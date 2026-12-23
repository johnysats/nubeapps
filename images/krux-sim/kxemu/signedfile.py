"""El ultimo PSBT firmado que aparecio en la carpeta, para ofrecerlo en la pagina.

Lo deja ahi el propio firmware (MicroSD) o el shim, siempre con "signed" en el nombre. Se busca en
la carpeta porque el firmware no avisa. Este archivo es identico en los seis simuladores que dejan
el firmado en un archivo (lo verifica design/signedfile-test.py); Jade solo lo muestra como QR.
"""
import base64
import binascii
import os
import re
import time

from .filecheck import MAX_BYTES, _psbt_ok

# nombre-signed.psbt, nombre-signed-001.psbt (Passport), nombre.signed.huella.psbt (Specter) y
# signed-1.txt (Kern). "unsigned.psbt" no.
NAME = re.compile(r"(^|[-.])signed[-.](.*\.)?(psbt|txt)$", re.IGNORECASE)
FOLDERS = ("", "transactions/")  # la segunda es donde Passport guarda lo que firmo por QR

# Solo lo firmado desde que arranco la app. Va por el entorno porque Krux se rearranca con execv.
START = float(os.environ.setdefault("SIM_STARTED", str(time.time())))

_checked = {}  # (ruta, mtime, tamano) -> si es un PSBT: la pagina pregunta cada pocos segundos


def _is_psbt(path):
    if os.path.getsize(path) > MAX_BYTES:
        return False
    with open(path, "rb") as handle:
        data = handle.read()
    text = b"".join(data.split())
    try:
        if text.startswith(b"cHNidP"):
            data = base64.b64decode(text, validate=True)
        elif text[:10].lower() == b"70736274ff":  # Passport guarda en hexadecimal lo firmado por QR
            data = binascii.unhexlify(text)
    except binascii.Error:
        return False
    return data[:5] == b"psbt\xff" and _psbt_ok(data)


def _signed(directory):
    """Nombres, relativos a la carpeta, de los PSBT firmados en esta sesion: el ultimo primero."""
    found = []
    for folder in FOLDERS:
        try:
            names = os.listdir(os.path.join(directory, folder))
        except OSError:
            continue
        for name in names:
            path = os.path.join(directory, folder, name)
            try:
                if NAME.search(name) and os.path.isfile(path) and os.path.getmtime(path) >= START:
                    found.append((os.path.getmtime(path), folder + name, path))
            except OSError:  # borrado desde /files mientras se lista
                continue
    for mtime, name, path in sorted(found, reverse=True):
        try:
            key = (path, mtime, os.path.getsize(path))
            if key not in _checked:
                _checked[key] = _is_psbt(path)
            if _checked[key]:
                yield name
        except OSError:
            continue


def newest(directory):
    """El ultimo PSBT firmado; "" si no hay ninguno."""
    return next(_signed(directory), "")


def read(directory, name):
    """El contenido de un firmado de esta sesion; None para cualquier otro nombre.

    No solo el ultimo: la pagina se refresca cada pocos segundos y puede ofrecer todavia el anterior.
    """
    if name not in _signed(directory):
        return None
    try:
        with open(os.path.join(directory, name), "rb") as handle:
            return handle.read()
    except OSError:
        return None
