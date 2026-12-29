"""NER-based PII detection for AnonPDF (milestone 2).

Detects names of people, locations/addresses and organizations with
Microsoft Presidio on top of spaCy, for Spanish (Paraguay) and English
(USA) documents. Runs 100% offline once the spaCy models are downloaded.

Models: ``es_core_news_md`` + ``en_core_web_md`` (medium, not lg: the lg
models are ~5x bigger for a small accuracy gain — not worth it for
personal local use).

Language detection: ``langdetect`` (tiny, pure-python, offline; good
enough for an es/en binary choice — heavier detectors add no value here).
"""

from __future__ import annotations

import re
import threading
import unicodedata
from functools import lru_cache

from langdetect import DetectorFactory, detect
from langdetect.lang_detect_exception import LangDetectException
from presidio_analyzer import AnalyzerEngine
from presidio_analyzer.nlp_engine import NlpEngineProvider

from pii import Match

# Conservative threshold: below this score NER candidates are dropped.
# Do not go below 0.35 — noise explodes (common words flagged as names).
NER_SCORE_THRESHOLD = 0.4

# Presidio entity type -> Spanish display label.
_LABELS = {
    "PERSON": "Nombre",
    "LOCATION": "Ubicación",
    "GPE": "Ubicación",
    "ORG": "Organización",
}

_ENGINE_MODELS = [
    {"lang_code": "es", "model_name": "es_core_news_md"},
    {"lang_code": "en", "model_name": "en_core_web_md"},
]

_analyzer: AnalyzerEngine | None = None
_analyzer_lock = threading.Lock()

# langdetect is probabilistic; pin the seed so results are reproducible.
DetectorFactory.seed = 0

# Matches that are pure digits/punctuation are junk for NER (regexes
# already own numbers — avoid double redaction).
_JUNK_RE = re.compile(r"[\W\d_]+", re.UNICODE)

MIN_MATCH_CHARS = 3

# Paragraphs at least this long get their own language detection (mixed es/en documents);
# shorter ones are too noisy for langdetect and use the caller's language.
MIN_LANG_CHARS = 80
_NER_BATCH = 64  # texts per spaCy pipe call
_PARAGRAPH_RE = re.compile(r"[^\n]+(?:\n(?!\n)[^\n]*)*")

# Form-field labels the md models often tag as names/places ("Teléfono",
# "Ciudad") or glue onto the entity on the next line ("Giménez\nCorreo").
# Compared lowercase and without accents. Single words only.
_FIELD_LABELS = frozenset(
    """
    apellido apellidos asunto banco barrio cargo cedula cel celular ciudad
    cliente contacto correo cuenta departamento direccion domicilio edad
    email empresa estado fax fecha firma localidad movil nacionalidad nombre
    nombres observacion observaciones ocupacion pais profesion referencia
    representante ruc sexo tel telefono titular
    beneficiario distrito documento genero parentesco provincia referencias solicitante sucursal
    address city client company contact country customer date email employee
    mobile name phone signature state title zip
    identidad cant cantidad descripcion c.i
    """.split()
)

# Words that are never PII when they make up the whole entity ("la Ley",
# a heading, a payment term). Whole-entity only: "Ley" is also a surname.
_GENERIC_ENTITIES = frozenset(
    """
    ley decreto articulo codigo referencias atentamente contado transferencia postulacion
    ingeniero ingeniera analista jefe jefa gerente docente abogado abogada contador contadora
    licenciado licenciada director directora secretario secretaria asistente administrador
    administradora vendedor vendedora medico medica enfermero enfermera profesor profesora
    """.split()
)
_ARTICLES = frozenset("el la los las un una".split())
_JOB_TITLE_RE = re.compile(
    r"(?:jef[ae]|gerente|analista|ingenier[oa]|director[a]?|coordinador[a]?|encargad[oa]|"
    r"licenciad[oa]|abogad[oa]|docente|profesor[a]?)\s+(?:de|del|en)\b",
    re.IGNORECASE,
)
_TITLE_TAIL_RE = re.compile(r"\s+(?:de|del|en)\b", re.IGNORECASE)
# A job title right before an entity: "Ingeniero en [Informática]" names a field, not a place.
_JOB_PREFIX_RE = re.compile(_JOB_TITLE_RE.pattern + r"\s+$", re.IGNORECASE)
# "Departamento de [Ventas]": a company unit, not a place.
_UNIT_PREFIX_RE = re.compile(r"(?:departamento|[áa]rea|gerencia|secci[óo]n|divisi[óo]n)\s+$", re.IGNORECASE)
_BUSINESS_UNITS = frozenset(
    """
    ventas compras finanzas personal contabilidad sistemas marketing administracion logistica
    produccion operaciones legal rrhh calidad mantenimiento tesoreria comercial
    """.split()
)
# A bank is an organization, not personal data.
_ORG_PREFIXES = frozenset({"banco"})

_TOKEN_RE = re.compile(r"\S+")
# Legal-entity suffix: a company name, never a person or a place.
_LEGAL_SUFFIX = r"(?:S\.?A\.?(?:E\.?|C\.?I\.?)?|S\.?R\.?L\.?|Ltda\.?|Inc\.?|LLC|Corp\.?)"
_LEGAL_RE = re.compile(r"\s" + _LEGAL_SUFFIX + r"(?!\w)")
_NEXT_FIELD_RE = re.compile(r"[ \t]*[^\s:]{1,30}(?:[ \t]+[^\s:]{1,30}){0,2}[ \t]*:")


def _fold(word: str) -> str:
    """Lowercase, strip accents and surrounding punctuation."""
    decomposed = unicodedata.normalize("NFD", word.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip(".,:;()")


def _trim_labels(text: str, start: int, end: int) -> tuple[int, int]:
    """Shrink [start, end) so it holds no field labels at either edge.

    Also cuts a span at the first line break whose next line starts with
    "label:" — that is the next form field, not the entity.
    """
    while True:
        tokens = [(start + m.start(), start + m.end()) for m in _TOKEN_RE.finditer(text[start:end])]
        if not tokens:
            return start, start
        if _fold(text[slice(*tokens[0])]) in _FIELD_LABELS:
            start = tokens[1][0] if len(tokens) > 1 else end
            continue
        last = text[slice(*tokens[-1])]
        # "N°" (número) cut right before its sign is a label fragment.
        if _fold(last) in _FIELD_LABELS or (last == "N" and text[end : end + 1] in ("°", "º")):
            end = tokens[-2][1] if len(tokens) > 1 else start
            continue
        newline = text.find("\n", start, end)
        while newline != -1:
            # The next line is another form field or a job title, not part of the name.
            # A line with a digit inside the span ("Firmante 4") is a heading, never part of a name.
            line_end = text.find("\n", newline + 1, end)
            line_end = end if line_end == -1 else line_end
            if (
                _NEXT_FIELD_RE.match(text, newline + 1)
                or _JOB_TITLE_RE.match(text, newline + 1)
                or re.search(r"\d", text[newline + 1 : line_end])
            ):
                break
            newline = text.find("\n", newline + 1, end)
        if newline != -1:
            end = newline
            continue
        return start, end


def get_analyzer() -> AnalyzerEngine:
    """Return the singleton AnalyzerEngine, building it on first call.

    Raises OSError if a spaCy model is missing. Loading happens only here,
    never at import time (models take seconds to load).
    """
    global _analyzer
    if _analyzer is None:
        with _analyzer_lock:
            if _analyzer is None:
                provider = NlpEngineProvider(
                    nlp_configuration={
                        "nlp_engine_name": "spacy",
                        "models": _ENGINE_MODELS,
                    }
                )
                _analyzer = AnalyzerEngine(
                    nlp_engine=provider.create_engine(),
                    supported_languages=["es", "en"],
                )
    return _analyzer


@lru_cache(maxsize=4096)  # repeated headers/lines in long documents
def detect_language(sample: str) -> str:
    """Detect 'es' or 'en' from a text sample; default 'es' on ties/errors."""
    try:
        lang = detect(sample)
    except LangDetectException:
        return "es"
    return lang if lang in ("es", "en") else "es"


def _analyze(para: str, language: str, offset: int, text: str, artifacts) -> list[Match]:
    """Run NER on one paragraph *para* located at *offset* in the page *text*.

    *artifacts* are the precomputed spaCy results for *para* (batched by the caller).
    """
    results = get_analyzer().analyze(
        text=para,
        language=language,
        entities=list(_LABELS),
        score_threshold=NER_SCORE_THRESHOLD,
        nlp_artifacts=artifacts,
    )
    matches: list[Match] = []
    for r in results:
        r_start, r_end = r.start + offset, r.end + offset
        # Offsets must point at the exact entity text: they map to char boxes.
        first = _TOKEN_RE.match(text, r_start)
        start, end = _trim_labels(text, r_start, r_end)
        # "Tecnodemo S.A. Soy Ingeniero en Informática": cut a trailing job noun and the glued "Soy".
        while True:
            tail = _TOKEN_RE.findall(text[start:end])[-1:]
            word = _fold(tail[0]) if tail else ""
            if word == "soy" or (word in _GENERIC_ENTITIES and _TITLE_TAIL_RE.match(text, end)):
                end = text.rindex(tail[0], start, end)
                continue
            break
        chunk = text[start:end].strip()
        if len(chunk) < MIN_MATCH_CHARS or _JUNK_RE.fullmatch(chunk):
            continue
        label = None
        inner_suffix = _LEGAL_RE.search(chunk)
        if inner_suffix or _LEGAL_RE.match(text, start + len(chunk)):
            # "Juan Pérez S.R.L.": a person-named company still leaks the name, so keep it
            # (without the suffix). "Tecnodemo S.A." has a single word and stays a company.
            base = chunk[: inner_suffix.start()] if inner_suffix else chunk
            base = base.strip()
            if len([w for w in base.split() if w[:1].isupper()]) < 2:
                continue
            if r.entity_type != "PERSON":
                # Tagged ORG/LOCATION: keep only if the inner chunk alone reads as a full person name.
                if _fold(base.split()[0]) in _ORG_PREFIXES:
                    continue
                inner = get_analyzer().analyze(text=base, language=language, entities=["PERSON"], score_threshold=NER_SCORE_THRESHOLD)
                if not any(i.start == 0 and i.end == len(base) for i in inner):
                    continue
                label = _LABELS["PERSON"]
            chunk = base
        if first and _fold(first.group(0)) in _ORG_PREFIXES and start > r_start:
            continue
        words = [_fold(w) for w in chunk.split()]
        while words and words[0] in _ARTICLES:
            words.pop(0)
        if not words:  # only articles: nothing to redact
            continue
        title = _JOB_TITLE_RE.match(chunk)
        # "Analista de Sistemas" is a bare title; more words may be a name.
        if " ".join(words) in _GENERIC_ENTITIES or (title and len(chunk[title.end():].split()) <= 1):
            continue
        before = text[max(0, start - 40) : text.index(chunk, start)]
        if r.entity_type != "PERSON" and len(words) <= 2 and _JOB_PREFIX_RE.search(before):
            continue
        if words[0] in ("de", "del") and _UNIT_PREFIX_RE.search(before) and _fold(" ".join(words[1:])) in _BUSINESS_UNITS:
            continue
        start = text.index(chunk, start)
        matches.append(Match(label or _LABELS[r.entity_type], chunk, start, start + len(chunk)))
    return matches


def find_ner(text: str, language: str | None = None) -> list[Match]:
    """Find names/locations/organizations in *text*.

    Same match shape as pii.find_pii so both merge seamlessly. *language*
    is the document language (cheaper, more stable); when omitted it is
    auto-detected from *text* itself. Long paragraphs are re-detected on
    their own, so the minority language of a mixed es/en document is
    analysed with the right model. Each paragraph is analysed as written
    and again line by line: the spaCy models often miss a name that sits
    right under a heading line. The per-line pass only adds entities the
    first one did not see.
    """
    if len(text.strip()) < MIN_MATCH_CHARS:
        return []
    language = language or detect_language(text)

    # Collect every paragraph and line first: spaCy is much faster on a batch
    # than on thousands of single calls.
    jobs: list[tuple[str, str, int, bool]] = []  # (text, language, offset, is_line)
    for para in _PARAGRAPH_RE.finditer(text):
        chunk = para.group(0)
        if len(chunk.strip()) < MIN_MATCH_CHARS:
            continue
        lang = detect_language(chunk) if len(chunk.strip()) >= MIN_LANG_CHARS else language
        jobs.append((chunk, lang, para.start(), False))
        if "\n" in chunk:
            offset = para.start()
            for line in chunk.split("\n"):
                if len(line.strip()) >= MIN_MATCH_CHARS:
                    jobs.append((line, lang, offset, True))
                offset += len(line) + 1

    artifacts: list = [None] * len(jobs)
    engine = get_analyzer().nlp_engine
    for lang in {j[1] for j in jobs}:
        todo = [k for k, j in enumerate(jobs) if j[1] == lang]
        done = engine.process_batch([jobs[k][0] for k in todo], lang, batch_size=_NER_BATCH)
        for k, (_, art) in zip(todo, done):
            artifacts[k] = art

    matches: list[Match] = []
    found: list[Match] = []
    for (chunk, lang, offset, is_line), art in zip(jobs, artifacts):
        hits = _analyze(chunk, lang, offset, text, art)
        if is_line:  # only adds entities the paragraph pass did not see
            found.extend(m for m in hits if not any(m.start < o.end and o.start < m.end for o in found))
        else:
            matches.extend(found)
            found = hits
    matches.extend(found)
    return matches
