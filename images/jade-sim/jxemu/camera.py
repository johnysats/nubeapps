"""Camara virtual: un archivo de /files servido como QR.

El navegador solo entrega la webcam por HTTPS o localhost, y Umbrel sirve las apps por HTTP
en la LAN, asi que la pagina de upstream (`getUserMedia`) no sirve aca. En vez de una camara
real, la "escena" que ve el dispositivo es un archivo elegido en /files, codificado en el
formato que el firmware espera para cada cosa:

| Archivo | Que se le muestra |
|---|---|
| PSBT (binario o base64) | UR `crypto-psbt` animado, una parte por frame |
| texto de 12 o 24 palabras BIP39 | SeedQR numerico (4 digitos por palabra) |
| cualquier otro texto | QR de una sola parte con el texto tal cual |

Con la pagina abierta por HTTPS (umbrelOS lo ofrece con su propia CA) hay una segunda fuente:
la **webcam del navegador**. La pagina manda JPEG de 320x240 a ~6 fps y cada pedido del
firmware recibe el ultimo. La camara es *pull* (un cuadro por pedido), asi que el ultimo pedido
dice si el dispositivo esta escaneando: con eso la pagina apaga la webcam cuando deja de
escanear y la vuelve a prender cuando vuelve.
"""
import io
import logging
import os
import threading
import time

import qrcode
from PIL import Image
from mnemonic import Mnemonic
from ur.ur_encoder import UREncoder
from ur.ur import UR
from urtypes.crypto import PSBT as UR_PSBT

logger = logging.getLogger(__name__)

CAMERA_SIZE = (320, 240)
QR_SIDE = 220  # el QR ocupa el alto del frame menos un margen, como una foto de cerca
MAX_UR_FRAGMENT = 200  # bytes por parte: mas grande, el QR se vuelve ilegible al escalarlo

_BLANK = Image.new("L", CAMERA_SIZE, 255).tobytes()

# Cuadros de la webcam del navegador: lo que se acepta. Un JPEG de 320x240 pesa 10-30 KB.
WEBCAM_MAX_BYTES = 1 << 20
WEBCAM_MAX_SIDE = 1280
# Sin cuadros nuevos en este tiempo (webcam en pausa, pestana cerrada) la camara queda tapada.
WEBCAM_STALE = 2.0
# El firmware pide un cuadro tras otro mientras una pantalla de escaneo esta abierta: si el
# ultimo pedido fue hace menos que esto, esta escaneando.
IN_USE_WINDOW = 1.5
SOURCES = ("file", "webcam")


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
        self.source = "file"
        self._scene = None
        self._webcam = None  # el ultimo cuadro de la webcam, ya en el formato del firmware
        self._webcam_at = 0.0
        self._read_at = 0.0
        self._lock = threading.Lock()

    def list_files(self):
        try:
            entries = sorted(
                name for name in os.listdir(self.directory)
                if os.path.isfile(os.path.join(self.directory, name)) and not name.startswith(".")
            )
        except OSError:
            return []
        return entries

    def select(self, name):
        # Solo el nombre: el `file=` viene del navegador y un "../" o una ruta absoluta
        # sacaria la camara de la carpeta compartida.
        with self._lock:
            self.selected = os.path.basename(name or "")
            self.source = "file"
            self._scene = None

    def set_source(self, source):
        if source not in SOURCES:
            raise ValueError(source)
        with self._lock:
            self.source = source
            self._scene = None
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
                # La pagina ya manda el 4:3 de la camara; el resize es por si no.
                frame = image.convert("L").resize(CAMERA_SIZE, Image.BILINEAR).tobytes()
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
                import base64
                data = base64.b64decode(data)
            ur = UR("crypto-psbt", UR_PSBT(data).to_cbor())
            encoder = UREncoder(ur, MAX_UR_FRAGMENT)
            # Una vuelta completa: con fountain codes el firmware necesita al menos las
            # partes puras, y repetirlas en orden alcanza para que arme el PSBT.
            parts = [encoder.next_part().upper() for _ in range(max(encoder.fountain_encoder.seq_len(), 1))]
            return Scene(parts, "psbt")

        text = data.decode("utf-8", errors="replace").strip()
        digits = _seedqr_digits(text)
        if digits:
            return Scene([digits], "seedqr")
        return Scene([text], "text")

    def next_frame(self) -> bytes:
        """Un frame de 320x240 en escala de grises, listo para el firmware."""
        with self._lock:
            self._read_at = time.monotonic()
            if self.source == "webcam":
                fresh = time.monotonic() - self._webcam_at < WEBCAM_STALE
                return self._webcam if fresh and self._webcam else _BLANK
            if self._scene is None:
                self._scene = self._build_scene()
            scene = self._scene
        if scene is None:
            return _BLANK
        qr = qrcode.make(scene.next_part(), border=2).convert("L")
        qr = qr.resize((QR_SIDE, QR_SIDE), Image.NEAREST)
        frame = Image.new("L", CAMERA_SIZE, 255)
        frame.paste(qr, ((CAMERA_SIZE[0] - QR_SIDE) // 2, (CAMERA_SIZE[1] - QR_SIDE) // 2))
        return frame.tobytes()


source = None


def init(directory):
    global source
    source = Source(directory)
    return source
