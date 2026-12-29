"""PDF redaction engine for AnonPDF, built on PyMuPDF.

Redaction here is REAL: page content is physically removed by
``page.apply_redactions()``, not just painted over. The document is then
scrubbed (metadata, XMP, links, attachments, JavaScript, form values, hidden
text) and saved with garbage collection so removed objects do not survive.

Coordinates: text and image boxes come from PyMuPDF in *unrotated* page
space, which is also what redaction annotations expect. The preview image is
rendered *rotated*, so boxes are mapped with ``page.rotation_matrix`` for
display and back with ``page.derotation_matrix`` for manual boxes.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

import pymupdf

from ner import detect_language, find_ner
from pii import Match, find_pii
from statement import is_statement, relax

# Sample size (chars) for per-document language detection.
LANG_SAMPLE_CHARS = 2000

# Preview rendering defaults.
PREVIEW_DPI = 120
PREVIEW_QUALITY = 80

REDACT_FILL = (0, 0, 0)  # black box: the reader sees something was removed

IMAGE_LABEL = "Imagen"
MANUAL_LABEL = "Tachadura manual"
ANNOT_LABEL = "Anotación o comentario"
OFFPAGE_LABEL = "Texto fuera de la página"

# Catalog entries the output may keep. Everything else can carry code (/OpenAction,
# /AA) or document text outside the page content (structure tree, named
# destinations, page labels, attached files, application data).
_CATALOG_KEYS_TO_KEEP = frozenset(
    "Type Pages Version Extensions AcroForm OCProperties OutputIntents ViewerPreferences PageLayout Lang".split()
)
# Page entries dropped for the same reason.
_PAGE_KEYS_TO_DROP = ("AA", "AF")
# Dropped from any dictionary: XFA form data, and application data (often a full private copy of the content).
_KEYS_TO_DROP_ANYWHERE = ("XFA", "PieceInfo")
# Actions that run code, open something outside the document or send data out.
_ACTIVE_ACTIONS = frozenset(
    "JavaScript Launch URI SubmitForm ImportData GoToR GoToE GoTo3DView Rendition Movie Sound RichMediaExecute".split()
)

# Leak post-check only looks for values at least this long in raw objects.
POSTCHECK_MIN_CHARS = 6

# A page whose extracted text has more than this share of control or
# replacement characters is unreadable (e.g. fonts without ToUnicode):
# detection cannot see its contents, so the preview warns about it.
UNREADABLE_RATIO = 0.3


class RedactionLeakError(RuntimeError):
    """The output still contains text that was selected for redaction."""

# Detected values at least this long are also redacted wherever else they
# appear in the document (NER is context-dependent and may miss repeats).
PROPAGATE_MIN_CHARS = 4

# Images smaller than this (points, either side) are decoration, not content.
MIN_IMAGE_SIDE = 8

# rawdict without embedded image data, with ligatures expanded ("ﬁ" -> "fi")
# so regexes and NER see plain text.
_TEXT_FLAGS = (
    pymupdf.TEXTFLAGS_RAWDICT
    & ~pymupdf.TEXT_PRESERVE_IMAGES
    & ~pymupdf.TEXT_PRESERVE_LIGATURES
)

# For seeing text drawn outside the page: the clip flag must be cleared too,
# a clip=INFINITE_RECT() alone is not always honored.
_UNCLIPPED_FLAGS = _TEXT_FLAGS & ~pymupdf.TEXT_MEDIABOX_CLIP

Box = tuple[float, float, float, float]


@dataclass
class Finding:
    """A single preview/redaction candidate with PDF coordinates."""

    id: str
    page: int  # 1-based page number
    label: str  # Spanish display label
    text: str  # matched string (or image description)
    rects: list[Box]  # unrotated PDF rects (x0, y0, x1, y1)
    start: int = 0
    end: int = 0
    enabled: bool = True
    kind: str = "text"  # "text" | "image"
    vector: bool = False  # drawn as line art: removing it must delete the drawing, not just text


@dataclass
class PageText:
    """Text of one page plus the box of every character.

    ``boxes[i]`` is the bbox of ``text[i]``, or None for the synthetic
    newlines inserted between lines and blocks. Detection runs on ``text``,
    so match offsets map to exact character boxes — no re-searching.
    """

    text: str
    boxes: list[Box | None]
    # Indices where a hyphen-wrapped line was joined to the previous one:
    # a match crossing one still gets a separate rect per line.
    joins: frozenset[int] = frozenset()


_SOFT_HYPHEN = "\u00ad"
# Characters that, ending a line, may be a word-wrap hyphen.
_LINE_END_HYPHENS = ("-", _SOFT_HYPHEN, "\u2010")


def _union(a: Box, b: Box) -> Box:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _page_text(page: pymupdf.Page) -> PageText:
    """Page text with one box per character.

    Words wrapped with a hyphen at the end of a line are joined for
    detection ("Gimé-" + "nez" -> "Giménez"): a soft hyphen is always
    dropped, a plain one only when a lowercase letter follows (a digit or
    capital means a real hyphen: "234-" + "567", "Pérez-" + "Gómez", and so
    does an email local part: "ana-" + "perez@x.com"); either
    way the newline goes. A dropped hyphen widens the box of the character
    before it, so the redaction still covers it. Privacy beats precision: a
    false join only changes a match slightly, a missed one leaks half a name.
    """
    chars: list[str] = []
    boxes: list[Box | None] = []
    joins: set[int] = set()

    def add(c: str, box: Box) -> None:
        if c == _SOFT_HYPHEN:  # invisible: never part of a word for detection
            if boxes and boxes[-1] is not None:
                boxes[-1] = _union(boxes[-1], box)
            return
        chars.append(c)
        boxes.append(box)

    for block in page.get_text("rawdict", flags=_TEXT_FLAGS)["blocks"]:
        lines = [
            [(c, tuple(ch["bbox"])) for span in line["spans"] for ch in span["chars"] for c in ch["c"]]
            for line in block.get("lines", [])
        ]
        for i, line in enumerate(lines):
            for c, box in line:
                add(c, box)
            wrapped = i + 1 < len(lines) and lines[i + 1] and line and line[-1][0] in _LINE_END_HYPHENS
            if wrapped:
                nxt = "".join(c for c, _ in lines[i + 1])
                # "ana-" + "perez@x.com": a hyphen inside an email local part is real.
                if line[-1][0] != _SOFT_HYPHEN and lines[i + 1][0][0].islower() and "@" not in nxt.split()[0]:
                    chars.pop()
                    hyphen_box = boxes.pop()
                    if boxes and boxes[-1] is not None:
                        boxes[-1] = _union(boxes[-1], hyphen_box)
                joins.add(len(chars))
                continue  # joined: no newline
            chars.append("\n")
            boxes.append(None)
        chars.append("\n")
        boxes.append(None)
    return PageText("".join(chars), boxes, frozenset(joins))


def _is_unreadable(text: str) -> bool:
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return False
    bad = sum(1 for c in chars if not c.isprintable() or c == "\ufffd")
    return bad / len(chars) > UNREADABLE_RATIO


def _span_rects(
    boxes: list[Box | None], start: int, end: int, joins: frozenset[int] = frozenset()
) -> list[Box]:
    """Union the character boxes of text[start:end], one rect per line."""
    rects: list[Box] = []
    cur: Box | None = None
    for i, b in enumerate([*boxes[start:end], None], start):
        if cur is not None and (b is None or i in joins):
            rects.append(cur)
            cur = None
        if b is not None:
            cur = b if cur is None else _union(cur, b)
    return rects


def _document_language(texts: list[str]) -> str:
    """Detect the document language once, from the concatenated first pages."""
    return detect_language.__wrapped__("".join(texts)[:LANG_SAMPLE_CHARS])  # uncached: once per document


def _overlaps(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start < e and s < end for s, e in spans)


def _matches_for_text(text: str, language: str) -> list[Match]:
    """Regex PII first, then NER; regex wins on overlapping spans."""
    matches = find_pii(text)
    regex_spans = [(m.start, m.end) for m in matches]
    for m in find_ner(text, language):
        if not _overlaps(m.start, m.end, regex_spans):
            matches.append(m)
    return matches


# re.IGNORECASE also equates i/I with İ and ı, s with ſ and k with the Kelvin sign.
_FOLD_SPECIAL = str.maketrans({"İ": "i", "ı": "i", "ſ": "s", "\u212a": "k"})
_NON_ASCII_RE = re.compile(r"[^\x00-\x7f]")


def _fold(s: str) -> str:
    """Fold for a substring prefilter that never rejects an IGNORECASE regex match.

    Non-ASCII characters collapse to one placeholder (their case variants can differ
    in str.lower()), so a regex match always implies a match of the folded strings.
    """
    return _NON_ASCII_RE.sub("\0", s.translate(_FOLD_SPECIAL).lower())


def _propagate(texts: list[str], per_page: list[list[Match]]) -> None:
    """Add every other occurrence of each detected value, on every page.

    Whole-word, whitespace-tolerant matching: "Juan Pérez" also matches
    "Juan\\nPérez" but never the inside of a longer token.
    """
    known: dict[str, str] = {}
    for matches in per_page:
        for m in matches:
            if len(m.text) >= PROPAGATE_MIN_CHARS:
                known.setdefault(m.text, m.pattern)
    patterns = [
        (
            re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, value.split())) + r"(?!\w)", re.IGNORECASE),
            label,
            _fold(" ".join(value.split())),
        )
        for value, label in known.items()
    ]
    for text, matches in zip(texts, per_page):
        spans = [(m.start, m.end) for m in matches]
        collapsed = _fold(" ".join(text.split()))
        for regex, label, needle in patterns:
            if needle not in collapsed:  # cheap prefilter: thousands of values x pages
                continue
            for hit in regex.finditer(text):
                if not _overlaps(hit.start(), hit.end(), spans):
                    matches.append(Match(label, hit.group(0), hit.start(), hit.end()))
                    spans.append((hit.start(), hit.end()))


def _image_findings(page: pymupdf.Page) -> list[Finding]:
    """One disabled finding per visible image: the user decides."""
    findings: list[Finding] = []
    seen: set[Box] = set()
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"])
        box = (r.x0, r.y0, r.x1, r.y1)
        if r.width < MIN_IMAGE_SIDE or r.height < MIN_IMAGE_SIDE or box in seen:
            continue
        seen.add(box)
        findings.append(
            Finding(
                id=uuid.uuid4().hex,
                page=page.number + 1,
                label=IMAGE_LABEL,
                text=f"Imagen {len(findings) + 1} ({info['width']}×{info['height']} px)",
                rects=[box],
                enabled=False,
                kind="image",
            )
        )
    return findings


BARCODE_LABEL = "Código de barras"
DRAWN_BARCODE_TEXT = "Código de barras dibujado"
_MIN_BARS = 20
_MIN_BAR_LENGTH = 10.0  # points
_MAX_BAR_WIDTH = 8.0
_MAX_BAR_GAP = 10.0
_CAPTION_MARGIN = 14.0  # the code printed next to the bars
_CAPTION_RE = re.compile(r"(?<!\w)(?=\w*\d{4})[A-Z0-9]{8,}(?!\w)")

_CAPTION_TAIL_RE = re.compile(r"(?<!\w)\d+(?!\w)")


def _drawn_rects(page: pymupdf.Page) -> list[Box]:
    """Bounding box of every subpath drawn on the page, stroke width included."""
    out: list[Box] = []
    for d in page.get_cdrawings():
        pad = (d.get("width") or 0) / 2 if "s" in d["type"] else 0
        cur: Box | None = None
        last = None
        for item in d.get("items", ()):  # clip and group entries have none
            if item[0] == "l":
                a, b = item[1], item[2]
                box = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
                if cur is not None and a == last:
                    cur = _union(cur, box)
                else:
                    if cur is not None:
                        out.append((cur[0] - pad, cur[1] - pad, cur[2] + pad, cur[3] + pad))
                    cur = box
                last = b
            elif item[0] in ("re", "qu"):
                r = pymupdf.Rect(item[1]) if item[0] == "re" else pymupdf.Quad(item[1]).rect
                out.append((r.x0 - pad, r.y0 - pad, r.x1 + pad, r.y1 + pad))
        if cur is not None:
            out.append((cur[0] - pad, cur[1] - pad, cur[2] + pad, cur[3] + pad))
    return out


def _barcode_boxes(page: pymupdf.Page) -> list[Box]:
    """Barcodes drawn as line art, upright or sideways.

    A run of at least ``_MIN_BARS`` thin parallel bars of equal extent. Uneven spacing
    tells it from a grid or a ruler, whose lines repeat at a fixed step.
    """
    rects = _drawn_rects(page)
    found: list[Box] = []
    for axis in (0, 1):  # bars side by side along x, then along y
        other = 1 - axis
        groups: dict[tuple[int, int], list[Box]] = {}
        for r in rects:
            if r[axis + 2] - r[axis] <= _MAX_BAR_WIDTH and r[other + 2] - r[other] >= _MIN_BAR_LENGTH:
                groups.setdefault((round(r[other] / 4), round(r[other + 2] / 4)), []).append(r)
        for bars in groups.values():
            bars.sort(key=lambda r: r[axis])
            run = [bars[0]]
            for r in [*bars[1:], None]:
                if r is not None and r[axis] - run[-1][axis + 2] <= _MAX_BAR_GAP:
                    run.append(r)
                    continue
                steps = {round(b[axis] - a[axis], 1) for a, b in zip(run, run[1:])}
                if len(run) >= _MIN_BARS and max(steps) - min(steps) > 0.3:
                    box = run[0]
                    for b in run[1:]:
                        box = _union(box, b)
                    # Guard bars run longer than the rest: same barcode, another group.
                    for other_box in [b for b in found if pymupdf.Rect(b).intersects(box)]:
                        found.remove(other_box)
                        box = _union(box, other_box)
                    found.append(box)
                run = [r]
    return found


def _add_captions(pt: PageText, matches: list[Match], barcodes: list[Box]) -> None:
    """The code printed along a drawn barcode says what the bars encode."""
    near = [pymupdf.Rect(b) + (-_CAPTION_MARGIN, -_CAPTION_MARGIN, _CAPTION_MARGIN, _CAPTION_MARGIN) for b in barcodes]

    def printed(regex: re.Pattern) -> list[tuple[re.Match, Box]]:
        spans = [(m, _span_rects(pt.boxes, m.start(), m.end(), pt.joins)) for m in regex.finditer(pt.text)]
        return [(m, rs[0]) for m, rs in spans if rs and any(n.intersects(rs[0]) for n in near)]

    codes = printed(_CAPTION_RE) if near else []
    # The code may go on after a gap: figures on the same printed line, in either direction.
    tails = [
        (m, r) for m, r in (printed(_CAPTION_TAIL_RE) if codes else [])
        if any(abs((r[a] + r[a + 2]) - (c[a] + c[a + 2])) < 4 for _, c in codes for a in [0 if c[3] - c[1] > c[2] - c[0] else 1])
    ]
    for m, _ in codes + tails:
        if any(o.start <= m.start() and m.end() <= o.end and o.pattern == BARCODE_LABEL for o in matches):
            continue
        matches[:] = [o for o in matches if not (m.start() <= o.start and o.end <= m.end())]
        matches.append(Match(BARCODE_LABEL, m.group(), m.start(), m.end()))


def detect_statement(pdf_bytes: bytes) -> bool:
    """Statement detection on the same text `analyze_pdf` relaxes (hyphen-joined `_page_text`)."""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return is_statement([_page_text(page).text for page in doc])


def analyze_pdf(pdf_bytes: bytes) -> list[Finding]:
    """Run PII + NER detection on every page and list its images.

    Returns a flat list of ``Finding`` objects with a stable id, Spanish
    label, matched text and exact unrotated PDF rectangles. Text findings
    default to enabled; image findings default to disabled.
    """
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        page_texts = [_page_text(page) for page in doc]
        texts = [pt.text for pt in page_texts]
        language = _document_language(texts)
        per_page = [_matches_for_text(t, language) for t in texts]
        if is_statement(texts):
            per_page = [relax(pt.text, ms, pt.boxes) for pt, ms in zip(page_texts, per_page)]
        barcodes = [_barcode_boxes(page) for page in doc]
        for pt, ms, boxes in zip(page_texts, per_page, barcodes):
            _add_captions(pt, ms, boxes)
        _propagate(texts, per_page)

        findings: list[Finding] = []
        for i, (pt, matches) in enumerate(zip(page_texts, per_page)):
            for m in sorted(matches, key=lambda m: m.start):
                rects = _span_rects(pt.boxes, m.start, m.end, pt.joins)
                if not rects:
                    continue
                findings.append(
                    Finding(
                        id=uuid.uuid4().hex,
                        page=i + 1,
                        label=m.pattern,
                        text=" ".join(m.text.split()),
                        rects=rects,
                        start=m.start,
                        end=m.end,
                    )
                )
            findings.extend(
                Finding(id=uuid.uuid4().hex, page=i + 1, label=BARCODE_LABEL,
                        text=DRAWN_BARCODE_TEXT, rects=[box], vector=True)
                for box in barcodes[i]
            )
            findings.extend(_image_findings(doc[i]))
    detect_language.cache_clear()  # its keys are paragraphs of this document
    return findings


def render_page(pdf_bytes: bytes, page_num: int, fmt: str = "jpeg") -> bytes:
    """Render one page (1-based) as JPEG (or PNG). Raises IndexError if out of range."""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        if not 1 <= page_num <= doc.page_count:
            raise IndexError(page_num)
        pix = doc[page_num - 1].get_pixmap(dpi=PREVIEW_DPI)
        return pix.tobytes(fmt, jpg_quality=PREVIEW_QUALITY) if fmt == "jpeg" else pix.tobytes(fmt)


def _normalize_rects(rects: list[Box], page: pymupdf.Page) -> list[dict[str, float]]:
    """Unrotated PDF rects -> {x,y,width,height} relative to the rendered image."""
    pw, ph = page.rect.width, page.rect.height
    norm: list[dict[str, float]] = []
    for box in rects:
        r = pymupdf.Rect(box) * page.rotation_matrix
        norm.append({"x": r.x0 / pw, "y": r.y0 / ph, "width": r.width / pw, "height": r.height / ph})
    return norm


def manual_rect(page: pymupdf.Page, x: float, y: float, width: float, height: float) -> Box:
    """Normalized box drawn on the rendered image -> unrotated PDF rect."""
    pw, ph = page.rect.width, page.rect.height
    r = pymupdf.Rect(x * pw, y * ph, (x + width) * pw, (y + height) * ph) & page.rect
    r = r * page.derotation_matrix
    return (r.x0, r.y0, r.x1, r.y1)


def preview_data(pdf_bytes: bytes, findings: list[Finding]) -> tuple[list[dict], list[dict]]:
    """Return (page_records, finding_records) for the preview UI.

    Page records carry the rendered pixel size (images are served lazily by
    the web layer). Finding rects are normalized to the rendered image.
    """
    scale = PREVIEW_DPI / 72
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        page_records = [
            {
                "page_num": page.number + 1,
                "width": round(page.rect.width * scale),
                "height": round(page.rect.height * scale),
                "has_text": bool(text.strip()),
                "unreadable": _is_unreadable(text),
            }
            for page, text in ((page, page.get_text()) for page in doc)
        ]
        finding_records = [
            {
                "id": f.id,
                "page_num": f.page,
                "label": f.label,
                "kind": f.kind,
                "matched_text": f.text,
                "enabled": f.enabled,
                "rects": _normalize_rects(f.rects, doc[f.page - 1]),
            }
            for f in findings
        ]
    return page_records, finding_records


def _offpage_text_rects(page: pymupdf.Page) -> list[Box]:
    """Boxes of characters drawn entirely outside the visible page.

    Text extraction clips to the page by default, so such text is never
    detected — yet it stays in the content stream for any other extractor.
    Invisible text is removed unconditionally.
    """
    area = page.rect * page.derotation_matrix
    rects: list[Box] = []
    for block in page.get_text("rawdict", flags=_UNCLIPPED_FLAGS, clip=pymupdf.INFINITE_RECT())["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for ch in span["chars"]:
                    r = pymupdf.Rect(ch["bbox"])
                    if not r.is_empty and not r.intersects(area):
                        rects.append((r.x0, r.y0, r.x1, r.y1))
    return rects


# Marked-content properties that carry text of their own (``/Span
# <</ActualText (...)>> BDC``): extractors read them even after the glyphs
# they describe are redacted. A name directly followed by a string only
# occurs inside such inline dictionaries.
_MARKED_TEXT_KEY_RE = re.compile(rb"/(?:ActualText|Alt|E)(?![\w#])\s*(?=[(<])")


def _string_end(data: bytes, start: int) -> int | None:
    """Index just past the PDF string (hex or literal) starting at *start*."""
    if data[start] == ord("<"):
        end = data.find(b">", start)
        return None if end < 0 else end + 1
    depth, i = 0, start
    while i < len(data):
        c = data[i]
        if c == ord("\\"):
            i += 2
            continue
        if c == ord("("):
            depth += 1
        elif c == ord(")"):
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


# ``BI <dict> ID <binary> EI``: the data is raw bytes and may look like
# anything, including "/E(", so stripping must leave it alone. The data has
# no reliable length, hence the usual "whitespace EI whitespace" delimiter.
_INLINE_IMAGE_RE = re.compile(rb"(?<!\S)BI(?=\s)(.*?)(?<!\S)ID(?:\r\n|[ \t\r\n\f\0])(.*?)(?<!\S)EI(?!\S)", re.S)


def _strip_marked_text(data: bytes) -> bytes:
    images = [m.span() for m in _INLINE_IMAGE_RE.finditer(data)]
    parts, pos = [], 0
    for m in _MARKED_TEXT_KEY_RE.finditer(data):
        if m.start() < pos or data.startswith(b"<<", m.end()):
            continue
        if any(s <= m.start() < e for s, e in images):
            continue
        end = _string_end(data, m.end())
        if end is not None:
            parts.append(data[pos : m.start()])
            pos = end
    parts.append(data[pos:])
    return b"".join(parts)


def _scrub_marked_text(doc: pymupdf.Document) -> None:
    """Drop /ActualText, /Alt and /E from every object of the document.

    Covers inline BDC dictionaries in page and form XObject streams (at any
    nesting depth) and the dictionaries they reference by name, whether
    indirect objects or inline in a /Resources /Properties entry. Walking all
    objects needs no traversal, so reference cycles between forms are moot.
    """
    content_xrefs = {x for page in doc for x in page.get_contents()}
    for xref in range(1, doc.xref_length()):
        if doc.xref_is_stream(xref) and (
            xref in content_xrefs or doc.xref_get_key(xref, "Subtype")[1] == "/Form"
        ):
            data = doc.xref_stream(xref) or b""
            cleaned = _strip_marked_text(data)
            if cleaned != data:
                doc.update_stream(xref, cleaned)
        # The dictionary only: update_object keeps a stream's data.
        obj = (doc.xref_object(xref, compressed=True) or "").encode("utf-8")
        cleaned = _strip_marked_text(obj)
        if cleaned != obj:
            doc.update_object(xref, cleaned.decode("utf-8"))


def _delete_annotations(page: pymupdf.Page) -> int:
    """Delete comments, notes, highlights, stamps... (not form fields)."""
    count = 0
    while (annot := page.first_annot) is not None:
        page.delete_annot(annot)
        count += 1
    return count


def _drop_document_text(doc: pymupdf.Document) -> None:
    """Bookmarks and every catalog entry the output does not need."""
    doc.set_toc([])
    mupdf = pymupdf.mupdf
    catalog = mupdf.pdf_load_object(pymupdf._as_pdf_document(doc), doc.pdf_catalog())
    # Not xref_set_key: it reads a slash in the document's own key names as a path and rejects blanks.
    for key in [mupdf.pdf_to_name(mupdf.pdf_dict_get_key(catalog, i)) for i in range(mupdf.pdf_dict_len(catalog))]:
        if key not in _CATALOG_KEYS_TO_KEEP:
            mupdf.pdf_dict_dels(catalog, key)


def _drop_active_content(doc: pymupdf.Document) -> None:
    """Remove scripts, external actions, XFA forms and embedded files wherever they are.

    ``scrub()`` only replaces JavaScript held in objects of their own. Most
    actions are written inline in the page, field or annotation that triggers
    them, so this walks every dictionary, nested ones included. The keys /A and
    /AA are never matched by name alone: fonts may be called that.
    """
    mupdf = pymupdf.mupdf
    pdf = pymupdf._as_pdf_document(doc)

    def name(obj, key: str) -> str:
        return mupdf.pdf_to_name(mupdf.pdf_dict_gets(obj, key))  # follows references

    for xref in range(1, doc.xref_length()):
        stack = [mupdf.pdf_load_object(pdf, xref)]
        while stack:
            obj = stack.pop()
            if mupdf.pdf_is_array(obj):
                stack += [mupdf.pdf_array_get(obj, i) for i in range(mupdf.pdf_array_len(obj))]
            elif mupdf.pdf_is_dict(obj):
                keys = [mupdf.pdf_to_name(mupdf.pdf_dict_get_key(obj, i)) for i in range(mupdf.pdf_dict_len(obj))]
                if name(obj, "S") in _ACTIVE_ACTIONS:
                    drop = keys
                elif name(obj, "Type") == "Page":
                    drop = _PAGE_KEYS_TO_DROP
                elif any(mupdf.pdf_is_string(mupdf.pdf_dict_gets(obj, k)) for k in ("F", "UF")):
                    drop = ("EF",)  # a file specification
                else:
                    drop = ()
                for key in (*drop, *_KEYS_TO_DROP_ANYWHERE):
                    mupdf.pdf_dict_dels(obj, key)
                stack += [mupdf.pdf_dict_get_val(obj, i) for i in range(mupdf.pdf_dict_len(obj))]
            # Indirect children are visited on their own turn; following them would loop.
            stack = [o for o in stack if not mupdf.pdf_is_indirect(o)]


def _assert_no_leak(out: bytes, values: set[str]) -> bool:
    """Fail closed if any redacted value is still in the output.

    Returns whether the check ran (it is skipped when there are no values to look for).

    Checks unclipped text of every page (whole word) and, for longer values,
    every non-binary object and stream verbatim.
    """
    if not values:
        return False
    values = sorted(values)
    word_res = [(v, re.compile(r"(?<!\w)" + re.escape(v) + r"(?!\w)")) for v in values]
    long_res = [(v, r) for v, r in word_res if len(v) >= POSTCHECK_MIN_CHARS]

    def found(res: list, haystack: str) -> bool:
        # A match implies the literal is a substring: a cheap test before the regex.
        return any(v in haystack and r.search(haystack) for v, r in res)

    with pymupdf.open(stream=out, filetype="pdf") as doc:
        for page in doc:
            text = " ".join(page.get_text(flags=_UNCLIPPED_FLAGS, clip=pymupdf.INFINITE_RECT()).split())
            if found(word_res, text):
                raise RedactionLeakError(f"page {page.number + 1}")
        for xref in range(1, doc.xref_length()):
            obj = doc.xref_object(xref, compressed=False) or ""
            chunks = [obj]
            # Exact subtype: "/Image" alone also matches /ImageB in a form's /ProcSet.
            binary = doc.xref_get_key(xref, "Subtype")[1] == "/Image" or "/Length1" in obj or "/FontFile" in obj or "Type1C" in obj
            if doc.xref_is_stream(xref) and not binary:
                chunks.append((doc.xref_stream(xref) or b"").decode("latin-1"))
            if any(found(long_res, chunk) for chunk in chunks):
                raise RedactionLeakError(f"object {xref}")
    return True


def _values_that_must_be_gone(findings: list[Finding], disabled_ids: set[str]) -> set[str]:
    """Redacted values that may not appear anywhere in the output.

    Only propagated values qualify (shorter ones are redacted where detected,
    other copies may legitimately stay), and never a value that also lives
    inside a finding the user chose to keep ("Juan" within a kept "Juan Pérez").
    """
    kept = [f.text for f in findings if f.id in disabled_ids]
    values = set()
    for f in findings:
        if f.id in disabled_ids or f.kind != "text" or f.vector or len(f.text) < PROPAGATE_MIN_CHARS:
            continue
        word = re.compile(r"(?<!\w)" + re.escape(f.text) + r"(?!\w)")
        if not any(word.search(k) for k in kept):
            values.add(f.text)
    return values


def _count_kept(page: pymupdf.Page, kept: list[Finding]) -> int:
    """How many unmarked text findings still have a character on the redacted page.

    Reads the page instead of trusting the choice: a manual box may have removed
    the value anyway, wholly (not kept) or in part (still kept). Call it before
    ``scrub()``, which drops hidden OCR text whose image still shows the value.
    """
    if not kept:
        return 0
    pt = _page_text(page)
    centers = [
        ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        for c, b in zip(pt.text, pt.boxes) if b is not None and not c.isspace()
    ]
    return sum(
        any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in f.rects for x, y in centers)
        for f in kept
    )


def redact_pdf(
    pdf_bytes: bytes,
    decisions: dict | None = None,
    findings: list[Finding] | None = None,
) -> tuple[bytes, dict]:
    """Redact findings, scrub the document and return ``(bytes, summary)``.

    When ``decisions`` is None every *enabled* finding is redacted (text yes,
    images no). Otherwise it must contain:

      - ``disabled_ids``: finding ids to skip (everything else is redacted)
      - ``manual``: list of ``{page_num, rect}`` unrotated PDF rectangles

    ``findings`` may be supplied to avoid re-analyzing the document.
    Raises ``RedactionLeakError`` if a redacted value survives in the output.
    """
    if findings is None:
        findings = analyze_pdf(pdf_bytes)
    if decisions is None:
        disabled_ids = {f.id for f in findings if not f.enabled}
        manual: list[dict] = []
    else:
        disabled_ids = set(decisions.get("disabled_ids", []))
        manual = list(decisions.get("manual", []))

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    page_count = doc.page_count
    language = _document_language([page.get_text() for page in doc])
    by_pattern: dict[str, int] = {}
    kept = 0

    def count(label: str, n: int = 1) -> None:
        if n:
            by_pattern[label] = by_pattern.get(label, 0) + n

    by_page: dict[int, list[Finding]] = {}
    for f in findings:
        by_page.setdefault(f.page, []).append(f)

    for page in doc:
        page_num = page.number + 1
        count(ANNOT_LABEL, _delete_annotations(page))

        for f in by_page.get(page_num, []):
            if f.id in disabled_ids:
                continue
            for rect in f.rects:
                page.add_redact_annot(rect, fill=REDACT_FILL)
            count(f.label)

        offpage = _offpage_text_rects(page)
        for rect in offpage:
            page.add_redact_annot(rect, fill=REDACT_FILL)
        count(OFFPAGE_LABEL, 1 if offpage else 0)

        # IMAGE_PIXELS blanks only the image pixels under a redaction: a box
        # over a scanned page really removes that content, the rest stays.
        # Vector art is kept for text findings (table rules, backgrounds)...
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        )

        # ...but a manual box must remove everything under it, including
        # vector signatures, logos and text converted to outlines. So must a drawn barcode.
        manual_boxes = [
            box["rect"] for box in manual
            if box.get("page_num") == page_num and not pymupdf.Rect(box["rect"]).is_empty
        ]
        drawn = [f for f in by_page.get(page_num, []) if f.vector]
        boxes = manual_boxes + [r for f in drawn if f.id not in disabled_ids for r in f.rects]
        if boxes:
            for rect in boxes:
                page.add_redact_annot(rect, fill=REDACT_FILL)
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
            )
            count(MANUAL_LABEL, len(manual_boxes))

        kept += _count_kept(page, [f for f in by_page.get(page_num, [])
                                   if f.kind == "text" and not f.vector and f.id in disabled_ids])
        if any(f.id in disabled_ids for f in drawn):
            left = [pymupdf.Rect(b) for b in _barcode_boxes(page)]
            kept += sum(f.id in disabled_ids and any(b.intersects(f.rects[0]) for b in left) for f in drawn)

    _scrub_marked_text(doc)

    # Metadata, XMP, links, attachments, form values, hidden text.
    doc.scrub()
    _drop_document_text(doc)
    _drop_active_content(doc)
    out = doc.tobytes(garbage=4, deflate=True)
    doc.close()

    verified = _assert_no_leak(out, _values_that_must_be_gone(findings, disabled_ids))

    summary = {
        "page_count": page_count,
        "language": language,
        "findings": by_pattern,
        "total": sum(by_pattern.values()),
        "verified": verified,
        "kept": kept,
    }
    return out, summary
