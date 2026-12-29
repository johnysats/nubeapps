"""Benchmark for large PDFs (roadmap P1): analysis time, peak RSS, redaction time, preview size.

    .venv/bin/python tests/bench_large.py [pages] [--profile]

Generates a text PDF with PII on every page (no files written), then times
analyze_pdf, the upload/preview round trip through the web layer and redact_pdf.
"""

import cProfile
import pstats
import re
import resource
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pymupdf
from fastapi.testclient import TestClient

from main import app
from redactor import analyze_pdf, redact_pdf

NAMES = ["María Fernanda López", "Juan Carlos Giménez", "Roberto Villalba", "Ana Beatriz Cardozo"]
FILLER = (
    "El presente informe resume las actividades del período y las decisiones "
    "tomadas por el comité durante la reunión ordinaria celebrada en la sede."
)


def build(pages: int) -> bytes:
    doc = pymupdf.open()
    for p in range(pages):
        page = doc.new_page()
        y = 60
        for i in range(48):
            n = p * 48 + i
            if i % 6 == 0:
                line = f"Responsable: {NAMES[n % 4]}, correo persona{n}@example.com, tel. 0981 {100000 + n % 900000}"
            elif i % 6 == 3:
                line = f"Cédula {1 + n % 9}.{200 + n % 700}.{100 + n % 800} - Asunción, Paraguay"
            else:
                line = FILLER[: 60 + (n % 40)]
            page.insert_text((50, y), line, fontsize=9)
            y += 14
    return doc.tobytes(garbage=3, deflate=True)


def rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    pages = int(args[0]) if args else 150
    pdf = build(pages)
    print(f"pages={pages} size={len(pdf) / 1e6:.2f} MB")
    with TestClient(app) as client:  # lifespan warms the NER models
        analyze_pdf(build(2))
        base = rss_mb()
        prof = cProfile.Profile() if "--profile" in sys.argv else None
        t = time.perf_counter()
        if prof:
            prof.enable()
        findings = analyze_pdf(pdf)
        if prof:
            prof.disable()
        t_an = time.perf_counter() - t
        print(f"analyze: {t_an:.1f} s, {len(findings)} findings, peak RSS {rss_mb():.0f} MB (before: {base:.0f})")
        if prof:
            pstats.Stats(prof).sort_stats("cumulative").print_stats(18)
        t = time.perf_counter()
        up = client.post("/upload", files={"file": ("big.pdf", pdf, "application/pdf")}, follow_redirects=False)
        t_up = time.perf_counter() - t
        t = time.perf_counter()
        html = client.get(up.headers["location"]).text
        t_pv = time.perf_counter() - t
        rows = len(re.findall(r'<li class="(?:group|row)', html))
        print(f"upload (analysis): {t_up:.1f} s; preview render: {t_pv:.2f} s; HTML {len(html) / 1e6:.2f} MB, {rows} list rows")
        t = time.perf_counter()
        out, summary = redact_pdf(pdf, findings=findings)
        print(f"redact: {time.perf_counter() - t:.1f} s, {summary['total']} redactions, out {len(out) / 1e6:.2f} MB, peak RSS {rss_mb():.0f} MB")


if __name__ == "__main__":
    main()
