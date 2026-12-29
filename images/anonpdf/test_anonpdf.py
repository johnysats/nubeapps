"""End-to-end verification script for AnonPDF milestones 1-3.

Builds a synthetic PDF with known PII, runs analyze + redact, and asserts:
  (a) PII strings are NOT extractable from the redacted PDF
  (b) benign text IS still present
  (c) a Luhn-failing card number is NOT redacted
  (d) metadata is empty
  (e) NER names (Spanish + English) are NOT extractable (milestone 2)
  (f) benign context around the names IS still present
  (g) the interactive preview endpoint renders images + findings (m3)
  (h) disabling a finding leaves its text in the PDF (m3)
  (i) a manual redaction box removes the covered text (m3)
  (j) milestone 4 regressions: multi-line PII, substring over-redaction,
      propagation, rotated pages, images, links/XMP, server hardening

Run with the project venv python. Exits non-zero on any failure.
"""

import ast
import base64
import hashlib
import io
import json
import logging
import os
import re
import signal
import sys
import threading
import time
import unittest.mock
import zlib

import pymupdf
from fastapi.testclient import TestClient

from main import app
from ner import find_ner
import uuid
from pathlib import Path

from redactor import PREVIEW_DPI, Finding, RedactionLeakError, analyze_pdf, redact_pdf

PII_EMAIL = "juan.perez@example.com"
PII_CI = "3.456.789"
PII_SSN = "123-45-6789"
PII_PHONE = "+595 981 123456"
PII_CARD_OK = "4111 1111 1111 1111"  # passes Luhn
CARD_BAD = "4111 1111 1111 1112"  # fails Luhn -> must survive
PII_IBAN = "DE89370400440532013000"
BENIGN = "Este es un texto inofensivo sin datos sensibles."
MANUAL_TARGET = "TEXTO MANUAL PARA BORRAR"
PII_NAME_ES = "Juan Carlos Pérez Giménez"
PII_NAME_EN = "Michael Johnson"
ES_BLOCK = f"Mi nombre es {PII_NAME_ES}, nacido en Asunción."
EN_BLOCK = f"Employee: {PII_NAME_EN}, based in Austin, Texas."


def build_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    lines = [
        f"Contacto: {PII_EMAIL}",
        f"Cédula: {PII_CI}",
        f"SSN: {PII_SSN}",
        f"Teléfono: {PII_PHONE}",
        f"Tarjeta: {PII_CARD_OK}",
        f"Referencia interna: {CARD_BAD}",
        f"IBAN: {PII_IBAN}",
        BENIGN,
    ]
    y = 72
    for line in lines:
        page.insert_text((72, y), line, fontsize=11)
        y += 20
    # Separate text blocks for the milestone-2 NER cases.
    page.insert_text((72, y + 20), ES_BLOCK, fontsize=11)
    page.insert_text((72, y + 60), EN_BLOCK, fontsize=11)
    # Text that will be removed via a manual redaction box in milestone 3.
    page.insert_text((72, y + 100), MANUAL_TARGET, fontsize=11)
    doc.set_metadata({"author": "Test Author", "title": "Secret Doc"})
    data = doc.tobytes()
    doc.close()
    return data


def _pdf_response_text(data: bytes) -> str:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return "".join(page.get_text() for page in doc)


def main() -> int:
    failures = 0

    def check(name: str, ok: bool) -> None:
        nonlocal failures
        print(f"{'PASS' if ok else 'FAIL'}: {name}")
        if not ok:
            failures += 1

    pdf = build_pdf()

    findings = analyze_pdf(pdf)
    found_patterns = {f.label for f in findings}
    check(
        "analyze_pdf detects expected pattern types",
        {"Email", "Cédula de identidad", "SSN", "Teléfono", "Tarjeta de crédito", "IBAN"}
        <= found_patterns,
    )
    check("analyze_pdf detects NER names", "Nombre" in found_patterns)
    check("analyze_pdf findings carry absolute rects", all(f.rects for f in findings))

    email_finding = next((f for f in findings if f.label == "Email"), None)
    check("analyze_pdf returns an email finding", email_finding is not None)

    redacted, summary = redact_pdf(pdf)
    check("summary reports findings", summary["total"] >= 6)
    check("summary reports detected language", summary["language"] in ("es", "en"))
    check("summary says the post-check ran when there were values to check", summary.get("verified") is True)
    _, kept_summary = redact_pdf(pdf, decisions={"disabled_ids": [f.id for f in findings], "manual": []}, findings=findings)
    check("summary says the post-check did not run when nothing was propagated", kept_summary.get("verified") is False)

    text = _pdf_response_text(redacted)
    metadata = pymupdf.open(stream=redacted, filetype="pdf").metadata

    for label, needle in [
        ("email", PII_EMAIL),
        ("CI", PII_CI),
        ("SSN", PII_SSN),
        ("phone", PII_PHONE),
        ("Luhn-valid card", PII_CARD_OK),
        ("IBAN", PII_IBAN),
        ("Spanish person name", PII_NAME_ES),
        ("English person name", PII_NAME_EN),
    ]:
        check(f"redacted output does not contain {label}", needle not in text)

    check("benign text is still present", BENIGN in text)
    check("Luhn-failing card is NOT redacted", CARD_BAD in text)
    check("Spanish context survives NER", "Mi nombre es" in text and "nacido en" in text)
    check("English context survives NER", "based in" in text)
    # 'format' (PDF version) is inherent to the file, not scrubbable metadata.
    scrubbable = {k: v for k, v in metadata.items() if k not in ("format", "encryption")}
    check(
        "metadata is empty",
        all(not v for v in scrubbable.values()),
    )

    # --- Milestone 3: interactive preview via TestClient ------------------
    with TestClient(app) as client:
        response = client.post("/upload", files={"file": ("test.pdf", pdf, "application/pdf")}, follow_redirects=False)
        check("upload redirects to preview", response.status_code in (302, 303))
        preview_url = response.headers.get("location")
        check("upload returns a preview location", preview_url is not None and "/preview/" in preview_url)

        preview = client.get(preview_url)
        check("preview page returns 200", preview.status_code == 200)
        check("preview page references page images", f"/page/{preview_url.rsplit('/', 1)[-1]}/1" in preview.text)
        check("preview page lists at least one finding", 'data-id="' in preview.text)

        token = preview_url.rsplit("/", 1)[-1]

        # Extract the per-upload finding ids from the embedded JSON.
        data_match = re.search(
            r'<script id="findings-data" type="application/json">(.*?)</script>',
            preview.text,
            re.S,
        )
        preview_findings = json.loads(data_match.group(1)) if data_match else []
        uploaded_email = next(
            (f for f in preview_findings if f["label"] == "Email"), None
        )
        check("preview contains an email finding", uploaded_email is not None)

        # Disable the email finding and redact; the email must survive.
        disabled_payload = {
            "disabled_ids": [uploaded_email["id"]] if uploaded_email else [],
            "manual": [],
        }
        redact_resp = client.post(f"/redact/{token}", json=disabled_payload, follow_redirects=False)
        check("redact endpoint redirects", redact_resp.status_code in (302, 303))

        disabled_download = client.get(f"/download/{token}")
        check("download after disabled redaction returns PDF", disabled_download.status_code == 200)
        disabled_text = _pdf_response_text(disabled_download.content)
        check("disabled email remains in PDF", PII_EMAIL in disabled_text)
        check("other PII still removed when email disabled", PII_SSN not in disabled_text)

        # Manual redaction: cover MANUAL_TARGET with a normalized box.
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            page = doc[0]
            pw, ph = page.rect.width, page.rect.height
            rects = page.search_for(MANUAL_TARGET)
        check("manual target is searchable in synthetic PDF", bool(rects))

        manual_boxes = []
        if rects:
            r = rects[0]
            manual_boxes.append(
                {
                    "page_num": 1,
                    "x": r.x0 / pw,
                    "y": r.y0 / ph,
                    "width": (r.x1 - r.x0) / pw,
                    "height": (r.y1 - r.y0) / ph,
                }
            )

        response2 = client.post("/upload", files={"file": ("test2.pdf", pdf, "application/pdf")}, follow_redirects=False)
        token2 = response2.headers["location"].rsplit("/", 1)[-1]
        manual_payload = {
            "disabled_ids": [],
            "manual": manual_boxes,
        }
        redact_resp2 = client.post(f"/redact/{token2}", json=manual_payload, follow_redirects=False)
        check("manual redact endpoint redirects", redact_resp2.status_code in (302, 303))

        manual_download = client.get(f"/download/{token2}")
        check("download after manual redaction returns PDF", manual_download.status_code == 200)
        manual_text = _pdf_response_text(manual_download.content)
        check("manual target is removed", MANUAL_TARGET not in manual_text)
        check("email still removed with manual redaction", PII_EMAIL not in manual_text)

    milestone4_checks(check)
    redacted_page_checks(check)
    field_report_checks(check)
    unreadable_text_checks(check)
    long_birth_date_checks(check)
    context_boundary_checks(check)
    detection_quality_checks(check)
    actualtext_checks(check)
    redactor_r5_d2_checks(check)
    job_title_name_checks(check)
    preview_ui_checks(check)
    keyboard_box_checks(check)
    milestone7_detection_checks(check)
    scanned_ocr_checks(check)
    large_document_checks(check)
    milestone7_review_checks(check)
    hardening_checks(check)
    operations_checks(check)
    healthcheck_checks(check)
    redact_deadline_checks(check)
    store_sweep_checks(check)
    expired_message_checks(check)
    retention_checks(check)
    english_detection_checks(check)
    language_checks(check)
    kept_findings_checks(check)
    active_content_checks(check)
    isolation_checks(check)

    print(f"\n{'ALL PASS' if failures == 0 else f'{failures} FAILURE(S)'}")
    return 1 if failures else 0


# --- Milestone 4 ---------------------------------------------------------

M4_PHONE_HEAD = "+595 971"
M4_PHONE_TAIL = "654321"
M4_SSN = "321-54-9876"
M4_SSN_LOOKALIKE = "A321-54-98760Z"  # contains the SSN as a substring only
M4_ACCOUNT = "40221188776655"
M4_ROT_EMAIL = "rotada@example.com"
M4_ROT_MANUAL = "BORRAR EN PAGINA ROTADA"
GRAY = 200
FORM_TEXT = (
    "Cliente: María Fernanda Giménez\n"
    "Correo: maria@example.com\n"
    "Representante: Roberto Ayala Franco\n"
    "Ciudad: Asunción\n"
    "Teléfono: +595 981 123456\n"
    "Domicilio: Av. Mariscal López 1234, Barrio Herrera\n"
    "Address: 742 Evergreen Terrace, Springfield\n"
    "Observaciones: ninguna"
)
FORM_LABELS = ["Cliente", "Correo", "Representante", "Ciudad", "Teléfono", "Domicilio", "Address", "Observaciones"]
FORM_VALUES = ["María Fernanda Giménez", "Roberto Ayala Franco", "Mariscal López", "1234", "Barrio Herrera", "742 Evergreen"]


def build_m4_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    # A phone number broken across two lines of the same text block.
    page.insert_text((72, 72), f"Llamar al {M4_PHONE_HEAD}\n{M4_PHONE_TAIL} urgente", fontsize=11)
    page.insert_text((72, 140), f"SSN: {M4_SSN}", fontsize=11)
    page.insert_text((72, 170), f"Codigo de producto {M4_SSN_LOOKALIKE}", fontsize=11)
    page.insert_text((72, 200), f"Cuenta: {M4_ACCOUNT}", fontsize=11)
    page.insert_link(
        {"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 300, 200, 320), "uri": "mailto:oculto@example.com"}
    )
    gray = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), 0)
    gray.clear_with(GRAY)
    page.insert_image(pymupdf.Rect(300, 400, 400, 500), pixmap=gray)

    # Page 2: the account number again, without any context keyword.
    page2 = doc.new_page()
    page2.insert_text((72, 72), f"Transferir a {M4_ACCOUNT} antes del viernes.", fontsize=11)

    # Page 3: rotated page.
    page3 = doc.new_page()
    page3.insert_text((72, 72), f"Correo: {M4_ROT_EMAIL}", fontsize=11)
    page3.insert_text((72, 300), M4_ROT_MANUAL, fontsize=11)
    page3.set_rotation(90)

    doc.set_xml_metadata("<x:xmpmeta xmlns:x='adobe:ns:meta/'>secret author</x:xmpmeta>")
    data = doc.tobytes()
    doc.close()
    return data


def _image_space_box(pdf: bytes, page_index: int, needle: str) -> dict:
    """Normalized box of *needle* in the rendered (rotated) page image."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        page = doc[page_index]
        r = page.search_for(needle)[0] * page.rotation_matrix
        pw, ph = page.rect.width, page.rect.height
        return {
            "page_num": page_index + 1,
            "x": r.x0 / pw,
            "y": r.y0 / ph,
            "width": r.width / pw,
            "height": r.height / ph,
        }


def _region_has_ink(pdf: bytes, page_index: int, box: dict) -> bool:
    """True if the rendered page has dark pixels inside a normalized box."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        pix = doc[page_index].get_pixmap(dpi=72)
    x0, y0 = int(box["x"] * pix.width), int(box["y"] * pix.height)
    x1 = int((box["x"] + box["width"]) * pix.width)
    y1 = int((box["y"] + box["height"]) * pix.height)
    for y in range(max(0, y0), min(pix.height, y1)):
        for x in range(max(0, x0), min(pix.width, x1)):
            if sum(pix.pixel(x, y)) < 300:
                return True
    return False


def _image_pixel(pdf: bytes) -> tuple:
    """A pixel from the center of the first embedded image (page 1)."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        images = doc[0].get_images()
        if not images:
            return ()
        pix = pymupdf.Pixmap(doc, images[0][0])
        return pix.pixel(pix.width // 2, pix.height // 2)


def _preview_findings(html: str) -> list[dict]:
    m = re.search(r'<script id="findings-data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else []


LEAK = "filtrado@example.com"


def _all_strings(data: bytes) -> str:
    """Every decompressed stream and object source of a PDF, concatenated."""
    parts = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for xref in range(1, doc.xref_length()):
            parts.append(doc.xref_object(xref, compressed=False) or "")
            if doc.xref_is_stream(xref):
                parts.append((doc.xref_stream(xref) or b"").decode("latin-1"))
    return "\n".join(parts)


def leak_checks(check) -> None:
    """PII hidden in places a viewer may not show must not survive."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((72, 72), f"Contacto visible: {LEAK}", fontsize=11)
    page.insert_text((-400, 100), f"Fuera de pagina {LEAK}", fontsize=11)
    page.insert_text((72, 950), f"Debajo de la pagina {LEAK}", fontsize=11)
    # With annotations present PyMuPDF clipped extraction even with an
    # infinite clip rect; keep both in the same page to cover that.
    page.add_text_annot((300, 300), f"Comentario {LEAK}")
    page.add_freetext_annot(pymupdf.Rect(300, 400, 550, 440), f"Nota {LEAK}")
    doc.set_toc([[1, f"Marcador {LEAK}", 1]])
    cat = doc.pdf_catalog()
    st = doc.get_new_xref()
    doc.update_object(st, f"<< /Type /StructTreeRoot /ActualText ({LEAK}) >>")
    doc.xref_set_key(cat, "StructTreeRoot", f"{st} 0 R")
    # A vector "signature" with no text, covered later by a manual box.
    shape = page.new_shape()
    shape.draw_bezier((100, 600), (150, 550), (200, 650), (250, 600))
    shape.finish(color=(0, 0, 0), width=3)
    shape.commit()
    pdf = doc.tobytes()

    findings = analyze_pdf(pdf)
    out, summary = redact_pdf(
        pdf,
        decisions={
            "disabled_ids": [],
            "manual": [
                {"page_num": 1, "rect": (90, 530, 260, 670)},
                {"page_num": 1, "rect": (600, 0, 600, 10)},  # empty after clipping
            ],
        },
        findings=findings,
    )
    raw = _all_strings(out)
    check("leak: off-page text is removed", "Fuera de pagina" not in raw and "Debajo de la pagina" not in raw)
    check("leak: annotation comments are removed", "Comentario" not in raw and "Nota " not in raw)
    check("leak: bookmarks are removed", "Marcador" not in raw)
    check("leak: struct tree ActualText is removed", "ActualText" not in raw)
    check("leak: email absent from every object and stream", LEAK not in raw)
    with pymupdf.open(stream=out, filetype="pdf") as d:
        curves = [i for dr in d[0].get_drawings() for i in dr["items"] if i[0] == "c"]
        check("leak: manual box removes vector drawings", not curves)
    check("leak: empty manual boxes are not counted", summary["findings"].get("Tachadura manual") == 1)

    caps = pymupdf.open()
    p = caps.new_page()
    p.insert_text((72, 72), "Firmado por Juan Carlos Benítez Ortiz en Asunción.", fontsize=11)
    p.insert_text((72, 120), "JUAN CARLOS BENÍTEZ ORTIZ", fontsize=11)
    caps_out, _ = redact_pdf(caps.tobytes())
    check("leak: propagation is case-insensitive", "BENÍTEZ" not in _pdf_response_text(caps_out))


def _finding(pdf: bytes, text: str, occurrence: int = 0, enabled: bool = True) -> Finding:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        r = doc[0].search_for(text)[occurrence]
    return Finding(uuid.uuid4().hex, 1, "Nombre", text, [(r.x0, r.y0, r.x1, r.y1)], enabled=enabled)


def postcheck_checks(check) -> None:
    """The fail-closed post-check must block real leaks, not valid choices."""
    import main as main_module

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Firmó Juan Pérez. Testigo: Juan. Revisó Ana. Copia: Ana.", fontsize=11)
    pdf = doc.tobytes()

    # Keep the full name, redact the lone "Juan": "Juan" survives inside the kept name.
    kept_full = [_finding(pdf, "Juan Pérez", enabled=False), _finding(pdf, "Juan", occurrence=1)]
    try:
        out, _ = redact_pdf(pdf, decisions={"disabled_ids": [kept_full[0].id], "manual": []}, findings=kept_full)
        ok = "Juan Pérez" in _pdf_response_text(out)
    except RedactionLeakError:
        ok = False
    check("postcheck: value inside a kept finding does not block", ok)

    # A short value (not propagated) redacted at one place only.
    short = [_finding(pdf, "Ana", occurrence=0)]
    try:
        redact_pdf(pdf, decisions={"disabled_ids": [], "manual": []}, findings=short)
        ok = True
    except RedactionLeakError:
        ok = False
    check("postcheck: short non-propagated value does not block", ok)

    # A finding whose box misses its text is a real leak: no output.
    secret = pymupdf.open()
    secret.new_page().insert_text((72, 72), "Correo secreto@example.com", fontsize=11)
    secret_pdf = secret.tobytes()
    wrong_box = Finding(uuid.uuid4().hex, 1, "Email", "secreto@example.com", [(300, 500, 400, 520)])
    try:
        redact_pdf(secret_pdf, decisions={"disabled_ids": [], "manual": []}, findings=[wrong_box])
        blocked = False
    except RedactionLeakError:
        blocked = True
    check("postcheck: a surviving value blocks the output", blocked)

    original = main_module.redact_upload
    main_module.redact_upload = leaking_job
    try:
        with TestClient(main_module.app) as client:
            up = client.post("/upload", files={"file": ("s.pdf", secret_pdf, "application/pdf")}, follow_redirects=False)
            token = up.headers["location"].rsplit("/", 1)[-1]
            r = client.post(f"/redact/{token}", json={})
            check("postcheck: leak returns 500 with an explanation", r.status_code == 500 and "verificación" in r.text)
            check("postcheck: no download after a blocked redaction", client.get(f"/download/{token}").status_code == 404)
    finally:
        main_module.redact_upload = original


def redacted_page_checks(check) -> None:
    """/redacted/{token}/{n} renders the REDACTED pdf and only exists once it was produced."""
    box = {"page_num": 1, "x": 0.3, "y": 0.5, "width": 0.2, "height": 0.1}
    with TestClient(app) as client:
        up = client.post("/upload", files={"file": ("r.pdf", build_pdf(), "application/pdf")}, follow_redirects=False)
        token = up.headers["location"].rsplit("/", 1)[-1]
        check("rp: redacted page is 404 before redacting", client.get(f"/redacted/{token}/1").status_code == 404)
        check("rp: redacted page of an unknown token is 404", client.get("/redacted/nope/1").status_code == 404)
        client.post(f"/redact/{token}", json={"disabled_ids": [], "manual": [box]}, follow_redirects=False)
        img = client.get(f"/redacted/{token}/1")
        check("rp: redacted page is a PNG", img.status_code == 200 and img.content[:4] == b"\x89PNG")
        check("rp: redacted page is not cached", img.headers.get("cache-control") == "no-store")
        check("rp: redacted page out of range is 404", client.get(f"/redacted/{token}/99").status_code == 404)
        result = client.get(f"/result/{token}").text
        check("rp: /result shows one image per page", result.count(f'src="/redacted/{token}/') == 1)
        red = pymupdf.Pixmap(img.content)
        with pymupdf.open(stream=build_pdf(), filetype="pdf") as doc:
            orig = doc[0].get_pixmap(dpi=PREVIEW_DPI)
    cx, cy = int((box["x"] + box["width"] / 2) * red.width), int((box["y"] + box["height"] / 2) * red.height)
    check("rp: centre of a redacted box differs from the original page", red.pixel(cx, cy) != orig.pixel(cx, cy))


def milestone4_checks(check) -> None:
    import main as main_module

    pdf = build_m4_pdf()
    findings = analyze_pdf(pdf)

    redacted, _ = redact_pdf(pdf)
    with pymupdf.open(stream=redacted, filetype="pdf") as doc:
        pages_text = [p.get_text() for p in doc]
        links = sum(len(p.get_links()) for p in doc)
        xmp = doc.get_xml_metadata()
    full = "".join(pages_text)

    check("m4: phone split across lines is removed", M4_PHONE_TAIL not in full and M4_PHONE_HEAD not in full)
    check("m4: SSN-like substring of another token is NOT redacted", M4_SSN_LOOKALIKE in full)
    check("m4: real SSN is removed", M4_SSN not in pages_text[0].replace(M4_SSN_LOOKALIKE, ""))
    check("m4: account number propagated to page without context", M4_ACCOUNT not in pages_text[1])
    check("m4: context around propagated value survives", "antes del viernes" in pages_text[1])
    check("m4: rotated page email is removed", M4_ROT_EMAIL not in pages_text[2])
    check("m4: links (mailto) are removed", links == 0)
    check("m4: XMP metadata is removed", "secret" not in (xmp or ""))

    images = [f for f in findings if f.label == "Imagen"]
    check("m4: images are listed as findings", len(images) == 1)
    check("m4: images are NOT selected by default", all(not f.enabled for f in images))
    check("m4: unselected image keeps its pixels", _image_pixel(redacted)[:3] == (GRAY,) * 3)

    leak_checks(check)
    postcheck_checks(check)

    form_doc = pymupdf.open()
    form_page = form_doc.new_page()
    form_page.insert_text((72, 72), FORM_TEXT, fontsize=11)
    form_out, _ = redact_pdf(form_doc.tobytes())
    form_text = _pdf_response_text(form_out)
    for label in FORM_LABELS:
        check(f"m4: form label '{label}' is not redacted", f"{label}:" in form_text)
    for value in FORM_VALUES:
        check(f"m4: form value '{value}' is redacted", value not in form_text)
    chat_names = [m.text for m in find_ner("Juan Benítez: hola, ¿cómo estás?\nAna Martínez: bien.", "es")]
    check("m4: names before a colon in a chat are still detected", any("Juan" in n for n in chat_names))

    with TestClient(main_module.app) as client:
        up = client.post("/upload", files={"file": ("año ñandú.pdf", pdf, "application/pdf")}, follow_redirects=False)
        token = up.headers["location"].rsplit("/", 1)[-1]
        preview = client.get(f"/preview/{token}")
        check("m4: preview does not inline page images", "data:image/jpeg;base64," not in preview.text)
        img = client.get(f"/page/{token}/1")
        check("m4: page image endpoint serves JPEG", img.status_code == 200 and img.content[:2] == b"\xff\xd8")
        check("m4: page image out of range is 404", client.get(f"/page/{token}/99").status_code == 404)
        check("m4: unredacted page images are not cached", img.headers.get("cache-control") == "no-store")
        oob = client.post(
            f"/redact/{token}",
            json={"manual": [{"page_num": 99, "x": 0.1, "y": 0.1, "width": 0.1, "height": 0.1}]},
        )
        check("m4: manual box on a missing page is 422", oob.status_code == 422)

        pf = _preview_findings(preview.text)
        rot = next((f for f in pf if f["matched_text"] == M4_ROT_EMAIL), None)
        check("m4: rotated finding overlay sits on the rendered text", rot is not None and _region_has_ink(pdf, 2, rot["rects"][0]))

        image_id = next((f["id"] for f in pf if f["label"] == "Imagen"), None)
        others_disabled = [f["id"] for f in pf if f["id"] != image_id]
        resp = client.post(
            f"/redact/{token}",
            json={"disabled_ids": others_disabled, "manual": [_image_space_box(pdf, 2, M4_ROT_MANUAL)]},
            follow_redirects=False,
        )
        check("m4: redact with image + rotated manual box redirects", resp.status_code == 303)
        out = client.get(f"/download/{token}")
        out_text = _pdf_response_text(out.content)
        check("m4: selected image pixels are wiped", _image_pixel(out.content)[:3] != (GRAY,) * 3)
        check("m4: rotated manual box removes its text", M4_ROT_MANUAL not in out_text)
        check("m4: disabled findings survive", M4_SSN in out_text)
        cd = out.headers.get("content-disposition", "")
        # The uploaded name may hold a person's name: it must not travel with the anonymized file.
        # Detected text was kept here, so the name must not say the file is anonymous either.
        check("ux5-1: PDF download has a neutral name", cd == 'attachment; filename="documento_parcial.pdf"')

        check("m4: result page links back to review", f"/preview/{token}" in client.get(f"/result/{token}").text)
        again = client.get(f"/preview/{token}")
        check("m4: manual boxes are restored on review", '"page_num": 3' in again.text.split('id="manual-data"')[-1][:300])

        bad = client.post(f"/redact/{token}", json={"disabled_ids": [], "manual": [{"page_num": "x"}]})
        check("m4: malformed redact payload is 422, not 500", bad.status_code == 422)

        missing = client.get("/preview/doesnotexist", headers={"accept": "text/html"})
        check("m4: unknown token renders an HTML error page", missing.status_code == 404 and "<html" in missing.text)

        enc_doc = pymupdf.open()
        enc_doc.new_page().insert_text((72, 72), "secreto", fontsize=11)
        enc = enc_doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
        r = client.post("/upload", files={"file": ("enc.pdf", enc, "application/pdf")}, follow_redirects=False)
        location = r.headers.get("location", "")
        # POST -> redirect -> GET: refreshing the error page must not re-submit the upload.
        check("u2: upload error redirects to a GET page", r.status_code == 303 and location.startswith("/?error="))
        check("m4: password-protected PDF gets a clear error", "contraseña" in client.get(location).text)

        def upload_encrypted(password: str):
            return client.post(
                "/upload", files={"file": ("enc.pdf", enc, "application/pdf")},
                data={"password": password}, follow_redirects=False,
            )

        r = upload_encrypted("wrong")
        check("pw: wrong password redirects to its own error", r.headers.get("location") == "/?error=bad_password")
        check("pw: wrong password message is shown", "contraseña no es correcta" in client.get("/?error=bad_password").text)
        r = upload_encrypted("u")
        location = r.headers.get("location", "")
        check("pw: correct password reaches the review", r.status_code == 303 and location.startswith("/preview/"))
        if location.startswith("/preview/"):
            enc_token = location.rsplit("/", 1)[1]
            entry = main_module._results[enc_token]
            check("pw: password is not kept in the store", "password" not in entry and "u" not in entry.values())
            check("pw: same file keeps the same digest", entry["digest"] == hashlib.sha256(enc).hexdigest())
            check("pw: page image renders", client.get(f"/page/{enc_token}/1").status_code == 200)
            client.post(f"/redact/{enc_token}", json={"disabled_ids": [], "manual": []})
            with pymupdf.open(stream=client.get(f"/download/{enc_token}").content, filetype="pdf") as out_doc:
                check("pw: download opens without a password", not out_doc.needs_pass and "secreto" in out_doc[0].get_text())
        r = client.post(
            "/upload", files={"file": ("plain.pdf", pdf, "application/pdf")},
            data={"password": "unneeded"}, follow_redirects=False,
        )
        check("pw: password is ignored for an unprotected PDF", r.headers.get("location", "").startswith("/preview/"))
        r = client.get("/?error=<script>x</script>")
        check("u2: unknown error code is not reflected", "<script>x" not in r.text and 'class="error"' not in r.text)

        # Every input error code redirects and renders its own message.
        old_max_bytes = main_module.MAX_UPLOAD_BYTES
        main_module.MAX_UPLOAD_BYTES = 10
        try:
            big = client.post("/upload", files={"file": ("big.pdf", pdf, "application/pdf")}, follow_redirects=False)
        finally:
            main_module.MAX_UPLOAD_BYTES = old_max_bytes
        bad_inputs = {
            "too_large": big,
            "not_pdf": client.post("/upload", files={"file": ("x.pdf", b"hello", "application/pdf")}, follow_redirects=False),
            "damaged": client.post("/upload", files={"file": ("x.pdf", b"%PDF-1.7 garbage", "application/pdf")}, follow_redirects=False),
        }
        for code, resp in bad_inputs.items():
            location = resp.headers.get("location", "")
            check(
                f"u2: {code} redirects and renders its message",
                resp.status_code == 303
                and location == f"/?error={code}"
                and main_module.UPLOAD_ERRORS[code] in client.get(location).text,
            )

        # Server-side failures keep their 5xx status (visible in metrics) and are logged.
        old_analyze = main_module.analyze_upload
        main_module.analyze_upload = failing_job
        records: list[logging.LogRecord] = []
        handler = logging.Handler()
        handler.emit = records.append
        logging.getLogger("anonpdf").addHandler(handler)
        try:
            r = client.post("/upload", files={"file": ("x.pdf", pdf, "application/pdf")}, follow_redirects=False)
        finally:
            main_module.analyze_upload = old_analyze
            logging.getLogger("anonpdf").removeHandler(handler)
        check("u2: analysis failure is a 500 with a message", r.status_code == 500 and "No se pudo analizar" in r.text)
        check("u2: analysis failure is logged with its traceback", any("in failing_job" in rec.getMessage() for rec in records))

        old_ner_error = main_module._ner_error
        main_module._ner_error = "Modelos no disponibles."
        try:
            r = client.post("/upload", files={"file": ("x.pdf", pdf, "application/pdf")}, follow_redirects=False)
        finally:
            main_module._ner_error = old_ner_error
        check("u2: NER unavailable is a 503 with its message", r.status_code == 503 and "Modelos no disponibles." in r.text)

        r = client.post("/upload", files={"file": ("x.pdf", pdf, "application/octet-stream")}, follow_redirects=False)
        check("m4: PDF sent as octet-stream is accepted", r.status_code == 303)

        blank_doc = pymupdf.open()
        blank_doc.new_page()
        r = client.post("/upload", files={"file": ("blank.pdf", blank_doc.tobytes(), "application/pdf")})
        check("m4: page without text layer shows a warning", "sin capa de texto" in r.text)

        old_max = main_module.STORE_MAX_ENTRIES
        main_module.STORE_MAX_ENTRIES = 1
        try:
            first = client.post("/upload", files={"file": ("a.pdf", pdf, "application/pdf")}, follow_redirects=False)
            client.post("/upload", files={"file": ("b.pdf", pdf, "application/pdf")}, follow_redirects=False)
            evicted = client.get(first.headers["location"], headers={"accept": "text/html"})
            check("m4: store evicts old entries beyond its cap", evicted.status_code == 404)
        finally:
            main_module.STORE_MAX_ENTRIES = old_max


def field_report_checks(check) -> None:
    """Regressions from a real-document test: amounts and redaction fill."""
    from pii import find_pii

    def ci_values(text: str) -> list[str]:
        return [m.text for m in find_pii(text) if m.pattern == "Cédula de identidad"]

    check("fr: Gs. amount is not a cédula", ci_values("Total a pagar: Gs. 1.500.000") == [])
    check("fr: ₲ amount is not a cédula", ci_values("Monto ₲ 2.350.000 abonado") == [])
    check("fr: amount followed by Gs. is not a cédula", ci_values("Saldo 1.750.000 Gs. pendiente") == [])
    check("fr: amount with decimals is not a cédula", ci_values("Importe 1.200.000,00") == [])
    check("fr: amount followed by guaraníes is not a cédula", ci_values("son 3.000.000 guaraníes") == [])
    check(
        "fr: cédula next to an amount is still detected",
        ci_values("C.I. 4.567.890 abonó Gs. 1.500.000") == ["4.567.890"],
    )

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Firmó Juan Pérez hoy.", fontsize=11)
    pdf = doc.tobytes()
    finding = _finding(pdf, "Juan Pérez")
    out, _ = redact_pdf(pdf, decisions={"disabled_ids": [], "manual": []}, findings=[finding])
    x0, y0, x1, y1 = finding.rects[0]
    with pymupdf.open(stream=out, filetype="pdf") as d:
        pix = d[0].get_pixmap(dpi=72)
    center = pix.pixel(int((x0 + x1) / 2), int((y0 + y1) / 2))
    check("fr: redacted area is filled black", sum(center[:3]) < 60)


def unreadable_text_checks(check) -> None:
    """R2: pages whose text extracts as garbage (no ToUnicode) are flagged."""
    from redactor import preview_data

    with open("tests/corpus/sin_tounicode.pdf", "rb") as fh:
        garbled = fh.read()
    pages, _ = preview_data(garbled, analyze_pdf(garbled))
    check("r2: page without ToUnicode is flagged unreadable", pages[0]["unreadable"] is True)

    readable = build_pdf()
    pages, _ = preview_data(readable, analyze_pdf(readable))
    check("r2: normal text pages are not flagged", not any(p["unreadable"] for p in pages))

    blank = pymupdf.open()
    blank.new_page()
    pages, _ = preview_data(blank.tobytes(), [])
    check("r2: page without text is not flagged unreadable", pages[0]["unreadable"] is False)

    with TestClient(app) as client:
        resp = client.post("/upload", files={"file": ("g.pdf", garbled, "application/pdf")})
        html = resp.text
    check("r2: preview warns about unreadable pages", "La página 1 tiene texto ilegible" in html)
    check("r2: unreadable warning does not block redaction", 'id="apply" class="primary">' in html)


def long_birth_date_checks(check) -> None:
    """D5: long-form birth dates are detected only with birth context."""
    from pii import find_pii

    def dob(text: str) -> list[str]:
        return [m.text for m in find_pii(text) if m.pattern == "Fecha de nacimiento"]

    check("d5: Spanish long birth date", dob("nacida el 14 de mayo de 1987 en Asunción") == ["14 de mayo de 1987"])
    check("d5: Spanish long date with 'del'", dob("Fecha de nacimiento: 3 de enero del 1990") == ["3 de enero del 1990"])
    check("d5: English month-first birth date", dob("Date of birth: July 4, 1985") == ["July 4, 1985"])
    check("d5: English day-first birth date", dob("born on 4 July 1985 in Ohio") == ["4 July 1985"])
    check("d5: abbreviated month", dob("DOB: Sep. 12, 1990") == ["Sep. 12, 1990"])
    check("d5: long date without context is kept", dob("Asunción, 15 de marzo de 2024") == [])
    check("d5: English date without context is kept", dob("Signed on July 4, 2024") == [])
    check("d5: 'dob' inside a word is not birth context", dob("pago doble el 12/03/2024") == [] and dob("formato Adobe 01/02/2020") == [])
    check("d5: D.O.B. with dots is still birth context", dob("D.O.B. 12/03/1990") == ["12/03/1990"])


def context_boundary_checks(check) -> None:
    """Keywords and prefixes inside a longer token are not PII context."""
    from ner import detect_language
    from pii import find_pii
    from redactor import _assert_no_leak

    def found(text: str) -> list[tuple[str, str]]:
        return [(m.pattern, m.text) for m in find_pii(text)]

    check("phone: 595 inside a longer number is not a phone", found("Factura 00159512345678 emitida") == [])
    check("phone: +595 and bare 595 numbers still match", found("Tel +595 981 123456 o 595981123456") == [("Teléfono", "+595 981 123456"), ("Teléfono", "595981123456")])
    check("account: 'cuenta' inside a word is not account context", found("se descuenta 123456789 del total") == [])
    check("account: plural keyword still counts", found("Cuentas: 123456789") == [("Cuenta bancaria", "123456789")])

    # A form XObject with an inline /ProcSet naming /ImageB is text, not an image.
    doc = pymupdf.open()
    page = doc.new_page()
    xref = doc.get_new_xref()
    doc.update_object(xref, "<</Type/XObject/Subtype/Form/BBox[0 0 10 10]/Resources<</ProcSet[/PDF/Text/ImageB]>>>>")
    doc.update_stream(xref, b"BT (SECRETO123) Tj ET")
    doc.xref_set_key(page.xref, "Resources", f"<</XObject<</Fm0 {xref} 0 R>>>>")
    try:
        _assert_no_leak(doc.tobytes(), {"SECRETO123"})
        caught = False
    except RedactionLeakError:
        caught = True
    check("post-check: form XObject with /ImageB in its ProcSet is still scanned", caught)

    redact_pdf(build_pdf())
    check("language cache keeps no document text after analysis", detect_language.cache_info().currsize == 0)


def actualtext_checks(check) -> None:
    """R3: replacement text in marked content does not survive redaction."""
    with open("tests/corpus/actualtext.pdf", "rb") as fh:
        tagged = fh.read()
    try:
        out, _ = redact_pdf(tagged)
        ok = True
    except RedactionLeakError:
        ok = False
    check("r3: hex /ActualText does not block redaction", ok)
    if ok:
        text = _pdf_response_text(out)
        check("r3: tagged values are removed", "Cabrera" not in text and "3.201.456" not in text and "ana.cabrera" not in text)
        check("r3: untagged text survives", "Documento sin otros datos personales." in text)
        check("r3: no ActualText left in any object", "ActualText" not in _all_strings(out))

    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), "Firma: Juan Pérez", fontsize=11)
    pg.clean_contents()
    xref = pg.get_contents()[0]
    stream = pg.read_contents().decode("latin-1")
    doc.update_stream(xref, ("/Span <</Alt (x) /ActualText (Firma: Juan Pérez \\(ok\\))>> BDC\n" + stream + "\nEMC").encode("latin-1"))
    pdf = doc.tobytes()
    try:
        out, _ = redact_pdf(pdf, findings=[_finding(pdf, "Juan Pérez")])
        raw = _all_strings(out)
        ok = "ActualText" not in raw and "/Alt" not in raw and "Juan" not in _pdf_response_text(out)
    except RedactionLeakError:
        ok = False
    check("r3: literal /ActualText with escaped parens is removed", ok)


def detection_quality_checks(check) -> None:
    """D7 escapes, D6 false positives and D4 form labels."""
    from ner import _trim_labels, find_ner
    from pii import find_pii

    def pii(text: str, label: str) -> list[str]:
        return [m.text for m in find_pii(text) if m.pattern == label]

    def names(text: str) -> list[str]:
        return [m.text for m in find_ner(text, "es")]

    # D7: escapes
    check("d7: spaced IBAN with bank letters", pii("el IBAN GB82 WEST 1234 5698 7654 32.", "IBAN") == ["GB82 WEST 1234 5698 7654 32"])
    check("d7: IBAN with letters failing mod-97 is kept", pii("ref AB12 CDEF 1234 5698 7654 32 ok", "IBAN") == [])
    check("d7: digits-only IBAN still found", pii("IBAN: DE89370400440532013000", "IBAN") == ["DE89370400440532013000"])
    check("d7: IBAN followed by an uppercase label is still found", pii("IBAN ES91 2100 0418 4502 0005 1332 BIC: CAIXESBB", "IBAN") == ["ES91 2100 0418 4502 0005 1332"])
    street = pii("domiciliado en Avda. España\n2210 c/ Perú, teléfono", "Dirección")
    check("d7: street number on the next line is covered", any("2210" in t for t in street))
    check("d7: next-line date is not a street number", not any("3" in t for t in pii("Calle Itapúa\n3 de marzo de 2024", "Dirección")))
    check("d7: US ZIP after state", pii("Austin, TX 78701", "Dirección") == ["78701"])
    check("d7: ZIP+4", pii("Austin, TX 78701-1234", "Dirección") == ["78701-1234"])
    check("d7: bare 5-digit number is not a ZIP", pii("Pedido 78701 enviado", "Dirección") == [])
    check("d7: Paraguayan landline in parentheses", pii("Tel. (021) 445 678", "Teléfono") == ["(021) 445 678"])
    for number in ("021 445 678", "021-445-678", "021.445.678", "021 445678", "021 4456789", "0336 272 123"):
        check(f"landline without parentheses: {number}", pii(f"Llamar al {number} de mañana", "Teléfono") == [number])
    for label in ("Teléfono", "Telefono", "TELÉFONO", "Tel.", "Teléf.", "Fax", "Línea baja"):
        check(f"landline with no separators after {label}", pii(f"{label}: 021445678", "Teléfono") == ["021445678"])
    for other in ("Factura 021-001-0004567", "Factura 021-445-0004567", "Referencia 021445678", "Monto 1.021.445.678",
                  "Comprobante 99-021-445-678", "Código 021 445 678-9", "Total 021 145 678"):
        check(f"not a landline: {other}", pii(other, "Teléfono") == [])

    # Barcode fonts: the bars are characters, so the card number they encode stays in the text layer.
    def code128(digits: str, name: str) -> str:
        """Code 128 text as barcode fonts write it: digit pairs, then letters, then the checksum."""
        values = [105] + [int(digits[i:i + 2]) for i in range(0, len(digits), 2)]
        values += [100] + [ord(c) - 32 for c in name]
        values += [(values[0] + sum(i * v for i, v in enumerate(values[1:], 1))) % 103, 106]
        return "".join(chr(v + (32 if v < 95 else 105)) for v in values)

    bars = code128("004111111111111111", "A1")  # value 0 is a blank
    check("barcode: Code 128 text is detected whole", pii(f"PAGINA: 2\n{bars}\nFINAL", "Código de barras") == [bars])
    spaced = bars[:4] + " " + bars[4:]
    check("barcode: still detected when extraction alters its blanks", pii(spaced, "Código de barras") == [spaced])
    check("barcode: accented words are not a barcode",
          pii("ÑANDUTÍ Y ÑEMBYÓ\nÑEMBYÓ\nÒ\nÓ", "Código de barras") == [])
    bdoc = pymupdf.open()
    bdoc.new_page().insert_text((40, 700), bars, fontsize=26)
    out, _ = redact_pdf(bdoc.tobytes())
    with pymupdf.open(stream=out, filetype="pdf") as d:
        check("barcode: nothing of it is left after redaction", d[0].get_text().strip() == "")

    # D6: false positives
    check("d6: amount without currency is not a CI", pii("3\n1.500.000\n10%\n4.500.000\n", "Cédula de identidad") == [])
    check("d6: bare dotted CI is still found", pii("2.345.678", "Cédula de identidad") == ["2.345.678"])
    check("d6: round CI with context is still found", pii("C.I. N° 2.000.000", "Cédula de identidad") == ["2.000.000"])
    check("d6: invoice number is not a CI", pii("Asunción\nFACTURA N° 001-001-0004567\nFecha", "Cédula de identidad") == [])
    check("d6: plain CI with context is still found", pii("con CI 3201456 y", "Cédula de identidad") == ["3201456"])
    for sample in ("Documento: 4567890", "Doc. 4567890", "Nro. de documento: 4.567.890"):
        check(f"CI after document label: {sample}",
              any(m.pattern == "Cédula de identidad" for m in find_pii(sample)))
    check("'documental' is not a CI label",
          not any(m.pattern == "Cédula de identidad" for m in find_pii("Prueba documental 4567890")))
    contract = (
        "Cláusula Primera: Objeto. EL PRESTADOR se obliga a prestar servicios de consultoría informática "
        "de acuerdo con la Ley N° 1183/85 (Código Civil Paraguayo) y demás normas aplicables.\n"
        "Cláusula Segunda: Honorarios. Transferencia a la cuenta corriente N° 0123456789 del Banco Ejemplo, "
        "a nombre de EL PRESTADOR."
    )
    found = names(contract)
    check("d6: law is not a place", not any("Ley" in t for t in found))
    check("d6: bank name is not a place", not any("Ejemplo" in t for t in found))
    found = names("Referencias\nReferencia profesional: Lic. Ana Beatriz Cabrera, CI 3.201.456")
    check("d6: heading is not a name", "Referencias" not in found)
    check("d6: real name next to a heading is kept", any("Ana Beatriz Cabrera" in t for t in found))
    found = names("Rosa Elena Villalba Samudio\nElvira Mabel Gómez Ayala\nJefa de Recursos Humanos\nAnalista de Sistemas")
    check("d6: job titles are not names", not any("Jefa" in t or "Analista" in t or "Recursos" in t for t in found))
    check("d6: names next to job titles are kept", any("Elvira Mabel Gómez Ayala" in t for t in found))
    check("d6: person after a profession word is kept", any("Juan Carlos Pérez" in t for t in names("El Ingeniero Juan Carlos Pérez firmó el acta.")))

    # D4: form labels
    for label in ("Distrito", "Provincia", "Barrio", "Departamento", "Ciudad"):
        check(f"d4: label {label} is trimmed", _trim_labels(label, 0, len(label)) == (len(label), len(label)))
    check("d4: value after Distrito is kept", _trim_labels("Distrito Luque", 0, 14) == (9, 14))


def _set_resource(doc: pymupdf.Document, pg: pymupdf.Page, key: str, value: str) -> None:
    kind, val = doc.xref_get_key(pg.xref, "Resources")
    if kind == "xref":
        doc.xref_set_key(int(val.split()[0]), key, value)
    else:
        doc.xref_set_key(pg.xref, f"Resources/{key}", value)


def _marked_pdf(content_prefix: str = "", resources: dict[str, str] | None = None) -> tuple[bytes, pymupdf.Document]:
    """One page with "Firma: Juan Pérez"; its content is wrapped in a BDC."""
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), "Firma: Juan Pérez", fontsize=11)
    pg.clean_contents()
    xref = pg.get_contents()[0]
    doc.update_stream(xref, (content_prefix + pg.read_contents().decode("latin-1") + "\nEMC").encode("latin-1"))
    for key, value in (resources or {}).items():
        _set_resource(doc, pg, key, value)
    return doc.tobytes(), doc


def _redacts_cleanly(pdf: bytes, secret: str = "Juan Pérez") -> bool:
    try:
        out, _ = redact_pdf(pdf, findings=[_finding(pdf, secret)])
    except RedactionLeakError:
        return False
    return "Juan" not in _all_strings(out) and "P\u00e9rez" not in _all_strings(out) and "Juan" not in _pdf_response_text(out)


def milestone7_detection_checks(check) -> None:
    """D8 leftovers from milestone 6 and D3 mixed-language documents."""
    from pii import find_pii

    def pii(text: str, label: str) -> list[str]:
        return [m.text for m in find_pii(text) if m.pattern == label]

    def names(text: str, language: str = "es") -> list[str]:
        return [m.text for m in find_ner(text, language)]

    # D8a: IBAN split by a line break.
    check("d8a: IBAN split by a line break is found", pii("IBAN: ES91 2100 0418 4502\n0005 1332 fin", "IBAN") == ["ES91 2100 0418 4502\n0005 1332"])
    check("d8a: IBAN with a label on the next line is trimmed", pii("IBAN ES91 2100 0418 4502 0005 1332\nBIC: CAIXESBB", "IBAN") == ["ES91 2100 0418 4502 0005 1332"])

    # D8b: ZIP after a state code that is also a common word needs the "City, ST" comma.
    check("d8b: word-like code is not a state", pii("SAVE 50 IN 12345 units", "Dirección") == [])
    check("d8b: 'OK 12345' is not a ZIP", pii("Pedido OK 12345", "Dirección") == [])
    check("d8b: ambiguous state with comma is a ZIP", pii("Boise, ID 83702", "Dirección") == ["83702"])
    check("d8b: unambiguous state without comma is a ZIP", pii("San Francisco CA 94105", "Dirección") == ["94105"])

    # D8c: names the NER misses when a heading line sits right above them.
    with open("tests/corpus/guiones.pdf", "rb") as fh:
        found = " | ".join(f.text for f in analyze_pdf(fh.read()))
    check("d8c: name below a 'Firmante 2' heading is found", "María Fernanda Ortigoza Duarte" in found)
    check("d8c: soft-hyphen surname is found", "Ortigoza Villalba" in found)
    check("d8c: 'Declaro que' is not a finding", "Declaro" not in found)

    # D8d: a real hyphen before lowercase (email local part) is kept in the text.
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Correo: ana-", fontsize=11)
    doc[0].insert_text((72, 88), "perez@example.com fin", fontsize=11)
    mail_pdf = doc.tobytes()
    mails = [f for f in analyze_pdf(mail_pdf) if f.label == "Email"]
    check("d8d: hyphenated email is one finding with its hyphen", [f.text for f in mails] == ["ana-perez@example.com"] and len(mails[0].rects) == 2)
    out, _ = redact_pdf(mail_pdf)
    check("d8d: hyphenated email is redacted", "perez@" not in _pdf_response_text(out))

    # D8e: remaining false positives from D6.
    check("d8e: 'Ingeniero en Informática' is not a place",
          not any("Informática" in t or "Ingeniero" in t for t in names(
              "Me dirijo a usted para postularme en Tecnodemo S.A. Soy Ingeniero en Informática \npor la Universidad Modelo de Asunción.")))
    check("d8e: 'Departamento de Ventas' is not a place", not any("Ventas" in t for t in names("Planilla de personal - Departamento de Ventas\n\nNombre")))

    # D3: minority-language paragraph is analysed with its own model.
    mixed = (
        "El cliente Sofía Esperanza Domínguez Acosta vive en Asunción y su expediente fue revisado por el área "
        "de cumplimiento sin observaciones pendientes durante el mes.\n\n"
        "The customer works with Sarah Connor at the Chicago office and everything was reviewed by the compliance "
        "team without any pending comments this month."
    )
    found = names(mixed, "es")
    check("d3: English paragraph in a Spanish document keeps its names", any("Sarah Connor" in t for t in found))
    check("d3: English paragraph in a Spanish document keeps its places", any("Chicago" in t for t in found))
    check("d3: majority-language names are still found", any("Sofía Esperanza Domínguez Acosta" in t for t in found))
    found = names(mixed, "en")
    check("d3: Spanish paragraph in an English document keeps its names", any("Domínguez Acosta" in t for t in found))
    check("d3: no overlapping duplicate findings", len(found) == len({(m.start, m.end) for m in find_ner(mixed, "en")}))

    # ---- Milestone 8 (T2): detection leftovers ----
    check("m8: IBAN split mid-group is found", pii("IBAN GB82 WEST 1234 56\n98 7654 32 fin", "IBAN") == ["GB82 WEST 1234 56\n98 7654 32"])
    check("m8: IBAN split mid-group at the last group is found", pii("IBAN ES91 2100 0418 4502 0005 13\n32 fin", "IBAN") == ["ES91 2100 0418 4502 0005 13\n32"])
    check("m8: mid-group split failing mod-97 is kept", pii("ref AB12 CDEF 1234 56\n98 7654 32 ok", "IBAN") == [])
    check("m8: ordinary numbers across lines are not an IBAN", pii("Total 1234 5678\n9012 3456 7890", "IBAN") == [])
    wrapped = pymupdf.open()
    wp = wrapped.new_page()
    wp.insert_text((72, 72), "IBAN: GB82 WEST 1234 56", fontsize=11)
    wp.insert_text((72, 88), "98 7654 32 fin", fontsize=11)
    wrapped_pdf = wrapped.tobytes()
    ibans = [f for f in analyze_pdf(wrapped_pdf) if f.label == "IBAN"]
    check("m8: mid-group IBAN is one finding with a box per line", len(ibans) == 1 and len(ibans[0].rects) == 2)
    out, _ = redact_pdf(wrapped_pdf)
    check("m8: mid-group IBAN is redacted", "7654" not in _pdf_response_text(out) and "WEST" not in _pdf_response_text(out))
    for company in ("Tecnodemo S.A.", "Soluciones Digitales S.R.L.", "Agro Norte S.A.E.", "Banca Central S.A.C.I.", "Acme Ltda.", "Acme Inc.", "Acme LLC", "Acme Corp."):
        check(f"m8: company '{company}' is not redacted", not names(f"Me postulo en {company} Soy Ingeniero", "es") and not names(f"Trabajé en {company} durante años.", "es"))
    for person in ("Juan Pérez S.R.L.", "María González Ltda.", "Carlos Benítez Gómez S.A."):
        name = person.rsplit(" ", 1)[0]
        got = " ".join(names(f"Contrato firmado con {person} por servicios.", "es"))
        check(f"d10: person-named company '{person}' does not leak the name", all(w in got for w in name.split()))
    # D10: an IBAN may wrap at most one line break per group; a run of breaks is not an IBAN.
    broken = pii("IBAN ES91 2100 0418 4502 0005 1332\n1\n2\n3 x", "IBAN")
    check("d10: IBAN with several breaks in one group stops before them", len(broken) == 1 and broken[0].startswith("ES91") and "\n2" not in broken[0])
    # D11: the IBAN checksum decides whether a short trailing line belongs to the IBAN.
    check("d11: valid IBAN does not absorb a stray character on the next line", pii("IBAN ES91 2100 0418 4502 0005 1332\n7 fin", "IBAN") == ["ES91 2100 0418 4502 0005 1332"])
    check("d11: IBAN split mid-group still absorbs the continuation", pii("IBAN GB82 WEST 1234 56\n98 7654 32 fin", "IBAN") == ["GB82 WEST 1234 56\n98 7654 32"])
    # An invalid digits-only IBAN (typo, OCR error) whose first five groups pass mod-97 by chance stays whole.
    check("d11: invalid digits-only IBAN is not shortened to a valid prefix", pii("IBAN ES90 0934 3242 8344 9472 8500 fin", "IBAN") == ["ES90 0934 3242 8344 9472 8500"])
    check("d11: invalid IBAN wrapping its last group is not shortened to a valid prefix", pii("IBAN ES90 0934 3242 8344 9472\n8500 fin", "IBAN") == ["ES90 0934 3242 8344 9472\n8500"])
    # D11: a person-named company tagged ORG (not PERSON) still redacts the name and keeps the suffix.
    from presidio_analyzer import RecognizerResult

    import ner

    class OrgEngine:
        def process_batch(self, texts, language, **_):
            return ((t, None) for t in texts)

    def org_analyzer(full, inner_label):
        class A:
            nlp_engine = OrgEngine()

            def analyze(self, text, **_):
                if full in text:
                    return [RecognizerResult("ORG", text.index(full), text.index(full) + len(full), 0.9)]
                return [RecognizerResult(inner_label, 0, len(text), 0.85)] if inner_label else []

        return A()

    for full in ("Juan Pérez S.R.L.", "Carlos Benítez Gómez S.A."):
        with patch_attr(ner, "get_analyzer", lambda *a, **k: org_analyzer(full, "PERSON")):
            got = [m.text for m in ner.find_ner(f"Contrato firmado con {full} por servicios.", "es")]
        check(f"d11: ORG-tagged '{full}' redacts the name without the suffix", got == [full.rsplit(" ", 1)[0]])
    with patch_attr(ner, "get_analyzer", lambda *a, **k: org_analyzer("Banco Ejemplo S.A.", "LOCATION")):
        check("d11: ORG-tagged company whose inner chunk is not a person stays a company", ner.find_ner("Contrato firmado con Banco Ejemplo S.A. por servicios.", "es") == [])
    with patch_attr(ner, "get_analyzer", lambda *a, **k: org_analyzer("Servicios Generales S.A.", None)):
        check("d11: ORG-tagged company whose inner chunk has no person stays a company", ner.find_ner("Contrato firmado con Servicios Generales S.A. por servicios.", "es") == [])
    check("m8: 'Cédula de Identidad N°' yields no stray fragment", names("Cédula de Identidad N° 4.512.873") == [])
    check("m8: 'C.I. N°' yields no stray fragment", not any(t.startswith("C.I.") for t in names("con C.I. N° 3.876.214, domiciliada")))
    check("m8: table header 'Cant.' is not a name", names("Descripción Cant. Precio unit. IVA Total") == [])
    check("m8: CI after 'C.I. N°' is still found", pii("C.I. N° 3.876.214", "Cédula de identidad") == ["3.876.214"])


def job_title_name_checks(check) -> None:
    """A job title glued to a name must not drop the name (review R3-jobtitle-prefix-drop)."""
    from presidio_analyzer import RecognizerResult

    import ner

    text = "Firma: Jefa de Ventas Ana Lucía Benítez, Asunción."
    entity = "Jefa de Ventas Ana Lucía Benítez"
    title = "Analista de Sistemas"

    class FakeEngine:  # no spaCy: batching just pairs each text with no artifacts
        def process_batch(self, texts, language, **_):
            return ((t, None) for t in texts)

    class FakeAnalyzer:
        nlp_engine = FakeEngine()

        def analyze(self, text, **_):
            return [RecognizerResult("PERSON", text.index(entity), text.index(entity) + len(entity), 0.9)]

    with patch_attr(ner, "get_analyzer", lambda *a, **k: FakeAnalyzer()):
        found = [m.text for m in ner.find_ner(text, "es")]
        check("jobtitle: title + name keeps the name redacted", any("Benítez" in t for t in found))
        title_text = f"Puesto: {title}."

        class TitleAnalyzer:
            nlp_engine = FakeEngine()

            def analyze(self, text, **_):
                return [RecognizerResult("PERSON", text.index(title), text.index(title) + len(title), 0.9)]

        with patch_attr(ner, "get_analyzer", lambda *a, **k: TitleAnalyzer()):
            check("jobtitle: bare job title is still dropped", ner.find_ner(title_text, "es") == [])


def redactor_r5_d2_checks(check) -> None:
    """R5a/R5b: marked-text scrubbing edge cases; D2: hyphenated line breaks."""
    from redactor import _strip_marked_text

    # R5a: inline image data is binary and may contain "/E(" or "/E<".
    blob = b"/E(ab)/E<41>xyz!"
    inline = b"q 4 0 0 4 100 100 cm\nBI /W 4 /H 4 /CS /G /BPC 8 ID " + blob + b"\nEI Q\n"
    data = b"/Span <</ActualText (x)>> BDC\n" + inline + b"EMC\n"
    cleaned = _strip_marked_text(data)
    check("r5a: inline image bytes survive stripping", inline in cleaned)
    check("r5a: marked text next to an inline image is still stripped", b"ActualText" not in cleaned)

    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), "Firma: Juan Pérez", fontsize=11)
    pg.clean_contents()
    xref = pg.get_contents()[0]
    doc.update_stream(xref, pg.read_contents() + b"\n" + inline)
    pdf = doc.tobytes()
    out, _ = redact_pdf(pdf, findings=[_finding(pdf, "Juan Pérez")])
    with pymupdf.open(stream=out, filetype="pdf") as odoc:
        content = odoc[0].read_contents()
    check("r5a: inline image survives redact_pdf byte-identical", blob in content)

    # R5b: named properties, inline and indirect, referenced from /Resources.
    pdf, _ = _marked_pdf(
        "/Span /MC0 BDC\n/Span /MC1 BDC\n",
        {"Properties": "<</MC1 <</ActualText (Firma: Juan P\\351rez)>> /MC0 <</E (Juan P\\351rez)>> >>"},
    )
    check("r5b: named property dicts with ActualText/Alt/E do not block or leak", _redacts_cleanly(pdf))

    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), "Firma: Juan Pérez", fontsize=11)
    pg.clean_contents()
    prop = doc.get_new_xref()
    doc.update_object(prop, "<</ActualText (Juan P\\351rez) /Alt (Juan P\\351rez) /E (Juan P\\351rez)>>")
    _set_resource(doc, pg, "Properties", f"<</MC0 {prop} 0 R>>")
    cx = pg.get_contents()[0]
    doc.update_stream(cx, b"/Span /MC0 BDC\n" + pg.read_contents() + b"\nEMC")
    pdf = doc.tobytes()
    check("r5b: indirect property dict is cleaned", _redacts_cleanly(pdf))

    # R5b: form XObject inside a form XObject.
    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((72, 72), "Firma: Juan Pérez", fontsize=11)
    pg.clean_contents()
    outer, inner = doc.get_new_xref(), doc.get_new_xref()
    form = "<</Type/XObject/Subtype/Form/BBox[0 0 600 800]/Resources<</XObject<</{} {} 0 R>>>>>>"
    doc.update_object(outer, form.format("In", inner))
    doc.update_object(
        inner,
        "<</Type/XObject/Subtype/Form/BBox[0 0 600 800]"
        "/Resources<</Properties<</MC0<</ActualText (Juan P\\351rez)>>>>>>>>",
    )
    doc.update_stream(outer, b"/In Do")
    doc.update_stream(inner, b"/Span /MC0 BDC BT /F1 1 Tf (x) Tj ET EMC")
    _set_resource(doc, pg, "XObject", f"<</Out {outer} 0 R>>")
    cx = pg.get_contents()[0]
    doc.update_stream(cx, pg.read_contents() + b"\n/Out Do")
    pdf = doc.tobytes()
    check("r5b: nested form XObject marked text is cleaned", _redacts_cleanly(pdf))

    # D2: words hyphenated at the end of a line.
    with open("tests/corpus/guiones.pdf", "rb") as fh:
        hyph = fh.read()
    from redactor import _page_text

    with pymupdf.open(stream=hyph, filetype="pdf") as hdoc:
        joined = _page_text(hdoc[0]).text
    check("d2: wrapped words are joined for detection", all(w in joined for w in ("Giménez", "María Fernanda", "Cardozo", "López 1234")))
    check("d2: a real hyphen before a digit is kept", "234-567" in joined)
    found = " | ".join(f.text for f in analyze_pdf(hyph))
    check("d2: 'Gimé-/nez' name is a finding", "Juan Carlos Giménez Benítez" in found)
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Celular: 0981 234-", fontsize=11)
    doc[0].insert_text((72, 88), "567 y nada mas.", fontsize=11)
    phone_pdf = doc.tobytes()
    phone = [f for f in analyze_pdf(phone_pdf) if f.label == "Teléfono"]
    check("d2: phone split after its own hyphen is one finding on both lines", len(phone) == 1 and len(phone[0].rects) == 2)
    out, _ = redact_pdf(hyph)
    text = _pdf_response_text(out)
    check("d2: no half of a hyphenated name survives", not any(w in text for w in ("Gimé", "nez Ben", "tavo", "dozo", "Ló-", "pez 1234")))


def preview_ui_checks(check) -> None:
    """U1 grouping + U3 accessibility: server-rendered markup of the preview."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
    page.insert_text((72, 90), "Otro: ANA@example.com", fontsize=11)
    page.insert_text((72, 108), "Y otro: ana@example.com", fontsize=11)
    page.insert_text((72, 126), "Solo: bob@example.com", fontsize=11)
    with TestClient(app) as client:
        up = client.post("/upload", files={"file": ("g.pdf", doc.tobytes(), "application/pdf")}, follow_redirects=False)
        html = client.get(up.headers["location"]).text
    groups = re.findall(r'<li class="group"[^>]*data-ids="([^"]*)"', html)
    check("u1: repeated value renders one group", len(groups) == 1)
    check("u1: group holds every occurrence (case-insensitive)", bool(groups) and len(groups[0].split()) == 3)
    check("u1: group shows a counter and a toggle", "×3" in html and 'class="toggle-occ"' in html and 'aria-expanded="false"' in html)
    check("u1: unique value stays a plain row", "bob@example.com" in html and len(groups) == 1)
    check("u3: live region announces changes", 'id="announcer"' in html and 'aria-live="polite"' in html)
    check("u3: lists are labelled", 'id="findingsList" aria-label=' in html and 'id="manualList" aria-label=' in html)
    check("u3: row checkbox label has type and value", "Eliminar Email: ana@example.com" in html)


def keyboard_box_checks(check) -> None:
    """U4: manual boxes can be created, moved, resized, confirmed and cancelled with the keyboard."""
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
    with TestClient(app) as client:
        up = client.post("/upload", files={"file": ("k.pdf", doc.tobytes(), "application/pdf")}, follow_redirects=False)
        html = client.get(up.headers["location"]).text
    check("u4: hint mentions the keyboard flow", "Shift" in html and "Enter" in html.split('id="manualHint"')[1].split("</div>")[0])


def build_scanned_pdf(words: list[tuple[str, tuple[float, float]]]) -> tuple[bytes, bytes]:
    """Synthetic scan: raster page image + invisible OCR text (render mode 3).

    Returns ``(pdf, original PNG)``; each word is drawn into the raster and
    repeated as invisible text at the same position, like OCR tools do.
    """
    src = pymupdf.open()
    sp = src.new_page(width=420, height=300)
    for text, pos in words:
        sp.insert_text(pos, text, fontsize=14, fontname="helv")
    pix = sp.get_pixmap(dpi=150, alpha=False)
    png = pix.tobytes("png")
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=300)
    page.insert_image(page.rect, stream=png)
    for text, pos in words:
        page.insert_text(pos, text, fontsize=14, fontname="helv", render_mode=3)
    return doc.tobytes(), png


def scanned_ocr_checks(check) -> None:
    """R4: redacting the OCR layer also blanks the pixels of the scan."""
    email = "lucia.gomez@example.com"
    words = [
        ("Contacto:", (40, 60)),
        (email, (40, 100)),
        ("Documento de ejemplo sin datos", (40, 200)),
    ]
    pdf, png = build_scanned_pdf(words)
    check("r4: OCR layer is extractable before redaction", email in pymupdf.open(stream=pdf)[0].get_text())
    findings = analyze_pdf(pdf)
    email_f = [f for f in findings if f.label == "Email"]
    check("r4: OCR text is detected", len(email_f) == 1)
    if not email_f:  # pixel checks below need the detected box
        return
    out, _ = redact_pdf(pdf, findings=findings)
    with pymupdf.open(stream=out, filetype="pdf") as odoc:
        opage = odoc[0]
        check("r4: OCR text is gone from extraction", email not in opage.get_text())
        check("r4: scan image is still there", len(opage.get_images()) == 1)
        out_pix = pymupdf.Pixmap(odoc.extract_image(opage.get_images()[0][0])["image"])
    orig = pymupdf.Pixmap(png)
    scale = orig.width / 420

    def dark(pix: pymupdf.Pixmap, r: pymupdf.Rect) -> int:
        n = 0
        for y in range(max(int(r.y0 * scale), 0), min(int(r.y1 * scale) + 1, pix.height)):
            for x in range(max(int(r.x0 * scale), 0), min(int(r.x1 * scale) + 1, pix.width)):
                if sum(pix.pixel(x, y)[:3]) < 384:
                    n += 1
        return n

    rect = pymupdf.Rect(email_f[0].rects[0])
    check("r4: original scan has glyph pixels under the box", dark(orig, rect) > 100)
    check("r4: no glyph pixels left under the redaction box", dark(out_pix, rect) == 0)
    other = pymupdf.Rect(40, 188, 380, 206)
    check("r4: pixels outside the box are preserved", dark(out_pix, other) == dark(orig, other) and dark(orig, other) > 100)
    contact = pymupdf.Rect(40, 48, 120, 66)
    check("r4: neighbouring line is preserved", dark(out_pix, contact) == dark(orig, contact) and dark(orig, contact) > 50)


def large_document_checks(check) -> None:
    """P1: propagation and the post-check must not be values x pages quadratic."""
    import redactor
    from pii import Match
    from redactor import _assert_no_leak, _propagate

    real_compile = re.compile
    calls = [0]

    class CountingRegex:  # counts regex scans: deterministic, unlike wall-clock limits
        def __init__(self, rx):
            self.rx = rx

        def finditer(self, s):
            calls[0] += 1
            return self.rx.finditer(s)

        def search(self, s):
            calls[0] += 1
            return self.rx.search(s)

    counting = patch_attr(redactor.re, "compile", lambda *a, **k: CountingRegex(real_compile(*a, **k)))

    pages = 120
    texts = [
        "\n".join(f"Tel. 0981 {100000 + p * 40 + i} y {p * 40 + i}@example.com" for i in range(40)) + "\nJuan   Pérez"
        for p in range(pages)
    ]
    per_page = [[Match("Teléfono", f"0981 {100000 + p * 40}", 5, 16)] + [Match("Nombre", "Juan Pérez", 0, 0)] * (p == 0)
                for p in range(pages)]
    for p in range(1, pages):  # a few thousand distinct known values
        per_page[p].extend(Match("Email", f"{p * 40 + i}@example.com", 0, 0) for i in range(40))
    known = len({m.text for ms in per_page for m in ms})
    with counting:
        _propagate(texts, per_page)
    check("p1: propagation does not scan every value on every page", calls[0] < known * pages // 10)
    check("p1: propagation still finds whitespace/case variants", all(any(m.text == "Juan   Pérez" for m in ms) for ms in per_page))
    values = {f"{n}@example.com" for n in range(4000)} | {"0981 100000"}
    big = pymupdf.open()
    for p in range(60):
        pg = big.new_page()
        for i in range(30):
            pg.insert_text((40, 40 + i * 20), f"Linea limpia numero {p}-{i} del informe", fontsize=9)
    clean_pdf = big.tobytes()
    calls[0] = 0
    try:
        with counting:
            _assert_no_leak(clean_pdf, values)
        clean = True
    except RedactionLeakError:
        clean = False
    check("p1: post-check with thousands of values skips absent ones and is clean", clean and calls[0] < 100)
    leaky = pymupdf.open()
    leaky.new_page().insert_text((40, 60), "mail 77@example.com here")
    try:
        _assert_no_leak(leaky.tobytes(), values)
        caught = False
    except RedactionLeakError:
        caught = True
    check("p1: post-check still catches a leaked value", caught)


def milestone7_review_checks(check) -> None:
    """Advisories from the milestone 7 native review."""
    from presidio_analyzer import RecognizerResult

    import ner
    from pii import Match
    from redactor import _propagate

    # R3-propagate-prefilter-casefold: re.IGNORECASE matches I/İ/ı, S/ſ and K/K (Kelvin)
    # while str.lower() does not, so the prefilter must not skip those pages.
    texts = ["Firma: Ibrahim Kaya", "Testigo: İbrahim Kaya", "Roſa Soſa", "Rosa Sosa"]
    per_page = [[Match("Nombre", "Ibrahim Kaya", 7, 19)], [], [], [Match("Nombre", "Rosa Sosa", 0, 9)]]
    _propagate(texts, per_page)
    check("m7: propagation matches a dotted capital I variant", any(m.text == "İbrahim Kaya" for m in per_page[1]))
    check("m7: propagation matches a long-s variant", any(m.text == "Roſa Soſa" for m in per_page[2]))

    # R3-ner-empty-words-index: a span made only of articles must be skipped, not crash.
    class FakeEngine:
        def process_batch(self, texts, language, **_):
            return ((t, None) for t in texts)

    class FakeAnalyzer:
        nlp_engine = FakeEngine()

        def analyze(self, text, **_):
            i = text.index("Las Los")
            return [RecognizerResult("ORGANIZATION", i, i + 7, 0.9)]

    with patch_attr(ner, "get_analyzer", lambda *a, **k: FakeAnalyzer()):
        try:
            found = [m.text for m in ner.find_ner("Ver Las Los en el anexo.", "es")]
            ok = "Las Los" not in found
        except IndexError:
            ok = False
    check("m7: an articles-only NER span is skipped without crashing", ok)


def hardening_checks(check) -> None:
    """Milestone 9: security headers and a cap on concurrent heavy jobs."""
    import main as main_module

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
    pdf = doc.tobytes()
    with TestClient(main_module.app) as client:
        up = client.post("/upload", files={"file": ("h.pdf", pdf, "application/pdf")}, follow_redirects=False)
        preview = client.get(up.headers["location"])
        h = preview.headers
        csp = h.get("content-security-policy", "")
        check("m9: preview is never cached", h.get("cache-control") == "no-store")
        check("m9: no referrer leaks the token", h.get("referrer-policy") == "no-referrer")
        check("m9: nosniff", h.get("x-content-type-options") == "nosniff")
        check("m9: CSP keeps data on the own origin", all(d in csp for d in ("default-src 'self'", "connect-src 'self'", "img-src 'self'", "frame-ancestors 'none'", "object-src 'none'")))
        check("m9: headers also on the index", client.get("/").headers.get("cache-control") == "no-store")

        # Saturate the job slots: new heavy work must be refused, not queued into an OOM.
        token = up.headers["location"].rsplit("/", 1)[1]
        held = 0
        with patch_attr(main_module, "JOB_WAIT_SECONDS", 0):
            while main_module._jobs.acquire(blocking=False):
                held += 1
            try:
                busy = client.post("/upload", files={"file": ("h.pdf", pdf, "application/pdf")}, follow_redirects=False)
                check("m9: upload refused while busy", busy.status_code == 303 and busy.headers["location"] == "/?error=busy")
                check("m9: busy message shown", "ocupado" in client.get("/?error=busy").text)
                r = client.post(f"/redact/{token}", json={}, follow_redirects=False)
                check("m9: redaction refused while busy", r.status_code == 503)
            finally:
                for _ in range(held):
                    main_module._jobs.release()
        check("m9: job slots exist", held == main_module.MAX_CONCURRENT_JOBS)
        ok = client.post(f"/redact/{token}", json={}, follow_redirects=False)
        check("m9: redaction works once slots are free", ok.status_code == 303)


def no_server(*a, **k):
    raise OSError("no server")


def redact_deadline_checks(check) -> None:
    """P6: one deadline per /redact request covers document lock + job slot."""
    import main as main_module

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
    with TestClient(main_module.app) as client:
        up = client.post("/upload", files={"file": ("d.pdf", doc.tobytes(), "application/pdf")}, follow_redirects=False)
        token = up.headers["location"].rsplit("/", 1)[1]
        wait_seconds, n = 2.0, 4
        # Sharing one deadline, every request answers about one wait after it started; waiting in
        # series, request k would answer after k waits (up to n * wait_seconds). 1.5 sits between.
        max_elapsed_allowed = wait_seconds * 1.5
        statuses = []
        elapsed = []
        held = 0

        def redact_timed():
            start = time.monotonic()
            statuses.append(client.post(f"/redact/{token}", json={}, follow_redirects=False).status_code)
            elapsed.append(time.monotonic() - start)

        with patch_attr(main_module, "JOB_WAIT_SECONDS", wait_seconds):
            while main_module._jobs.acquire(blocking=False):
                held += 1
            try:
                threads = [threading.Thread(target=redact_timed) for _ in range(n)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=60)
            finally:
                for _ in range(held):
                    main_module._jobs.release()
        check("p6: duplicate redactions all answer 503 while busy", statuses == [503] * n)
        check("p6: duplicates share one deadline, not N in series", len(elapsed) == n and max(elapsed) < max_elapsed_allowed)
        ok = client.post(f"/redact/{token}", json={}, follow_redirects=False)
        check("p6: redaction works again after the busy period", ok.status_code == 303)


def healthcheck_checks(check) -> None:
    """P7: the in-container branches of healthcheck.main (the outside branch is in operations_checks), with kill/urlopen/container_age injected."""
    import healthcheck

    class OkResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def run(urlopen, age):
        killed = []
        with patch_attr(healthcheck, "ATTEMPTS", 1), patch_attr(healthcheck.urllib.request, "urlopen", urlopen), patch_attr(healthcheck, "container_age", lambda: age), unittest.mock.patch.dict(os.environ, {"ANONPDF_CONTAINER": "1"}):
            rc = healthcheck.main(kill=lambda *a: killed.append(a))
        return rc, killed

    rc, killed = run(no_server, healthcheck.STARTUP_GRACE - 1)
    check("p7: unhealthy inside the grace period is not killed", rc == 1 and killed == [])
    rc, killed = run(no_server, healthcheck.STARTUP_GRACE)
    check("p7: unhealthy after the grace period kills once with (-1, SIGKILL)", rc == 1 and killed == [(-1, signal.SIGKILL)])
    rc, killed = run(lambda *a, **k: OkResponse(), healthcheck.STARTUP_GRACE + 1000)
    check("p7: healthy server returns 0 and kills nothing", rc == 0 and killed == [])

    # container_age parses field 22 (starttime) of /proc/1/stat and btime of /proc/stat.
    stat = "1 (init (x)) S " + " ".join(["0"] * 18) + " 500 0"  # starttime = 500 ticks
    files = {"/proc/1/stat": stat, "/proc/stat": "cpu 0\nbtime 1000\n"}
    with unittest.mock.patch("builtins.open", lambda path, *a, **k: io.StringIO(files[path])), patch_attr(healthcheck.os, "sysconf", lambda name: 100), patch_attr(healthcheck.time, "time", lambda: 1100.0):
        age = healthcheck.container_age()
    check("p7: container_age reads starttime past a ')' in the command name", abs(age - 95.0) < 1e-6)


def operations_checks(check) -> None:
    """Milestone 10: logs never carry PDF text (P5) and a liveness endpoint (I6)."""
    import logging

    import main as main_module

    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(name)s %(message)s"))
    loggers = [logging.getLogger(n) for n in ("anonpdf", "uvicorn.error")]
    for lg in loggers:
        lg.addHandler(handler)

    try:
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
        with TestClient(main_module.app) as client, patch_attr(main_module, "analyze_upload", failing_job):
            r = client.post("/upload", files={"file": ("x.pdf", doc.tobytes(), "application/pdf")})
            check("m10: analysis failure answers 500", r.status_code == 500)
            health = client.get("/healthz")
            check("m10: healthz answers ok", health.status_code == 200 and health.text == "ok")

        # A second redaction of the same document waits on its lock without
        # holding a job slot, so a double submit cannot starve other users.
        doc2 = pymupdf.open()
        doc2.new_page().insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
        with TestClient(main_module.app) as client:
            up = client.post("/upload", files={"file": ("y.pdf", doc2.tobytes(), "application/pdf")}, follow_redirects=False)
            token = up.headers["location"].rsplit("/", 1)[1]
            entry = main_module._entry(token)
            waiting = threading.Event()
            real_lock = entry["lock"]

            class SignalingLock:
                """Signals that a redaction reached the document lock, then really waits."""

                def acquire(self, *a, **k):
                    waiting.set()
                    return real_lock.acquire(*a, **k)

                def release(self):
                    real_lock.release()

                def __enter__(self):
                    self.acquire()

                def __exit__(self, *exc):
                    self.release()

            responses = []
            real_lock.acquire()
            entry["lock"] = SignalingLock()
            t = threading.Thread(target=lambda: responses.append(client.post(f"/redact/{token}", json={}, follow_redirects=False)))
            t.start()
            try:
                check("m10: redaction reaches the document lock", waiting.wait(timeout=30))
                slots = [main_module._jobs.acquire(blocking=False) for _ in range(main_module.MAX_CONCURRENT_JOBS)]
                for got in slots:
                    if got:
                        main_module._jobs.release()
                check("m10: waiting on the document lock holds no job slot", all(slots))
            finally:
                real_lock.release()
            t.join(timeout=60)
            check("m10: redaction proceeds once the lock is free", len(responses) == 1 and responses[0].status_code == 303)
        try:
            failing_job()
        except ValueError:
            logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
    finally:
        for lg in loggers:
            lg.removeHandler(handler)
    # The health check may only kill inside the container: on a host,
    # kill(-1) would take down every process of the user.
    import healthcheck

    killed = []
    # Deterministic: no real probe of port 8002, and the container flag pinned off.
    # main() gets a recording fake: the real os.kill must never be reachable here.
    with patch_attr(healthcheck, "ATTEMPTS", 1), patch_attr(healthcheck.urllib.request, "urlopen", no_server), unittest.mock.patch.dict(os.environ, {"ANONPDF_CONTAINER": ""}):
        rc = healthcheck.main(kill=lambda *a: killed.append(a))
    check("m10: health check never kills outside the container", rc == 1 and not killed)

    out = buf.getvalue()
    check("m10: logs keep the failure type", out.count("ValueError") >= 2 and "KeyError" in out)
    check("m10: logs keep where it failed", "test_anonpdf.py" in out)
    check("m10: exception messages never reach the logs", "4567890" not in out and "Pérez" not in out)


def store_sweep_checks(check) -> None:
    """UX-1: an idle document is dropped on schedule, not only when someone else touches the store."""
    import main as main_module

    with patch_attr(main_module, "STORE_SWEEP_SECONDS", 0.05), TestClient(main_module.app):
        token = main_module._store({"original": b"x"})
        with main_module._results_lock:
            # The store is ordered by last use, so an entry idle for over the TTL is always the oldest one.
            main_module._results[token]["touched"] -= main_module.STORE_TTL_SECONDS + 1
            main_module._results.move_to_end(token, last=False)
        deadline = time.monotonic() + 5
        while token in main_module._results and time.monotonic() < deadline:
            time.sleep(0.05)
        check("ux1: an expired document is dropped without any request", token not in main_module._results)
        main_module._results.pop(token, None)


def kept_findings_checks(check) -> None:
    """UX-r4-1: the summary counts detected text the user kept and that is still in the output."""
    for rotation in (0, 90):
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Contacto: ana@example.com", fontsize=11)
        page.insert_text((72, 120), "Contacto: beto@example.com", fontsize=11)
        page.insert_image((72, 200, 172, 300), pixmap=pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 20, 20), False))
        page.set_rotation(rotation)
        pdf = doc.tobytes()
        findings = analyze_pdf(pdf)
        ana, beto = (next(f for f in findings if f.text == t) for t in ("ana@example.com", "beto@example.com"))
        images = [f.id for f in findings if f.kind == "image"]

        def kept(disabled: list[str], rects: list = ()) -> int | None:
            manual = [{"page_num": 1, "rect": r} for r in rects]
            return redact_pdf(pdf, decisions={"disabled_ids": disabled, "manual": manual}, findings=findings)[1].get("kept")

        x0, y0, x1, y1 = ana.rects[0]
        name = f"at rotation {rotation}"
        check(f"ux4-1: nothing kept when only the image is unmarked, {name}", len(images) == 1 and kept(images) == 0)
        check(f"ux4-1: each unmarked text finding counts, {name}", kept([ana.id]) == 1 and kept([ana.id, beto.id, *images]) == 2)
        check(f"ux4-1: an unknown id does not count, {name}", kept(["no-such-id"]) == 0)
        check(f"ux4-1: a kept finding under a manual box does not count, {name}", kept([ana.id, beto.id], [(x0 - 2, y0 - 2, x1 + 2, y1 + 2)]) == 1)
        check(f"ux4-1: a half-covered finding still counts, {name}", kept([ana.id], [(x0 - 2, y0 - 2, (x0 + x1) / 2, y1 + 2)]) == 1)


def expired_message_checks(check) -> None:
    """UX-r3-3: the expired-link error says why the link expired."""
    import main as main_module

    with TestClient(main_module.app) as client:
        page = client.get("/preview/no-such-token", headers={"accept": "text/html"})
        check("ux3-3: the expired-link page states the 15-minute retention", page.status_code == 404 and "15 minutos" in page.text.partition('role="alert"')[2].partition("</")[0])
        check("ux3-3: the expired-link JSON detail states the 15-minute retention", "15 minutos" in client.get("/preview/no-such-token").json()["detail"])


def retention_checks(check) -> None:
    """Documents live 15 idle minutes; using the review keeps them, and the user can delete them at once."""
    import main as main_module
    from i18n import EN

    check("ttl: documents expire after 15 idle minutes", main_module.STORE_TTL_SECONDS == 15 * 60)
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
    with TestClient(main_module.app) as client:
        check("ttl: the start page states the 15 minutes", "15 minutos después del último uso" in client.get("/").text)
        r = client.post("/upload", files={"file": ("a.pdf", pdf.tobytes(), "application/pdf")})
        token = r.url.path.rsplit("/", 1)[1]
        client.post(f"/redact/{token}", json={})
        entry = main_module._results[token]
        entry["touched"] -= 600
        before = entry["touched"]
        alive = client.post(f"/keepalive/{token}")
        check("ttl: keepalive renews an open document", alive.status_code == 204 and entry["touched"] >= before + 600)
        check("ttl: keepalive on an unknown document is a 404", client.post("/keepalive/nope").status_code == 404)

        other = main_module._store({"original": b"x"})
        gone = client.post(f"/delete/{token}", follow_redirects=False)
        check("delete: goes back to the start page", gone.status_code == 303 and gone.headers["location"] == "/?deleted=1")
        check("delete: the document leaves memory", token not in main_module._results)
        check("delete: other documents stay", main_module._results.pop(other, None) is not None)
        paths = (f"/preview/{token}", f"/page/{token}/1", f"/redacted/{token}/1", f"/result/{token}", f"/download/{token}")
        check("delete: no address serves it any more", all(client.get(u).status_code == 404 for u in paths))
        check("delete: repeating it is harmless", client.post(f"/delete/{token}", follow_redirects=False).status_code == 303)
        check("delete: a link cannot trigger it", client.get(f"/delete/{token}").status_code == 405)
        notice = "Borramos del servidor el PDF que subiste y el resultado."
        check("delete: the start page confirms it", notice in client.get("/?deleted=1").text and notice not in client.get("/").text)
        check("delete: the confirmation is in English", notice in EN and EN[notice] in client.get("/?deleted=1&lang=en").text)


def english_detection_checks(check) -> None:
    """US formats that the detectors used to miss, and look-alikes that must stay."""
    from pii import find_pii

    cases = [
        ("Call 512-555-0147 today", "Teléfono", "512-555-0147"),
        ("Fax 512.555.0147", "Teléfono", "512.555.0147"),
        ("Call 1-512-555-0147 today", "Teléfono", "1-512-555-0147"),
        ("Toll free 1.800.555.0147", "Teléfono", "1.800.555.0147"),
        ("Phone: 1 512 555 0147", "Teléfono", "1 512 555 0147"),
        ("Phone: 15125550147", "Teléfono", "15125550147"),
        ("Cell: 5125550147", "Teléfono", "5125550147"),
        ("Phone number: 512 555 0147", "Teléfono", "512 555 0147"),
        ("Driver's License: D1234567", "Licencia o pasaporte", "D1234567"),
        ("Driver’s license No. 12345678", "Licencia o pasaporte", "12345678"),
        ("DL# S530-4607-9871", "Licencia o pasaporte", "S530-4607-9871"),
        ("Passport Number:\nX12345678", "Licencia o pasaporte", "X12345678"),
        ("EIN: 12-3456789", "EIN", "12-3456789"),
        ("Employer Identification Number (EIN): 98-7654321", "EIN", "98-7654321"),
        ("Tax ID 98-7654321", "EIN", "98-7654321"),
        ("SSN: 123 45 6789", "SSN", "123 45 6789"),
        ("Social Security Number 123456789", "SSN", "123456789"),
        ("Account No. 1234567", "Cuenta bancaria", "1234567"),
        ("Acct #: 12345678", "Cuenta bancaria", "12345678"),
        ("Routing number: 021000021", "Cuenta bancaria", "021000021"),
        ("Date of birth: March 14th, 1985", "Fecha de nacimiento", "March 14th, 1985"),
        ("Lives at 1500 Ocean Pkwy", "Dirección", "1500 Ocean Pkwy"),
        ("at 77 Sunset Way, Suite 200", "Dirección", "77 Sunset Way, Suite 200"),
        ("at 221 Elm Street, Apt 4B", "Dirección", "221 Elm Street, Apt 4B"),
        ("at 450 N Main St Springfield", "Dirección", "450 N Main St"),
        ("at 12 Maple Circle", "Dirección", "12 Maple Circle"),
        ("at 350 5th Avenue", "Dirección", "350 5th Avenue"),
        ("P.O. Box 1234", "Dirección", "P.O. Box 1234"),
    ]
    for text, label, value in cases:
        got = [(m.pattern, m.text) for m in find_pii(text)]
        check(f"en: {text!r} -> {label}", (label, value) in got)
    for text in (
        "Order 1512-555-01478 shipped", "Invoice 12-3456789", "Total 1,234,567.00", "Your account 2024-01-15 statement",
        "a passport is required", "Decreto DL 5001-2020", "Mix 5 dl 12000 ml", "Unit price 12 Main item", "version 512.555.01470", "Order 21-512-555-0147",
        "Gs. 512.555.014", "tax id required", "in 2024 Stock rose",
    ):
        check(f"en: nothing is flagged in {text!r}", find_pii(text) == [])
    # Labels padded with blanks (forms, tables) must not make the label patterns backtrack: ~0.5 s at 120 before.
    start = time.perf_counter()
    for label in ("Phone", "SSN", "Account No.", "EIN", "Passport", "DL#"):
        find_pii(label + " " * 120 + "x")
    find_pii("12 Oak St Apt" + " " * 10_000 + "x")
    check("en: a label followed by a long run of blanks is analyzed quickly", time.perf_counter() - start < 0.5)
    check("en: the value is found after a long run of blanks", [m.text for m in find_pii("Passport No." + " " * 2000 + "X12345678")] == ["X12345678"])


def language_checks(check) -> None:
    """The interface speaks Spanish or English: explicit choice, then cookie, then browser, then Spanish."""
    import string

    import main as main_module
    from i18n import EN

    root = Path(main_module.__file__).parent
    used: set[str] = set()
    for name in ("index.html", "preview.html", "result.html"):
        src = (root / "templates" / name).read_text(encoding="utf-8")
        used |= {m[1] for m in re.finditer(r"""(?<![\w$.])(?:_|t)\('((?:[^'\\]|\\.)*)'""", src)}
    missing = sorted(k for k in used if k not in EN)
    check(f"i18n: every template string has an English text (missing: {missing})", len(used) > 100 and not missing)

    def fields(text: str) -> set:
        return {f for _, f, _, _ in string.Formatter().parse(text) if f is not None}

    check("i18n: translations keep the placeholders", all(fields(k) == fields(v) for k, v in EN.items()))
    backend = [*main_module.UPLOAD_ERRORS.values(), main_module.EXPIRED, main_module.BUSY, main_module.TOO_COMPLEX]
    for node in ast.walk(ast.parse((root / "main.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            values = [k.value for k in node.keywords if k.arg == "detail"]
            if getattr(node.func, "id", "") == "_error":
                values.append(node.args[1])
        elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_ner_error":
            values = [node.value]
        else:
            continue
        backend += [v.value for v in values if isinstance(v, ast.Constant)]
    check("i18n: every server message has an English text", len(backend) > 10 and all(m in EN for m in backend))
    labels = set()
    for name, pattern in (("pii.py", r'(?:add\(|Match\(|^    \()"([^"]+)"'), ("ner.py", r'^\s+"[A-Z_]+": "([^"]+)",$'), ("redactor.py", r'^[A-Z]+_LABEL = "([^"]+)"')):
        labels |= set(re.findall(pattern, (root / name).read_text(encoding="utf-8"), re.M))
    check("i18n: every finding label has an English text", len(labels) > 15 and labels <= set(EN))

    html = {"accept": "text/html"}
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 60))
    page.insert_image(pymupdf.Rect(72, 200, 200, 330), pixmap=pix)
    pdf = doc.tobytes()
    with TestClient(main_module.app) as client:
        def lang(path="/", **headers) -> str:
            return re.search(r'<html lang="(\w+)"', client.get(path, headers=headers).text)[1]

        check("i18n: Spanish without any preference", lang() == "es")
        check("i18n: the browser language is used", lang(**{"accept-language": "en-US,en;q=0.9,es;q=0.8"}) == "en")
        check("i18n: quality values rank the browser languages", lang(**{"accept-language": "en;q=0.3, es-PY;q=0.9"}) == "es")
        check("i18n: other browser languages fall back to Spanish", lang(**{"accept-language": "fr-FR"}) == "es")
        check("i18n: a malformed header falls back to Spanish", lang(**{"accept-language": "en;q=x,;;"}) == "es")
        check("i18n: an unknown lang value is ignored", lang("/?lang=xx") == "es" and "lang" not in client.cookies)
        check("i18n: the explicit choice wins", lang("/?lang=en", **{"accept-language": "es"}) == "en")
        check("i18n: the choice is remembered", lang(**{"accept-language": "es"}) == "en")
        error = client.get("/?error=not_pdf").text
        check("i18n: upload errors are in English", EN[main_module.UPLOAD_ERRORS["not_pdf"]] in error)
        check("i18n: the switch keeps the upload error", "/?lang=es&amp;error=not_pdf" in error)
        check("i18n: the switch does not reflect an unknown error code", "zzz" not in client.get("/?error=zzz").text)
        expired = client.get("/preview/nope", headers=html)
        check("i18n: the expired page is in English", expired.status_code == 404 and EN[main_module.EXPIRED] in expired.text)
        check("i18n: JSON errors are in English", client.get("/preview/nope").json()["detail"] == EN[main_module.EXPIRED])
        r = client.post("/upload", files={"file": ("a.pdf", pdf, "application/pdf")})
        token = r.url.path.rsplit("/", 1)[1]
        check("i18n: the image finding is named in English", "Image 1 (60×60 px)" in r.text and "Imagen 1" not in r.text)
        check("i18n: the label stays canonical for the script", 'data-label="Imagen">Image<' in r.text)
        result = client.post(f"/redact/{token}", json={}).text
        check("i18n: the result page is in English", EN["Listo, tu PDF está anonimizado"] in result)
        name = client.get(f"/download/{token}").headers["content-disposition"]
        check("i18n: the download has an English name", name == 'attachment; filename="document_anonymized.pdf"')
        client.get("/?lang=es")
        name = client.get(f"/download/{token}").headers["content-disposition"]
        check("i18n: the Spanish download name is unchanged", name == 'attachment; filename="documento_anonimo.pdf"')


# Jobs for the tests below. Module level: they run in a child process, which imports them by name.
def failing_job(*_args):
    secret = "Juan Pérez 4567890"
    raise ValueError(f"cannot parse {secret!r}") from KeyError(secret)


def leaking_job(*_args):
    raise RedactionLeakError("simulated")


def pickling_job(*_args):
    return {"refused": Finding("x", 1, "Email", "x", [])}, []


def isolation_checks(check) -> None:
    """A PDF that hangs or bloats MuPDF only loses its own job: the server stays up and keeps its documents."""
    import jobs
    import main as main_module

    def simple_doc(content: bytes, pages: int = 1) -> bytes:
        kids = b" ".join(b"%d 0 R" % (5 + i) for i in range(pages))
        page = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F 3 0 R>>>>>>"
        return hostile_pdf([
            b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count %d/Kids[%s]>>" % (pages, kids),
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>", pdf_stream(content), *[page] * pages,
        ])

    normal = simple_doc(b"BT /F 12 Tf 72 700 Td (Mail: ana@example.com) Tj ET")
    slow = simple_doc(b"q Q " * 60_000_000)  # 240 MB once inflated: seconds inside MuPDF holding the GIL
    greedy = simple_doc(b"1 1 m 5 9 l S\n" * 150_000)  # hundreds of MB of drawings from a 5 KB file

    with TestClient(main_module.app) as client:
        def upload(data: bytes) -> str:
            files = {"file": ("h.pdf", data, "application/pdf")}
            return client.post("/upload", files=files, follow_redirects=False).headers.get("location", "")

        kept = upload(normal)
        check("isolation: a normal upload works", kept.startswith("/preview/"))
        token = kept.rsplit("/", 1)[1]

        with patch_attr(main_module, "JOB_SECONDS", 1.5):
            result: list[str] = []
            start = time.monotonic()
            t = threading.Thread(target=lambda: result.append(upload(slow)))
            t.start()
            worst = 0.0
            while t.is_alive():
                before = time.monotonic()
                client.get("/healthz")
                worst = max(worst, time.monotonic() - before)
                time.sleep(0.02)
            check("isolation: a hanging PDF is cut at the deadline", result == ["/?error=too_complex"] and time.monotonic() - start < 6)
            check(f"isolation: the server answers meanwhile (worst {worst:.2f} s)", worst < 1)
        with patch_attr(main_module, "JOB_MEMORY_BYTES", 60 * 1024 * 1024):
            check("isolation: a memory-hungry PDF is refused", upload(greedy) == "/?error=too_complex")
        with patch_attr(main_module, "JOB_SECONDS", 0.001):
            r = client.post(f"/redact/{token}", json={})
            check("isolation: a redaction over its limit says so", r.status_code == 422 and "demasiado complejo" in r.text)
        with patch_attr(main_module, "RENDER_SECONDS", 0.001):
            check("isolation: a page render over its limit is refused", client.get(f"/page/{token}/1").status_code == 422)
        check("isolation: stored documents survive", client.get(f"/page/{token}/1").status_code == 200)
        check("isolation: and can still be redacted", client.post(f"/redact/{token}", json={}).status_code == 200)
        check("isolation: every slot is given back", main_module._jobs._value == main_module.MAX_CONCURRENT_JOBS
              and main_module._renders._value == main_module.MAX_CONCURRENT_RENDERS)
    try:
        jobs.run_job(pickling_job, timeout=30, memory=main_module.JOB_MEMORY_BYTES)
        refused = False
    except jobs.JobError as exc:
        refused = exc.name == "TypeError"
    check("isolation: a job can only answer plain JSON", refused)


def hostile_pdf(objects: list[bytes]) -> bytes:
    """Assemble a raw PDF: object 1 is the catalog. PyMuPDF cannot write most of these structures."""
    out, offsets = b"%PDF-1.7\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, xref)


def pdf_stream(raw: bytes, extra: bytes = b"") -> bytes:
    data = zlib.compress(raw, 9)
    return b"<<%s/Length %d/Filter/FlateDecode>>stream\n" % (extra, len(data)) + data + b"\nendstream"


def active_content_checks(check) -> None:
    """The output carries no code, no external actions and no data the review never showed."""
    js = b"<</S/JavaScript/JS(%s)>>"
    pdf = hostile_pdf([
        b"<</Type/Catalog/Pages 2 0 R/OpenAction " + js % b"MARKopen" + b"/AA<</WC " + js % b"MARKcatalog" + b">>"
        b"/URI<</Base(http://MARKbase)>>/PieceInfo<</App<</Private(MARKpiece)>>>>/AF[11 0 R]"
        b"/My#20Key(MARKspace)/My#2FKey(MARKslash)/AcroForm<</F(form)/XFA[(datasets)6 0 R]/Fields[7 0 R]/DR<</Font<</A 3 0 R/AA 3 0 R>>>>/DA(/A 12 Tf 0 g)>>>>",
        b"<</Type/Pages/Count 1/Kids[5 0 R]>>",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        pdf_stream(b"BT /A 12 Tf 72 700 Td (Benign text) Tj /AA 12 Tf 0 -20 Td (Second font) Tj ET /X Do"),
        # Fonts named like the action keys: a blind removal of /A and /AA would lose the text.
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources 9 0 R"
        b"/AA<</O<</S/Launch/F(MARKpage)>>>>/PieceInfo<</App<</Private(MARKpagepiece)>>>>"
        b"/Annots[<</Type/Annot/Subtype/Link/Rect[0 0 9 9]/A<</S/Launch/F(MARKlink)>>>> 7 0 R]>>",
        pdf_stream(b"<xfa:data><name>MARKxfa</name></xfa:data>"),
        b"<</Type/Annot/Subtype/Widget/FT/Tx/T(field)/Rect[72 600 200 620]/P 5 0 R"
        b"/A 8 0 R/AA<</K " + js % b"MARKkey" + b"/F<</S/SubmitForm/F(http://MARKsubmit)>>>>>>",
        b"<</S/GoTo/D[5 0 R/Fit]/Next[<</S/URI/URI(http://MARKuri)>> 10 0 R]>>",
        b"<</Font<</A 3 0 R/AA 3 0 R>>/XObject<</X 14 0 R>>>>",
        b"<</S 12 0 R/JS(MARKindirect)>>",
        b"<</Type/Filespec/F(a.xml)/UF(a.xml)/EF<</F 13 0 R>>>>",
        b"/JavaScript",
        pdf_stream(b"MARKattached", b"/Type/EmbeddedFile"),
        pdf_stream(b"", b"/Type/XObject/Subtype/Form/BBox[0 0 9 9]/PieceInfo<</App<</Private(MARKform)>>>>"),
    ])
    out, _ = redact_pdf(pdf, findings=[])
    with pymupdf.open(stream=out, filetype="pdf") as doc:
        raw = "\n".join(
            doc.xref_object(x) + (doc.xref_stream(x) or b"").decode("latin-1") for x in range(1, doc.xref_length())
        )
        left = sorted(set(re.findall(r"MARK\w+", raw)))
        check(f"active: no action, script, XFA or attachment survives {left}", not left)
        names = ("OpenAction", "JavaScript", "Launch", "XFA", "SubmitForm", "EF")
        keys = [k for k in names if re.search(rf"/{k}\b(?!\s+null)", raw)]
        check(f"active: no active keys remain {keys}", not keys)
        text = doc[0].get_text()
        check("active: page text and fonts named A/AA are kept", "Benign text" in text and "Second font" in text)
        check("active: the form field is kept", [w.field_name for w in doc[0].widgets()] == ["field"])


class patch_attr:
    """Temporarily set a module attribute (tiny stand-in for unittest.mock.patch.object)."""

    def __init__(self, obj, name, value):
        self.obj, self.name, self.value = obj, name, value

    def __enter__(self):
        self.old = getattr(self.obj, self.name, None)
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *exc):
        setattr(self.obj, self.name, self.old)


if __name__ == "__main__":
    sys.exit(main())

