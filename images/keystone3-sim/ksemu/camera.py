"""Camara virtual: lo que "ve" el Keystone es un archivo de la MicroSD emulada.

Aca no hay imagenes ni QR dibujados. El simulador de upstream, compilado sin
`GET_QR_DATA_FROM_SCREEN` (ver ../patches/LEEME.md), lee `assets/qrcode_data.txt` cuando
entras a la pantalla de escaneo y toma **cada linea como un QR ya decodificado**: se las pasa
tal cual a su parser de UR. Asi que la camara de ksemu es solo un traductor de "el usuario
eligio este archivo" a esas lineas.

Como llega decodificado no hay tamano maximo de QR ni hace falta animar nada: el PSBT va en
un solo UR mientras entre en un fragmento (`FRAGMENT`), que es el caso normal. El limite real
lo pone el firmware: 100 KB de archivo y 3000 lineas.

**El orden importa y no se puede evitar**: el firmware lee el archivo al abrir la pantalla de
escaneo, una sola vez. Primero se elige el archivo en la pagina, despues se entra a escanear
en el dispositivo. Esta dicho en la carcasa y en el LEEME de la MicroSD.

**La webcam del navegador captura antes de escanear**, por lo mismo: el firmware no vuelve a
leer el archivo, asi que no hay escaneo en vivo posible. Con la fuente webcam, cada cuadro
pasa por zbar hasta tener el QR completo (un UR animado se arma con `URDecoder` y se
reescribe en un solo fragmento); recien ahi se escribe `qrcode_data.txt`, la pagina apaga la
webcam y avisa que hay que entrar a escanear.
"""
import base64
import binascii
import io
import os
import threading
import time

from PIL import Image
from pyzbar import pyzbar

from ur.cbor_lite import CBOREncoder
from ur.ur import UR
from ur.ur_decoder import URDecoder
from ur.ur_encoder import UREncoder

PSBT_MAGIC = b"psbt\xff"
# Un fragmento de este tamano deja el PSBT tipico en una sola parte. Solo importa para no
# quedarse sin memoria: el "QR" nunca se dibuja, asi que no hay una version de QR que llenar.
FRAGMENT = 20000

ASSETS_DIR = os.environ.get("KSEMU_ASSETS_DIR", "/data/assets")
QR_FILE = os.path.join(ASSETS_DIR, "qrcode_data.txt")

# Los cuadros de la webcam vienen del navegador: solo JPEG chicos.
WEBCAM_MAX_BYTES = 1024 * 1024
WEBCAM_MAX_SIDE = 1280
SOURCES = ("file", "webcam")


class SourceSelector:
    """A que archivo de la carpeta compartida esta "apuntando" la camara."""

    def __init__(self, directory):
        self.directory = directory
        self.selected = None
        self.error = None
        self.parts = 0
        self.source = "file"
        self._decoder = None
        self.captured = None  # que quedo capturado por la webcam: {"type", "parts"}
        self.progress = 0.0
        self._webcam_at = 0.0
        self._lock = threading.Lock()

    def set_source(self, name):
        """Cambia entre archivo y webcam. Pasar a webcam empieza una captura nueva."""
        if name not in SOURCES:
            raise ValueError(name)
        if name == "file":
            with self._lock:
                self.source = "file"
            self.select(self.selected)  # vuelve a dejar el archivo elegido
            return
        with self._lock:
            self.source = "webcam"
            self.error = None
            self.parts = 0
            self._decoder = None
            self.captured = None
            self.progress = 0.0
            _write([])  # hasta que se capture algo, la pantalla de escaneo no ve nada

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
                gray = image.convert("L")
        except Exception:  # noqa: BLE001 -- cualquier cosa que Pillow no entienda
            return "JPEG ilegible"
        with self._lock:
            if self.source != "webcam":
                return "la camara no esta en modo webcam"
            self._webcam_at = time.monotonic()
            if self.captured:
                return None  # ya hay captura: la pagina apaga la webcam en el proximo estado
        # zbar fuera del lock: es lo caro y el estado no lo necesita.
        texts = [code.data.decode("utf-8", "replace").strip()
                 for code in pyzbar.decode(gray, symbols=[pyzbar.ZBarSymbol.QRCODE])]
        with self._lock:
            for text in texts:
                if text and not self.captured and self.source == "webcam":
                    self._receive(text)
        return None

    def _receive(self, text):
        """Un QR leido por la webcam. Con el lock tomado."""
        if not text.lower().startswith("ur:"):
            # Texto suelto (una direccion, un descriptor): va tal cual, en una linea.
            self._capture([text], "texto", 1)
            return
        if self._decoder is None or not self._decoder.receive_part(text):
            # Primer QR, u otro UR distinto del que se venia armando: se empieza de nuevo.
            self._decoder = URDecoder()
            if not self._decoder.receive_part(text):
                self._decoder = None
                return
        decoder = self._decoder
        self.progress = decoder.estimated_percent_complete()
        if not decoder.is_complete():
            return
        self._decoder = None
        if not decoder.is_success():
            self.error = f"UR invalido: {decoder.result_error()}"
            self.progress = 0.0
            return
        ur = decoder.result
        parts = max(decoder.expected_part_count(), 1)
        lines = [text] if parts == 1 else _ur_lines(ur)
        self._capture(lines, f"ur:{ur.type}", parts)

    def _capture(self, lines, kind, parts):
        _write(lines)
        self.error = None
        self.parts = len(lines)
        self.captured = {"type": kind, "parts": parts}
        self.progress = 1.0
        print(f"ksemu: webcam capturo {kind} ({parts} partes)", flush=True)

    def webcam_live(self):
        return time.monotonic() - self._webcam_at < 2.0

    def list_files(self):
        """Nombres de la carpeta, del mas reciente al mas viejo."""
        if not os.path.isdir(self.directory):
            return []
        names = [
            name
            for name in os.listdir(self.directory)
            if not name.startswith(".") and os.path.isfile(os.path.join(self.directory, name))
        ]

        def mtime(name):  # el archivo puede desaparecer desde /files entre el listado y el orden
            try:
                return os.path.getmtime(os.path.join(self.directory, name))
            except OSError:
                return 0.0

        return sorted(names, key=mtime, reverse=True)

    def select(self, name):
        # Solo el nombre: el `file=` viene del navegador y un "../" o una ruta absoluta
        # sacaria la camara de la carpeta compartida.
        with self._lock:
            self.source = "file"
            self.captured = None
            self._decoder = None
            self.selected = os.path.basename(name) if name else None
            self.error = None
            self.parts = 0
            path = self.resolve()
            if path is None:
                _write([])
                return
            try:
                lines = _lines(path)
            except (OSError, ValueError) as error:
                self.error = str(error)
                _write([])
                return
            self.parts = len(lines)
            _write(lines)

    def resolve(self):
        """Ruta completa del archivo que ve la camara, o None si no hay ninguno."""
        if not self.selected:
            return None
        path = os.path.join(self.directory, self.selected)
        return path if os.path.isfile(path) else None


source = SourceSelector(os.environ.get("KSEMU_SD_DIR", "/data/assets/sd"))


def _lines(path):
    """Las lineas que el firmware va a leer como QR sucesivos."""
    with open(path, "rb") as handle:
        raw = handle.read()
    name = os.path.basename(path)

    if raw[:5] == PSBT_MAGIC:
        return _ur_psbt(raw)

    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ValueError(f"{name}: binario no reconocido (no es un PSBT)")

    if text.startswith("cHNidP"):
        # Sin los blancos: los exportadores cortan el base64 en lineas de 64 y `validate`
        # no tolera un salto de linea en el medio.
        try:
            return _ur_psbt(base64.b64decode("".join(text.split()), validate=True))
        except binascii.Error:
            raise ValueError(f"{name}: parece un PSBT en base64, pero no es base64 valido")

    # Cualquier otra cosa -un UR ya armado, un xpub, un descriptor, una direccion- va tal
    # cual, una linea por QR. Las lineas vacias y los comentarios se descartan para poder
    # anotar el archivo, igual que en ccq1.
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not lines:
        raise ValueError(f"{name}: el archivo esta vacio")
    return lines


def _ur_psbt(raw):
    encoder = CBOREncoder()
    encoder.encodeBytes(raw)
    return _ur_lines(UR("crypto-psbt", encoder.get_bytes()))


def _ur_lines(ur):
    ur_encoder = UREncoder(ur, FRAGMENT)
    # seq_len() es 1 cuando entra en un fragmento; con mas, las partes 1..N son las que el
    # firmware necesita para reconstruirlo (despues repite hasta completar, pero no hace
    # falta darle mas).
    return [ur_encoder.next_part().upper()
            for _ in range(max(ur_encoder.fountain_encoder.seq_len(), 1))]


def _write(lines):
    """Deja el archivo que lee el firmware. Atomico: lo puede estar leyendo justo ahora."""
    temporary = QR_FILE + ".tmp"
    with open(temporary, "w") as handle:
        handle.write("\n".join(lines) + ("\n" if lines else ""))
    os.replace(temporary, QR_FILE)


def start():
    """Arranca sin ninguna escena: la pantalla de escaneo no ve nada hasta que se elija."""
    try:
        _write([])
    except OSError as error:
        print("ksemu: no pude preparar el archivo de la camara:", error)
    return source
