# Realistic PDF corpus

Nine small PDFs with fictitious data (example.com emails, test card numbers,
invented people) plus one JSON manifest each. `run_corpus.py` pushes every PDF
through the real pipeline and writes `REPORT.md` with what was missed.

```bash
.venv/bin/python tests/corpus/generate.py     # rebuild PDFs + manifests (needs /usr/bin/soffice)
.venv/bin/python tests/corpus/run_corpus.py   # run the pipeline, rewrite REPORT.md (~10 s)
```

- Most PDFs come from LibreOffice headless (HTML -> Writer -> PDF); the form,
  the `/ActualText` page and the no-ToUnicode file are post-processed with PyMuPDF.
- Manifest (`<name>.json`): `redact` = planted sensitive values with a `type`;
  `keep` = values that must survive (false-positive probes). `probe` tags the
  known weak spot (R2, R3, D2, D3, D4) a failure maps to.
- A planted value counts as detected only if it is gone from the unclipped page
  text (names/addresses: every word) and from all non-binary PDF objects/streams
  (literal and UTF-16BE hex). Pipeline exceptions (e.g. `RedactionLeakError`)
  are recorded per document.
- `run_corpus.py` is a measurement tool: it always exits 0. Regenerating the
  PDFs changes their bytes (timestamps) but not the report.
