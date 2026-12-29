"""Pure PII detection module for AnonPDF.

Detects personally identifiable information in plain text using regular
expressions. Patterns are deliberately conservative to limit false positives.
Spanish (Paraguay) and English (USA) documents are supported.

Names and places come from NER (ner.py); this module covers structured PII
plus addresses that follow a label or a street-type pattern.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Match:
    """A single PII finding in a text."""

    pattern: str  # Spanish label used for display
    text: str  # the matched string
    start: int  # start offset in the source text
    end: int  # end offset in the source text


def _luhn_ok(digits: str) -> bool:
    """Validate a digit string with the Luhn algorithm."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _code128_ok(chars: str) -> bool:
    """Validate the checksum of Code 128 text (values 0-94 are chr(32+v), the rest chr(105+v))."""
    values = [ord(c) - (32 if ord(c) < 127 else 105) for c in chars]
    return (values[0] + sum(i * v for i, v in enumerate(values[1:-2], 1))) % 103 == values[-2]


# --- Context keywords -------------------------------------------------------

_ACCOUNT_CTX = re.compile(
    r"\b(?:cuentas?|accounts?|cbu)\b",  # whole words: not "descuenta" or "accountant"
    re.IGNORECASE,
)

_CI_CTX = re.compile(
    r"(?:c[ée]dula|\bdocumento\b|\bdoc\.|\bc\.?\s?i(?![^\W\d_])\.?\.?\s*(?:n[úu]mero|de\s+identidad)?)",
    re.IGNORECASE,
)

_BIRTH_CTX = re.compile(
    r"(?:nacimiento|fecha\s+de\s+nacimiento|\bnacid[oa]\b|birth|\bborn\b|date\s+of\s+birth|\bd\.?o\.?b\b)",
    re.IGNORECASE,
)

_CTX_WINDOW = 60  # characters to look back for a context keyword


def _has_context(text: str, start: int, ctx_re: re.Pattern) -> bool:
    window = text[max(0, start - _CTX_WINDOW) : start]
    return bool(ctx_re.search(window))


# --- Regexes ----------------------------------------------------------------

_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")

_PHONE_RE = re.compile(
    r"(?:"
    r"(?<!\d)\+?595[\s.-]?(?:9\d{2})[\s.-]?\d{3}[\s.-]?\d{3}"  # Paraguay mobile +595 9xx
    r"|(?<!\d)\+?595[\s.-]?\d{2,4}[\s.-]?\d{3}[\s.-]?\d{3}"  # Paraguay other +595
    r"|\b09\d{2}[\s.-]?\d{3}[\s.-]?\d{3}\b"  # Paraguay mobile local 09xx xxxxxx
    r"|\+1[\s.-]?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}"  # US +1
    r"|\(\d{3}\)\s?\d{3}[\s.-]?\d{4}"  # US (xxx) xxx-xxxx
    r"|(?<![\d.-])(?:1[.-])?[2-9]\d{2}([.-])[2-9]\d{2}\1\d{4}(?![.-]?\d)"  # US xxx-xxx-xxxx or 1-xxx-xxx-xxxx, same separator twice
    r"|\(0\d{2,3}\)\s?\d{3}[\s.-]?\d{3,4}"  # Paraguay landline (021) 445 678
    r"|(?<!\d)(?<!\d[.,/-])0[2-8]\d{1,2}[ .-][2-9]\d{2}[ .-]?\d{3,4}(?![.,/-]?\d)"  # Paraguay landline 021 445 678
    r")"
)

# Code 128 drawn with a barcode font: start A/B/C, data, checksum and stop are plain characters,
# so whatever the bars encode (often the full card number) is readable in the text layer.
_BARCODE_RE = re.compile(r"(?<!\w)[ÐÑÒ][^\n]{4,}Ó(?!\w)")

_CARD_RE = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")

# BBAN may hold letters (GB82 WEST 1234 ...); those are validated with mod-97.
# A group separator may be a space or a line break (wrapped IBAN).
# A line break may also fall inside a 4-char group ("... 1234 56\n98 7654 32").
_IBAN_GAP = r"(?:[ ]|[ ]?\n[ \t]*)?"
# At most one line break per group, so a run of short lines is not swallowed.
_A = r"[A-Z0-9]"
_IBAN_CHARS = rf"(?:{_A}{{4}}|{_A}\n[ \t]*{_A}{{3}}|{_A}{{2}}\n[ \t]*{_A}{{2}}|{_A}{{3}}\n[ \t]*{_A})"
_IBAN_TAIL = rf"(?:{_A}{{1,3}}|{_A}\n[ \t]*{_A}{{1,2}}|{_A}{{2}}\n[ \t]*{_A})"
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:" + _IBAN_GAP + _IBAN_CHARS + r"){3,7}(?:" + _IBAN_GAP + _IBAN_TAIL + r")?\b")


def _compact(value: str) -> str:
    return re.sub(r"\s", "", value)


def _iban_ok(compact: str, strict: bool = False) -> bool:
    """Digits-only IBANs are accepted as-is (unless *strict*); ones with letters need mod-97."""
    if compact[4:].isdigit() and not strict:
        return True
    rearranged = compact[4:] + compact[:4]
    return int("".join(str(int(c, 36)) for c in rearranged)) % 97 == 1


_ACCOUNT_RE = re.compile(r"\b\d{8,20}\b")

_CI_DOT_RE = re.compile(r"\b\d{1,2}(?:\.\d{3}){1,2}\b")  # 1.234.567 style
_CI_PLAIN_RE = re.compile(r"\b\d{6,8}\b")
# Round dotted numbers ("1.500.000") are amounts; a real CI ending in .000 needs CI context.
# Dotted numbers are also how amounts are written ("Gs. 1.500.000").
_CURRENCY_BEFORE_RE = re.compile(r"(?:\bGs\.?|₲|\bPYG|\bUSD|US\$|\$|€)\s*$", re.IGNORECASE)
_CURRENCY_AFTER_RE = re.compile(r"^(?:,\d{1,2}\b|\s*(?:Gs\b|₲|PYG\b|guaran[ií]es\b))", re.IGNORECASE)

_RUC_RE = re.compile(r"\b\d{6,8}-\d{1,2}\b")

# English labels followed by their value, on the same line or the next one ("Passport No.\nX1234567").
# The values are bare numbers, so only the label makes them personal data.
# Blanks are possessive: every part between them is optional, so a long run could be split in ~n^4 ways.
_LABEL_GAP = r"\)?\.?[ \t]*+(?:(?i:number|num|no)\b\.?|#)?[ \t]*+(?:is\b)?[ \t]*+[:#]?[ \t]*+(?:\n[ \t]*+)?"
_ID_VALUE = r"(?=(?:[A-Z-]*\d){4})[A-Z0-9](?:-?[A-Z0-9]){4,18}"


def _labelled(label: str, value: str) -> re.Pattern:
    return re.compile(rf"\b(?:{label}){_LABEL_GAP}({value})(?!\w|[.-]\d)")


_LABELLED_RES = [
    # Paraguay landline with no separators: the label tells it from any other reference number.
    ("Teléfono", _labelled(r"(?i:tel(?:[eé]f(?:ono)?)?|fax|l[ií]nea baja)", r"0[2-8]\d{1,2}[2-9]\d{5,6}")),
    ("Teléfono", _labelled(r"(?i:(?:tele)?phone|tel|cell|mobile|fax)", r"(?:1 ?)?[2-9]\d{2} ?[2-9]\d{2} ?\d{4}")),
    ("SSN", _labelled(r"(?i:ssn|social security)", r"\d{3}[ -]?\d{2}[ -]?\d{4}")),
    ("Cuenta bancaria", _labelled(r"(?i:account|acct|routing|aba)", r"\d{6,17}")),
    ("EIN", _labelled(r"(?i:ein|employer identification|tax(?:payer)? id(?:entification)?)", r"\d{2}-?\d{7}")),
    ("Licencia o pasaporte", _labelled(
        r"(?i:driver(?:['’]?s)?['’]?[ \t]+licen[sc]e|passport)|DL(?=[ \t]*(?:#|:|No\b))", _ID_VALUE)),
]

_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

# Rest of the line after an address label ("Domicilio: Av. X 123, Barrio").
_ADDRESS_LINE_RE = re.compile(
    r"(?:domicilio|direcci[óo]n|residencia|address)[ \t]*:[ \t]*([^\n]{4,})",
    re.IGNORECASE,
)

# Street-type prefix + capitalized words + optional house number (es),
# or house number + words + street type (en). Same-line only.
_STREET_RE = re.compile(
    r"\b(?:Av(?:da)?\.|Avenida|Calle|Ruta|Pasaje|Boulevard)[ \t]+"
    r"(?:(?:de|del|la|las|los|y)[ \t]+|[A-ZÁÉÍÓÚÑ0-9][\w.'’-]*[ \t]*){1,6}"
    r"(?:(?:N[º°o]\.?|esq\.?)[ \t]*)?"
    r"(?:\n[ \t]*(?=\d{1,5}\b(?![ \t]+de\b|[%/]|\.\d)))?(?:\d{1,5}\b)?"
    r"|\b\d{1,5}[ \t]+(?:(?:[A-Z][\w.'’-]*|\d{1,3}(?:st|nd|rd|th))[ \t]+){1,4}"
    r"(?:Street|Avenue|Road|Boulevard|Lane|Drive|Terrace|Court|Parkway|Way|Circle|Highway|Trail"
    r"|St|Ave|Rd|Blvd|Ln|Dr|Ct|Pkwy|Cir|Hwy)\b\.?"
    r"(?:,?[ \t]+(?:(?:Apt|Apartment|Suite|Ste|Unit)\b\.?[ \t]*+#?|#)[ \t]*+(?:\d[\w-]*|[A-Z]\b))?"
    r"|\b(?i:P\.?[ ]?O\.?[ ]?Box)[ \t]+\d{1,6}\b"
)

# US ZIP only right after a state abbreviation ("Austin, TX 78701"): bare 5-digit numbers are too common.
_US_STATES = (
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
    "OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC"
).split()
# Codes that are also common words ("IN", "OK", "ME") count only after a comma ("Boise, ID 83702").
_WORD_STATES = "DE HI ID IN LA MA ME OH OK OR".split()
_PLAIN_STATES = "|".join(c for c in _US_STATES if c not in _WORD_STATES)
_ZIP_RE = re.compile(
    rf"(?:(?<![A-Z])(?:{_PLAIN_STATES})|(?<=,)[ \t]*(?:{'|'.join(_WORD_STATES)}))[ \t]+(\d{{5}}(?:-\d{{4}})?)\b"
)

_DATE_RE = re.compile(
    r"\b(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}[/-]\d{1,2}[/-]\d{1,2})\b"
)

_MONTH_ES = r"(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|se?tiembre|octubre|noviembre|diciembre)"
_MONTH_EN = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
_LONG_DATE_RE = re.compile(
    rf"\b(?:\d{{1,2}}\s+de\s+{_MONTH_ES}\s+del?\s+\d{{4}}"
    rf"|{_MONTH_EN}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_EN},?\s+\d{{4}})\b",
    re.IGNORECASE,
)


def find_pii(text: str) -> list[Match]:
    """Find PII in *text* and return a deduplicated list of matches.

    Overlapping matches are deduplicated by span: the first (earliest,
    longest) match on a given span wins.
    """
    matches: list[Match] = []

    def add(pattern: str, m: re.Match, value: str | None = None) -> None:
        matches.append(Match(pattern, value if value is not None else m.group(0), m.start(), m.end()))

    for m in _EMAIL_RE.finditer(text):
        add("Email", m)

    for m in _PHONE_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if len(digits) >= 9:  # be conservative: at least 9 digits
            add("Teléfono", m)

    for m in _BARCODE_RE.finditer(text):
        # Extraction may drop or add blanks (value 0) and break the checksum. No Spanish word
        # starts with Ò, so the numeric start is enough alone; Ð and Ñ need the checksum.
        if m.group(0)[0] == "Ò" or _code128_ok(m.group(0)):
            add("Código de barras", m)

    for m in _CARD_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            add("Tarjeta de crédito", m)

    for m in _IBAN_RE.finditer(text):
        # The optional trailing group may swallow a label after the IBAN
        # ("... 1332 BIC"); drop trailing groups until one validates.
        value = m.group(0)
        # Strict step (mod-97 also for digits-only IBANs): a single stray character on the
        # next line is dropped when the IBAN validates without it and not with it. Only that
        # one character may go, so an invalid IBAN (typo, OCR) is never cut to a prefix
        # that validates by chance. The lenient loop below only sheds trailing labels.
        head = re.sub(r"\s*\n\s*\S$", "", value)
        if head != value and len(_compact(head)) >= 15 and _iban_ok(_compact(head), strict=True) and not _iban_ok(_compact(value), strict=True):
            value = head
        while value:
            compact = _compact(value)
            if 15 <= len(compact) <= 34 and _iban_ok(compact):
                matches.append(Match("IBAN", value, m.start(), m.start() + len(value)))
                break
            value = re.sub(r"\s+\S*$", "", value) if re.search(r"\s", value) else ""

    for m in _ACCOUNT_RE.finditer(text):
        if _has_context(text, m.start(), _ACCOUNT_CTX):
            add("Cuenta bancaria", m)

    for m in _CI_DOT_RE.finditer(text):
        if not (
            (m.group(0).endswith(".000") and not _has_context(text, m.start(), _CI_CTX))
            or _CURRENCY_BEFORE_RE.search(text, max(0, m.start() - 8), m.start())
            or _CURRENCY_AFTER_RE.match(text[m.end():m.end() + 12])
        ):
            add("Cédula de identidad", m)

    for m in _CI_PLAIN_RE.finditer(text):
        if _has_context(text, m.start(), _CI_CTX):
            add("Cédula de identidad", m)

    for m in _RUC_RE.finditer(text):
        add("RUC", m)

    for m in _SSN_RE.finditer(text):
        add("SSN", m)

    for label, labelled_re in _LABELLED_RES:
        for m in labelled_re.finditer(text):
            matches.append(Match(label, m.group(1), m.start(1), m.end(1)))

    for m in _IP_RE.finditer(text):
        octets = m.group(0).split(".")
        if all(0 <= int(o) <= 255 for o in octets):
            add("Dirección IP", m)

    for m in _ADDRESS_LINE_RE.finditer(text):
        value = m.group(1).rstrip()
        matches.append(Match("Dirección", value, m.start(1), m.start(1) + len(value)))

    for m in _STREET_RE.finditer(text):
        add("Dirección", m)

    for m in _ZIP_RE.finditer(text):
        matches.append(Match("Dirección", m.group(1), m.start(1), m.end(1)))

    for date_re in (_DATE_RE, _LONG_DATE_RE):
        for m in date_re.finditer(text):
            if _has_context(text, m.start(), _BIRTH_CTX):
                add("Fecha de nacimiento", m)

    # Dedupe overlapping spans: keep earliest, then longest.
    matches.sort(key=lambda x: (x.start, -(x.end - x.start)))
    result: list[Match] = []
    last_end = -1
    for m in matches:
        if m.start >= last_end:
            result.append(m)
            last_end = m.end
    return result
