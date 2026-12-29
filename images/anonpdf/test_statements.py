"""Tests for credit-card statement detection and the synthetic fixtures.

Run: .venv/bin/python test_statements.py  (must end in ALL PASS)
"""
import sys

import pymupdf

from redactor import analyze_pdf, redact_pdf
from pii import Match
from redactor import _page_text
from statement import (is_movement_row, is_statement, movement_spans, movements_csv, page_lines,
                       parse_statement, relax, _parse_movement, summary_csv)
from tests.statements.fixtures import FIXTURES, layout_c, layout_a


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def redact_with_broken_parser(*args):
    """A job (module level: it runs in a child process) whose statement parser fails quoting the document."""
    import jobs

    def boom(_pdf):
        raise ValueError("cannot parse row JUAN CARLOS BENITEZ ACOSTA")

    jobs.parse_statement = boom
    return jobs.redact_upload(*args)


def main() -> int:
    failures = 0

    def check(name: str, ok: bool) -> None:
        nonlocal failures
        print(f"{'PASS' if ok else 'FAIL'}: {name}")
        if not ok:
            failures += 1

    outs: dict[str, str] = {}
    for make in FIXTURES:
        fx = make()
        with pymupdf.open(stream=fx.pdf, filetype="pdf") as doc:
            texts = [p.get_text() for p in doc]
        check(f"{fx.name} is a statement", is_statement(texts))
        flat = " ".join(" ".join(texts).split())
        check(f"{fx.name} pii all present in text", all(v in flat for v in fx.pii))
        check(f"{fx.name} keep all present in text", all(v in flat for v in fx.keep))
        check(f"{fx.name} pii and keep are disjoint (card last 4 excepted)",
              not any(k in p or p in k for k in fx.keep if len(k) > 4 for p in fx.pii))
        check(f"{fx.name} movements/saldo sane", fx.movements >= 15 and fx.saldo_actual > 0)
        for p in fx.pii:
            digits = p.replace(" ", "")
            if digits.isdigit() and len(digits) == 16:
                check(f"{fx.name} card is Luhn-valid", luhn_ok(digits))
        for ev in ("GONZALEZ GIMENEZ ELECTRODOM.", "PANADERIA DOÑA MARIA LUISA",
                   "FERRETERIA RAMON GONZALEZ", "SU PAGO - GRACIAS"):
            check(f"{fx.name} has evidence merchant {ev}", ev in flat)

        findings = analyze_pdf(fx.pdf)
        redacted, _ = redact_pdf(fx.pdf, findings=findings)
        with pymupdf.open(stream=redacted, filetype="pdf") as rdoc:
            out = " ".join(" ".join(p.get_text().split()) for p in rdoc)
        outs[fx.name] = out
        for v in fx.pii:
            check(f"{fx.name}: removed {v!r}", v not in out)
        for v in fx.keep:
            check(f"{fx.name}: kept {v!r}", v in out)
    check("holder_name_in_movement_is_redacted", "Benítez" not in outs["layout_c"] and "BENITEZ" not in outs["layout_c"])
    check("card last 4 visible", "7897" in outs["layout_a"] and "4517 6512 3456" not in outs["layout_a"])

    utility = ("Estado de cuenta. Saldo anterior 1.000.000. Saldo actual 1.200.000. "
               "Vencimiento 15/10/26. Total a pagar 1.200.000. Cuenta 1234567890.")

    def small_pdf(cells: list[str]) -> bytes:
        """One text line per cell, each at its own y (cell-per-line layout)."""
        doc = pymupdf.open()
        page = doc.new_page()
        for i, c in enumerate(cells):
            page.insert_text((50, 60 + 16 * i), c, fontsize=10)
        data = doc.tobytes()
        doc.close()
        return data

    def page_of(cells: list[str]):
        with pymupdf.open(stream=small_pdf(cells), filetype="pdf") as d:
            return _page_text(d[0])

    def out_text(pdf: bytes) -> str:
        red, _ = redact_pdf(pdf, findings=analyze_pdf(pdf))
        with pymupdf.open(stream=red, filetype="pdf") as d:
            return " ".join(" ".join(p.get_text().split()) for p in d)

    probes = {
        "label_before_date": ["Fecha de cierre", "30/09/26", "Juan Carlos Benítez",
                              "Domicilio: Avda. Mcal. López 1234", "Deuda del periodo", "1.250.000"],
        "sr_prefix": ["Fecha de cierre", "30/09/26", "Sr. Juan Carlos Benítez",
                      "Avda. Mcal. López 1234", "Importe", "1.250.000"],
        "nombre_cell": ["Fecha de cierre", "30/09/26", "Nombre", "Juan Carlos Benítez", "Pagar", "1.250.000"],
        "cierre_only": ["Cierre", "30/09/26", "Juan Carlos Benítez", "Avda. Mcal. López 1234", "1.250.000"],
        "sr_lone_cell": ["30/09/26", "Sr.", "Juan Carlos Benítez", "1.250.000"],
        "single_line_cliente": ["30/09/26 Cliente: JUAN PEREZ 1.250.000"],
        "single_line_titular": ["30/09/26 Titular: JUAN PEREZ Limite 5.000.000"],
        "label_and_date_on_row": ["Fecha de cierre: 30/09/26 JUAN PEREZ 1.250.000"],
    }
    for name, cells in probes.items():
        pt = page_of(cells)
        check(f"header_probe_{name}: no movement span", movement_spans(pt.text, pt.boxes) == [])
        who = "Juan Carlos Benítez" if "Juan Carlos Benítez" in pt.text else "JUAN PEREZ"
        i = pt.text.index(who)
        hm = [Match("Nombre", who, i, i + len(who))]
        check(f"header_probe_{name}: relax keeps the name", relax(pt.text, hm, pt.boxes) == hm)
    # Layout C, invented values: (x, y, text) cells, several per visual row.
    def grid(cells: list[tuple]):
        doc = pymupdf.open()
        page = doc.new_page(width=616, height=862)
        for x, y, t in cells:
            page.insert_text((x, y), t, fontsize=8)
        pt = _page_text(page)
        doc.close()
        return pt

    def relaxed(cells: list[tuple], label: str, value: str) -> bool:
        """True when a finding on every occurrence of `value` is dropped by relax."""
        pt = grid(cells)
        i, ms = pt.text.find(value), []
        while i >= 0:
            ms.append(Match(label, value, i, i + len(value)))
            i = pt.text.find(value, i + 1)
        assert ms, value
        return relax(pt.text, ms, pt.boxes) == []

    CI = "Cédula de identidad"
    fx_row = [(34, 100, "LOC.: SPRINGFIELD"), (228, 100, "9,99 LIQ.MARCA U$:"),
              (371, 100, "9,99 COTIZ.: 7.312,45"), (530, 100, "1.473.052")]
    loan = [(174, 100, "12.345.678"), (278, 100, "3.456.789"), (369, 100, "(=) DEUDA TOTAL"), (519, 100, "23.456.781")]
    purchases = [(150, 100, "T.A.N. (Tasa Anual Nominal)"), (289, 100, "15,49"),
                 (369, 100, "(+) Compras y cargos del mes"), (531, 100, "2.345.671")]
    charges = [(34, 100, "Días Mora"), (100, 100, "Interés + Int. Morat. + Punit."),
               (260, 100, "IVA s/Cgos-Comis. + IVA s/Intereses = Gastos Financieros")]
    plan = [(34, 100, "todo el saldo, de acuerdo al siguiente cuadro:"), (240, 100, "G. 2.345.671"),
            (320, 100, "6 meses"), (360, 100, "G. 3.456.789")]
    for name, cells, label, value in (
        ("amount on a foreign-purchase row", fx_row, CI, "1.473.052"),
        ("city on a foreign-purchase row", fx_row, "Ubicación", "SPRINGFIELD"),
        ("credit line amount", loan, CI, "12.345.678"),
        ("available credit amount", loan, CI, "3.456.789"),
        ("total debt amount", loan, CI, "23.456.781"),
        ("purchases amount", purchases, CI, "2.345.671"),
        ("purchases label", purchases, "Ubicación", "(+) Compras"),
        ("late-days label", charges, "Nombre", "Días Mora"),
        ("late label", charges, "Nombre", "Mora"),
        ("punitive label", charges, "Nombre", "Punit"),
        ("charges label", charges, "Ubicación", "Cgos-Comis"),
        ("plan amount", plan, CI, "2.345.671"),
        ("second plan amount", plan, CI, "3.456.789"),
        ("minimum payment in prose", [(34, 100, "su pago mínimo en la fecha de"), (240, 100, "G. 2.345.671"),
                                      (300, 100, "que se muestra en este")], CI, "2.345.671"),
        ("currency marks", [(34, 100, "G. G. meses")], "Nombre", "G. G."),
        ("small dotted number", [(34, 100, "3 1 0 1.234")], CI, "1.234"),
        ("numbers-only row", [(34, 100, "3.456.789"), (120, 100, "1.234"), (200, 100, "0"), (260, 100, "3.458.023")], CI, "3.458.023"),
    ):
        check(f"layout C: {name} stays visible", relaxed(cells, label, value))
    for name, cells, label, value in (
        ("unlabelled CI alone on a row", [(34, 100, "4.567.812")], CI, "4.567.812"),
        ("CI next to a name", [(34, 100, "JUAN PEREZ 4.567.812"), (369, 100, "(=) DEUDA TOTAL"), (519, 100, "23.456.781")], CI, "4.567.812"),
        ("CI after an initial", [(34, 100, "JUAN G. 4.567.812")], CI, "4.567.812"),
        ("labelled small CI", [(34, 100, "C.I.: 98.765")], CI, "98.765"),
        ("CI under its header row", [(34, 90, "Documento"), (174, 90, "Limite"), (34, 100, "4.567.812"), (174, 100, "9.876.543")], CI, "4.567.812"),
        ("surname Mora", [(34, 100, "CARLOS MORA"), (100, 100, "")], "Nombre", "CARLOS MORA"),
        ("surname Mora alone", [(34, 100, "Mora 1234")], "Nombre", "Mora"),
        ("city outside a purchase row", [(34, 100, "LOC.: SPRINGFIELD")], "Ubicación", "SPRINGFIELD"),
        ("an avenue", [(34, 100, "Avda. Mcal. López 1234")], "Dirección", "Avda. Mcal. López"),
        ("a company's RUC", [(34, 100, "80099999-1")], "RUC", "80099999-1"),
        ("a mailbox at the bank", [(34, 100, "juan.perez@example.com")], "Email", "juan.perez@example.com"),
    ):
        check(f"layout C: {name} is still redacted", not relaxed(cells, label, value))

    # Layout C, invented values. Figures are larger than their labels and share
    # only the vertical center with them.
    bdoc = pymupdf.open()
    bpage = bdoc.new_page(width=616, height=862)

    def cell(x: float, center: float, t: str, size: float = 7) -> None:
        bpage.insert_text((x, center + size * 0.35), t, fontsize=size)

    for y, cells in (
        (196, [(235, "CIERRE"), (295, "VENCIMIENTO")]),
        (206, [(186, "Actual"), (369, "Deuda Anterior")]),
        (218, [(182, "Anterior"), (369, "(-) Pagos")]),
        (241, [(150, "T.A.N. (Tasa Anual Nominal)"), (369, "(+) Compras y cargos del mes")]),
        (253, [(369, "(=) DEUDA TOTAL DEL PERIODO")]),
        (272, [(171, "LÍNEA DE CRÉDITO"), (285, "DISPONIBLE")]),
        (285, [(369, "(=) DEUDA TOTAL")]),
    ):
        for x, t in cells:
            cell(x, y, t)
    for x, y, t in ((221, 206, "18/11/2026"), (294, 206, "05/12/2026"), (543, 206, "812.345"),
                    (221, 218, "18/10/2026"), (294, 218, "05/11/2026"), (537, 218, "-812.345"),
                    (531, 241, "2.345.671"), (531, 253, "2.345.671"),
                    (174, 285, "12.345.678"), (278, 285, "3.456.789"), (519, 285, "8.888.889")):
        cell(x, y, t, 11)
    for y, cells in (
        (322, [(34, "03/11/26"), (96, "04/11/26"), (196, "12345 SU PAGO, GRACIAS."), (536, "-812.345")]),
        (333, [(34, "18/11/26"), (96, "18/11/26"), (202, "4321 Seg.de canc.Deuda"), (456, "NO 10%"), (548, "12.345")]),
        (408, [(34, "05/11/26"), (96, "06/11/26"), (166, "1234567890 TIENDA DE PRUEBA"), (377, "03/12"), (456, "NO"), (542, "234.567")]),
        (570, [(34, "07/11/26"), (96, "09/11/26"), (190, "654321 TIENDA *Servicio Prueba")]),
        (581, [(34, "LOC.: SPRINGFIELD"), (228, "9,99 LIQ.MARCA U$:"), (371, "9,99 COTIZ.: 7.312,45"), (548, "73.051")]),
        (592, [(34, "07/11/26"), (96, "09/11/26"), (190, "654322 IVA LEY 1234-S.DIGITAL"), (456, "NO"), (554, "7.305")]),
        (603, [(34, "08/11/26"), (96, "09/11/26"), (190, "654323 SIN DETALLE")]),
        (614, [(34, "09/11/26"), (96, "10/11/26"), (166, "1234567891 OTRA TIENDA"), (542, "111.222")]),
        (636, [(190, "COMPRAS LOCALES")]),
        (690, [(33, "Compras no Financiab."), (118, "+"), (148, "Gastos Financieros"), (224, "+"),
               (257, "% Compras Financiab."), (340, "+"), (385, "Saldo en Mora"), (444, "="),
               (491, "P A G O"), (532, "M I N I M O")]),
        (701, [(53, "1.111.111"), (175, "9.999"), (282, "222.222"), (413, "0"), (503, "1.343.332")]),
        (720, [(33, "El pago mínimo: G. 7.654.321")]),
    ):
        for x, t in cells:
            cell(x, y, t)
    moves, summ = parse_statement(bdoc.tobytes())
    by_code = {m.codigo: m for m in moves}
    check("layout C csv: one movement per purchase, foreign ones included",
          [m.codigo for m in moves] == ["12345", "4321", "1234567890", "654321", "654322", "1234567891"])
    shop = by_code.get("1234567890")
    check("layout C csv: operation and process dates are separate fields",
          shop is not None and (shop.fecha, getattr(shop, "fecha_proceso", None)) == ("05/11/26", "06/11/26"))
    check("layout C csv: description holds only the merchant", shop is not None and shop.descripcion == "TIENDA DE PRUEBA")
    check("layout C csv: installment and amount", shop is not None and (shop.cuota, shop.monto_gs) == ("03/12", 234567))
    check("layout C csv: rate column is not part of the description",
          "4321" in by_code and by_code["4321"].descripcion == "Seg.de canc.Deuda")
    fx = by_code.get("654321")
    check("layout C csv: foreign purchase takes its amounts from the detail row",
          fx is not None and (fx.descripcion, fx.moneda, fx.monto_moneda_original, fx.monto_gs)
          == ("TIENDA *Servicio Prueba", "USD", "9.99", 73051))
    check("layout C csv: the payment is negative", "12345" in by_code and by_code["12345"].monto_gs == -812345
          and by_code["12345"].tipo == "pago")
    check("layout C csv: a row without amount is not glued to the previous movement",
          "654322" in by_code and by_code["654322"].descripcion == "IVA LEY 1234-S.DIGITAL")
    check("layout C csv: a section title is not glued to the movement above it",
          "1234567891" in by_code and by_code["1234567891"].descripcion == "OTRA TIENDA")
    check("layout C csv: the summary is read", dict(summ) == {
        "saldo anterior": "812.345", "saldo actual": "2.345.671", "deuda total": "8.888.889",
        "pago mínimo": "1.343.332",
        "límite de crédito": "12.345.678", "disponible": "3.456.789",
        "fecha de cierre": "18/11/2026", "vencimiento": "05/12/2026"})

    pt = page_of(probes["label_before_date"])
    j = pt.text.index("Avda")
    um = [Match("Ubicación", "Avda. Mcal. López 1234", j, j + 22)]
    check("header_probe_address_kept_by_relax", relax(pt.text, um, pt.boxes) == um)

    def placed_page(items: list[tuple[float, float, str, float]]):
        doc = pymupdf.open()
        page = doc.new_page(width=800)
        for x, y, t, fs in items:
            page.insert_text((x, y), t, fontsize=fs)
        with pymupdf.open(stream=doc.tobytes(), filetype="pdf") as d:
            return _page_text(d[0])

    N = "Juan Carlos Benítez"
    placed = {
        "label_in_middle_drawn_first": [(110, 100, "Titular:", 10), (30, 100, "30/09/26", 10), (170, 100, N, 10),
                                        (400, 100, "1.250.000", 10)],
        "label_in_middle_drawn_last": [(30, 100, "30/09/26", 10), (170, 100, N, 10), (400, 100, "1.250.000", 10),
                                       (110, 100, "Titular:", 10)],
        "label_right_drawn_first": [(600, 100, "Cliente", 10), (30, 100, "30/09/26", 10), (150, 100, N, 10),
                                    (400, 100, "1.250.000", 10)],
        "big_date_pulls_small_lines": [(30, 100, "30/09/26", 20), (120, 96, N, 10), (120, 108, "1.250.000", 10)],
        "labels_row_above": [(30, 90, "Fecha de cierre", 10), (300, 90, "Titular", 10), (600, 90, "Deuda", 10),
                             (30, 100, "30/09/26", 10), (300, 100, N, 10), (600, 100, "1.250.000", 10)],
    }
    for name, items in placed.items():
        pt = placed_page(items)
        i = pt.text.index(N)
        hm = [Match("Nombre", N, i, i + len(N))]
        check(f"placed_{name}: no span covers the name",
              not any(a < i + len(N) and i < b for a, b in movement_spans(pt.text, pt.boxes)))
        check(f"placed_{name}: relax keeps the name", relax(pt.text, hm, pt.boxes) == hm)
    def font_page(items: list[tuple[float, str]], fs: float, font: str):
        doc = pymupdf.open()
        page = doc.new_page(width=800)
        for x, t in items:
            page.insert_text((x, 100), t, fontsize=fs, fontname=font)
        with pymupdf.open(stream=doc.tobytes(), filetype="pdf") as d:
            return _page_text(d[0])

    def glyphs(x: float, word: str, step: float) -> list[tuple[float, str]]:
        return [(x + k * step, ch) for k, ch in enumerate(word)]

    tight = {
        "helv_5pt": ([(30, "30/09/26"), (100, "Titular " + N), (400, "1.250.000")], 5, "helv"),
        "tiro_6pt": ([(30, "30/09/26"), (100, "Titular " + N), (400, "1.250.000")], 6, "tiro"),
        "helv_5pt_no_space_char": ([(30, "30/09/26"), (100, "Titular"), (115.1, N), (400, "1.250.000")], 5, "helv"),
        "letter_spaced_with_spaces": ([(30, "30/09/26"), (100, "T i t u l a r"), (170, N), (400, "1.250.000")],
                                      10, "helv"),
        "letter_spaced_glyphs": ([(30, "30/09/26"), *glyphs(100, "Titular", 9), (170, N), (400, "1.250.000")],
                                 10, "helv"),
    }
    for name, (items, fs, font) in tight.items():
        pt = font_page(items, fs, font)
        i = pt.text.index(N)
        hm = [Match("Nombre", N, i, i + len(N))]
        check(f"tight_{name}: no span covers the name",
              not any(a < i + len(N) and i < b for a, b in movement_spans(pt.text, pt.boxes)))
        check(f"tight_{name}: relax keeps the name", relax(pt.text, hm, pt.boxes) == hm)
    check("letter_spaced_header_row_is_not_a_movement",
          not is_movement_row("30/09/26 T i t u l a r JUAN PEREZ 1.250.000")
          and not is_movement_row("30/09/26 TitularJUAN PEREZ 1.250.000"))
    pt = font_page([(30, "03/09/26"), (70, "482913"), (110, "SUPERMERCADO NORTE"), (400, "485.300")], 5, "helv")
    check("small_type_real_movement_is_a_movement", len(movement_spans(pt.text, pt.boxes)) == 1)
    pt = placed_page([(30, 100, "30/09/26", 10), (30, 140, "Domicilio", 10), (170, 100, "ZZ", 10),
                      (400, 100, "1.250.000", 10)])
    j = pt.text.index("Domicilio")
    check("movement_span_skips_other_rows_drawn_in_between",
          not any(a <= j < b for a, b in movement_spans(pt.text, pt.boxes)))
    pt = placed_page([(30, 90, "FECHA", 10), (100, 90, "DESCRIPCION", 10), (500, 90, "IMPORTE", 10),
                      (30, 100, "03/09/26", 10), (100, 100, "SUPERMERCADO NORTE", 10), (500, 100, "485.300", 10)])
    check("first_row_under_column_header_is_a_movement", len(movement_spans(pt.text, pt.boxes)) == 1)

    hdr = small_pdf(["TARJETA DE CREDITO", "**** **** **** 7890", "Vencimiento", "15/10/26",
                     "Fecha de cierre", "30/09/26", "Juan Carlos Benítez",
                     "Avda. Mcal. López 1234", "Saldo anterior", "1.250.000"])
    o = out_text(hdr)
    check("cell_per_line_header_address_redacted", "Mcal. López" not in o)
    check("cell_per_line_header_amount_kept", "1.250.000" in o)
    hdr1 = small_pdf(["TARJETA DE CREDITO Saldo anterior 1.000 Vencimiento 15/10/26 **** **** **** 7890",
                      "30/09/26 Titular: JUAN PEREZ Limite 5.000.000"])
    check("single_line_header_name_redacted", "PEREZ" not in out_text(hdr1))
    check("movement_row_definition", is_movement_row("03/09/26 482913 SUPERMERCADO NORTE 485.300")
          and not is_movement_row("30/09/26 Cliente: JUAN PEREZ 1.250.000")
          and not is_movement_row("Fecha de cierre: 30/09/26 1.250.000"))
    check("12_digit_luhn_number_is_not_card_marker",
          not is_statement([utility + " 1000 0000 0008"]))

    check("account_statement_without_card_marker_is_not_statement", not is_statement([utility]))
    check("masked_card_counts_as_card_marker", is_statement([utility + " **** **** **** 7890"]))
    check("luhn_card_counts_as_card_marker", is_statement([utility + " 4517 6512 3456 7897"]))
    check("contract_with_some_markers_is_not_statement",
          not is_statement(["Contrato de alquiler. Vencimiento del plazo: 31/12/26. Pago con tarjeta."]))
    with pymupdf.open(stream=layout_a().pdf, filetype="pdf") as doc:
        lines = page_lines(doc[0])
    check("page_lines joins columns", any("GONZALEZ GIMENEZ" in l and "541.667" in l for l in lines))

    parsed = {}
    for make in FIXTURES:
        fx = make()
        redacted, _ = redact_pdf(fx.pdf)
        movs, summary = parse_statement(redacted)
        parsed[fx.name] = (movs, summary)
        check(f"{fx.name}: all movements parsed", len(movs) == fx.movements)
        check(f"{fx.name}: totals close", fx.saldo_anterior + sum(m.monto_gs or 0 for m in movs) == fx.saldo_actual)
        csv_text = movements_csv(movs).decode("utf-8-sig") + summary_csv(summary).decode("utf-8-sig")
        for v in fx.pii:
            check(f"{fx.name}: CSV does not leak {v!r}", v not in csv_text)
    c_movs, a_movs, d_movs = (parsed[n][0] for n in ("layout_c", "layout_a", "layout_d"))
    check("credit with trailing minus is negative", any(m.monto_gs == -2500000 for m in c_movs))
    check("credit with CR is negative", any(m.monto_gs == -2500000 for m in d_movs))
    check("USD decimal normalized", any(m.moneda == "USD" and m.monto_moneda_original == "15.49" for m in a_movs))
    check("installment captured", any(m.cuota == "03/12" for m in d_movs))
    check("line_with_redacted_gap_still_parses", any("TRANSFERENCIA" in m.descripcion for m in c_movs))
    check("continuation line appended", any(m.descripcion == "SUPERMERCADO NORTE MCAL LOPEZ" for m in c_movs))
    check("operation code kept", any(m.codigo == "Op. 12345678" for m in parsed["layout_b"][0]))
    check("tipo by keywords", {m.descripcion: m.tipo for m in a_movs}["IVA S/INTERESES 10%"] == "iva"
          and {m.descripcion: m.tipo for m in a_movs}["SU PAGO - GRACIAS"] == "pago")
    check("summary fields", dict(parsed["layout_a"][1]).get("pago mínimo") == "412.000"
          and dict(parsed["layout_a"][1]).get("TNA") == "28,50%")
    check("foreign credit n- is negative", _parse_movement("10/03/26 REFUND 15,49-").monto_moneda_original == "-15.49")
    check("foreign credit CR is negative",
          _parse_movement("10/03/26 Op. 123456 LIBROS USD 15,49 15,49 CR").monto_moneda_original == "-15.49")
    for row, orig, gsv, desc in (("03/09/26 LIBROS USD 1.234,56", "1234.56", None, "LIBROS"),
                                 ("03/09/26 LIBROS US$ 15,49", "15.49", None, "LIBROS"),
                                 ("03/09/26 LIBROS U$S 1.234,56 9.000.000", "1234.56", 9000000, "LIBROS")):
        mv = _parse_movement(row)
        check(f"foreign-marked amount is not Gs: {row!r}", (mv.moneda, mv.monto_moneda_original, mv.monto_gs, mv.descripcion)
              == ("USD", orig, gsv, desc))
    check("Gs credit carries sign to the middle USD amount",
          _parse_movement("10/03/26 LIBROS USD 15,49 2.500.000-").monto_moneda_original == "-15.49"
          and _parse_movement("10/03/26 LIBROS USD 15,49 2.500.000 CR").monto_moneda_original == "-15.49")
    check("foreign charge stays positive", _parse_movement("10/03/26 SHOP 15,49").monto_moneda_original == "15.49")
    check("descargo is not comision", _parse_movement("10/03/26 DESCARGO SA 1.000").tipo == "consumo"
          and _parse_movement("10/03/26 CARGO MENSUAL 1.000").tipo == "comision")
    foot = pymupdf.open()
    fp = foot.new_page()
    for i, t in enumerate(["03/09/26 482913 FARMACIA 1.000", "Página 1 de 2", "04/09/26 482914 KIOSCO 2.000", "Pág. 2/3"]):
        fp.insert_text((30, 40 + 12 * i), t, fontname="cour", fontsize=8.5)
    fm, _ = parse_statement(foot.tobytes())
    check("page footer not glued to description", [m.descripcion for m in fm] == ["FARMACIA", "KIOSCO"])
    check("CSV header", movements_csv([]).decode("utf-8-sig").splitlines()[0]
          == "fecha,codigo,descripcion,cuota,moneda,monto_moneda_original,monto_gs,tipo,fecha_proceso")

    def rows_pdf(rows: list[str], pages: int = 1) -> bytes:
        doc = pymupdf.open()
        for _ in range(pages):
            pg = doc.new_page(width=700, height=900)
            for i, t in enumerate(rows):
                pg.insert_text((30, 40 + 12 * i), t, fontname="cour", fontsize=8.5)
        data = doc.tobytes()
        doc.close()
        return data

    # --- statement words inside real movements (Task 4b item 1) ----------
    word_rows = {
        "03/09/26 482913 COMISION RENOVACION TARJETA 50.000": "COMISION RENOVACION TARJETA",
        "04/09/26 482914 SEGURO TARJETA 15.000": "SEGURO TARJETA",
        "05/09/26 482915 INTERESES SALDO FINANCIADO 120.000": "INTERESES SALDO FINANCIADO",
        "06/09/26 482916 TRANSFERENCIA A CUENTA 300.000": "TRANSFERENCIA A CUENTA",
        "07/09/26 482917 PAGO TOTAL 1.000.000-": "PAGO TOTAL",
        "08/09/26 482918 ESTACION TOTAL 250.000": "ESTACION TOTAL",
    }
    for row in word_rows:
        check(f"statement-word row is a movement: {row}", is_movement_row(row))
    wm, _ = parse_statement(rows_pdf(list(word_rows)))
    check("statement-word rows parse into the CSV", [m.descripcion for m in wm] == list(word_rows.values()))
    with pymupdf.open(stream=rows_pdf(list(word_rows)), filetype="pdf") as d:
        wpt = _page_text(d[0])
    check("statement-word rows are relaxed (one span each, consecutive rows)",
          len(movement_spans(wpt.text, wpt.boxes)) == len(word_rows))
    check("identity label row is still not a movement", not is_movement_row("30/09/26 Titular: JUAN PEREZ 1.250.000"))
    check("summary phrase row is not a movement", not is_movement_row("28/09/26 Saldo actual 3.125.387")
          and not is_movement_row("28/09/26 S a l d o a c t u a l 3.125.387")
          and not is_movement_row("28/09/26 Pago   minimo 412.000")
          and not is_movement_row("28/09/26 Total a pagar 3.125.387"))

    # --- amount shapes (item 2) -------------------------------------------
    for row, gs_, desc in (("10/09/26 KIOSCO Gs. 500", 500, "KIOSCO"), ("10/09/26 KIOSCO Gs 485300", 485300, "KIOSCO"),
                           ("10/09/26 KIOSCO ₲500", 500, "KIOSCO"), ("10/09/26 KIOSCO gs. 485300-", -485300, "KIOSCO"),
                           ("03/09/26 482913 SUPERMERCADO 485.300,00", 485300, "SUPERMERCADO"),
                           ("03/09/26 482913 AUTOS Gs. 123456789", 123456789, "AUTOS")):
        check(f"amount shape {row!r} is a movement", is_movement_row(row))
        mv = _parse_movement(row)
        check(f"amount shape {row!r} -> monto_gs {gs_}", mv.monto_gs == gs_ and mv.moneda == ""
              and mv.descripcion == desc)
    for row in ("15/10/26 Avda. Mcal. López 1234", "30/09/26 JUAN PEREZ 1234", "30/09/26 482913",
                "03/09/26 482913 KIOSCO 500", "03/09/26 SUPERMERCADO 485300"):
        check(f"bare undotted number without currency is not an amount: {row!r}", not is_movement_row(row))
    pt = page_of(["15/10/26 Avda. Mcal. López 1234"])
    j = pt.text.index("Avda")
    um = [Match("Ubicación", "Avda. Mcal. López 1234", j, j + 22)]
    check("bare-number address row: relax keeps the Ubicación", relax(pt.text, um, pt.boxes) == um)
    check("ten digits after Gs. is not an amount", not is_movement_row("03/09/26 COMPRA Gs. 1234567890"))

    # --- review fix round: holder labels and summary phrases ---------------
    for row in ("30/09/26 Tarjetahabiente: JUAN PEREZ 1.250.000", "30/09/26 TarjetahabienteJUAN PEREZ 1.250.000",
                "30/09/26 T a r j e t a h a b i e n t e JUAN PEREZ 1.250.000",
                "30/09/26 Cardholder JUAN PEREZ 1.250.000",
                "30/09/26 Tarjeta: JUAN PEREZ 1.250.000", "30/09/26 Tarjeta : JUAN PEREZ 1.250.000",
                "30/09/26 T a r j e t a : JUAN PEREZ 1.250.000", "30/09/26 Cuenta: JUAN PEREZ 1.250.000",
                "30/09/26 Tarjeta Nº 1234 JUAN PEREZ 1.250.000", "30/09/26 Tarjeta N° 1234 JUAN PEREZ 1.250.000",
                "30/09/26 Tarjeta Nro 1234 JUAN PEREZ 1.250.000", "30/09/26 Cuenta No. 1234 JUAN PEREZ 1.250.000",
                "30/09/26 Deuda total JUAN PEREZ 1.250.000"):
        check(f"labelled holder row is not a movement: {row!r}", not is_movement_row(row))
    for phrase in ("deuda total", "Saldo Total", "TOTAL DEUDA", "monto a pagar", "Importe a pagar",
                   "saldo vencido", "Pago total sugerido"):
        check(f"summary phrase {phrase!r} row is not a movement", not is_movement_row(f"28/09/26 {phrase} 3.125.387"))
    check("statement word followed by other words is still a movement",
          is_movement_row("03/09/26 TARJETA NORTE SA 15.000") and is_movement_row("03/09/26 SEGURO TARJETA 15.000"))
    lab = {
        "colon": [(30, 100, "30/09/26", 10), (110, 100, "Tarjeta:", 10), (170, 100, N, 10), (500, 100, "1.250.000", 10)],
        "colon_6pt": [(30, 100, "30/09/26", 10), (110, 100, "Tarjeta:", 6), (170, 100, N, 10), (500, 100, "1.250.000", 10)],
        "letter_spaced_colon": [(30, 100, "30/09/26", 10), (110, 100, "T a r j e t a :", 10), (200, 100, N, 10),
                                (500, 100, "1.250.000", 10)],
        "deuda_total": [(30, 100, "30/09/26", 10), (110, 100, "Deuda total", 10), (200, 100, N, 10),
                        (500, 100, "1.250.000", 10)],
        "cuenta_colon": [(30, 100, "30/09/26", 10), (110, 100, "Cuenta:", 10), (170, 100, N, 10), (500, 100, "1.250.000", 10)],
        "tarjeta_numero": [(30, 100, "30/09/26", 10), (110, 100, "Tarjeta Nº 1234", 10), (200, 100, N, 10),
                           (500, 100, "1.250.000", 10)],
    }
    for name, items in lab.items():
        pt = placed_page(items)
        i = pt.text.index(N)
        hm = [Match("Nombre", N, i, i + len(N))]
        check(f"labelled_{name}: relax keeps the name", relax(pt.text, hm, pt.boxes) == hm)
    check("installment is not the amount", not is_movement_row("03/09/26 482913 HELADERA 03/12")
          and _parse_movement("03/09/26 HELADERA 03/12 1.250.000").cuota == "03/12")
    check("ten bare digits is not an amount", not is_movement_row("03/09/26 COMPRA 1234567890"))

    # --- movement_spans cost (item 3) -------------------------------------
    import time
    big = pymupdf.open()
    for _ in range(3):
        pg = big.new_page(width=600, height=900)
        for i in range(60):
            y = 40 + 14 * i
            for x, t in ((30, f"{i % 28 + 1:02d}/09/26"), (90, f"{482900 + i}"),
                         (150, f"SUPERMERCADO NORTE SUC {i}"), (480, f"{(i + 1) * 1000:,}".replace(",", "."))):
                pg.insert_text((x, y), t, fontsize=9)
    with pymupdf.open(stream=big.tobytes(), filetype="pdf") as d:
        bpts = [_page_text(p) for p in d]
    t0 = time.perf_counter()
    nspans = sum(len(movement_spans(p.text, p.boxes)) for p in bpts)
    elapsed = time.perf_counter() - t0
    check(f"180 movements over 3 pages analyzed fast ({elapsed:.3f} s)", nspans == 180 and elapsed < 0.5)

    # --- continuation rows (item 4) ----------------------------------------
    disclaimer = "Los intereses se calculan sobre el saldo financiado."
    cm, _ = parse_statement(rows_pdf(["03/09/26 482913 FARMACIA 1.000", disclaimer]))
    check("disclaimer after last movement is not glued", [(m.descripcion, m.tipo) for m in cm] == [("FARMACIA", "consumo")])
    cm, _ = parse_statement(rows_pdf(["03/09/26 482913 FARMACIA 1.000", "Consulte las condiciones en la web."]))
    check("row ending with a period is not glued", [m.descripcion for m in cm] == ["FARMACIA"])
    cm, _ = parse_statement(rows_pdf(["03/09/26 482913 FARMACIA 1.000", "SUC CENTRO",
                                      "VER CONDICIONES GENERALES EN WWW EJEMPLO COM PY ANTES DE OPERAR SIEMPRE"]))
    check("long row is not glued", [m.descripcion for m in cm] == ["FARMACIA SUC CENTRO"])
    cm, _ = parse_statement(rows_pdf(["03/09/26 482913 FARMACIA 1.000", "SUC CENTRO", "ASUNCION"]))
    check("at most one continuation row per movement", [m.descripcion for m in cm] == ["FARMACIA SUC CENTRO"])

    # --- CSV formula injection (item 5) ------------------------------------
    from statement import Movement
    evil = Movement("03/09/26", "=1+1", "@SUM(A1)", "", "USD", "-15.49", -1000, "consumo")
    rows_ = movements_csv([evil, Movement("04/09/26", "+5", "-X", "", "", "", 5, "otro"),
                           Movement("04/09/26", "-12", "-1+A1", "", "", "", 5, "otro"),
                           Movement("05/09/26", "", "\tTAB", "", "", "", 1, "otro"),
                           Movement("06/09/26", "", "\rCR", "", "", "", 1, "otro")]).decode("utf-8-sig")
    import csv as _csv
    parsed_rows = list(_csv.reader(rows_.splitlines(keepends=True)))[1:]
    check("CSV injection: text cells get a leading quote",
          [(r[1], r[2]) for r in parsed_rows] == [("'=1+1", "'@SUM(A1)"), ("'+5", "'-X"), ("-12", "'-1+A1"), ("", "'\tTAB"), ("", "'\rCR")])
    check("CSV injection: numeric cells untouched", parsed_rows[0][5:7] == ["-15.49", "-1000"])
    srows = list(_csv.reader(summary_csv([("=cmd", "-1.000"), ("saldo actual", "3.125.387")])
                             .decode("utf-8-sig").splitlines()))[1:]
    check("CSV injection: summary cells get a leading quote",
          srows == [["'=cmd", "-1.000"], ["saldo actual", "3.125.387"]])

    # --- final review fixes ------------------------------------------------
    def cells_pdf(rows: list[list[tuple[float, str]]]) -> bytes:
        """One insert_text per cell, one visual row per entry (header-table layout)."""
        doc = pymupdf.open()
        page = doc.new_page(width=842, height=595)
        for k, row in enumerate(rows):
            for x, t in row:
                page.insert_text((x, 40 + 14 * k), t, fontname="helv", fontsize=9)
        data = doc.tobytes()
        doc.close()
        return data

    header_table = cells_pdf([
        [(40, "BANCO EJEMPLO - EXTRACTO DE TARJETA DE CREDITO")],
        [(40, "Titular"), (220, "C.I. Nro."), (320, "Cuenta"), (420, "Fecha de cierre"), (540, "Vencimiento"),
         (660, "Limite de credito")],
        [(40, "MARIA ELENA ROJAS VILLALBA"), (220, "3.456.789"), (320, "XXXX XXXX XXXX 1234"), (420, "30/09/26"),
         (540, "15/10/26"), (660, "10.000.000")],
        [(40, "Saldo anterior: 1.000.000   Pago minimo: 200.000   Saldo actual: 1.054.900   Disponible: 8.945.100")],
        [(40, "FECHA"), (100, "DESCRIPCION"), (500, "IMPORTE Gs.")],
        [(40, "04/09/26"), (100, "KIOSCO EXPRESS 245"), (500, "54.900")],
    ])
    with pymupdf.open(stream=header_table, filetype="pdf") as d:
        check("header table: detected as a statement", is_statement([p.get_text() for p in d]))
    ht_out = out_text(header_table)
    check("header table: CI under a C.I. label is redacted", "3.456.789" not in ht_out)
    # Outside movements the generic CI rule applies unchanged (bare dotted summary values
    # without a currency mark may be redacted, as in generic mode); movements keep amounts.
    check("header table: movement amount and merchant kept", all(v in ht_out for v in ("54.900", "KIOSCO EXPRESS")))
    for row in ("30/09/26 JUAN PEREZ C.I. 4.567.890", "30/09/26 R.U.C. 4567890-1 JUAN PEREZ 15.000",
                "30/09/26 JUAN PEREZ Cédula 15.000", "30/09/26 JUAN PEREZ C. I. 15.000",
                "30/09/26 Tarjeta N.º 1234 JUAN PEREZ 15.000", "30/09/26 Tarjeta N.° 1234 JUAN PEREZ 15.000"):
        check(f"dotted/spelled label row is not a movement: {row!r}", not is_movement_row(row))
    for row in ("03/09/26 COMPRA Gs.1.250.000", "03/09/26 COMPRA ₲1.250.000"):
        check(f"glued currency dotted amount is a movement: {row!r}", is_movement_row(row))
        check(f"glued currency dotted amount parses: {row!r}",
              is_movement_row(row) and _parse_movement(row).monto_gs == 1250000)
    debit = ("Extracto de cuenta. Tarjeta de débito asociada. Saldo anterior 1.000.000. "
             "Vencimiento 15/10/26. Disponible 1.200.000.")
    check("account statement mentioning tarjeta de débito is not a statement", not is_statement([debit]))
    check("tarjeta de credito phrase is a card marker",
          is_statement([debit.replace("débito", "crédito")]))

    # --- web flow: banner and CSV downloads --------------------------------
    from fastapi.testclient import TestClient
    from main import app
    from test_anonpdf import build_pdf

    def flow(pdf: bytes):
        r = client.post("/upload", files={"file": ("Extracto Juan Pérez.pdf", pdf, "application/pdf")}, follow_redirects=False)
        token = r.headers["location"].rsplit("/", 1)[-1]
        return token, client.get(f"/preview/{token}")

    with TestClient(app) as client:
        fx = layout_a()
        token, prev = flow(fx.pdf)
        check("statement preview shows banner", "extracto de tarjeta" in prev.text)
        client.post(f"/redact/{token}", json={"disabled_ids": [], "manual": []})
        res = client.get(f"/result/{token}")
        check("result offers movements CSV", "/movimientos.csv" in res.text and "/resumen.csv" in res.text)
        mv = client.get(f"/download/{token}/movimientos.csv")
        body = mv.content.decode("utf-8-sig")
        check("movements CSV 200 text/csv", mv.status_code == 200 and mv.headers["content-type"].startswith("text/csv"))
        check("movements CSV header", body.startswith("fecha,codigo,descripcion,"))
        check("movements CSV has no pii", not any(v in body for v in fx.pii))
        sm = client.get(f"/download/{token}/resumen.csv")
        check("summary CSV 200", sm.status_code == 200 and not any(v in sm.content.decode("utf-8-sig") for v in fx.pii))
        for name, resp in (("anonimo.pdf", client.get(f"/download/{token}")), ("movimientos.csv", mv), ("resumen.csv", sm)):
            check(f"ux5-1: {name} download has a neutral name",
                  resp.headers["content-disposition"] == f'attachment; filename="documento_{name}"')
        check("CSV unknown token is 404", client.get("/download/nope/movimientos.csv").status_code == 404)
        token, prev = flow(build_pdf())
        check("generic preview has no banner", "extracto de tarjeta" not in prev.text)
        client.post(f"/redact/{token}", json={"disabled_ids": [], "manual": []})
        check("generic result has no CSV links", ".csv" not in client.get(f"/result/{token}").text)
        check("generic CSV is 404", client.get(f"/download/{token}/movimientos.csv").status_code == 404
              and client.get(f"/download/{token}/resumen.csv").status_code == 404)
        # A marker wrapped with a hyphen ("Pago mi-" / "nimo") is joined by the detection text:
        # the banner must follow the same detection that relaxed the findings.
        wdoc = pymupdf.open()
        wdoc.new_page().insert_text((50, 60), "Extracto de tarjeta de credito. Saldo anterior 1.000.000.\n"
                                    "Pago mi-\nnimo 200.000.\n04/09/26 KIOSCO 54.900", fontsize=10)
        token, prev = flow(wdoc.tobytes())
        check("banner follows the relaxation's detection (hyphen-wrapped marker)",
              "extracto de tarjeta" in prev.text)

        import logging
        import main as main_mod
        # Redacting again (one finding disabled) rebuilds the CSV from the new redacted bytes.
        token, _ = flow(layout_c().pdf)
        client.post(f"/redact/{token}", json={"disabled_ids": [], "manual": []})
        first_csv = client.get(f"/download/{token}/movimientos.csv").content.decode("utf-8-sig")
        entry = main_mod._entry(token)
        in_movement = max((f for f in entry["findings"] if f.text == "JUAN CARLOS BENITEZ ACOSTA"),
                          key=lambda f: f.rects[0][1])
        client.post(f"/redact/{token}", json={"disabled_ids": [in_movement.id], "manual": []})
        second_csv = client.get(f"/download/{token}/movimientos.csv").content.decode("utf-8-sig")
        check("re-redact: first CSV had the name redacted", "BENITEZ" not in first_csv)
        check("re-redact: CSV rebuilt from the new bytes",
              "TRANSFERENCIA A JUAN CARLOS BENITEZ ACOSTA" in second_csv
              and second_csv == movements_csv(parse_statement(main_mod._entry(token)["redacted"])[0]).decode("utf-8-sig"))

        # A parser failure keeps the PDF download and logs nothing from the document.
        secret = "JUAN CARLOS BENITEZ ACOSTA"

        records: list[str] = []

        class Grab(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))

        grab = Grab()
        main_mod.logger.addHandler(grab)
        real_redact = main_mod.redact_upload
        main_mod.redact_upload = redact_with_broken_parser
        try:
            token, _ = flow(layout_c().pdf)
            client.post(f"/redact/{token}", json={"disabled_ids": [], "manual": []})
            check("parser failure: PDF download still 200", client.get(f"/download/{token}").status_code == 200)
            check("parser failure: both CSV routes 404",
                  client.get(f"/download/{token}/movimientos.csv").status_code == 404
                  and client.get(f"/download/{token}/resumen.csv").status_code == 404)
        finally:
            main_mod.redact_upload = real_redact
            main_mod.logger.removeHandler(grab)
        check("parser failure: logged, without document content",
              any("statement CSV failed" in r for r in records) and not any(secret in r for r in records))

    # Layout A, full page (invented data): holder block above "Zona", loose header numbers, bank boilerplate.
    def layout_a_page(rotation: int = 0, glyph_caption: bool = True) -> bytes:
        with pymupdf.open() as doc:
            p = doc.new_page(width=617, height=863)

            def put(x, y, t, size=8, font="cour"):
                p.insert_text((x, y), t, fontsize=size, fontname=font)

            put(141, 76, "Rios, Elva", 13)
            put(434, 82, "70123456")
            put(141, 98, "LOS LAPACHOS 1234 C/ PALMA")
            put(141, 110, "EDIF. NARANJO PISO 3")
            put(141, 123, ".")
            put(141, 136, "VILLA MORRA ASU")
            put(296, 136, "RETENER *0001")
            put(358, 136, "Tel: 555123")
            put(29, 142, "0900999  Nro: 12")
            put(141, 147, "Zona")
            put(29, 180, "TARJETA 4111 1111 1111 1111 CLASICA ORO")
            put(40, 300, "16/11/26 16/11/26 3203749 TIENDA *ONE 25")
            put(40, 312, "16/11/26 16/11/26 3203750 IVA LEY 6380-S.DIGITAL NO")
            put(540, 312, "720")
            put(40, 324, "16/11/26 16/11/26 3203751 INTERES CUOTA 02/10 NO 10%")
            put(540, 324, "880")
            put(220, 205, "Actual 03/12/2026 18/12/2026", 7)
            put(370, 205, "Deuda Anterior", 7, "helv")
            put(530, 205, "1.234.567")
            put(150, 270, "LINEA DE CREDITO", 7, "helv")
            put(290, 270, "DISPONIBLE", 7, "helv")
            put(40, 760, "II) Pago mínimo: si cada mes, usted realiza solamente el pago mínimo", 7, "helv")
            put(270, 820, "Cta.Cte.: 700123456", 7)
            put(402, 820, "Elva", 7)  # drawn in pieces, out of reading order
            put(378, 820, "RIOS", 7)
            put(395, 820, ",", 7)
            q = doc.new_page(width=617, height=863)
            q.insert_text((40, 60), "Tarjeta de crédito: SAC. Accede a www.example.com en dólares americanos.",
                          fontsize=7)
            q.insert_text((40, 80), "Fecha de cierre, saldo anterior, vencimiento", fontsize=7)
            q.draw_rect(pymupdf.Rect(30, 40, 590, 100), width=0.5)
            y = 650.0
            for i in range(40):  # sideways bars: uneven widths and gaps, equal length
                bar = 0.8 * (1 + i % 3)
                q.draw_rect(pymupdf.Rect(560, y, 590 if i % 2 else 597, y + bar), color=None, fill=(0, 0, 0), width=0)
                y += bar + 0.8 * (1 + i % 2)
            q.insert_text((556, 780), "90121A0000123456", fontsize=7, rotate=90)
            q.insert_text((556, 690), "777", fontsize=7, rotate=90)  # tail of the printed code
            if rotation:
                q.set_rotation(rotation)
            return doc.tobytes()

    for rotation in (0, 90):
        real = layout_a_page(rotation)
        found = analyze_pdf(real)
        got = {(f.label, f.text) for f in found}
        tag = f"layout A (page 2 at {rotation})"
        check(f"{tag}: holder name is a Nombre", ("Nombre", "Rios, Elva") in got)
        for line in ("LOS LAPACHOS 1234 C/ PALMA", "EDIF. NARANJO PISO 3", "VILLA MORRA ASU"):
            check(f"{tag}: address line {line}", ("Dirección", line) in got)
        check(f"{tag}: a line with only a dot is not an address", ("Dirección", ".") not in got)
        check(f"{tag}: the card product is not a finding", not any("CLASICA" in t for _, t in got))
        small = [(m.descripcion, m.cuota, m.monto_gs) for m in parse_statement(real)[0]]
        check(f"{tag}: amounts under 1.000 are movements, a merchant ending in a figure is not {small}",
              small == [("IVA LEY 6380-S.DIGITAL", "", 720), ("INTERES CUOTA", "02/10", 880)])
        bars = [f for f in found if f.vector]
        check(f"{tag}: drawn barcode is one finding", len(bars) == 1 and bars[0].label == "Código de barras")
        check(f"{tag}: barcode caption is a Código de barras", ("Código de barras", "90121A0000123456") in got)
        out, summ = redact_pdf(real, findings=found)
        with pymupdf.open(stream=out, filetype="pdf") as d:
            text = " ".join(" ".join(p.get_text().split()) for p in d)
            check(f"{tag}: bars are gone, not just covered, and the frame stays",
                  sum(len(g["items"]) for g in d[1].get_drawings()) <= 4 and any(g["rect"].width > 500 or g["rect"].height > 500 for g in d[1].get_drawings()))
        check(f"{tag}: the tail of the printed code goes too", ("Código de barras", "777") in got)
        check(f"{tag}: holder name in the footer is a Nombre", {("Nombre", "Elva"), ("Nombre", "RIOS")} <= got)
        check(f"{tag}: the header number after Tel: is a Teléfono", ("Teléfono", "555123") in got)
        check(f"{tag}: no holder data left", not any(v in text for v in ("RIOS", "Rios", "Elva", "LAPACHOS", "NARANJO", "MORRA", "90121A")))
        for v in ("70123456", "RETENER *0001", "0900999 Nro: 12", "1111 CLASICA", "1.234.567",
                  "LINEA DE CREDITO", "Pago mínimo", "Accede", "www.example.com", "americanos", "Zona"):
            check(f"{tag}: keeps {v}", v in text)
        off = {f.id for f in bars}
        kept_out, kept_summ = redact_pdf(real, {"disabled_ids": off, "manual": []}, found)
        with pymupdf.open(stream=kept_out, filetype="pdf") as d:
            check(f"{tag}: an unmarked barcode stays and counts as kept",
                  sum(len(g["items"]) for g in d[1].get_drawings()) >= 40 and kept_summ["kept"] == 1)
        _, manual_summ = redact_pdf(real, {"disabled_ids": off, "manual": [{"page_num": 2, "rect": bars[0].rects[0]}]} if bars else None, found)
        check(f"{tag}: an unmarked barcode under a manual box is not kept", manual_summ["kept"] == 0)

    # Layout D, full page (invented data): the holder's phone is in the header, the account is short.
    def layout_d_page(phone: str, account: str) -> bytes:
        with pymupdf.open() as doc:
            p = doc.new_page(width=617, height=863)

            def put(x, y, t, size=8, font="cour"):
                p.insert_text((x, y), t, fontsize=size, fontname=font)

            put(375, 136, phone)  # values drawn before their labels
            put(298, 820, account, 7)
            put(141, 76, "Rios, Elva", 13)
            put(434, 82, "70123456")
            put(141, 98, "LOS LAPACHOS Y PALMA 123")
            put(141, 136, "LAMBARE")
            put(328, 136, "*0001")
            put(357, 136, "Tel:")
            put(141, 147, "Zona")
            put(500, 90, "CONSULTAS:", 6, "helv")
            put(500, 98, "Call Center: 595 21 555 6000", 6, "helv")
            put(500, 106, "Bloqueo de tarjeta: 595 21 555 6001 y", 6, "helv")
            put(500, 119, "Asistencia al Viajero:", 6, "helv")
            put(500, 127, "- Paraguay 595 21 555 6002", 6, "helv")
            put(141, 160, "Estimado, puede solicitar su Factura en cualquiera de nuestras sucursales.", 7, "helv")
            put(29, 180, "TARJETA 5555 5555 5555 4444 MASTERCARD CLASICA")
            put(29, 200, "Vencimiento, Deuda anterior, saldo actual, pago mínimo, disponible", 7, "helv")
            put(255, 808, "El Pago Mínimo será debitado de su cuenta.", 7, "helv")
            put(255, 820, "Cta.Cte.:", 7, "helv")
            put(378, 820, "Rios, Elva", 7)
            return doc.tobytes()

    for phone, account in (("555123", "654321"), ("0981 555 123", "12345-6"), ("021 555-123", "1234567/8")):
        real = layout_d_page(phone, account)
        found = analyze_pdf(real)
        got = {(f.label, f.text) for f in found}
        check(f"layout D: header phone {phone} is a Teléfono", ("Teléfono", phone) in got)
        check(f"layout D: account {account} is a Cuenta bancaria", ("Cuenta bancaria", account) in got)
        with pymupdf.open(stream=redact_pdf(real, findings=found)[0], filetype="pdf") as d:
            text = " ".join(d[0].get_text().split())
        check(f"layout D: no holder data left ({phone})", not any(v in text for v in (phone, account, "Rios", "Elva", "LAPACHOS", "LAMBARE")))
        for v in ("70123456", "*0001", "595 21 555 6000", "595 21 555 6001", "595 21 555 6002", "Paraguay", "Call Center",
                  "Factura", "4444 MASTERCARD"):
            check(f"layout D: keeps {v} ({phone})", v in text)
    for desc in ("RENOV. CUOTA 1/2", "Mantenim.Mensual"):
        check(f"movement: {desc} is comision", _parse_movement(f"03/12/26 03/12/26 4002 {desc} 24.179").tipo == "comision")

    with pymupdf.open() as doc:  # evenly spaced rules (a grid) are not a barcode
        p = doc.new_page()
        for i in range(40):
            p.draw_line((50 + i * 5, 100), (50 + i * 5, 140), width=0.5)
        check("barcode: a regular grid is not one", not [f for f in analyze_pdf(doc.tobytes()) if f.vector])
    with pymupdf.open() as doc:  # stroked bars
        p, x = doc.new_page(), 50.0
        for i in range(40):
            p.draw_line((x, 100), (x, 140), width=0.8 * (1 + i % 3))
            x += 3 + i % 2
        check("barcode: stroked bars are one", len([f for f in analyze_pdf(doc.tobytes()) if f.vector]) == 1)

    glued = _parse_movement("10/11/26 10/11/26 5800000000 COMERCIO LARGO INVENTADO01/10 NO 100.584".replace(" NO ", " "))
    check("movement: installment glued to a long merchant is split",
          (glued.descripcion, glued.cuota) == ("COMERCIO LARGO INVENTADO", "01/10"))
    reversal = _parse_movement("10/11/26 10/11/26 5800000000 TIENDA AZUL 02/10R -20.584")
    check("movement: a reversed installment is split",
          (reversal.descripcion, reversal.cuota, reversal.monto_gs) == ("TIENDA AZUL", "02/10", -20584))
    for desc, tipo in (("Telefonia Pago de Factura - Telefonia In", "consumo"), ("Cuota Anual 1/1", "comision"),
                       ("SU PAGO, GRACIAS.", "pago")):
        check(f"movement: {desc} is {tipo}", _parse_movement(f"03/12/26 03/12/26 4002 {desc} 24.179").tipo == tipo)
    for row, ok in (("16/11/26 16/11/26 3203750 IVA NO 720", True), ("16/11/26 16/11/26 3203750 IVA NO 10% -720", True),
                    ("16/11/26 16/11/26 3203750 TIENDA 25", False), ("16/11/26 IVA NO 720", False),
                    ("16/11/26 16/11/26 Titular JUAN PEREZ NO 720", False)):
        check(f"small amount row {row!r}: {ok}", is_movement_row(row) == ok)
    check("movement: Seg.de canc.Deuda is a comision", _parse_movement("03/12/26 03/12/26 4002 Seg.de canc.Deuda 24.179").tipo == "comision")
    check("movement: a name with Seg inside stays consumo", _parse_movement("03/12/26 03/12/26 4002 SEGOVIA HOGAR 24.179").tipo == "consumo")

    print(f"\n{'ALL PASS' if failures == 0 else f'{failures} FAILURE(S)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
