"""Camara virtual: un archivo de la MicroSD servido como QR.

El navegador solo entrega la webcam por HTTPS o localhost y Umbrel sirve las apps por HTTP
en la LAN, asi que aca no hay camara real: la "escena" que ve el dispositivo es un archivo
elegido de la carpeta compartida, codificado en el formato que el firmware espera.

`data_codecs/qr_factory.py` del firmware reconoce, en este orden, UR2, UR1, QR pelado y
—solo si la pantalla lo pide explicitamente— SeedQR:

| Archivo | Que se le muestra |
|---|---|
| PSBT (binario o base64) | UR `crypto-psbt` animado, una parte por frame |
| texto de 12 o 24 palabras BIP39 | SeedQR numerico (4 digitos por palabra) |
| cualquier otro texto | QR de una sola parte con el texto tal cual |

Por HTTPS la fuente puede ser la **webcam del navegador**: la pagina manda JPEG de 640x480 a
~6 fps y cada `capture` del firmware recibe el ultimo, recortado a CAMERA_SIZE. Los capture
dicen si el dispositivo esta escaneando: con eso la pagina apaga la webcam cuando deja de
escanear y la vuelve a prender cuando escanea otra vez.
"""
import base64
import io
import logging
import os
import threading
import time

import numpy as np
import qrcode
from PIL import Image, ImageOps
from mnemonic import Mnemonic
from ur.ur import UR
from ur.ur_encoder import UREncoder
from urtypes.crypto import PSBT as UR_PSBT

logger = logging.getLogger(__name__)

# Lo que el firmware recibe por el pipe de la camara: el recorte ya escalado que en el
# dispositivo real sale del sensor (`CameraSimulator.capture()` de upstream).
CAMERA_SIZE = (396, 330)
MAX_UR_FRAGMENT = 200  # bytes por parte; mas grande, el QR se vuelve ilegible

# Cuadros de la webcam del navegador: lo que se acepta. Un JPEG de 640x480 pesa 30-80 KB.
WEBCAM_MAX_BYTES = 1 << 20
WEBCAM_MAX_SIDE = 1280
# Sin cuadros nuevos en este tiempo (webcam en pausa, pestana cerrada) la camara ve blanco.
WEBCAM_STALE = 2.0
# El firmware pide un cuadro varias veces por segundo mientras escanea.
IN_USE_WINDOW = 1.5
SOURCES = ("file", "webcam")

_BLANK = None


def _blank():
    global _BLANK
    if _BLANK is None:
        _BLANK = _to_rgb565(Image.new("L", CAMERA_SIZE, 255).convert("RGB"))
    return _BLANK


def _to_rgb565(image):
    """RGB de 8 bits a los dos bytes por pixel que lee el firmware, byte bajo primero."""
    array = np.asarray(image, dtype=np.uint16)
    packed = ((array[:, :, 0] & 0xF8) << 8) | ((array[:, :, 1] & 0xFC) << 3) | (array[:, :, 2] >> 3)
    return packed.astype("<u2").tobytes()


def _is_psbt(data: bytes) -> bool:
    return data[:5] == b"psbt\xff" or data[:6] == b"cHNidP"


def _seedqr_digits(text: str):
    """Indices BIP39 en 4 digitos, o None si el texto no es un mnemonico."""
    words = text.split()
    if len(words) not in (12, 24):
        return None
    wordlist = Mnemonic("english").wordlist
    try:
        return "".join(f"{wordlist.index(word.lower()):04d}" for word in words)
    except ValueError:
        return None


def _version(path):
    """Cambia si el archivo es otro, o el mismo con contenido nuevo (resubido desde /files)."""
    try:
        return path and (path, os.path.getmtime(path), os.path.getsize(path))
    except OSError:  # borrado justo ahora
        return None


class Scene:
    """Las partes ya codificadas de un archivo, y por cual va la animacion."""

    def __init__(self, parts, kind):
        self.parts = parts
        self.kind = kind
        self._index = 0

    def next_part(self):
        part = self.parts[self._index % len(self.parts)]
        self._index += 1
        return part


class Source:
    def __init__(self, directory):
        self.directory = directory
        self.selected = ""
        self._scene = None
        self._shown = None  # el _version() del archivo de _scene
        self.source = "file"
        self._webcam = None  # el ultimo cuadro de la webcam, ya en RGB565
        self._webcam_at = 0.0
        self._read_at = 0.0
        self._lock = threading.Lock()

    def list_files(self):
        try:
            return sorted(
                name for name in os.listdir(self.directory)
                if os.path.isfile(os.path.join(self.directory, name)) and not name.startswith(".")
            )
        except OSError:
            return []

    def select(self, name):
        # Solo el nombre: el `file=` viene del navegador y un "../" o una ruta absoluta
        # sacaria la camara de la carpeta compartida.
        with self._lock:
            self.selected = os.path.basename(name or "")
            self._scene = None
            self.source = "file"

    def set_source(self, source):
        if source not in SOURCES:
            raise ValueError(source)
        with self._lock:
            self.source = source
            self._webcam = None
            self._webcam_at = 0.0

    def camera_in_use(self):
        """Si el dispositivo esta en una pantalla de escaneo (pidio un cuadro hace poco)."""
        with self._lock:
            return time.monotonic() - self._read_at < IN_USE_WINDOW

    def webcam_live(self):
        with self._lock:
            return self.source == "webcam" and time.monotonic() - self._webcam_at < WEBCAM_STALE

    def webcam_frame(self, data):
        """Un cuadro de la webcam del navegador. Devuelve un error, o None si se acepto.

        El cuerpo viene del navegador: se acepta solo un JPEG chico, y se le leen las
        dimensiones antes de decodificarlo entero.
        """
        if len(data) > WEBCAM_MAX_BYTES:
            return "cuadro demasiado grande"
        if data[:3] != b"\xff\xd8\xff":
            return "no es un JPEG"
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.format != "JPEG" or max(image.size) > WEBCAM_MAX_SIDE:
                    return "JPEG fuera de tamano"
                frame = _to_rgb565(ImageOps.fit(image.convert("RGB"), CAMERA_SIZE, Image.BILINEAR))
        except Exception:  # noqa: BLE001 -- cualquier cosa que Pillow no entienda
            return "JPEG ilegible"
        with self._lock:
            if self.source != "webcam":
                return "la camara no esta en modo webcam"
            self._webcam = frame
            self._webcam_at = time.monotonic()
        return None

    def resolve(self):
        if not self.selected:
            return None
        path = os.path.join(self.directory, self.selected)
        return path if os.path.isfile(path) else None

    def _build_scene(self):
        path = self.resolve()
        if not path:
            return None
        with open(path, "rb") as handle:
            data = handle.read()

        if _is_psbt(data):
            if data[:6] == b"cHNidP":
                data = base64.b64decode(data)
            encoder = UREncoder(UR("crypto-psbt", UR_PSBT(data).to_cbor()), MAX_UR_FRAGMENT)
            parts = [encoder.next_part().upper()
                     for _ in range(max(encoder.fountain_encoder.seq_len(), 1))]
            return Scene(parts, "psbt")

        text = data.decode("utf-8", errors="replace").strip()
        digits = _seedqr_digits(text)
        if digits:
            return Scene([digits], "seedqr")
        return Scene([text], "text")

    def next_frame(self) -> bytes:
        # Nada de lo que pase aca puede propagarse: el firmware pide el frame y se queda
        # bloqueado esperandolo, asi que una excepcion (un texto que no entra en un QR, un
        # base64 roto, el archivo borrado a mitad) dejaria el dispositivo colgado para
        # siempre. Un frame en blanco es lo mismo que enfocar una pared.
        try:
            with self._lock:
                self._read_at = time.monotonic()
                if self.source == "webcam":
                    fresh = time.monotonic() - self._webcam_at < WEBCAM_STALE
                    return self._webcam if fresh and self._webcam else _blank()
                version = _version(self.resolve())
                if self._scene is None or version != self._shown:
                    self._scene = None  # si el nuevo no se puede leer, no seguir con el viejo
                    self._shown = version
                    self._scene = self._build_scene()
                scene = self._scene
            if scene is None:
                return _blank()
            return _to_rgb565(_render(scene.next_part()))
        except Exception:
            logger.exception("pxemu: no pude armar el frame de %s", self.selected)
            return _blank()


def _render(payload):
    """El QR centrado en el frame, con modulos de un numero entero de pixeles.

    Reescalar un QR chico a un tamano que no sea multiplo exacto de su cuadricula deja los
    modulos de distinto ancho y el decodificador falla de a ratos, asi que el tamano del
    modulo se elige entero y el QR se centra en el sobrante.
    """
    code = qrcode.QRCode(border=2)
    code.add_data(payload)
    code.make(fit=True)
    modules = len(code.get_matrix())
    box = max(1, min(CAMERA_SIZE) // modules)
    image = code.make_image(fill_color="black", back_color="white").convert("RGB")
    image = image.resize((modules * box, modules * box), Image.NEAREST)
    frame = Image.new("RGB", CAMERA_SIZE, "white")
    frame.paste(image, ((CAMERA_SIZE[0] - image.width) // 2, (CAMERA_SIZE[1] - image.height) // 2))
    return frame


source = None


def init(directory):
    global source
    source = Source(directory)
    return source
