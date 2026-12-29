"""Run the real redaction pipeline over the corpus and write REPORT.md.

For each ``<name>.pdf`` + ``<name>.json``: ``analyze_pdf`` -> enable every
finding (images included) -> ``redact_pdf``, then check the output:

* each planted value must be absent from extracted text (unclipped, with
  widget values) and from every decompressed object/stream (literal and
  UTF-16BE hex, which is how /ActualText is stored);
* each must-keep value that was present in the source must still be there.

This is a measurement tool, not a gate: it always exits 0.

Usage: .venv/bin/python tests/corpus/run_corpus.py
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))

from redactor import _UNCLIPPED_FLAGS, RedactionLeakError, analyze_pdf, redact_pdf  # noqa: E402

# Planted value statuses. OK = detected and removed; the rest count as missed.
OK, LEAKED, PARTIAL, RAW_ONLY, BLIND, BLOCKED = (
    "ok", "leaked", "partial", "raw_only", "blind", "blocked")
STATUS_TEXT = {
    OK: "removed",
    LEAKED: "still in page text",
    PARTIAL: "partly removed (some words survive)",
    RAW_ONLY: "gone from page text but still in file objects",
    BLIND: "never extractable from the source (pipeline blind)",
    BLOCKED: "pipeline raised, no output produced",
}
STOPWORDS = {"del", "los", "las", "and", "the", "por", "con"}
TOKEN_RE = re.compile(r"\w+", re.UNICODE)


# --------------------------------------------------------------------------
# Extraction helpers
# --------------------------------------------------------------------------

def collapse(text: str) -> str:
    return " ".join(text.replace("\u00ad", "").split())


def text_variants(text: str) -> list[str]:
    """Plain collapsed text plus a variant with end-of-line hyphens joined."""
    plain = collapse(text)
    joined = collapse(re.sub(r"[-\u00ad]\s*\n\s*", "", text))  # hyphen was only a break mark
    kept = collapse(re.sub(r"(?<=-)\s*\n\s*", "", text))  # hyphen belongs to the value
    return list(dict.fromkeys([plain, joined, kept]))


def extract_text(data: bytes) -> str:
    parts = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            parts.append(page.get_text(flags=_UNCLIPPED_FLAGS, clip=pymupdf.INFINITE_RECT()))
            for w in page.widgets() or []:
                if w.field_value:
                    parts.append(str(w.field_value))
    return "\n".join(parts)


def all_strings(data: bytes) -> str:
    """Every decompressed stream and object source of a PDF, concatenated."""
    parts = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for xref in range(1, doc.xref_length()):
            obj = doc.xref_object(xref, compressed=False) or ""
            parts.append(obj)
            # Embedded font programs and images are binary: a short digit
            # string matches by chance there (same exclusion as redactor).
            binary = "/Image" in obj or "/Length1" in obj or "/FontFile" in obj or "Type1C" in obj
            if doc.xref_is_stream(xref) and not binary:
                parts.append((doc.xref_stream(xref) or b"").decode("latin-1"))
    return "\n".join(parts)


def in_raw(value: str, raw: str, raw_lower: str) -> bool:
    if value in raw:
        return True
    return value.encode("utf-16-be").hex() in raw_lower  # /ActualText style


def word_in(token: str, variants: list[str]) -> bool:
    rx = re.compile(r"(?<!\w)" + re.escape(token) + r"(?!\w)", re.IGNORECASE)
    return any(rx.search(v) for v in variants)


def contains(value: str, variants: list[str]) -> bool:
    v = collapse(value).lower()
    return any(v in t.lower() for t in variants)


def tokens_of(entry: dict) -> list[str]:
    """Words that must individually disappear (names and addresses only)."""
    if entry["type"] not in ("name", "address"):
        return []
    words = TOKEN_RE.findall(entry["value"]) + [
        w for frag in entry.get("fragments", []) for w in TOKEN_RE.findall(frag)]
    return sorted({w for w in words if len(w) >= 3 and w.lower() not in STOPWORDS})


# --------------------------------------------------------------------------
# Per-document run
# --------------------------------------------------------------------------

def image_rects(data: bytes) -> list[tuple[int, pymupdf.Rect]]:
    rects = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            for img in page.get_images(full=True):
                for r in page.get_image_rects(img[0]):
                    rects.append((page.number, pymupdf.Rect(r)))
    return rects


def image_blanked(src: bytes, out: bytes) -> bool:
    """True when every image area of the source renders (near) black in the output."""
    rects = image_rects(src)
    if not rects:
        return False
    with pymupdf.open(stream=out, filetype="pdf") as doc:
        for pno, rect in rects:
            pix = doc[pno].get_pixmap(clip=rect, dpi=72, colorspace=pymupdf.csGRAY)
            if sum(pix.samples) / max(1, len(pix.samples)) > 25:
                return False
    return True


def run_document(manifest: dict, src: bytes) -> dict:
    res = {"manifest": manifest, "error": None, "findings": [], "summary": None,
           "planted": [], "keep": [], "unplanned": [], "src_issues": []}
    src_variants = text_variants(extract_text(src))
    src_raw = all_strings(src)
    src_raw_lower = src_raw.lower()
    blind_doc = manifest.get("unextractable", False)

    out = None
    try:
        findings = analyze_pdf(src)
        for f in findings:
            f.enabled = True
        res["findings"] = findings
        out, res["summary"] = redact_pdf(src, None, findings)
    except RedactionLeakError as exc:
        res["error"] = f"RedactionLeakError: {exc}"
    except Exception as exc:  # measurement tool: record and go on
        res["error"] = f"{type(exc).__name__}: {exc}"

    out_variants = text_variants(extract_text(out)) if out else []
    out_raw = all_strings(out) if out else ""
    out_raw_lower = out_raw.lower()

    for entry in manifest["redact"]:
        row = {"entry": entry, "status": OK, "detail": ""}
        res["planted"].append(row)
        if entry["type"] == "image":
            if out is None:
                row["status"] = BLOCKED
            elif not image_blanked(src, out):
                row["status"] = LEAKED
                row["detail"] = "image area not blank in output"
            continue
        value = entry["value"]
        present = contains(value, src_variants) or in_raw(value, src_raw, src_raw_lower)
        if not present:
            if blind_doc:
                row["status"] = BLIND
            else:
                row["status"] = "source_missing"
                res["src_issues"].append(value)
            continue
        if not contains(value, src_variants) and blind_doc:
            row["status"] = BLIND
            continue
        if out is None:
            row["status"] = BLOCKED
            continue
        toks = tokens_of(entry)
        left = [t for t in toks if word_in(t, out_variants)]
        if contains(value, out_variants) or (toks and len(left) == len(toks)):
            row["status"] = LEAKED
        elif left:
            row["status"] = PARTIAL
            row["detail"] = "left: " + ", ".join(left)
        elif in_raw(value, out_raw, out_raw_lower):
            row["status"] = RAW_ONLY

    for entry in manifest["keep"]:
        row = {"entry": entry, "status": "kept", "detail": ""}
        res["keep"].append(row)
        value = entry["value"]
        if blind_doc:
            row["status"] = "n/a"
        elif not contains(value, src_variants):
            row["status"] = "source_missing"
            res["src_issues"].append(value)
        elif out is None:
            row["status"] = "n/a"
        elif not contains(value, out_variants):
            row["status"] = "removed"

    planted_lower = [collapse(e["value"]).lower() for e in manifest["redact"] if e["type"] != "image"]
    planted_lower += [collapse(fr).lower() for e in manifest["redact"] for fr in e.get("fragments", [])]
    seen = set()
    for f in res["findings"]:
        if f.kind != "text":
            continue
        t = collapse(f.text).lower()
        if any(t in p or p in t for p in planted_lower):
            continue
        seen.add((f.label, f.text.strip()))
    res["unplanned"] = sorted(seen)
    return res


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

def pct(n: int, total: int) -> str:
    return f"{100 * n / total:.0f}%" if total else "-"


def md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def build_report(results: list[dict]) -> str:
    L: list[str] = []
    add = L.append

    planted = [(r, p) for r in results for p in r["planted"] if p["status"] != "source_missing"]
    ok = sum(1 for _, p in planted if p["status"] == OK)
    keeps = [(r, k) for r in results for k in r["keep"] if k["status"] in ("kept", "removed")]
    removed = sum(1 for _, k in keeps if k["status"] == "removed")
    errors = [r for r in results if r["error"]]

    add("# Corpus report (R1)")
    add("")
    add("Generated by `tests/corpus/run_corpus.py` from the PDFs in this directory. "
        "Every finding is enabled (images included) and the output is checked against each manifest. "
        "This is a measurement, not a gate. Regenerate with the commands in `README.md`.")
    add("")
    add("## Summary")
    add("")
    add(f"- Documents: {len(results)}; pipeline errors: {len(errors)}")
    add(f"- Planted sensitive values: {len(planted)}; removed: {ok} ({pct(ok, len(planted))}); "
        f"missed: {len(planted) - ok} ({pct(len(planted) - ok, len(planted))})")
    add(f"- Must-keep values: {len(keeps)}; wrongly removed (false positives): {removed} "
        f"({pct(removed, len(keeps))})")
    issues = [(r, v) for r in results for v in r["src_issues"]]
    if issues:
        add(f"- CORPUS PROBLEM: {len(issues)} manifest values are not in the source PDF text: "
            + "; ".join(f"{r['manifest']['document']}: {v}" for r, v in issues))
    add("")

    add("## Per document")
    add("")
    add("| Document | Planted | Removed | Missed | Keep | False positives | Pipeline error |")
    add("|---|---:|---:|---:|---:|---:|---|")
    for r in results:
        pl = [p for p in r["planted"] if p["status"] != "source_missing"]
        pok = sum(1 for p in pl if p["status"] == OK)
        kp = [k for k in r["keep"] if k["status"] in ("kept", "removed")]
        kr = sum(1 for k in kp if k["status"] == "removed")
        err = md_escape(r["error"]) if r["error"] else "-"
        add(f"| {r['manifest']['document']} | {len(pl)} | {pok} | {len(pl) - pok} "
            f"| {len(kp)} | {kr} | {err} |")
    add("")

    add("## Per type (planted values)")
    add("")
    add("| Type | Planted | Removed | Missed | Miss rate |")
    add("|---|---:|---:|---:|---:|")
    by_type: dict[str, list[str]] = defaultdict(list)
    for _, p in planted:
        by_type[p["entry"]["type"]].append(p["status"])
    for t in sorted(by_type):
        sts = by_type[t]
        o = sts.count(OK)
        add(f"| {t} | {len(sts)} | {o} | {len(sts) - o} | {pct(len(sts) - o, len(sts))} |")
    add("")

    add("## False positives (must-keep values, by category)")
    add("")
    add("| Category | Checked | Removed | Rate |")
    add("|---|---:|---:|---:|")
    by_cat: dict[str, list[str]] = defaultdict(list)
    for _, k in keeps:
        by_cat[k["entry"]["category"]].append(k["status"])
    for c in sorted(by_cat):
        sts = by_cat[c]
        rm = sts.count("removed")
        add(f"| {c} | {len(sts)} | {rm} | {pct(rm, len(sts))} |")
    add("")

    add("## Failures")
    add("")
    add("Missed planted values and wrongly removed must-keep values, with the roadmap item they probe "
        "(`-` = not tied to a roadmap item: a new finding).")
    add("")
    add("| Document | Kind | Type / category | Value | Result | Probe | Note |")
    add("|---|---|---|---|---|---|---|")
    failures = 0
    for r in results:
        doc = r["manifest"]["document"]
        for p in r["planted"]:
            if p["status"] in (OK, "source_missing"):
                continue
            e = p["entry"]
            result = STATUS_TEXT[p["status"]] + (f" ({p['detail']})" if p["detail"] else "")
            add(f"| {doc} | missed | {e['type']} | {md_escape(e['value'])} | {result} "
                f"| {e.get('probe', '-')} | {md_escape(e.get('note', ''))} |")
            failures += 1
        for k in r["keep"]:
            if k["status"] != "removed":
                continue
            e = k["entry"]
            add(f"| {doc} | false positive | {e['category']} | {md_escape(e['value'])} "
                f"| removed although it must stay | {e.get('probe', '-')} | {md_escape(e.get('note', ''))} |")
            failures += 1
    if not failures:
        add("| - | - | - | - | none | - | - |")
    add("")

    add("## Missed values by result")
    add("")
    add("| Result | Count |")
    add("|---|---:|")
    by_status: dict[str, int] = defaultdict(int)
    for _, p in planted:
        if p["status"] != OK:
            by_status[p["status"]] += 1
    for st in sorted(by_status):
        add(f"| {STATUS_TEXT[st]} | {by_status[st]} |")
    if not by_status:
        add("| none | 0 |")
    add("")

    add("## Roadmap probes")
    add("")
    add("| Probe | Planted missed / total | Keep removed / total | Documents |")
    add("|---|---:|---:|---|")
    probes: dict[str, dict] = defaultdict(lambda: {"p": [], "k": [], "docs": set()})
    for r in results:
        doc = r["manifest"]["document"]
        for p in r["planted"]:
            if "probe" in p["entry"] and p["status"] != "source_missing":
                probes[p["entry"]["probe"]]["p"].append(p["status"])
                probes[p["entry"]["probe"]]["docs"].add(doc)
        for k in r["keep"]:
            if "probe" in k["entry"] and k["status"] in ("kept", "removed"):
                probes[k["entry"]["probe"]]["k"].append(k["status"])
                probes[k["entry"]["probe"]]["docs"].add(doc)
    for name in sorted(probes):
        d = probes[name]
        miss = sum(1 for s in d["p"] if s != OK)
        rm = d["k"].count("removed")
        add(f"| {name} | {miss} / {len(d['p'])} | {rm} / {len(d['k'])} | {', '.join(sorted(d['docs']))} |")
    add("")

    add("## Detections not in the manifest")
    add("")
    add("Findings whose text matches no planted value. Not automatically wrong (an unplanned real "
        "datum is fine; a stray word is a false positive); review by hand.")
    add("")
    any_unplanned = False
    for r in results:
        if not r["unplanned"]:
            continue
        any_unplanned = True
        add(f"- **{r['manifest']['document']}**: "
            + "; ".join(f"{md_escape(t)} [{label}]" for label, t in r["unplanned"]))
    if not any_unplanned:
        add("- none")
    add("")

    add("## Detail per document")
    add("")
    for r in results:
        m = r["manifest"]
        add(f"### {m['document']} - {m['title']}")
        add("")
        add(m["description"])
        add("")
        if r["error"]:
            add(f"Pipeline error: `{md_escape(r['error'])}`")
            add("")
        if r["summary"]:
            counts = ", ".join(f"{k}: {v}" for k, v in sorted(r["summary"]["findings"].items()))
            add(f"Language: {r['summary']['language']}; redactions by label: {counts or 'none'}.")
            add("")
        add("| Planted value | Type | Result |")
        add("|---|---|---|")
        for p in r["planted"]:
            e = p["entry"]
            res = STATUS_TEXT.get(p["status"], p["status"]) + (f" ({p['detail']})" if p["detail"] else "")
            add(f"| {md_escape(e['value'])} | {e['type']} | {res} |")
        add("")
        add("| Must-keep value | Category | Result |")
        add("|---|---|---|")
        for k in r["keep"]:
            e = k["entry"]
            add(f"| {md_escape(e['value'])} | {e['category']} | {k['status']} |")
        add("")
    return "\n".join(L).rstrip() + "\n"


def main() -> int:
    results = []
    for mpath in sorted(HERE.glob("*.json")):
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        src = (HERE / manifest["document"]).read_bytes()
        print(f"running {manifest['document']} ...", flush=True)
        results.append(run_document(manifest, src))
    report = build_report(results)
    (HERE / "REPORT.md").write_text(report, encoding="utf-8")
    print(f"wrote {HERE / 'REPORT.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
