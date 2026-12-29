"""Imported once by the fork server (see jobs.py): every job inherits the loaded models."""

import jobs  # noqa: F401  (the job code itself, so children do not import it)
from ner import detect_language, find_ner, get_analyzer

get_analyzer()
# Language profiles and parts of the pipelines load on first use: without this, every job would pay for it.
for text in ("Mi nombre es Ana y vivo en Asunción.", "My name is Ann and I live in Austin."):
    find_ner(text, detect_language(text))
detect_language.cache_clear()
