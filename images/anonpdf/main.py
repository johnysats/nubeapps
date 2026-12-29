"""AnonPDF — 100% local PDF anonymizer.

Upload a PDF, PII is detected automatically with regexes + NER (Presidio),
reviewed in an interactive preview, and physically redacted with PyMuPDF.
Nothing leaves the machine.

This process never opens a PDF: that happens in disposable processes with
time and memory limits (see jobs.py). Endpoints waiting for one are plain
``def``: FastAPI runs them in its threadpool.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartParser

from i18n import EN, LANGUAGES, pick_language, translate
from jobs import JobError, JobLimitError, analyze_upload, describe_exception, redact_upload, render, run_job, warm_up
from redactor import (
    DRAWN_BARCODE_TEXT,
    IMAGE_LABEL,
    Finding,
)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
PDF_MAGIC = b"%PDF-"
PDF_MAGIC_WINDOW = 1024  # the spec tolerates leading junk before the header

# In-memory store: originals can be 50 MB each, so cap the count and expire
# idle entries. Personal local use; nothing is ever written to disk.
STORE_MAX_ENTRIES = 10
STORE_TTL_SECONDS = 15 * 60  # the UI texts state this figure
STORE_SWEEP_SECONDS = 60

# Starlette spools uploads over 1 MB to a temp file on disk; keep them in RAM.
MultiPartParser.spool_max_size = MAX_UPLOAD_BYTES + 1024 * 1024

# Heavy jobs (analysis, redaction) peak at hundreds of MB each; the container
# is capped at 4 GB. A job over its limits is killed alone (see jobs.py).
# Reverse proxies often give up at 100 s, so waiting plus working must stay below that.
MAX_CONCURRENT_JOBS = int(os.environ.get("ANONPDF_MAX_JOBS", "2"))
JOB_WAIT_SECONDS = 20
JOB_SECONDS = 75
JOB_MEMORY_BYTES = 1280 * 1024 * 1024
_jobs = threading.BoundedSemaphore(MAX_CONCURRENT_JOBS)
# Page images are light and requested many at a time: they get their own slots.
MAX_CONCURRENT_RENDERS = 2
RENDER_SECONDS = 20
RENDER_MEMORY_BYTES = 512 * 1024 * 1024
_renders = threading.BoundedSemaphore(MAX_CONCURRENT_RENDERS)
MODEL_LOAD_SECONDS = 180
BUSY = "El servidor está ocupado con otros documentos. Probá de nuevo en un minuto."

# Every page shows sensitive data and the access token travels in the URL.
# Inline JS/CSS is allowed (the templates use it); everything else stays on
# this origin, so injected script could not send data anywhere.
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
}

LANG_COOKIE_SECONDS = 365 * 24 * 60 * 60

MAX_MANUAL_BOXES = 1000
MAX_DISABLED_IDS = 100_000

EXPIRED = "El enlace expiró o no es válido: los PDFs se borran 15 minutos después del último uso. Volvé a subir el PDF."

TOO_COMPLEX = "El PDF es demasiado complejo para procesarlo. Probá dividirlo en archivos más chicos."

# The NER engine (spaCy models) takes seconds to load, so it warms up in a
# background thread while the server is already accepting requests.
_ner_ready = threading.Event()
_ner_error: str | None = None


def _load_ner_models() -> None:
    global _ner_error
    try:
        run_job(warm_up, timeout=MODEL_LOAD_SECONDS, memory=JOB_MEMORY_BYTES)
    except Exception:
        _ner_error = (
            "No se pudieron cargar los modelos de lenguaje (NER). "
            "Instalalos con: .venv/bin/python -m spacy download "
            "es_core_news_md && .venv/bin/python -m spacy download en_core_web_md"
        )
    finally:
        _ner_ready.set()


def _sweep_store(stop: threading.Event) -> None:
    """Drop expired documents on schedule: eviction otherwise only runs when the store is touched."""
    while not stop.wait(STORE_SWEEP_SECONDS):
        with _results_lock:
            _evict_locked()


@asynccontextmanager
async def lifespan(app: FastAPI):
    threading.Thread(target=_load_ner_models, daemon=True).start()
    stop = threading.Event()
    threading.Thread(target=_sweep_store, args=(stop,), daemon=True).start()
    try:
        yield
    finally:
        stop.set()


app = FastAPI(title="AnonPDF", lifespan=lifespan)


def _lang(request: Request) -> str:
    return pick_language(
        request.query_params.get("lang"), request.cookies.get("lang"), request.headers.get("accept-language", "")
    )


def _language_context(request: Request) -> dict:
    """What every template needs to speak the user's language."""
    lang = _lang(request)
    return {"lang": lang, "_": lambda text, /, **params: translate(text, lang, **params), "messages": EN if lang == "en" else {}}


templates = Jinja2Templates(
    directory=Path(__file__).parent / "templates", context_processors=[_language_context]
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if (choice := request.query_params.get("lang")) in LANGUAGES:
        response.set_cookie("lang", choice, max_age=LANG_COOKIE_SECONDS, httponly=True, samesite="lax")
    return response

_results: OrderedDict[str, dict] = OrderedDict()  # token -> entry, LRU order
_results_lock = threading.Lock()


def _evict_locked() -> None:
    cutoff = time.monotonic() - STORE_TTL_SECONDS
    while _results and (
        len(_results) > STORE_MAX_ENTRIES
        or next(iter(_results.values()))["touched"] < cutoff
    ):
        _results.popitem(last=False)


def _store(entry: dict) -> str:
    token = uuid.uuid4().hex
    entry["touched"] = time.monotonic()
    with _results_lock:
        _results[token] = entry
        _evict_locked()
    return token


def _entry(token: str) -> dict:
    """Return a live entry (refreshing its TTL) or raise 404."""
    with _results_lock:
        _evict_locked()
        entry = _results.get(token)
        if entry is None:
            raise HTTPException(status_code=404, detail=EXPIRED)
        entry["touched"] = time.monotonic()
        _results.move_to_end(token)
        return entry


def _error(request: Request, message: str, status_code: int = 400) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "index.html", {"error": translate(message, _lang(request))}, status_code=status_code
    )


@app.exception_handler(StarletteHTTPException)
async def html_http_error(request: Request, exc: StarletteHTTPException):
    """Browsers get the upload page with a readable message, not raw JSON."""
    if "text/html" not in request.headers.get("accept", ""):
        if isinstance(exc.detail, str):
            exc.detail = translate(exc.detail, _lang(request))
        return await http_exception_handler(request, exc)
    message = exc.detail if exc.status_code != 404 or exc.detail != "Not Found" else "Página no encontrada."
    return _error(request, message, exc.status_code)


class _NoExceptionText(logging.Filter):
    """Log the exception type and frames, never its message.

    Messages from PyMuPDF, spaCy or our own code may quote text from the PDF
    (P5). The type plus file:line is enough to debug; the chain is kept too.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = describe_exception(record.exc_info[1])
        return True


logger = logging.getLogger("anonpdf")


def _log_failure(what: str, exc: Exception) -> None:
    """A job already sends its frames as text; anything else failed in this process."""
    if isinstance(exc, JobError):
        logger.error("%s\n%s", what, exc.trace)
    else:
        logger.error(what, exc_info=exc)


# uvicorn.error logs unhandled endpoint exceptions with the full traceback.
for _name in ("anonpdf", "uvicorn.error"):
    logging.getLogger(_name).addFilter(_NoExceptionText())

# Input errors travel as a code in the redirect URL, never as free text,
# so the index page cannot be made to display arbitrary messages.
# Server-side failures (NER unavailable, analysis crash) are not here: they
# answer 5xx directly so they stay visible in logs, metrics and the edge.
UPLOAD_ERRORS = {
    "too_large": "El archivo supera el límite de 50 MB.",
    "not_pdf": "El archivo no parece un PDF válido. Subí un archivo .pdf.",
    "encrypted": "El PDF está protegido con contraseña. Volvé a elegirlo y escribí la contraseña.",
    "bad_password": "La contraseña no es correcta. Volvé a elegir el PDF y escribila de nuevo.",
    "damaged": "No se pudo abrir el PDF: parece dañado.",
    "busy": BUSY,
    "too_complex": TOO_COMPLEX,
}


def _upload_error(code: str) -> RedirectResponse:
    """POST -> redirect -> GET, so refreshing the error page does not re-submit."""
    return RedirectResponse(url=f"/?error={code}", status_code=303)


@app.get("/healthz")
def healthz():
    """Liveness probe. Plain ``def`` on purpose: it fails if the threadpool hangs."""
    return Response("ok", media_type="text/plain")


@app.get("/", response_class=HTMLResponse)
def index(request: Request, error: str | None = None, deleted: bool = False):
    message = UPLOAD_ERRORS.get(error or "")
    context = {"error": translate(message, _lang(request)), "error_code": error} if message else {"deleted": deleted}
    return templates.TemplateResponse(request, "index.html", context)


@app.post("/upload")
def upload(request: Request, file: UploadFile, password: str = Form("")):
    # Content-Type is not checked: browsers may send application/octet-stream
    # for PDFs. The magic bytes are what matter.
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return _upload_error("too_large")
    if PDF_MAGIC not in data[:PDF_MAGIC_WINDOW]:
        return _upload_error("not_pdf")

    digest = hashlib.sha256(data).hexdigest()  # of the uploaded bytes: decrypting is not byte-stable
    _ner_ready.wait()  # first upload may wait for model warmup (seconds)
    if _ner_error is not None:
        return _error(request, _ner_error, 503)

    if not _jobs.acquire(timeout=JOB_WAIT_SECONDS):
        return _upload_error("busy")
    try:
        found, decrypted = run_job(analyze_upload, data, password, timeout=JOB_SECONDS, memory=JOB_MEMORY_BYTES)
    except JobLimitError:
        logger.warning("upload analysis hit its time or memory limit")
        return _upload_error("too_complex")
    except Exception as exc:
        _log_failure("upload analysis failed", exc)  # no filename: it may hold PII
        return _error(request, "No se pudo analizar el PDF.", 500)
    finally:
        _jobs.release()
    if "refused" in found:
        return _upload_error(found["refused"])
    if found["statement_error"]:
        logger.error("statement detection failed\n%s", found["statement_error"])

    token = _store(
        {
            "original": decrypted[0] if decrypted else data,
            "statement": found["statement"],
            "csv": None,
            "digest": digest,  # identity of the file for the restored review
            "filename": file.filename or "documento.pdf",
            "findings": [Finding(**f) for f in found["findings"]],
            "pages": found["pages"],
            "records": found["records"],
            "manual": [],  # normalized boxes as drawn, restored on re-review
            "lock": threading.Lock(),  # serializes redactions of this entry
            "redacted": None,
            "summary": None,
            "redacted_pages": None,
        }
    )
    return RedirectResponse(url=f"/preview/{token}", status_code=303)


@app.get("/preview/{token}", response_class=HTMLResponse)
def preview(request: Request, token: str):
    entry = _entry(token)
    finding_records = [{**r, "enabled": f.enabled} for r, f in zip(entry["records"], entry["findings"])]
    for f in finding_records:  # texts written by the app, not read from the document
        if f["kind"] == "image":
            f["matched_text"] = f["matched_text"].replace(IMAGE_LABEL, translate(IMAGE_LABEL, _lang(request)), 1)
        elif f["matched_text"] == DRAWN_BARCODE_TEXT:
            f["matched_text"] = translate(DRAWN_BARCODE_TEXT, _lang(request))
    return templates.TemplateResponse(
        request,
        "preview.html",
        {
            "token": token,
            "filename": entry["filename"],
            "digest": entry["digest"],
            "pages": entry["pages"],
            "findings": finding_records,
            "manual": entry["manual"],
            "statement": entry["statement"],
        },
    )


@app.post("/keepalive/{token}", status_code=204)
def keepalive(token: str) -> None:
    """The review page calls this while the user is active: reviewing makes no other request."""
    _entry(token)


@app.post("/delete/{token}")
def delete(token: str):
    """Forget the document now. An unknown token is already gone, so repeating it is not an error."""
    with _results_lock:
        _results.pop(token, None)
    return RedirectResponse(url="/?deleted=1", status_code=303)


def _render(pdf_bytes: bytes, pages: list[dict], page_num: int, fmt: str) -> Response:
    if not 1 <= page_num <= len(pages):
        raise HTTPException(status_code=404, detail="Página inexistente.")
    if not _renders.acquire(timeout=JOB_WAIT_SECONDS):
        raise HTTPException(status_code=503, detail=BUSY)
    try:
        _, [image] = run_job(render, pdf_bytes, page_num, fmt, timeout=RENDER_SECONDS, memory=RENDER_MEMORY_BYTES)
    except JobLimitError:
        logger.warning("page render hit its time or memory limit")
        raise HTTPException(status_code=422, detail=TOO_COMPLEX)
    except Exception as exc:
        _log_failure("page render failed", exc)
        raise HTTPException(status_code=500, detail="No se pudo mostrar la página.")
    finally:
        _renders.release()
    # Pages of sensitive documents: never let the browser keep them in its disk cache.
    return Response(content=image, media_type=f"image/{fmt}", headers={"Cache-Control": "no-store"})


@app.get("/page/{token}/{page_num}")
def page_image(token: str, page_num: int):
    entry = _entry(token)
    return _render(entry["original"], entry["pages"], page_num, "jpeg")


@app.get("/redacted/{token}/{page_num}")
def redacted_page_image(token: str, page_num: int):
    entry = _entry(token)
    if entry["redacted"] is None:
        raise HTTPException(status_code=404, detail=EXPIRED)
    return _render(entry["redacted"], entry["redacted_pages"], page_num, "png")


class ManualBox(BaseModel):
    """A box drawn on the rendered page, normalized to [0, 1]."""

    page_num: int
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)


class RedactRequest(BaseModel):
    disabled_ids: list[str] = Field(default=[], max_length=MAX_DISABLED_IDS)
    manual: list[ManualBox] = Field(default=[], max_length=MAX_MANUAL_BOXES)


@app.post("/redact/{token}")
def redact(token: str, body: RedactRequest):
    entry = _entry(token)
    # One deadline per request covers both waits. Document lock first: a double
    # submit waits here without holding a job slot that other users need.
    deadline = time.monotonic() + JOB_WAIT_SECONDS
    if not entry["lock"].acquire(timeout=JOB_WAIT_SECONDS):
        raise HTTPException(status_code=503, detail=BUSY)
    try:
        if not _jobs.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise HTTPException(status_code=503, detail=BUSY)
        try:
            return _redact_locked(token, entry, body)
        finally:
            _jobs.release()
    finally:
        entry["lock"].release()


def _redact_locked(token: str, entry: dict, body: RedactRequest):
    if any(not 1 <= box.page_num <= len(entry["pages"]) for box in body.manual):
        raise HTTPException(status_code=422, detail="Tachadura en una página inexistente.")

    # Persist the user's choices so going back to review keeps them.
    disabled = set(body.disabled_ids)
    for f in entry["findings"]:
        f.enabled = f.id not in disabled
    entry["manual"] = [box.model_dump() for box in body.manual]

    try:
        done, [redacted, *tables] = run_job(
            redact_upload, entry["original"], entry["findings"], disabled, entry["manual"], entry["statement"],
            timeout=JOB_SECONDS, memory=JOB_MEMORY_BYTES,
        )
    except JobLimitError:
        logger.warning("redaction hit its time or memory limit")
        raise HTTPException(status_code=422, detail=TOO_COMPLEX)
    except Exception as exc:
        if isinstance(exc, JobError) and exc.name == "RedactionLeakError":
            raise HTTPException(
                status_code=500,
                detail="La verificación final encontró texto sensible que no se pudo eliminar "
                "(PDF con una estructura inusual). No se generó el archivo para no darte un "
                "resultado inseguro.",
            )
        _log_failure("redaction failed", exc)
        raise HTTPException(status_code=500, detail="No se pudieron eliminar los datos.")

    entry["redacted"] = redacted
    entry["summary"] = done["summary"]
    entry["redacted_pages"] = done["pages"]
    if done["csv_error"]:
        logger.error("statement CSV failed\n%s", done["csv_error"])
    entry["csv"] = {"movimientos": tables[0], "resumen": tables[1], "count": done["csv_count"]} if tables else None
    return RedirectResponse(url=f"/result/{token}", status_code=303)


@app.get("/result/{token}", response_class=HTMLResponse)
def result(request: Request, token: str):
    entry = _entry(token)
    if entry["summary"] is None:
        return RedirectResponse(url=f"/preview/{token}", status_code=303)
    return templates.TemplateResponse(
        request,
        "result.html",
        {
            "token": token,
            "filename": entry["filename"],
            "summary": entry["summary"],
            "pages": entry["redacted_pages"],
            "csv_count": entry["csv"]["count"] if entry["csv"] else None,
        },
    )


@app.get("/download/{token}")
def download(request: Request, token: str):
    entry = _entry(token)
    if entry["redacted"] is None:
        raise HTTPException(status_code=404, detail=EXPIRED)
    # Fixed names: the uploaded one may hold the very data that was removed.
    # A file that still holds detected data must not travel under a name that says it is anonymous.
    summary = entry["summary"]
    suffix = "sin_anonimizar" if not summary["total"] else "parcial" if summary["kept"] else "anonimo"
    filename = translate(f"documento_{suffix}.pdf", _lang(request))
    return Response(
        content=entry["redacted"],
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/download/{token}/{name}.csv")
def download_csv(request: Request, token: str, name: str):
    entry = _entry(token)
    if name not in ("movimientos", "resumen") or not entry["csv"]:
        raise HTTPException(status_code=404, detail=EXPIRED)
    filename = translate(f"documento_{name}.csv", _lang(request))
    return Response(
        content=entry["csv"][name],
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


if __name__ == "__main__":
    # Binds all interfaces, needed inside a container. There is no login: outside
    # one, restrict the port with a firewall or put a proxy with authentication in front.
    uvicorn.run(app, host="0.0.0.0", port=8002)
