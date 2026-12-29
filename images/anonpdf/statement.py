"""Credit-card statement detection and layout helpers."""
import csv
import io
import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import astuple, dataclass, fields

import pymupdf

import pii
from pii import Match

_MARKERS = (
    "pago minimo", "fecha de cierre", "vencimiento", "limite de credito",
    "saldo anterior", "saldo actual", "total a pagar", "tarjeta de credito", "disponible",
)
_MIN_MARKERS = 3
_BASELINE_TOL = 2.0


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


# A statement must also mention a card: utility bills and bank-account statements
# share the saldo/vencimiento markers, and statement mode relaxes CI-dot detection.
_MASKED_CARD_RE = re.compile(r"(?:[*xX]{4}[ -]?){2,3}\d{4}")
_CARD_CANDIDATE_RE = re.compile(r"\b\d{4}(?:[ -]?\d{4}){3}\b")

# One movement = ONE visual row: starts with a date (dd/mm[/yy[yy]]) and ends with
# an amount (1.250.000, 15,49, -n, n-, n CR). `is_movement_row` is the single
# definition, shared by redaction (movement_spans, rows rebuilt from char boxes) and
# by the CSV parser (rows from page_lines).
# Gs: dotted thousands with optional ",dd" decimals (1.250.000, 485.300,00), or up to 9
# undotted digits (500, 485300) ONLY right after a currency mark (Gs., Gs, ₲): a bare
# number is too often a house number or a code. USD: n,dd. Not preceded by "/" so an
# installment (03/12) is never the amount.
_AMOUNT = (r"-?(?:(?<![\w.,/])(?:\d{1,3}(?:\.\d{3})+(?:,\d{2})?|\d+,\d{2})"
           r"|(?<!\w)(?:Gs\.?|₲)[ \t]*(?:\d{1,3}(?:\.\d{3})+(?:,\d{2})?|\d{1,9}))(?![\d.,])(?:-|[ \t]+CR)?")
_DATE_TOKEN = r"\d{2}/\d{2}(?:/\d{2}(?:\d{2})?)?\b"
MOVEMENT_RE = re.compile(r"^\s*" + _DATE_TOKEN + r".*?" + _AMOUNT + r"\s*$", re.IGNORECASE)
_DATE_RE = re.compile(r"(?:^[ \t]*|(?<=-))(" + _DATE_TOKEN + ")", re.MULTILINE)
# Header/summary rows. A movement row is rejected by an identity label, a summary
# phrase, or another header-only word; plain statement words (tarjeta, total, pago...)
# also name real movements ("SEGURO TARJETA", "PAGO TOTAL") and do not reject alone.
_IDENTITY_WORDS = frozenset(
    "titular tarjetahabiente cardholder nombre domicilio cliente socio sr sra documento cedula ci ruc telefono "
    "email direccion".split()
)
_OTHER_HEADER_WORDS = frozenset("cierre limite nro minimo estimado fecha tna tae".split())
_REJECT_WORDS = _IDENTITY_WORDS | _OTHER_HEADER_WORDS
_SUMMARY_PHRASES = (
    "saldo anterior", "saldo actual", "saldo a pagar", "pago minimo", "total a pagar",
    "limite de credito", "fecha de cierre", "vencimiento", "disponible",
    "deuda total", "saldo total", "total deuda", "monto a pagar", "importe a pagar", "saldo vencido",
    "pago total sugerido",
)
_STATEMENT_WORDS = frozenset(
    "tarjeta total pago cuenta interes intereses comision seguro monto importe cargo saldo "
    "deuda pagar tasa vencimiento disponible".split()
)
# Full set, for the row-above (header labels) rule and continuation rows.
_HEADER_WORDS = _REJECT_WORDS | _STATEMENT_WORDS
_BAND = 0.5  # max vertical-center distance, in date char heights, to share its visual row
_LABEL_WORDS = frozenset(
    "tarjeta saldo tasa importe gs pago total limite disponible vencimiento cierre "
    "interes intereses comision iva cuota moneda".split()
)
_NAME_LABELS = ("Nombre", "Ubicación")
_BOILERPLATE_LABELS = (*_NAME_LABELS, "Dirección", "RUC", "Email", "Teléfono")


def _has_card_marker(text: str) -> bool:
    if "tarjeta de credito" in _fold(" ".join(text.split())) or _MASKED_CARD_RE.search(text):
        return True
    return any(pii._luhn_ok(re.sub(r"\D", "", m.group(0))) for m in _CARD_CANDIDATE_RE.finditer(text))


def is_statement(texts: list[str]) -> bool:
    """True when >= 3 distinct statement markers and a card marker appear across all pages."""
    joined = " ".join(" ".join(t.split()) for t in texts)
    folded = _fold(joined)
    return sum(m in folded for m in _MARKERS) >= _MIN_MARKERS and _has_card_marker(joined)


# Layout A: an amount under 1.000 has no dots, so only the "NO 10%" column before it, on a
# two-date row, tells it from a merchant ending in a figure ("TIENDA*WEB 25").
_SMALL_AMOUNT_RE = re.compile(
    r"^(\s*" + _DATE_TOKEN + r"\s+" + _DATE_TOKEN + r"\s.*\s(?:NO|S[IÍ])(?:\s+\d{1,3}(?:,\d+)?%)?\s+)(-?)(\d{1,3})\s*$"
)


def _mark_small_amount(row: str) -> str:
    """Give an undotted small amount the currency mark that `_AMOUNT` asks for."""
    return _SMALL_AMOUNT_RE.sub(r"\1\2Gs. \3", row)


def is_movement_row(row: str) -> bool:
    """One visual row (cells joined by spaces) that is a movement: date first, amount last."""
    row = _mark_small_amount(" ".join(row.split()))
    return bool(MOVEMENT_RE.match(row)) and not _header_hits(row, _REJECT_WORDS) and not _labelled(row)


# Letter-spaced words ("T i t u l a r") and words glued by missing gaps ("TitularJUAN")
# must not hide a header word: also look in the row with single-letter runs joined
# and, for words of >= 5 letters, anywhere in the row with all separators removed.
# Dotted abbreviations ("C.I.", "R.U.C.", "C. I.") are joined the same way.
# Over-matching only keeps a real movement redacted (fails safe).
_LETTER_RUN_RE = re.compile(r"\b\w(?:\s+\w\b)+")
_DOTTED_LETTER_RE = re.compile(r"\b([^\W\d_])\.\s?(?=[^\W\d_]\b)")


def _row_words(row: str) -> set[str]:
    folded = _fold(row)
    joined = _LETTER_RUN_RE.sub(lambda m: re.sub(r"\s+", "", m.group()), folded)
    undotted = _DOTTED_LETTER_RE.sub(r"\1", folded)
    return set(re.findall(r"\w+", folded)) | set(re.findall(r"\w+", joined)) | set(re.findall(r"\w+", undotted))


def _header_hits(row: str, words: frozenset = _HEADER_WORDS) -> set[str]:
    """Header words of `words` plus summary phrases found in the row (folded, separators ignored)."""
    compact = re.sub(r"\W+", "", _fold(row))
    return ((words & _row_words(row)) | {w for w in words if len(w) >= 5 and w in compact}
            | {p for p in _SUMMARY_PHRASES if p.replace(" ", "") in compact})


# A statement word used as a label ("Tarjeta:", "Cuenta Nº 1234") introduces a value, often
# the holder's: separators before ":" are tolerated, letter-spaced labels are joined first.
_LABELLED_RE = re.compile(
    r"\b(?:" + "|".join(sorted(_HEADER_WORDS)) + r")[\s.]*(?::|n\.?\s?[o°º](?![a-z])|nro\b)"
)


def _labelled(row: str) -> bool:
    folded = _fold(row)
    joined = _LETTER_RUN_RE.sub(lambda m: re.sub(r"\s+", "", m.group()), folded)
    return bool(_LABELLED_RE.search(folded) or _LABELLED_RE.search(joined))


_COLUMN_HEADER_WORDS = frozenset("descripcion concepto detalle comercio establecimiento".split())


_CELL_GAP = 0.15  # horizontal gap, in char heights, that separates two drawn cells


def _row_text(chars: list[tuple[int, str, tuple]]) -> str:
    """Characters of one visual row (real spaces included) sorted by x.

    A space is also inserted where two glyphs are separated by a gap wider than
    `_CELL_GAP` char heights (cells drawn separately, without a space glyph), so the
    break scales with the type size instead of a fixed point distance.
    """
    out: list[str] = []
    prev = None
    for _, c, b in sorted(chars, key=lambda t: t[2][0]):
        if c.isspace():
            out.append(" ")
            continue
        if prev is not None and b[0] - prev[2] > _CELL_GAP * min(b[3] - b[1], prev[3] - prev[1]):
            out.append(" ")
        out.append(c)
        prev = b
    return "".join(out)


def movement_spans(text: str, boxes: list) -> list[tuple[int, int]]:
    """Offsets of the movements in a page text; `boxes` is the char bbox per offset (None = no box).

    A movement is one VISUAL row: every non-space character on the page whose vertical
    center is within half the smaller char height of the date's, whatever the drawing
    order. The date must be the leftmost thing on the row, the whole row (sorted by x)
    must pass `is_movement_row`, and the row above must not be a header-label row
    (>= 2 header words, unless it is the movement table's column header). The result is
    the runs of text offsets of that row, so other rows drawn in between are not covered.
    """
    boxed = [(i, c, b) for i, (c, b) in enumerate(zip(text, boxes)) if b is not None and c != "\n"]
    cys = {i: (b[1] + b[3]) / 2 for i, _, b in boxed}
    hs = {i: max(b[3] - b[1], 1.0) for i, _, b in boxed}
    # Sorted by vertical center so each row lookup is a bisect window, not a page scan.
    by_cy = sorted(boxed, key=lambda t: cys[t[0]])
    keys = [cys[t[0]] for t in by_cy]
    offsets = [t[0] for t in boxed]  # already sorted

    def band_of(center: float, h: float, below: float | None = None) -> list:
        lo, hi = bisect_left(keys, center - _BAND * h), bisect_right(keys, center + _BAND * h)
        return [t for t in by_cy[lo:hi] if abs(cys[t[0]] - center) <= _BAND * min(h, hs[t[0]])
                and (below is None or cys[t[0]] < below)]

    spans: list[tuple[int, int]] = []
    claimed: set[int] = set()
    for d in _DATE_RE.finditer(text):
        start, dend = d.start(1), d.end(1)
        if start in claimed or start not in cys or any(i not in cys for i in range(start, dend)):
            continue
        cy, h, x0 = cys[start], hs[start], boxes[start][0]
        band = sorted(band_of(cy, h))
        offs = {t[0] for t in band}
        row = [t for t in band if not t[1].isspace()]
        if any(t[2][0] < x0 - 0.5 for t in row) or not is_movement_row(_row_text(band)):
            continue
        # Nearest non-space char above the row (outside it) gives the row above.
        j = bisect_left(keys, cy) - 1
        while j >= 0 and (by_cy[j][1].isspace() or by_cy[j][0] in offs):
            j -= 1
        if j >= 0:
            arow = _row_text(sorted(t for t in band_of(keys[j], h, below=cy) if t[0] not in offs))
            # A labels row (>= 2 header words) protects the row under it, unless it is the
            # table's column header or itself a movement ("SEGURO TARJETA 15.000").
            if (len(_header_hits(arow)) >= 2 and not _COLUMN_HEADER_WORDS & _row_words(arow)
                    and not is_movement_row(arow)):
                continue
        claimed |= offs
        run_start = prev = None
        for i in sorted(offs):
            if run_start is None:
                run_start = i
            elif bisect_right(offsets, prev) < bisect_left(offsets, i):  # a boxed char of another row between
                spans.append((run_start, prev + 1))
                run_start = i
            prev = i
        spans.append((run_start, prev + 1))
    return sorted(spans)


# Foreign purchase detail, drawn on its own row under the movement (layout C):
# "LOC.: SPRINGFIELD 9,99 LIQ.MARCA U$: 9,99 COTIZ.: 7.312,45 73.052".
_FX_ROW_RE = re.compile(r"^\s*LOC\.?\s*:.*\bLIQ\.\s*MARCA\b.*" + _AMOUNT + r"\s*$", re.IGNORECASE)
# What may introduce an amount: a signed summary label ("(+) Compras y cargos del mes") or
# "G." as a currency mark. "G." after a capitalized word is an initial ("Juan G. 4.567.812").
_AMOUNT_LABEL_RE = re.compile(r"\([+=-]\)[^\d]*$|(?i:\bdeuda anterior)\s*$|(?:^|[^\w\s]|\b[a-záéíóúñ]+)\s*G\.\s*$")
_DOTTED_RE = re.compile(r"(?<![\w.,])\d{1,3}(?:\.\d{3})+(?![\w,]|\.\d)")
_CHARGE_WORDS = frozenset(
    "dias mora morat moratorio punit punitorio int interes intereses cgos cargos comis comision comisiones "
    "deveng susp iva compras cuotas deuda saldo tasa anual nominal efectiva gastos financieros mes "
    "linea credito disponible".split()
)
_MIN_CHARGE_WORDS = 3  # distinct, on the row: "Mora" alone is also a surname
# The bank's own help lines (layout D): label right before the phone, or on the row above.
_HELP_LINE_RE = re.compile(r"(?:call center|bloqueo de tarjeta)\s*:\s*$")
_HELP_HEADING = "asistencia al viajero"
# Words of the printed form that NER takes for names or places; none of them names a person.
_FORM_WORDS = frozenset(("pago minimo", "credito", "accede", "americanos", "dolares americanos", "factura",
                         "call center", "paraguay"))


def _row_around(boxes: list, text: str, start: int) -> tuple[str, str, str]:
    """(whole visual row, its part left of `start`, the row above) for the character at `start`."""
    if boxes[start] is None:
        return "", "", ""
    b0 = boxes[start]
    cy, h = (b0[1] + b0[3]) / 2, max(b0[3] - b0[1], 1.0)
    boxed = [(i, c, b) for i, (c, b) in enumerate(zip(text, boxes)) if b is not None and c != "\n"]

    def band(center: float, below: float) -> list:
        return [t for t in boxed if (c := (t[2][1] + t[2][3]) / 2) < below
                and abs(c - center) <= _BAND * min(h, max(t[2][3] - t[2][1], 1.0))]

    row = band(cy, float("inf"))
    top = min((t[2][1] + t[2][3]) / 2 for t in row)
    above = [(t[2][1] + t[2][3]) / 2 for t in boxed if not t[1].isspace() and (t[2][1] + t[2][3]) / 2 < top]
    rows = (row, [t for t in row if t[2][0] < b0[0]], band(max(above), top) if above else [])
    return tuple(" ".join(_row_text(r).split()) for r in rows)


def _is_amount(value: str, row: str, left: str, above: str) -> bool:
    """An unlabelled dotted number (CI-shaped) that its visual row shows to be an amount."""
    if _IDENTITY_WORDS & (_header_hits(row, _IDENTITY_WORDS) | _header_hits(above, _IDENTITY_WORDS)):
        return False
    if value.count(".") == 1 or _FX_ROW_RE.match(row) or _AMOUNT_LABEL_RE.search(left):
        return True
    # A run of figures opening the row (credit line, available, plan table); one alone may be a CI.
    figures = re.match(r"[\d.,\s-]*", row).group()
    return not re.search(r"[^\d.,\s-]", left) and len(_DOTTED_RE.findall(figures)) >= 2


def _is_boilerplate(m: Match, row: str, left: str = "", above: str = "") -> bool:
    """A bank label or purchase city that detection took for personal data."""
    if m.pattern == "Teléfono" and (_HELP_LINE_RE.search(_fold(left)) or _HELP_HEADING in _fold(above)):
        return True
    folded = _fold(" ".join(m.text.split()))
    bare = folded.strip(".,:;")
    if m.pattern not in _NAME_LABELS:
        return False
    if bare in _FORM_WORDS:
        return True
    if _FX_ROW_RE.match(row) or re.fullmatch(r"(?:g\. ?)+", folded):  # "G. G.": currency marks
        return True
    words = set(re.findall(r"[^\W\d_]+", folded))
    return (words <= _CHARGE_WORDS and not _IDENTITY_WORDS & _header_hits(row, _IDENTITY_WORDS)
            and len(_CHARGE_WORDS & _row_words(row)) >= _MIN_CHARGE_WORDS)


# Layouts A and D print the holder block as left-aligned lines: "Surname, Name", address, city, "Zona".
_HOLDER_NAME_RE = re.compile(r"[^\W\d_][^\d,]*,\s*[^\W\d_][^\d,]*")
_HOLDER_MAX_GAP = 45.0  # points between two consecutive lines of the block
_HOLDER_MAX_LINES = 6
_ALIGN_TOL = 4.0


def _holder_block(text: str, boxes: list) -> list[Match]:
    """Name and address lines stacked above the "Zona" label, whatever NER makes of them.

    Only cells that start at the label's left edge count, so other header figures on the
    same rows stay. Without a "Surname, Name" line on top it is not the holder block.
    """
    out: list[Match] = []
    for z in re.finditer(r"\bZona\b", text):
        anchor = boxes[z.start()]
        if anchor is None:
            continue
        cells = []
        for w in re.finditer(r"(?<!\S)\S", text):
            b = boxes[w.start()]
            if b is None or abs(b[0] - anchor[0]) > _ALIGN_TOL or b[3] > anchor[3] - 1:
                continue
            end = w.start()  # the cell ends at the line end, a run of spaces or a wide gap
            for i in range(w.start(), len(text)):
                if boxes[i] is None or text[i:i + 3].isspace() and "\n" not in text[i:i + 3]:
                    break
                if boxes[i][0] - boxes[max(end - 1, w.start())][2] > 2 * (b[3] - b[1]):
                    break
                end = i + 1
            cells.append((b[1], w.start(), w.start() + len(text[w.start():end].rstrip())))
        block, top = [], anchor[1]
        for y, start, end in sorted(cells, reverse=True)[:_HOLDER_MAX_LINES]:
            if top - y > _HOLDER_MAX_GAP:
                break
            block.append((start, end))
            top = y
        names = [i for i, (a, b) in enumerate(block) if _HOLDER_NAME_RE.fullmatch(text[a:b])]
        if names:
            out += [Match("Nombre" if i == names[-1] else "Dirección", text[a:b], a, b)
                    for i, (a, b) in enumerate(block[:names[-1] + 1]) if re.search(r"\w", text[a:b])]
    return out


def _value_after(text: str, boxes: list, start: int, end: int) -> list[tuple[int, int]]:
    """Offsets of the number printed right of the label text[start:end], whatever its length or drawing order."""
    if boxes[start] is None or boxes[end - 1] is None:
        return []
    b, right = boxes[start], boxes[end - 1][2]
    cy, h = (b[1] + b[3]) / 2, b[3] - b[1]
    row = sorted((bx[0], bx[2], i) for i, bx in enumerate(boxes)
                 if bx is not None and not start <= i < end and not text[i].isspace() and bx[0] >= right - 0.3 * h
                 and abs((bx[1] + bx[3]) / 2 - cy) <= _BAND * h)
    picked: list[int] = []
    for x0, x1, i in row:
        if x0 - right > (1.5 if picked else 4) * h or not (text[i].isdigit() or text[i] in "+()-/."):
            break
        picked.append(i)
        right = x1
    while picked and not text[picked[-1]].isdigit():
        picked.pop()
    if sum(text[i].isdigit() for i in picked) < 4:
        return []
    spans: list[tuple[int, int]] = []
    for i in sorted(picked):
        if spans and not text[spans[-1][1]:i].strip(" "):
            spans[-1] = (spans[-1][0], i + 1)
        else:
            spans.append((i, i + 1))
    return spans


_DEBIT_ACCOUNT_RE = re.compile(r"\bCta\.\s?Cte\.\s?:")
# Not \b: the previous cell may end in a digit glued to the label ("*0001Tel: 555123").
_HEADER_PHONE_RE = re.compile(r"(?<![^\W\d_])Tel\.?\s?:")


def relax(text: str, matches: list[Match], boxes: list) -> list[Match]:
    """Statement-mode filter: keep amounts, merchants and labels, mask the card down to 4 digits.

    The "Tel:" figure beside the holder block is taken for the holder's phone. Some
    issuers print an unrelated number there: redacting it is the safe mistake.
    """
    spans = movement_spans(text, boxes)
    out: list[Match] = []
    for m in matches:
        if m.pattern in _BOILERPLATE_LABELS and _is_boilerplate(m, *_row_around(boxes, text, m.start)):
            continue
        if m.pattern == "Cédula de identidad":
            # A dotted number without a C.I. label is an amount inside a movement or where
            # its row says so; elsewhere it needs no C.I. label in the row above.
            if (pii._CI_DOT_RE.fullmatch(m.text) and not pii._has_context(text, m.start, pii._CI_CTX)
                    and (any(a <= m.start and m.end <= b for a, b in spans)
                         or _is_amount(m.text, *_row_around(boxes, text, m.start)))):
                continue
        elif m.pattern in _NAME_LABELS:
            if any(m.start < b and a < m.end for a, b in spans):
                continue
            words = list(re.finditer(r"\S+", m.text))
            while words and _fold(words[-1].group().strip(".,:;")) in _LABEL_WORDS:
                words.pop()
            if not words:
                continue
            end = words[-1].end()
            if end < len(m.text):
                m = Match(m.pattern, m.text[:end], m.start, m.start + end)
        elif m.pattern == "Tarjeta de crédito":
            cut = re.search(r"[\s-]*\d{4}\s*$", m.text)
            if cut and cut.start() > 0:
                m = Match(m.pattern, m.text[: cut.start()], m.start, m.start + cut.start())
        out.append(m)
    holder = _holder_block(text, boxes)
    # The name again elsewhere on the page (debit account), perhaps drawn in pieces or reordered.
    for part in {p for h in holder if h.pattern == "Nombre" for p in re.findall(r"[^\W\d_]{4,}", h.text)}:
        holder += [Match("Nombre", m.group(), m.start(), m.end())
                   for m in re.finditer(rf"(?<!\w){part}(?!\w)", text, re.IGNORECASE)
                   if not any(h.start <= m.start() and m.end() <= h.end for h in holder)
                   and not any(a <= m.start() and m.end() <= b for a, b in spans)]
    labels = [("Cuenta bancaria", m) for m in _DEBIT_ACCOUNT_RE.finditer(text)]
    if holder:
        tops = [boxes[h.start][1] for h in holder if h.pattern == "Dirección"]
        labels += [("Teléfono", m) for m in _HEADER_PHONE_RE.finditer(text)
                   if boxes[m.start()] and tops and min(tops) - 5 <= boxes[m.start()][1] <= max(tops) + 20]
    holder += [Match(label, text[a:b], a, b) for label, m in labels for a, b in _value_after(text, boxes, m.start(), m.end())]
    return [m for m in out if not any(h.start <= m.start and m.end <= h.end for h in holder)] + holder


def page_lines(page: pymupdf.Page) -> list[str]:
    """Words grouped by baseline (~2 pt), sorted by x, joined with one space."""
    words = sorted(page.get_text("words"), key=lambda w: w[3])
    rows: list[list[tuple]] = []
    for w in words:
        if rows and abs(w[3] - rows[-1][-1][3]) <= _BASELINE_TOL:
            rows[-1].append(w)
        else:
            rows.append([w])
    return [" ".join(w[4] for w in sorted(r, key=lambda w: w[0])) for r in rows]


@dataclass
class Movement:
    fecha: str
    codigo: str
    descripcion: str
    cuota: str
    moneda: str
    monto_moneda_original: str
    monto_gs: int | None
    tipo: str
    fecha_proceso: str = ""  # last, so earlier CSV columns keep their place


_TRAILING_AMOUNT_RE = re.compile(_AMOUNT + r"\s*$", re.IGNORECASE)
_CODE_RE = re.compile(r"(?:Op\.?\s*)?\d{5,}")
_INSTALLMENT_RE = re.compile(r"\d{1,2}/\d{1,2}")
_FOREIGN_RE = re.compile(r"\d+,\d{2}")
_FX_DOTTED_RE = re.compile(r"\d{1,3}(?:\.\d{3})+,\d{2}")  # 1.234,56: foreign only after a mark
_FX_MARK_RE = re.compile(r"USD|US\$|U\$S", re.IGNORECASE)
_FX_TAIL_RE = re.compile(r"(?:^|\s)(?:USD|US\$|U\$S)$", re.IGNORECASE)
_MAX_CONTINUATION = 60  # chars of a wrapped description line
_FOOTER_RE = re.compile(r"^\s*p(?:agina|ag\b\.?)\s*\d")
_TIPOS = (
    ("pago", re.compile(r"\bpago\b(?! de (?:factura|servicio))")), ("iva", re.compile(r"\biva\b")),
    ("interes", re.compile(r"\binteres")),
    ("comision", re.compile(r"\b(?:comision|seguro|seg\.|cargo|cuota anual|renov\. cuota|mantenim)")),
)


# Two-date rows (layout C): operation date, process date, voucher number, merchant, installment,
# and a "NO 10%" rate column before the amount.
_TWO_DATES_RE = re.compile(r"^\s*" + _DATE_TOKEN + r"\s+(" + _DATE_TOKEN + r")\s+")
_DATES_ONLY_RE = re.compile(r"^\s*" + _DATE_TOKEN + r"\s+" + _DATE_TOKEN + r"[^A-Za-z]*$")
_VOUCHER_RE = re.compile(r"\d{4,}(?=\s)")
_RATE_COLUMN_RE = re.compile(r"\s+(?:NO|S[IÍ])(?:\s+\d{1,3}(?:,\d+)?%)?$")
_FX_USD_RE = re.compile(r"\bLIQ\.\s*MARCA\s+U\$S?\s*:?\s*-?([\d.]*\d,\d{2})", re.IGNORECASE)


def _tipo(desc: str) -> str:
    folded = _fold(desc)
    return next((t for t, rx in _TIPOS if rx.search(folded)), "consumo")


def _parse_movement(row: str) -> Movement:
    row = " ".join(row.split())
    m = _TRAILING_AMOUNT_RE.search(row)
    amount, middle = m.group(0).strip(), row[:m.start()].strip()
    negative = amount.startswith("-") or amount.endswith("-") or amount.upper().endswith("CR")
    foreign = "," in amount and "." not in amount  # 485.300,00 is Gs with decimals
    fx = _FX_TAIL_RE.search(middle)
    if fx:  # "USD 1.234,56": a foreign amount, whatever its shape
        foreign, middle = True, middle[:fx.start()].strip()
    digits = re.sub(r"\D", "", amount.split(",")[0] if not foreign else amount)
    gs = None if foreign else (-int(digits) if negative else int(digits))
    middle = re.sub(r"(?i)(?:\bGs\.?|₲)$", "", middle).strip()
    date, _, rest = middle.partition(" ")
    code = process_date = ""
    two = _TWO_DATES_RE.match(middle)
    if two:
        process_date, rest = two.group(1), middle[two.end():]
    cm = (_VOUCHER_RE if two else _CODE_RE).match(rest)
    if cm:
        code, rest = cm.group(0), rest[cm.end():].strip()
    if two:  # a long merchant runs into the installment column ("CHURRASQUER01/10"); "R" marks a reversal
        rest = re.sub(r"(?<=[^\W\d_]|\s)(\d{2}/\d{2})R?$", r" \1", rest)
    tokens = rest.split()
    cuota = moneda = original = ""
    # Right-to-left: the foreign amount (optionally "USD x") and the installment sit after the merchant.
    drop: set[int] = set()
    for i in range(len(tokens) - 1, -1, -1):
        marked = i > 0 and _FX_MARK_RE.fullmatch(tokens[i - 1])
        if not original and (_FOREIGN_RE.fullmatch(tokens[i]) or marked and _FX_DOTTED_RE.fullmatch(tokens[i])):
            original = tokens[i].replace(".", "").replace(",", ".")
            moneda = "USD"
            drop |= {i, i - 1} if marked else {i}
        elif not cuota and _INSTALLMENT_RE.fullmatch(tokens[i]):
            cuota = tokens[i]
            drop.add(i)
    tokens = [t for i, t in enumerate(tokens) if i not in drop]
    if foreign:
        value = re.sub(r"(?i)\s*CR$|-", "", amount).replace(".", "").replace(",", ".")
        original, moneda = ("-" if negative else "") + value, moneda or "USD"
    if negative and original and not original.startswith("-"):
        original = "-" + original
    desc = " ".join(tokens)
    return Movement(date, code, desc, cuota, moneda, original, gs, _tipo(desc), process_date)


def _drop_rate_column(row: str) -> str:
    """Two-date rows without their rate column: "Deuda NO 10%" also reads as a "Deuda Nº" label."""
    row = _mark_small_amount(row)
    amount = _TRAILING_AMOUNT_RE.search(row)
    if not amount or not _TWO_DATES_RE.match(row):
        return row
    return f"{_RATE_COLUMN_RE.sub('', row[:amount.start()].rstrip())} {amount.group(0).strip()}"


def _parse_foreign(head: str, detail: str) -> Movement:
    """A foreign purchase drawn on two rows: dates and merchant, then city and amounts."""
    m = _parse_movement(f"{head} {_TRAILING_AMOUNT_RE.search(detail).group(0).strip()}")
    usd = _FX_USD_RE.search(detail)
    if usd:
        sign = "-" if m.monto_gs is not None and m.monto_gs < 0 else ""
        m.moneda, m.monto_moneda_original = "USD", sign + usd.group(1).replace(".", "").replace(",", ".")
    return m


_SUMMARY_FIELDS = (
    ("saldo anterior", r"saldo anterior|deuda anterior"),
    ("saldo actual", r"saldo actual|total a pagar|deuda total del per[ií]odo"),
    ("deuda total", r"deuda total"),
    ("pago mínimo", r"pago m[ií]nimo"),
    ("límite de crédito", r"l[ií]mite de cr[eé]dito"),
    ("disponible", r"disponible"),
    ("fecha de cierre", r"fecha de cierre"),
    ("vencimiento", r"vencimiento|vence"),
    ("TNA", r"tna"),
    ("TAE", r"tae"),
)
_SUMMARY_VALUE = r"[\s:]*(?:Gs\.?\s*)?(\d{2}/\d{2}/\d{2,4}|-?\d[\d.,]*%?)"


# Layout C summary tables: the labels are in a header row, so the values are read by position.
_CREDIT_LINE_ROW_RE = re.compile(r"(?:^|\s)(\d[\d.]*) (\d[\d.]*) \(=\) deuda total (?=\d)", re.IGNORECASE)
# Letter-spaced header closing its row; the value closes the row of figures below it.
_MIN_PAYMENT_RE = re.compile(r"= p ?a ?g ?o m ?i ?n ?i ?m ?o\n[\d., -]*?(\d[\d.]*)$", re.MULTILINE)
_CURRENT_DATES_RE = re.compile(r"\bactual (\d{2}/\d{2}/\d{2,4}) (\d{2}/\d{2}/\d{2,4})", re.IGNORECASE)


def _center_rows(page: pymupdf.Page) -> list[str]:
    """Like `page_lines`, by vertical center: figures larger than their label miss its baseline."""
    rows: list[list[tuple]] = []
    for w in sorted(page.get_text("words"), key=lambda w: w[1] + w[3]):
        if rows and (w[1] + w[3] - rows[-1][-1][1] - rows[-1][-1][3]) / 2 <= _BASELINE_TOL:
            rows[-1].append(w)
        else:
            rows.append([w])
    return [" ".join(w[4] for w in sorted(r, key=lambda w: w[0])) for r in rows]


def _table_summary(text: str) -> dict[str, str]:
    """Summary values whose label is a column header instead of the text before them."""
    folded, found = _fold(text), {}
    line = _CREDIT_LINE_ROW_RE.search(folded)
    if line and re.search(r"linea de credito\s+disponible", folded):
        found["límite de crédito"], found["disponible"] = line.groups()
    minimum = _MIN_PAYMENT_RE.search(folded)
    if minimum:
        found["pago mínimo"] = minimum.group(1)
    dates = _CURRENT_DATES_RE.search(folded)
    if dates and re.search(r"\bcierre\s+vencimiento\b", folded):
        found["fecha de cierre"], found["vencimiento"] = dates.groups()
    return found


def parse_statement(pdf_bytes: bytes) -> tuple[list[Movement], list[tuple[str, str]]]:
    """Movements and summary (campo, valor) pairs read from the (redacted) statement PDF."""
    movements: list[Movement] = []
    other: list[str] = []
    centered: list[str] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for page in doc:
            centered += _center_rows(page)
            prev = False  # the previous row was a movement that may continue on this one
            head = ""  # the previous row was a purchase whose amounts are on this one
            for row in page_lines(page):
                pending, head = head, ""
                row = _drop_rate_column(row)
                if pending and _FX_ROW_RE.match(row):
                    movements.append(_parse_foreign(pending, row))
                    prev = False
                elif _TWO_DATES_RE.match(row) and not _TRAILING_AMOUNT_RE.search(row):
                    head, prev = row, False
                elif _DATES_ONLY_RE.match(row):  # closing and due dates next to a summary figure
                    prev = False
                    other.append(row)
                elif is_movement_row(row):
                    movements.append(_parse_movement(row))
                    # Two-date rows never wrap: what follows is a section title ("COMPRAS LOCALES").
                    prev = not _TWO_DATES_RE.match(row)
                elif (prev and ":" not in row and not _header_hits(row)
                      and not _TRAILING_AMOUNT_RE.search(row)
                      and not _FOOTER_RE.match(_fold(row))
                      and len(cont := " ".join(row.split())) <= _MAX_CONTINUATION
                      and not cont.endswith(".")):
                    # At most one wrapped line per movement; prose (long, or a sentence) is not one.
                    last = movements[-1]
                    last.descripcion = f"{last.descripcion} {cont}"
                    last.tipo = _tipo(last.descripcion)
                    prev = False
                else:
                    prev = False
                    other.append(row)
    text = "\n".join(other)
    by_center = "\n".join(centered)
    table = _table_summary(by_center)
    # In the table layout a label's baseline row holds another label's figure: read by center.
    source = by_center if table else text
    summary = []
    for name, label in _SUMMARY_FIELDS:
        found = re.search(rf"\b(?:{label}){_SUMMARY_VALUE}", source, re.IGNORECASE)
        value = table.get(name) or (found and found.group(1))
        if value:
            summary.append((name, value))
    return movements, summary


def _csv_bytes(header: list[str], rows) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


# Spreadsheets run cells starting with these as formulas (CSV injection).
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _text_cell(v: str) -> str:
    # A negative number ("-1.000") is data, not a formula; "-1+A1" still is one.
    risky = v.startswith(_FORMULA_START) and not re.fullmatch(r"-\d[\d.,]*", v)
    return "'" + v if risky else v


def movements_csv(movements: list[Movement]) -> bytes:
    """Text cells (codigo, descripcion) are formula-escaped; numeric ones are left as is."""
    def cells(m: Movement) -> list:
        row = ["" if v is None else v for v in astuple(m)]
        row[1], row[2] = _text_cell(m.codigo), _text_cell(m.descripcion)
        return row
    return _csv_bytes([f.name for f in fields(Movement)], (cells(m) for m in movements))


def summary_csv(summary: list[tuple[str, str]]) -> bytes:
    return _csv_bytes(["campo", "valor"], ((_text_cell(k), _text_cell(v)) for k, v in summary))
