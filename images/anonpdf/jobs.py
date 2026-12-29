"""PDF work in disposable processes.

A hostile PDF can keep MuPDF busy for minutes while it holds the GIL, or take
gigabytes of memory; a thread cannot be interrupted there. So the server never
opens a PDF itself: each job runs in its own process, with a memory limit and a
deadline after which it is killed.

Processes come from a fork server that already loaded the language models
(``job_warmup``), so a job starts in milliseconds. Results travel as JSON plus
raw bytes, never pickle: the server must not execute what a process that
parsed an untrusted file sends back.

This limits resources. It is not a sandbox: the process runs as the same user.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import resource
import threading
import traceback
from dataclasses import asdict
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, Callable

import pymupdf

from ner import get_analyzer
from redactor import (
    Finding,
    analyze_pdf,
    detect_statement,
    manual_rect,
    preview_data,
    redact_pdf,
    render_page,
)
from statement import movements_csv, parse_statement, summary_csv

MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_BLOB_BYTES = 256 * 1024 * 1024

_context = multiprocessing.get_context("forkserver")
# "__main__" too: otherwise every job imports the main script again.
_context.set_forkserver_preload(["__main__", "job_warmup"])


class JobError(RuntimeError):
    """The job raised. Carries the exception type and frames, never its message."""

    def __init__(self, name: str, trace: str):
        super().__init__(name)
        self.name, self.trace = name, trace


class JobLimitError(RuntimeError):
    """The job ran out of time or memory, or its process died."""


def _chain(exc: BaseException | None) -> list[BaseException]:
    chain: list[BaseException] = []
    while exc is not None and exc not in chain:
        chain.append(exc)
        exc = exc.__cause__ or exc.__context__
    return chain


def describe_exception(exc: BaseException) -> str:
    """Exception types and file:line of the whole chain, without messages: they may quote the PDF."""
    lines: list[str] = []
    for e in _chain(exc):
        lines.append(f"{type(e).__qualname__} (message withheld)")
        lines += [f"  {Path(f.filename).name}:{f.lineno} in {f.name}" for f in traceback.extract_tb(e.__traceback__)]
    return "\n".join(lines)


def _out_of_memory(exc: BaseException) -> bool:
    # MuPDF reports a failed malloc as a "system" error; PyMuPDF may wrap a MemoryError in a SystemError.
    return any(isinstance(e, (MemoryError, pymupdf.mupdf.FzErrorSystem)) for e in _chain(exc))


def _limit_process(memory: int) -> None:
    with open("/proc/self/statm") as f:
        used = int(f.read().split()[0]) * resource.getpagesize()
    resource.setrlimit(resource.RLIMIT_AS, (used + memory, used + memory))  # on top of the loaded models
    # If the container still runs out of memory, the kernel must pick this process and not the server.
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write("1000")


def _child(conn: Connection, memory: int, func: Callable, args: tuple) -> None:
    try:
        try:
            _limit_process(memory)
            value, blobs = func(*args)
            header = json.dumps({"value": value, "blobs": len(blobs)}).encode()
        except BaseException as exc:
            blobs = []
            header = json.dumps(
                {"error": type(exc).__qualname__, "trace": describe_exception(exc), "limit": _out_of_memory(exc)}
            ).encode()
        conn.send_bytes(header)
        for blob in blobs:
            conn.send_bytes(blob)
    except BaseException:
        # No memory left even to report it. Exit now: multiprocessing would print the
        # original exception, whose message may quote the PDF.
        os._exit(1)


def run_job(func: Callable[..., tuple[Any, list[bytes]]], *args, timeout: float, memory: int) -> tuple[Any, list[bytes]]:
    """Run ``func(*args)`` in its own process and return its ``(json_value, blobs)``."""
    receiver, sender = _context.Pipe(duplex=False)
    process = _context.Process(target=_child, args=(sender, memory, func, args), daemon=True)
    with receiver:
        with sender:
            process.start()
        # Killing closes the other end, which also unblocks a read stuck halfway through a message.
        watchdog = threading.Timer(timeout, process.kill)
        watchdog.start()
        try:
            reply = json.loads(receiver.recv_bytes(MAX_JSON_BYTES))
            if "error" not in reply:
                return reply["value"], [receiver.recv_bytes(MAX_BLOB_BYTES) for _ in range(reply["blobs"])]
        except (EOFError, OSError) as exc:
            raise JobLimitError("the process was killed or sent too much") from exc
        finally:
            watchdog.cancel()
            process.kill()
            process.join()
    if reply["limit"]:
        raise JobLimitError(reply["error"])
    raise JobError(reply["error"], reply["trace"])


# --- Jobs: they run in the child process and return (json_value, blobs) ------


def warm_up() -> tuple[None, list[bytes]]:
    get_analyzer()
    return None, []


def analyze_upload(data: bytes, password: str) -> tuple[dict, list[bytes]]:
    """Open, decrypt and analyze an upload. ``refused`` holds the code of an input error."""
    blobs = []
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                if not password:
                    return {"refused": "encrypted"}, []
                if not doc.authenticate(password):
                    return {"refused": "bad_password"}, []
                # Every later step reopens the bytes, so keep a decrypted copy
                # (in memory only) and never the password.
                data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE)
                blobs = [data]
    except Exception as exc:
        if _out_of_memory(exc):
            raise
        return {"refused": "damaged"}, []

    findings = analyze_pdf(data)
    statement, statement_error = False, None
    try:
        statement = detect_statement(data)
    except Exception as exc:
        statement_error = describe_exception(exc)
    pages, records = preview_data(data, findings)
    return {
        "findings": [asdict(f) for f in findings],
        "statement": statement,
        "statement_error": statement_error,
        "pages": pages,
        "records": records,
    }, blobs


def redact_upload(
    data: bytes, findings: list[Finding], disabled: set[str], manual: list[dict], statement: bool
) -> tuple[dict, list[bytes]]:
    """Redact with the user's choices. ``manual`` boxes are normalized to the rendered page."""
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        boxes = [
            {
                "page_num": b["page_num"],
                "rect": manual_rect(doc[b["page_num"] - 1], b["x"], b["y"], b["width"], b["height"]),
            }
            for b in manual
        ]
    redacted, summary = redact_pdf(data, decisions={"disabled_ids": disabled, "manual": boxes}, findings=findings)
    value = {
        "summary": summary,
        "pages": preview_data(redacted, [])[0],  # page sizes for /result
        "csv_count": None,
        "csv_error": None,
    }
    blobs = [redacted]
    if statement:
        # CSVs come from the redacted bytes; a failure must not lose the PDF.
        try:
            movements, totals = parse_statement(redacted)
            blobs += [movements_csv(movements), summary_csv(totals)]
            value["csv_count"] = len(movements)
        except Exception as exc:
            blobs = [redacted]
            value["csv_error"] = describe_exception(exc)
    return value, blobs


def render(data: bytes, page_num: int, fmt: str) -> tuple[None, list[bytes]]:
    return None, [render_page(data, page_num, fmt)]
