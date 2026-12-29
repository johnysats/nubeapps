"""Synthetic credit-card statement fixtures (fictitious data).

The four layouts (layout_a, layout_b, layout_c, layout_d) are
IMAGINED: they are not copied from real statements of any bank. Every value
(names, IDs, card numbers, merchants) is made up.

Each Fixture carries its ground truth: `pii` (strings that must disappear from
a redacted statement) and `keep` (strings that must survive). Both are written
exactly as they appear in the PDF text.
"""
from dataclasses import dataclass
from typing import Callable

import pymupdf

NAME_UP = "JUAN CARLOS BENITEZ ACOSTA"
NAME_GREET = "Juan Carlos Benítez"
CI = "4.567.890"
RUC = "4567890-1"
ADDRESS = "Avda. Mcal. López 1234 c/ Brasilia"
PHONE = "(0981) 123 456"
EMAIL = "jcbenitez@example.com"
CARD = "4517 6512 3456 7897"  # Luhn-valid
ACCOUNT = "1234567890"

SALDO_ANTERIOR = 2_500_000
LIMITE = 15_000_000
PAGO_MINIMO = "412.000"

# (day/month, merchant, USD amount or "", Gs amount)
MOVES = [
    ("03/09", "SUPERMERCADO NORTE MCAL LOPEZ", "", 485_300),
    ("04/09", "KIOSCO EXPRESS 245", "", 38_500),
    ("05/09", "ESTACION SAN LORENZO", "", 250_000),
    ("06/09", "FARMACIA EJEMPLO", "", 127_800),
    ("07/09", "VIDEO.EXAMPLE", "15,49", 116_175),
    ("08/09", "DELIVERY*COMIDAS", "", 89_000),
    ("10/09", "TELEFONIA MOVIL SA", "", 150_000),
    ("11/09", "FERRETERIA RAMON GONZALEZ", "", 312_000),
    ("12/09", "SHOPPING CENTRO - CAFE", "", 198_000),
    ("14/09", "TAXI *VIAJE TAXI.EXAMPLE", "7,32", 54_900),
    ("15/09", "GONZALEZ GIMENEZ ELECTRODOM.", "", 541_667),
    ("18/09", "PANADERIA DOÑA MARIA LUISA", "", 45_000),
    ("20/09", "TIENDA ONLINE PMTS", "64,90", 486_750),
    ("22/09", "SERVICIO - AGUA", "", 112_400),
    ("25/09", "SU PAGO - GRACIAS", "", -2_500_000),
    ("28/09", "INTERESES FINANCIACION", "", 87_354),
    ("28/09", "IVA S/INTERESES 10%", "", 8_735),
    ("28/09", "COMISION POR SEGURO DE VIDA", "", 18_000),
]
INSTALLMENT = "03/12"  # attached to the GONZALEZ GIMENEZ row
INSTALLMENT_MERCHANT = "GONZALEZ GIMENEZ ELECTRODOM."
FONT, SIZE, CHAR_W = "cour", 8.5, 5.1


@dataclass
class Fixture:
    name: str
    pdf: bytes
    pii: list[str]
    keep: list[str]
    movements: int
    saldo_anterior: int
    saldo_actual: int


def gs(n: int) -> str:
    return f"{abs(n):,}".replace(",", ".")


def _totals() -> tuple[int, int, int]:
    saldo_actual = SALDO_ANTERIOR + sum(m[3] for m in MOVES)
    return SALDO_ANTERIOR, saldo_actual, LIMITE - saldo_actual


def _render(pages: list[list[list[tuple[float, str]]]]) -> bytes:
    """pages -> rows -> [(x, text)]; each text is drawn with its own insert_text."""
    doc = pymupdf.open()
    for rows in pages:
        page = doc.new_page(width=842, height=595)
        y = 40.0
        for row in rows:
            for x, text in row:
                page.insert_text((x, y), text, fontname=FONT, fontsize=SIZE)
            y += 12
    data = doc.tobytes()
    doc.close()
    return data


def _one(text: str) -> list[tuple[float, str]]:
    return [(30, text)]


def _right(text: str, x_end: float) -> tuple[float, str]:
    return (x_end - len(text) * CHAR_W, text)


def layout_a() -> Fixture:
    sa, sc, disp = _totals()
    rows: list = [
        _one("BANCO EJEMPLO PARAGUAY S.A. - EXTRACTO DE TARJETA DE CREDITO"),
        _one("VISA CLASSIC"),
        _one(f"Titular: {NAME_UP}"),
        _one(f"C.I. Nro.: {CI}     RUC: {RUC}"),
        _one(f"Dirección: {ADDRESS}, Asunción"),
        _one(f"Teléfono: {PHONE}     Email: {EMAIL}"),
        _one(f"Nro. de Tarjeta: {CARD}"),
        _one(f"Cuenta Nro.: {ACCOUNT}"),
        _one(""),
        _one("Fecha de cierre: 28/09/26   Vencimiento: 15/10/26"),
        _one(f"Límite de crédito: Gs. {gs(LIMITE)}   Disponible: Gs. {gs(disp)}"),
        _one(f"Saldo anterior: Gs. {gs(sa)}   Pago mínimo: Gs. {PAGO_MINIMO}"),
        _one(f"Saldo actual: Gs. {gs(sc)}"),
        _one(""),
        [(30, "FECHA"), (90, "COD.AUT"), (150, "DESCRIPCION"), (480, "USD"), _right("IMPORTE Gs.", 790)],
    ]
    keep = ["28/09/26", "15/10/26", gs(LIMITE), gs(disp), gs(sa), gs(sc), PAGO_MINIMO,
            "28,50%", "32,10%", "9,50%", CARD[-4:]]
    for i, (d, merchant, usd, amt) in enumerate(MOVES):
        date, code = f"{d}/26", f"{482913 + i * 7919:06d}"
        desc = f"{merchant} {INSTALLMENT}" if merchant == INSTALLMENT_MERCHANT else merchant
        amount = f"-{gs(amt)}" if amt < 0 else gs(amt)
        row = [(30, date), (90, code), (150, desc), _right(amount, 790)]
        if usd:
            row.insert(3, (480, f"USD {usd}"))
            keep.append(usd)
        rows.append(row)
        keep += [date, code, merchant, amount]
    keep.append(INSTALLMENT)
    rows += [_one(""), _one("TNA: 28,50%   TAE: 32,10%   Tasa moratoria: 9,50%"),
             _one(f"Estimado {NAME_GREET}, recuerde abonar antes del vencimiento.")]
    pii = [NAME_UP, CI, RUC, ADDRESS, PHONE, EMAIL, CARD, ACCOUNT, NAME_GREET]
    return Fixture("layout_a", _render([rows]), pii, keep, len(MOVES), sa, sc)


def layout_b() -> Fixture:
    sa, sc, disp = _totals()
    rows: list = [
        _one("Resumen de tu tarjeta Mastercard Black"),
        _one(f"Hola, {NAME_GREET}"),
        _one("Tarjeta terminada en **** **** **** 7890"),
        _one("Documento: 4567890"),
        _one(""),
        _one("Período: 29/08/26 al 28/09/26"),
        _one(f"Total a pagar: Gs. {gs(sc)}   Pago mínimo: Gs. {PAGO_MINIMO}   Vence: 15/10/26"),
        _one(f"Límite de crédito: Gs. {gs(LIMITE)}   Disponible: Gs. {gs(disp)}"),
        _one(""),
    ]
    keep = ["**** **** **** 7890", "29/08/26", "28/09/26", "15/10/26", gs(sc), PAGO_MINIMO, gs(LIMITE), gs(disp)]
    for i, (d, merchant, usd, amt) in enumerate(MOVES):
        date, code = f"{d}/26", f"Op. {12345678 + i * 104729}"
        desc = f"{merchant} {INSTALLMENT}" if merchant == INSTALLMENT_MERCHANT else merchant
        amount = f"Gs. -{gs(amt)}" if amt < 0 else f"Gs. {gs(amt)}"
        parts = [date, code, desc] + ([f"USD {usd}"] if usd else []) + [amount]
        rows.append(_one("  ".join(parts)))
        keep += [date, code, merchant, amount] + ([usd] if usd else [])
    keep.append(INSTALLMENT)
    pii = [NAME_GREET, "4567890"]
    return Fixture("layout_b", _render([rows]), pii, keep, len(MOVES), sa, sc)


def layout_c() -> Fixture:
    sa, sc, disp = _totals()
    header = [(30, "FECHA"), (100, "AUT."), (170, "DETALLE"), (520, "USD"), _right("MONTO Gs.", 790)]
    # Replace one merchant by a transfer naming the holder; wrap another one.
    moves = [list(m) for m in MOVES]
    moves[2][1] = f"TRANSFERENCIA A {NAME_UP}"
    first: list = [
        _one("BANCO EJEMPLO - ESTADO DE CUENTA TARJETA DE CREDITO"),
        _one(f"Titular: {NAME_UP}"),
        _one(f"C.I.: {CI}"),
        _one("Tarjeta: XXXX-XXXX-XXXX-7897"),
        _one("Fecha de cierre: 28/09/26   Vencimiento: 15/10/26"),
        _one(f"Saldo anterior: Gs. {gs(sa)}   Saldo actual: Gs. {gs(sc)}"),
        _one(f"Pago mínimo: Gs. {PAGO_MINIMO}   Disponible: Gs. {gs(disp)}"),
        _one(""),
        header,
    ]
    keep = ["XXXX-XXXX-XXXX-7897", "7897", "28/09/26", "15/10/26", gs(sa), gs(sc), PAGO_MINIMO, gs(disp),
            "TRANSFERENCIA"]
    pages_rows = [first, [_one("BANCO EJEMPLO - ESTADO DE CUENTA (continuación)"), _one(""), header]]
    for i, (d, merchant, usd, amt) in enumerate(moves):
        date, code = f"{d}/26", f"{733100 + i * 3571:06d}"
        amount = f"{gs(amt)}-" if amt < 0 else gs(amt)
        rows = pages_rows[0 if i < 9 else 1]
        if merchant == "SUPERMERCADO NORTE MCAL LOPEZ":
            rows.append([(30, date), (100, code), (170, "SUPERMERCADO NORTE"), _right(amount, 790)])
            rows.append([(170, "MCAL LOPEZ")])
            keep += ["SUPERMERCADO NORTE", "MCAL LOPEZ"]
        else:
            desc = f"{merchant} {INSTALLMENT}" if merchant == INSTALLMENT_MERCHANT else merchant
            row = [(30, date), (100, code), (170, desc), _right(amount, 790)]
            if usd:
                row.insert(3, (520, f"USD {usd}"))
                keep.append(usd)
            rows.append(row)
            if not merchant.startswith("TRANSFERENCIA"):
                keep.append(merchant)
        keep += [date, code, amount]
    keep.append(INSTALLMENT)
    pii = [NAME_UP, CI]
    return Fixture("layout_c", _render(pages_rows), pii, keep, len(moves), sa, sc)


def layout_d() -> Fixture:
    sa, sc, disp = _totals()
    rows: list = [
        _one("BANCO EJEMPLO - RESUMEN DE TARJETA DE CREDITO"),
        _one(f"Sr. {NAME_UP.title().replace('Benitez', 'Benítez')}"),
        _one(f"RUC: {RUC}   C.I. Nro.: {CI}"),
        _one(f"Tarjeta Nro.: {CARD}"),
        _one(""),
        _one("Fecha de cierre: 28/09/2026   Vencimiento: 15/10/2026"),
        _one(f"Límite de crédito: Gs. {gs(LIMITE)}   Disponible: Gs. {gs(disp)}"),
        _one(f"Saldo anterior: Gs. {gs(sa)}   Saldo actual: Gs. {gs(sc)}   Pago mínimo: Gs. {PAGO_MINIMO}"),
        _one(""),
        [(30, "FECHA"), (110, "AUTORIZ."), (180, "COMERCIO"), (510, "CUOTA"), (570, "USD"),
         _right("IMPORTE", 790)],
    ]
    keep = ["28/09/2026", "15/10/2026", gs(LIMITE), gs(disp), gs(sa), gs(sc), PAGO_MINIMO, CARD[-4:]]
    for i, (d, merchant, usd, amt) in enumerate(MOVES):
        date, code = f"{d}/2026", f"{905220 + i * 6113:06d}"
        amount = f"{gs(amt)} CR" if amt < 0 else gs(amt)
        row = [(30, date), (110, code), (180, merchant), _right(amount, 790)]
        if merchant == INSTALLMENT_MERCHANT:
            row.insert(3, (510, INSTALLMENT))
            keep.append(INSTALLMENT)
        if usd:
            row.insert(3, (570, usd))
            keep.append(usd)
        rows.append(row)
        keep += [date, code, merchant, amount]
    pii = ["Juan Carlos Benítez Acosta", RUC, CI, CARD]
    return Fixture("layout_d", _render([rows]), pii, keep, len(MOVES), sa, sc)


FIXTURES: list[Callable[[], Fixture]] = [layout_a, layout_b, layout_c, layout_d]
