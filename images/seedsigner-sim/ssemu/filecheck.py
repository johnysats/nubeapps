"""Si el archivo elegido se puede mostrar en la camara, para avisarlo en la pagina.

Sin esto el usuario se entera recien al escanear, y la pagina decia "mostrando" igual. Es solo un
aviso: la camara sigue mostrando lo que pueda. Este archivo es identico en los siete simuladores
(lo verifica design/filecheck-test.py); lo que cambia es con que argumentos lo llama cada uno.
"""
import base64
import binascii
import os

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
MAX_BYTES = 16 << 20  # mas que esto no es un PSBT ni un texto: ni se lee

_last = (None, None)  # (clave, resultado): la pagina pregunta cada pocos segundos


def _varint(data, at):
    size = {0xFD: 2, 0xFE: 4, 0xFF: 8}.get(data[at], 0)
    if not size:
        return data[at], at + 1
    if at + 1 + size > len(data):
        raise IndexError
    return int.from_bytes(data[at + 1:at + 1 + size], "little"), at + 1 + size


def _psbt_ok(data):
    """Recorre los mapas clave-valor: un PSBT cortado o con basura no termina justo en uno."""
    at, closed = 5, False
    try:
        while at < len(data):
            size, at = _varint(data, at)
            closed = size == 0
            if not closed:
                size, at = _varint(data, at + size)
                at += size
    except IndexError:
        return False
    return closed and at == len(data) and data[5] != 0  # el primer mapa nunca esta vacio


def _check(path, images, max_text, raw_sizes):
    name = os.path.basename(path)
    if name == "LEEME.txt":
        return "readme"
    if images and os.path.splitext(name)[1].lower() in IMAGE_SUFFIXES:
        from PIL import Image
        try:
            with Image.open(path) as image:
                image.verify()
        except Exception:  # noqa: BLE001 -- cualquier cosa que Pillow no entienda
            return "binary"
        return None
    if os.path.getsize(path) > MAX_BYTES:
        return "long"
    with open(path, "rb") as handle:
        data = handle.read()
    if data[:5] == b"psbt\xff":
        return None if _psbt_ok(data) else "psbt"
    text = data.strip()
    if not text:
        return "empty"
    if text[:6] == b"cHNidP":
        try:
            decoded = base64.b64decode(b"".join(text.split()), validate=True)
        except binascii.Error:
            return "psbt"
        return None if _psbt_ok(decoded) else "psbt"
    if name.lower().endswith(".psbt") and text[:3].lower() != b"ur:":
        # Se llama PSBT y no es binario ni base64: vale en hexadecimal (asi lo guarda Passport) o no es.
        try:
            decoded = binascii.unhexlify(text)
        except binascii.Error:
            return "psbt"
        return None if decoded[:5] == b"psbt\xff" and _psbt_ok(decoded) else "psbt"
    if len(data) in raw_sizes:
        return None
    try:
        text.decode("utf-8")
    except UnicodeDecodeError:
        return "binary"
    return "long" if max_text and len(text) > max_text else None


def problem(path, images=False, max_text=None, raw_sizes=()):
    """None si se puede mostrar, o por que no: missing, readme, empty, psbt, binary o long.

    images: si esta camara muestra fotos. max_text: bytes que entran en su QR, si no lo parte.
    raw_sizes: largos de los QR binarios que acepta tal cual (Compact SeedQR).
    """
    global _last
    if not path:
        return None
    try:
        key = (path, os.path.getmtime(path), os.path.getsize(path))
        if _last[0] != key:
            _last = (key, _check(path, images, max_text, raw_sizes))
        return _last[1]
    except (OSError, ValueError):  # borrado desde /files; ValueError: un nombre con un byte nulo
        return "missing"
