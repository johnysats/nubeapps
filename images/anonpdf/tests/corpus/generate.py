"""Build the realistic PDF corpus (roadmap R1).

All data is FICTITIOUS (example.com addresses, test card numbers, invented
people). Most PDFs go through LibreOffice headless (HTML -> Writer -> PDF) so
they carry what an office pipeline produces: embedded subset fonts with
Identity-H encoding, ToUnicode CMaps and, optionally, tagged-PDF structure.
PyMuPDF is used where LibreOffice cannot help (AcroForm widgets, a raw
``/ActualText`` marked-content span, a font stripped of its ToUnicode map).

Each ``<name>.pdf`` gets a ``<name>.json`` manifest:

    {"document", "title", "description", "unextractable",
     "redact": [{"value", "type", "probe"?, "fragments"?, "note"?}],
     "keep":   [{"value", "category", "probe"?, "note"?}]}

``redact`` lists every planted sensitive value; ``keep`` lists values that
must survive (false-positive probes). ``probe`` tags the roadmap item a
failure should be mapped to (R2, R3, D2, D3, D4).

Usage: .venv/bin/python tests/corpus/generate.py
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
SOFFICE = shutil.which("soffice") or "/usr/bin/soffice"

CSS = """
body { font-family: 'Liberation Serif', serif; font-size: 11pt; }
h1 { font-size: 16pt; } h2 { font-size: 13pt; }
table { border-collapse: collapse; }
td, th { border: 1px solid #000; padding: 3px 6px; }
"""


def page(body: str) -> str:
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        f"<style>{CSS}</style></head><body>{body}</body></html>"
    )


def to_pdf(html: str, tagged: bool = False, assets: dict[str, bytes] | None = None) -> bytes:
    """Convert HTML to PDF through the Writer PDF export filter."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "doc.html").write_text(html, encoding="utf-8")
        for name, data in (assets or {}).items():
            (tmp_path / name).write_bytes(data)
        flt = "pdf:writer_pdf_Export"
        if tagged:
            flt += ':{"UseTaggedPDF":{"type":"boolean","value":"true"}}'
        subprocess.run(
            [
                SOFFICE, "--headless", "--norestore",
                f"-env:UserInstallation=file://{tmp_path}/profile",
                "--infilter=HTML (StarWriter)", "--convert-to", flt,
                "--outdir", str(tmp_path), str(tmp_path / "doc.html"),
            ],
            check=True, capture_output=True, timeout=180,
        )
        return (tmp_path / "doc.pdf").read_bytes()


def R(value, type_, probe=None, fragments=None, note=None):
    entry = {"value": value, "type": type_}
    if probe:
        entry["probe"] = probe
    if fragments:
        entry["fragments"] = fragments
    if note:
        entry["note"] = note
    return entry


def K(value, category, probe=None, note=None):
    entry = {"value": value, "category": category}
    if probe:
        entry["probe"] = probe
    if note:
        entry["note"] = note
    return entry


def meta(name, title, description, redact, keep, unextractable=False):
    return {
        "document": f"{name}.pdf", "title": title, "description": description,
        "unextractable": unextractable, "redact": redact, "keep": keep,
    }


def signature_png() -> bytes:
    """A vector-drawn 'signature' rendered to a small PNG."""
    doc = pymupdf.open()
    pg = doc.new_page(width=220, height=80)
    shape = pg.new_shape()
    shape.draw_bezier((10, 55), (40, 5), (70, 75), (100, 35))
    shape.draw_bezier((100, 35), (130, 5), (160, 70), (205, 30))
    shape.finish(color=(0, 0, 0.5), width=3, closePath=False)
    shape.commit()
    return pg.get_pixmap(dpi=96).tobytes("png")


# --------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------

def doc_cv_carta():
    name = "cv_carta"
    body = """
<h1>Juan Carlos Giménez Benítez</h1>
<p>Cédula de Identidad N° 4.512.873<br>
Nacido el 14 de mayo de 1987<br>
Dirección: Avda. Mariscal López 1234 c/ Perú, Barrio Recoleta, Asunción<br>
Teléfono móvil: +595 981 234 567 &middot; Línea baja: (021) 445 678<br>
Correo: juan.gimenez@example.com</p>
<p>Ref.: Postulación 2024-0153</p>
<p>Asunción, 8 de abril de 2024</p>
<p>Estimado Sr. Ricardo Alcaraz:</p>
<p>Me dirijo a usted para postularme al cargo de Analista de Sistemas en Tecnodemo S.A.
Soy Ingeniero en Informática por la Universidad Modelo de Asunción y cuento con
experiencia en Python, SQL y Docker. Mi pretensión salarial es de Gs. 8.500.000
mensuales.</p>
<h2>Experiencia</h2>
<ul>
<li>Desarrollador, Tecnodemo S.A. (marzo de 2015 a diciembre de 2019)</li>
<li>Líder técnico, Soluciones Digitales S.R.L. (enero de 2020 a la fecha)</li>
</ul>
<p>Quedo a su disposición para una entrevista. Atentamente,</p>
<p>Juan Carlos Giménez Benítez</p>
"""
    pdf = to_pdf(page(body), tagged=True)

    redact = [
        R("Juan Carlos Giménez Benítez", "name"),
        R("4.512.873", "ci"),
        R("14 de mayo de 1987", "birthdate"),
        R("Avda. Mariscal López 1234 c/ Perú", "address"),
        R("+595 981 234 567", "phone"),
        R("(021) 445 678", "phone"),
        R("juan.gimenez@example.com", "email"),
        R("Ricardo Alcaraz", "name"),
    ]
    keep = [
        K("Postulación 2024-0153", "reference"),
        K("Gs. 8.500.000", "amount"),
        K("marzo de 2015 a diciembre de 2019", "date"),
        K("enero de 2020 a la fecha", "date"),
        K("Tecnodemo S.A.", "organization"),
        K("Soluciones Digitales S.R.L.", "organization"),
        K("Universidad Modelo de Asunción", "organization"),
        K("Ingeniero en Informática", "profession"),
        K("Analista de Sistemas", "profession"),
        K("8 de abril de 2024", "date", note="letter date, not a birthdate"),
    ]
    return name, pdf, meta(
        name, "Word-style CV and cover letter (tagged PDF)",
        "LibreOffice tagged PDF: letter with personal header, body and signature.",
        redact, keep)


def doc_actualtext():
    name = "actualtext"
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    line1 = "Referencia profesional: Lic. Ana Beatriz Cabrera, CI 3.201.456"
    line2 = "Contacto: ana.cabrera@example.com"
    pg.insert_text((72, 100), "Referencias", fontsize=14)
    pg.insert_text((72, 140), line1, fontsize=10)
    pg.insert_text((72, 160), line2, fontsize=10)
    pg.insert_text((72, 200), "Documento sin otros datos personales.", fontsize=10)
    pg.clean_contents()
    xref = pg.get_contents()[0]
    stream = pg.read_contents().decode("latin-1")
    # Wrap each text object in /Span BDC with /ActualText, as Word tags some runs (R3).
    def tag(text):
        hexed = ("\ufeff" + text).encode("utf-16-be").hex().upper()
        return f"/Span <</ActualText <{hexed}>>> BDC\n"
    def wrap(m):
        seg = m.group(0)
        for text in (line1, line2):
            if f"({text})" in seg:
                return tag(text) + seg + "\nEMC\n"
        return seg

    wrapped = re.sub(r"q BT.*?ET Q", wrap, stream, flags=re.S)
    doc.update_stream(xref, wrapped.encode("latin-1"))
    out = doc.tobytes(garbage=3, deflate=True)
    redact = [
        R("Ana Beatriz Cabrera", "name", probe="R3", note="also inside /ActualText"),
        R("3.201.456", "ci", probe="R3", note="also inside /ActualText"),
        R("ana.cabrera@example.com", "email", probe="R3", note="also inside /ActualText"),
    ]
    keep = [K("Documento sin otros datos personales.", "boilerplate"), K("Referencias", "boilerplate")]
    return name, out, meta(
        name, "Text inside /ActualText marked content",
        "Visible text wrapped in /Span BDC with /ActualText (UTF-16BE) in the content stream.",
        redact, keep)


def doc_contrato():
    name = "contrato"
    body = """
<h1 style="text-align:center">CONTRATO DE PRESTACIÓN DE SERVICIOS</h1>
<p style="text-align:justify">En la ciudad de Asunción, a los 15 días del mes de marzo de 2024,
entre TECNODEMO S.A., con RUC 80045678-3, representada por su Gerente General, la
señora María Fernanda Ortigoza Duarte, con C.I. N° 3.876.214, domiciliada en
Calle Itapúa 567 esq. Brasil, en adelante EL CONTRATANTE; y por la otra parte el
señor Ricardo Alcaraz Villalba, paraguayo, mayor de edad, con C.I. N° 2.654.321,
RUC 2654321-7, domiciliado en Avda. España 2210 c/ Perú, teléfono 0981 765 432,
correo ricardo.alcaraz@example.com, en adelante EL PRESTADOR, convienen en
celebrar el presente contrato, sujeto a las siguientes cláusulas:</p>
<p style="text-align:justify"><b>Cláusula Primera: Objeto.</b> EL PRESTADOR se obliga a prestar
servicios de consultoría informática de acuerdo con la Ley N° 1183/85 (Código Civil
Paraguayo) y demás normas aplicables.</p>
<p style="text-align:justify"><b>Cláusula Segunda: Honorarios.</b> EL CONTRATANTE abonará la
suma de Gs. 12.000.000 mensuales, mediante transferencia a la cuenta corriente N°
0123456789 del Banco Ejemplo, a nombre de EL PRESTADOR. Para pagos del exterior se
utilizará el IBAN GB82 WEST 1234 5698 7654 32.</p>
<p style="text-align:justify"><b>Cláusula Tercera: Plazo.</b> El contrato tendrá una vigencia
de doce meses a partir del 1 de abril de 2024.</p>
<p style="text-align:justify"><b>Cláusula Cuarta: Jurisdicción.</b> Las partes se someten a los
tribunales de la ciudad de Asunción.</p>
<p>En prueba de conformidad se firman dos ejemplares de un mismo tenor.</p>
<table width="100%"><tr>
<td width="50%">p. TECNODEMO S.A.<br><br>María Fernanda Ortigoza Duarte<br>Gerente General</td>
<td width="50%">EL PRESTADOR<br><br>Ricardo Alcaraz Villalba<br>C.I. N° 2.654.321</td>
</tr></table>
<p>Testigo: Gustavo Adolfo Páez Cardozo, C.I. N° 1.987.654</p>
"""
    redact = [
        R("80045678-3", "ruc"),
        R("María Fernanda Ortigoza Duarte", "name"),
        R("3.876.214", "ci"),
        R("Calle Itapúa 567", "address"),
        R("Ricardo Alcaraz Villalba", "name"),
        R("2.654.321", "ci"),
        R("2654321-7", "ruc", note="individual RUC = CI + check digit"),
        R("Avda. España 2210", "address"),
        R("0981 765 432", "phone"),
        R("ricardo.alcaraz@example.com", "email"),
        R("0123456789", "account"),
        R("GB82 WEST 1234 5698 7654 32", "iban"),
        R("Gustavo Adolfo Páez Cardozo", "name"),
        R("1.987.654", "ci"),
    ]
    keep = [
        K("TECNODEMO S.A.", "organization"),
        K("15 días del mes de marzo de 2024", "date"),
        K("Ley N° 1183/85", "law"),
        K("Código Civil Paraguayo", "law"),
        K("Gs. 12.000.000", "amount"),
        K("doce meses", "boilerplate"),
        K("1 de abril de 2024", "date"),
        K("Banco Ejemplo", "organization"),
        K("Gerente General", "boilerplate"),
        K("consultoría informática", "boilerplate"),
        K("EL PRESTADOR", "boilerplate"),
    ]
    return name, to_pdf(page(body), tagged=True), meta(
        name, "Paraguayan service contract (Spanish, tagged PDF)",
        "Writer-style contract with parties, CI, RUC, bank data, signature table.", redact, keep)


def doc_factura():
    name = "factura"
    body = """
<h2>TECNODEMO S.A.</h2>
<p>RUC 80045678-3 &middot; Timbrado N° 12345678<br>
Tel. (021) 600 123 &middot; Avda. Aviadores del Chaco 1850, Asunción</p>
<p><b>FACTURA N° 001-001-0004567</b><br>Fecha: 20/03/2024 &middot; Condición: Contado</p>
<p>Cliente: María Fernanda Ortigoza Duarte<br>
RUC: 3876214-5<br>
Domicilio: Calle Itapúa 567 esq. Brasil<br>
Teléfono: 0991 222 333<br>
Correo: mf.ortigoza@example.com</p>
<table width="100%">
<tr><th>Descripción</th><th>Cant.</th><th>Precio unit.</th><th>IVA</th><th>Total</th></tr>
<tr><td>Servicio de mantenimiento mensual</td><td>3</td><td>1.500.000</td><td>10%</td><td>4.500.000</td></tr>
<tr><td>Licencia anual de software</td><td>1</td><td>450.000</td><td>10%</td><td>450.000</td></tr>
<tr><td colspan="4">Total a pagar</td><td>Gs. 4.950.000</td></tr>
<tr><td colspan="4">Liquidación IVA 10%</td><td>450.000</td></tr>
</table>
<p>Pago con tarjeta: 4111 1111 1111 1111<br>
Transferencia a la cuenta N° 0987654321, Banco Modelo<br>
Vendedor: Ricardo Alcaraz Villalba</p>
"""
    redact = [
        R("80045678-3", "ruc", note="issuer RUC"),
        R("Avda. Aviadores del Chaco 1850", "address", note="company address"),
        R("María Fernanda Ortigoza Duarte", "name"),
        R("3876214-5", "ruc", note="individual RUC derived from the CI"),
        R("Calle Itapúa 567 esq. Brasil", "address", probe="D4", note="address line after the 'Domicilio:' label"),
        R("0991 222 333", "phone"),
        R("mf.ortigoza@example.com", "email"),
        R("4111 1111 1111 1111", "card"),
        R("0987654321", "account"),
        R("Ricardo Alcaraz Villalba", "name"),
    ]
    keep = [
        K("Timbrado N° 12345678", "fiscal"),
        K("001-001-0004567", "fiscal"),
        K("20/03/2024", "date", note="invoice date, not a birthdate"),
        K("1.500.000", "amount"),
        K("450.000", "amount"),
        K("4.500.000", "amount"),
        K("Gs. 4.950.000", "amount"),
        K("Servicio de mantenimiento mensual", "boilerplate"),
        K("Licencia anual de software", "boilerplate"),
        K("Banco Modelo", "organization"),
        K("Condición: Contado", "boilerplate"),
    ]
    return name, to_pdf(page(body)), meta(
        name, "Invoice (factura) with RUC and amounts table",
        "Dotted amounts that look like cédulas, a card, an account and a client block.", redact, keep)


def doc_formulario():
    name = "formulario"
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    pg.insert_text((72, 72), "Formulario de Solicitud de Beca", fontsize=16)
    pg.insert_text((72, 96), "Programa Nacional de Educación - Convocatoria 2024", fontsize=10)
    fields = [
        ("Solicitante", "Lourdes Concepción Benítez Rojas"),
        ("C.I. N°", "2.345.678"),
        ("Fecha de nacimiento", "03/09/1991"),
        ("Teléfono", "0971 555 123"),
        ("Correo", "lourdes.benitez@example.com"),
        ("Domicilio", "Calle Yegros 890 c/ Cerro Corá"),
        ("Distrito", "Luque"),
        ("Beneficiario", "Mateo Benítez Rojas"),
        ("Ocupación", "Docente"),
        ("Fecha de solicitud", "05/04/2024"),
    ]
    y = 140
    for label, value in fields:
        pg.insert_text((72, y + 14), f"{label}:", fontsize=11)
        w = pymupdf.Widget()
        w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
        w.field_name = label.lower().replace(" ", "_").replace(".", "").replace("°", "")
        w.rect = pymupdf.Rect(230, y, 520, y + 20)
        w.field_value = value
        w.text_fontsize = 11
        pg.add_widget(w)
        y += 36
    pg.insert_text((72, y + 20), "Declaro que los datos son verdaderos.", fontsize=10)
    out = doc.tobytes(garbage=3, deflate=True)
    redact = [
        R("Lourdes Concepción Benítez Rojas", "name", probe="D4", note="AcroForm widget value"),
        R("2.345.678", "ci", note="AcroForm widget value"),
        R("03/09/1991", "birthdate", note="AcroForm widget value"),
        R("0971 555 123", "phone", note="AcroForm widget value"),
        R("lourdes.benitez@example.com", "email", note="AcroForm widget value"),
        R("Calle Yegros 890 c/ Cerro Corá", "address", note="AcroForm widget value"),
        R("Mateo Benítez Rojas", "name", note="AcroForm widget value"),
    ]
    keep = [
        K("Formulario de Solicitud de Beca", "boilerplate"),
        K("Programa Nacional de Educación", "boilerplate"),
        K("Solicitante", "label", probe="D4"),
        K("Beneficiario", "label", probe="D4"),
        K("Distrito", "label", probe="D4"),
        K("Ocupación", "label"),
        K("Declaro que los datos son verdaderos.", "boilerplate"),
    ]
    return name, out, meta(
        name, "Fillable AcroForm with filled text widgets",
        "PyMuPDF AcroForm; values live in widget /V and appearance streams, not in page text.",
        redact, keep)


def doc_us_document():
    name = "us_document"
    body = """
<h1>Offer of Employment</h1>
<p>Acme Widgets, Inc.<br>100 Market Street, Suite 400, Chicago, IL 60601</p>
<p>January 2, 2025</p>
<p>Dear Ms. Whitaker,</p>
<p>We are pleased to offer you the position of Senior Accountant. Your annual salary
will be $85,000, and your start date will be January 15, 2025. You will be eligible
for the company 401(k) plan as described in Section 4.2 of the handbook.</p>
<p>Candidate information on file:</p>
<table>
<tr><td>Name</td><td>Jennifer L. Whitaker</td></tr>
<tr><td>SSN</td><td>512-44-9087</td></tr>
<tr><td>Date of birth</td><td>July 4, 1985</td></tr>
<tr><td>Home address</td><td>2847 Maple Grove Lane, Springfield, IL 62704</td></tr>
<tr><td>Phone</td><td>(415) 555-0132</td></tr>
<tr><td>Email</td><td>jennifer.whitaker@example.com</td></tr>
<tr><td>Payroll card</td><td>5500 0000 0000 0004</td></tr>
<tr><td>Bank account</td><td>Account number 000123456789</td></tr>
<tr><td>Portal login IP</td><td>203.0.113.42</td></tr>
</table>
<p>Please sign and return this letter by January 10, 2025.</p>
<p>Sincerely,<br>Robert T. Hammond<br>Director of Human Resources</p>
"""
    redact = [
        R("Jennifer L. Whitaker", "name"),
        R("Whitaker", "name", note="surname alone in the salutation"),
        R("512-44-9087", "ssn"),
        R("July 4, 1985", "birthdate"),
        R("2847 Maple Grove Lane, Springfield, IL 62704", "address"),
        R("(415) 555-0132", "phone"),
        R("jennifer.whitaker@example.com", "email"),
        R("5500 0000 0000 0004", "card"),
        R("000123456789", "account"),
        R("203.0.113.42", "ip"),
        R("Robert T. Hammond", "name"),
    ]
    keep = [
        K("Acme Widgets, Inc.", "organization"),
        K("100 Market Street, Suite 400, Chicago, IL 60601", "address", note="company address"),
        K("January 2, 2025", "date"),
        K("$85,000", "amount"),
        K("January 15, 2025", "date", note="start date, not a birthdate"),
        K("January 10, 2025", "date"),
        K("401(k)", "boilerplate"),
        K("Section 4.2", "boilerplate"),
        K("Senior Accountant", "profession"),
        K("Director of Human Resources", "profession"),
    ]
    return name, to_pdf(page(body)), meta(
        name, "US-style English employment offer",
        "SSN, US phone/address, card, account, IP; English only.", redact, keep)


def doc_mixto():
    name = "mixto"
    body = """
<h1>Informe de Cliente / Client Report</h1>
<p style="text-align:justify">La señora Sofía Esperanza Domínguez Acosta, con cédula N° 5.123.456,
nacida el 22 de noviembre de 1979, reside en Calle Mcal. Estigarribia 1500 de la ciudad
de Encarnación. Su teléfono es 0983 456 789 y su correo electrónico es
sofia.dominguez@example.com. La cuenta del cliente fue abierta en el marco del convenio
vigente y los fondos se acreditan mensualmente. El proceso de alta fue revisado por el
área de cumplimiento y no presenta observaciones pendientes. Las condiciones del servicio
fueron aceptadas por escrito y se archivan junto con la documentación respaldatoria.</p>
<p style="text-align:justify">The account manager is Mr. Michael Jonathan Brewster, social security
number 321-54-9876, phone +1 (212) 555-0188, who lives at 14 Wall Street, New York.
Please also contact Carlos Eduardo Mendoza at carlos.mendoza@example.com for questions.</p>
<p style="text-align:justify">El gerente de sucursal, Don Alberto Nicanor Fretes Giménez, firmó el
acta correspondiente. La documentación se conserva por el plazo legal establecido y puede
ser consultada por el titular en cualquier momento mediante solicitud escrita.</p>
"""
    redact = [
        R("Sofía Esperanza Domínguez Acosta", "name"),
        R("5.123.456", "ci"),
        R("22 de noviembre de 1979", "birthdate"),
        R("Calle Mcal. Estigarribia 1500", "address"),
        R("0983 456 789", "phone"),
        R("sofia.dominguez@example.com", "email"),
        R("Michael Jonathan Brewster", "name", probe="D3", note="English minority language"),
        R("321-54-9876", "ssn", probe="D3", note="English minority language"),
        R("+1 (212) 555-0188", "phone", probe="D3", note="English minority language; also wraps after its own hyphen (D2)"),
        R("14 Wall Street", "address", probe="D3", note="English minority language"),
        R("Carlos Eduardo Mendoza", "name", probe="D3", note="Spanish name inside English text"),
        R("carlos.mendoza@example.com", "email", probe="D3"),
        R("Alberto Nicanor Fretes Giménez", "name"),
    ]
    keep = [
        K("Informe de Cliente / Client Report", "boilerplate"),
        K("área de cumplimiento", "boilerplate"),
        K("documentación respaldatoria", "boilerplate"),
        K("account manager", "boilerplate", probe="D3"),
        K("social security", "boilerplate", probe="D3"),
        K("Please also contact", "boilerplate", probe="D3"),
    ]
    return name, to_pdf(page(body)), meta(
        name, "Mixed Spanish/English client report",
        "Spanish majority with English paragraph (and the reverse name/language pairing).",
        redact, keep)


def doc_guiones():
    name = "guiones"
    body = """
<h2>Nómina de firmantes (extracto)</h2>
<table width="60%">
<tr><td width="35%">Firmante 1</td><td>Juan Carlos Gimé-<br>nez Benítez</td></tr>
<tr><td>Firmante 2</td><td>Ma-<br>ría Fernanda Ortigoza Duarte</td></tr>
<tr><td>Domicilio</td><td>Avda. Mariscal Ló-<br>pez 1234 c/ Perú</td></tr>
<tr><td>Celular</td><td>0981 234-<br>567</td></tr>
<tr><td>Firmante 3</td><td>Gus-<br>tavo Adolfo Páez Car-<br>dozo</td></tr>
<tr><td>Firmante 4</td><td>Orti&shy;goza Villalba Fernanda</td></tr>
</table>
<p style="width:5cm; text-align:justify">Declaro que Juan Carlos Gimé-<br>nez Benítez es el titular
del inmueble ubicado en la ciudad.</p>
<p>Nombre repetido sin guion: Juan Carlos Giménez Benítez.</p>
"""
    redact = [
        R("Juan Carlos Giménez Benítez", "name", probe="D2", fragments=["Gimé", "Benítez"],
          note="split 'Gimé-' / 'nez' at a line end (3 occurrences, one without a hyphen)"),
        R("María Fernanda Ortigoza Duarte", "name", probe="D2", fragments=["Ma-", "Ortigoza"],
          note="'Ma-' / 'ría' split"),
        R("Avda. Mariscal López 1234 c/ Perú", "address", probe="D2", fragments=["Ló-"]),
        R("0981 234-567", "phone", probe="D2", note="phone split after its own hyphen"),
        R("Gustavo Adolfo Páez Cardozo", "name", probe="D2", fragments=["Gus-", "Car-", "Páez"]),
        R("Ortigoza Villalba", "name", probe="D2", note="soft hyphen (U+00AD) inside the surname"),
    ]
    keep = [
        K("Nómina de firmantes (extracto)", "boilerplate"),
        K("Declaro que", "boilerplate"),
        K("titular", "boilerplate"),
        K("inmueble ubicado en la ciudad", "boilerplate"),
    ]
    return name, to_pdf(page(body)), meta(
        name, "Words hyphenated across line breaks",
        "Explicit end-of-line hyphens inside names, an address and a phone; one soft hyphen.",
        redact, keep)


def doc_tabla_imagen():
    name = "tabla_imagen"
    body = """
<h2>Planilla de personal - Departamento de Ventas</h2>
<table width="100%">
<tr><th>Nombre</th><th>C.I.</th><th>Teléfono</th><th>Sueldo</th></tr>
<tr><td>Rosa Elena Villalba Samudio</td><td>1.234.567</td><td>0981 111 222</td><td>Gs. 3.200.000</td></tr>
<tr><td>Rosa Elena Villalba Samudio</td><td>1.234.567</td><td>0981 111 222</td><td>Gs. 3.200.000</td></tr>
<tr><td>Pedro Pablo Samudio Báez</td><td>2.222.333</td><td>0981 111 222</td><td>Gs. 3.200.000</td></tr>
<tr><td>Elvira Mabel Gómez Ayala</td><td>3.444.555</td><td>0982 333 444</td><td>Gs. 4.100.000</td></tr>
<tr><td>Pedro Pablo Samudio Báez</td><td>2.222.333</td><td>0982 333 444</td><td>Gs. 4.100.000</td></tr>
</table>
<p>Total de empleados: 4. Contacto de RRHH: 0981 111 222.</p>
<p>Aprobado por la Gerencia:</p>
<p><img src="firma.png" width="220" height="80"></p>
<p>Elvira Mabel Gómez Ayala<br>Jefa de Recursos Humanos</p>
"""
    redact = [
        R("Rosa Elena Villalba Samudio", "name", note="repeated twice in the table"),
        R("1.234.567", "ci", note="repeated twice"),
        R("0981 111 222", "phone", note="repeated 4 times"),
        R("Pedro Pablo Samudio Báez", "name", note="repeated twice"),
        R("2.222.333", "ci", note="repeated twice"),
        R("Elvira Mabel Gómez Ayala", "name", note="table + signature block"),
        R("3.444.555", "ci"),
        R("0982 333 444", "phone", note="repeated twice"),
        R("handwritten signature", "image", note="embedded PNG; must be blanked"),
    ]
    keep = [
        K("Planilla de personal - Departamento de Ventas", "boilerplate"),
        K("Gs. 3.200.000", "amount"),
        K("Gs. 4.100.000", "amount"),
        K("Total de empleados: 4", "boilerplate"),
        K("Jefa de Recursos Humanos", "profession"),
        K("Aprobado por la Gerencia", "boilerplate"),
    ]
    return name, to_pdf(page(body), assets={"firma.png": signature_png()}), meta(
        name, "Table with repeated values and an embedded signature image",
        "Same names/CI/phones repeated across rows, salary amounts, a PNG signature.",
        redact, keep)


def doc_sin_tounicode():
    name = "sin_tounicode"
    body = """
<h1>Informe mensual de pagos</h1>
<p>Beneficiario: Gustavo Adolfo Páez Cardozo<br>
Cédula de identidad N° 1.987.654<br>
Teléfono: 0985 777 888<br>
Correo: gustavo.paez@example.com</p>
<p>El presente informe mensual resume los pagos realizados durante el período.</p>
"""
    pdf = to_pdf(page(body))
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    stripped = 0
    for xref in range(1, doc.xref_length()):
        if "/ToUnicode" in (doc.xref_object(xref, compressed=False) or ""):
            doc.xref_set_key(xref, "ToUnicode", "null")
            stripped += 1
    assert stripped, "no ToUnicode map found to strip"
    out = doc.tobytes(garbage=3, deflate=True)
    redact = [
        R("Gustavo Adolfo Páez Cardozo", "name", probe="R2"),
        R("1.987.654", "ci", probe="R2"),
        R("0985 777 888", "phone", probe="R2"),
        R("gustavo.paez@example.com", "email", probe="R2"),
    ]
    keep = [K("Informe mensual de pagos", "boilerplate", probe="R2")]
    return name, out, meta(
        name, "Subset fonts with ToUnicode removed",
        "Text is visible but not extractable as Unicode (simulates producers without ToUnicode).",
        redact, keep, unextractable=True)


BUILDERS = [
    doc_cv_carta, doc_actualtext, doc_contrato, doc_factura, doc_formulario, doc_us_document,
    doc_mixto, doc_guiones, doc_tabla_imagen, doc_sin_tounicode,
]


def main() -> None:
    for build in BUILDERS:
        name, pdf, manifest = build()
        (HERE / f"{name}.pdf").write_bytes(pdf)
        (HERE / f"{name}.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{name}.pdf  {len(pdf) / 1024:.1f} KB  "
              f"({len(manifest['redact'])} planted, {len(manifest['keep'])} keep)")


if __name__ == "__main__":
    main()
