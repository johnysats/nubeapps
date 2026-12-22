"""Camara virtual: el "mundo" que ve el SeedSigner es un archivo de la MicroSD.

SeedSigner no tiene E/S por archivos: todo entra por la camara escaneando QRs. Como en
un contenedor no hay webcam, el archivo que elegis en la pagina (o el mas reciente de la
carpeta) se codifica como QR -- animado si es un PSBT -- y se sirve como frames de video.
El resultado es el flujo real del dispositivo: entras a Scan y "ves" el QR.

Por HTTPS la fuente puede ser la **webcam del navegador**: la pagina manda JPEG de 640x480 a
~6 fps y el stream entrega el ultimo, recortado al cuadrado que pide el firmware. Los read()
del stream dicen si el dispositivo esta escaneando: con eso la pagina apaga la webcam cuando
deja de escanear y la vuelve a prender cuando escanea otra vez.
"""
import base64
import binascii
import io
import logging
import os
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import qrcode
from PIL import Image, ImageDraw, ImageOps

logger = logging.getLogger(__name__)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
PSBT_MAGIC = b"psbt\xff"

# Cada cuanto avanza el QR animado. Un dispositivo real mostrando un UR fountain va a
# ~5 fps; mas rapido que eso el decoder pierde frames.
PART_INTERVAL = 0.2

# Cuadros de la webcam del navegador: lo que se acepta. Un JPEG de 640x480 pesa 30-80 KB.
WEBCAM_MAX_BYTES = 1 << 20
WEBCAM_MAX_SIDE = 1280
# Sin cuadros nuevos en este tiempo (webcam en pausa, pestana cerrada) la camara ve un aviso.
WEBCAM_STALE = 2.0
# El firmware lee la camara varias veces por segundo mientras escanea.
IN_USE_WINDOW = 1.5
SOURCES = ("file", "webcam")


class SourceSelector:
    """A que archivo de la carpeta compartida esta "apuntando" la camara."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.selected = None  # None = automatico (el mas reciente)
        self.source = "file"
        self._webcam = None  # el ultimo cuadro de la webcam (PIL, RGB)
        self._webcam_seq = 0
        self._webcam_at = 0.0
        self._read_at = 0.0
        self._lock = threading.Lock()

    def list_files(self):
        if not self.directory.is_dir():
            return []
        files = [p for p in self.directory.iterdir() if p.is_file() and not p.name.startswith(".")]

        def mtime(path):  # el archivo puede desaparecer desde /files entre el listado y el orden
            try:
                return path.stat().st_mtime
            except OSError:
                return 0.0

        return sorted(files, key=mtime, reverse=True)

    def select(self, name):
        # Solo el nombre: el `file=` viene del navegador y un "../" o una ruta absoluta
        # sacaria la camara de la carpeta compartida.
        with self._lock:
            self.selected = Path(name).name if name else None
            self.source = "file"

    def set_source(self, source):
        if source not in SOURCES:
            raise ValueError(source)
        with self._lock:
            self.source = source
            self._webcam = None
            self._webcam_at = 0.0

    def mark_read(self):
        with self._lock:
            self._read_at = time.monotonic()

    def camera_in_use(self):
        """Si el dispositivo esta en una pantalla de escaneo (leyo la camara hace poco)."""
        with self._lock:
            return time.monotonic() - self._read_at < IN_USE_WINDOW

    def webcam_live(self):
        with self._lock:
            return self.source == "webcam" and time.monotonic() - self._webcam_at < WEBCAM_STALE

    def webcam(self):
        """(seq, imagen) del ultimo cuadro, o (seq, None) si no hay uno fresco."""
        with self._lock:
            fresh = time.monotonic() - self._webcam_at < WEBCAM_STALE
            return self._webcam_seq, (self._webcam if fresh else None)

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
                frame = image.convert("RGB")
        except Exception:  # noqa: BLE001 -- cualquier cosa que Pillow no entienda
            return "JPEG ilegible"
        with self._lock:
            if self.source != "webcam":
                return "la camara no esta en modo webcam"
            self._webcam = frame
            self._webcam_seq += 1
            self._webcam_at = time.monotonic()
        return None

    def resolve(self):
        with self._lock:
            selected = self.selected
        if selected:
            path = self.directory / selected
            if path.is_file():
                return path
        files = self.list_files()
        return files[0] if files else None


source = SourceSelector(Path(os.environ.get("SSEMU_SD_DIR", "/data/MicroSD")))


def _qr_image(data: str, side: int) -> Image.Image:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=1, border=3)
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    return img.resize((side, side), Image.NEAREST)


def _message_image(text: str, side: int) -> Image.Image:
    """Mensaje para el usuario dentro del frame de la camara (sin archivo, error...).

    Se dibuja a 240 px -- el tamano real de la pantalla del dispositivo -- y recien
    despues se escala: la fuente por defecto de PIL es de 11 px fijos y a 480 px el
    texto quedaria ilegible cuando el device reduce el frame para la vista previa.
    """
    base = 240
    img = Image.new("RGB", (base, base), (32, 32, 32))
    draw = ImageDraw.Draw(img)
    lines = []
    for paragraph in text.split("\n"):
        while len(paragraph) > 34:
            cut = paragraph.rfind(" ", 0, 34)
            cut = cut if cut > 0 else 34
            lines.append(paragraph[:cut])
            paragraph = paragraph[cut:].lstrip()
        lines.append(paragraph)
    y = max(4, base // 2 - len(lines) * 7)
    for line in lines:
        draw.text((8, y), line, fill=(220, 220, 220))
        y += 14
    return img.resize((side, side), Image.NEAREST)


def _load_source(path: Path):
    """Devuelve ('image', PIL.Image) | ('encoder', encoder) | ('error', str)."""
    from seedsigner.models.encode_qr import GenericStaticQrEncoder, UrPsbtQrEncoder
    from seedsigner.models.settings import Settings
    from seedsigner.models.settings_definition import SettingsConstants

    if path.suffix.lower() in IMAGE_SUFFIXES:
        return "image", Image.open(path).convert("RGB")

    raw = path.read_bytes()
    density = Settings.get_instance().get_value(SettingsConstants.SETTING__QR_DENSITY)

    psbt_bytes = None
    if raw[:5] == PSBT_MAGIC:
        psbt_bytes = raw
    else:
        try:
            text = raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            return "error", f"{path.name}: binario no reconocido"
        if text.startswith("cHNidP"):
            try:
                psbt_bytes = base64.b64decode(text)
            except binascii.Error:
                return "error", f"{path.name}: base64 invalido"
        else:
            # Descriptor, xpub, direccion, mnemonic...: QR estatico con el texto tal cual.
            return "encoder", GenericStaticQrEncoder(data=text, qr_density=density)

    from embit.psbt import PSBT

    try:
        psbt = PSBT.parse(psbt_bytes)
    except Exception as e:
        return "error", f"{path.name}: PSBT invalido ({e})"
    return "encoder", UrPsbtQrEncoder(psbt=psbt, qr_density=density)


class FileQRVideoStream:
    """Reemplazo de PiVideoStream: misma interfaz start()/read()/stop()."""

    def __init__(self, resolution=(320, 240), framerate=32, format="rgb", **kwargs):
        self.width, self.height = resolution
        self.frame = None
        self.should_stop = False
        self.is_stopped = True

        # La camara de un Pi entrega la escena; el frame se rota recien en
        # Camera.read_video_stream (90 + camera_rotation). Pre-rotamos al reves para que
        # los mensajes de texto se lean derechos en la pantalla del dispositivo.
        from seedsigner.models.settings import Settings
        from seedsigner.models.settings_definition import SettingsConstants

        rotation = int(Settings.get_instance().get_value(SettingsConstants.SETTING__CAMERA_ROTATION))
        self._pre_rotation = -(90 + rotation)

        # La pantalla de entropia por imagen no espera ningun QR: quiere una escena, y
        # le damos ruido. No se distingue por resolucion (scan y entropia piden las dos
        # un cuadrado), asi que miramos quien nos esta instanciando.
        self._entropy_mode = any(
            frame.filename.endswith("gui/screens/tools_screens.py")
            for frame in traceback.extract_stack()
        )

        self._path = None
        self._kind = None
        self._payload = None
        self._last_part = 0.0
        self._cached = None
        self._webcam_seq = -1

    def start(self):
        self.is_stopped = False
        if not self._entropy_mode:
            self._load(source.resolve())
        return self

    def _load(self, path):
        self._path = path
        if path is None:
            self._kind, self._payload = "error", "Sin archivos.\nSubi un PSBT en /files"
            return
        try:
            self._kind, self._payload = _load_source(path)
        except Exception as e:
            logger.exception("ssemu: no se pudo leer la fuente de la camara")
            self._kind, self._payload = "error", f"{path.name}: {e}"

    def _content(self, side: int) -> Image.Image:
        if self._entropy_mode:
            return Image.fromarray(
                np.frombuffer(os.urandom(side * side * 3), dtype=np.uint8).reshape(side, side, 3)
            )
        if self._kind == "webcam":
            if self._payload is None:
                return _message_image("Esperando la webcam del navegador...", side)
            return ImageOps.fit(self._payload, (side, side), Image.BILINEAR)
        if self._kind == "image":
            content = self._payload.copy()
            content.thumbnail((side, side))
            frame = Image.new("RGB", (side, side), "white")
            frame.paste(content, ((side - content.width) // 2, (side - content.height) // 2))
            return frame
        if self._kind == "encoder":
            return _qr_image(self._payload.next_part(), side)
        return _message_image(str(self._payload), side)

    def read(self):
        now = time.monotonic()
        if not self._entropy_mode:
            source.mark_read()
            if source.source == "webcam":
                seq, image = source.webcam()
                if self._kind != "webcam" or seq != self._webcam_seq or (image is None) != (self._payload is None):
                    self._kind, self._payload, self._webcam_seq = "webcam", image, seq
                    self._cached = None
                return self._frame(now)
            if self._kind == "webcam":
                self._path = object()  # vuelve del modo webcam: recargar el archivo
        resolved = None if self._entropy_mode else source.resolve()
        if not self._entropy_mode and resolved != self._path:
            # Cambiaron el archivo desde la pagina con la pantalla de Scan abierta:
            # apuntamos la camara al nuevo sin salir y volver a entrar.
            self._load(resolved)
            self._cached = None
        return self._frame(now)

    def _frame(self, now):
        if self._cached is None or now - self._last_part >= PART_INTERVAL:
            side = min(self.width, self.height)
            content = self._content(side).rotate(self._pre_rotation, expand=True)
            frame = Image.new("RGB", (self.width, self.height), "white")
            frame.paste(content, ((self.width - content.width) // 2,
                                  (self.height - content.height) // 2))
            self._cached = np.asarray(frame, dtype=np.uint8)
            self._last_part = now
        return self._cached

    def stop(self):
        self.should_stop = True
        self.is_stopped = True


class PiCameraError(Exception):
    """Lo importa hardware/camera.py para distinguir fallos de conexion de la camara."""


class PiCamera:
    """Modo de un solo frame (entropia por imagen y vista previa de rotacion).

    La entropia sale de os.urandom, no de una escena real: es un simulador, la seed que
    genere no debe usarse nunca con fondos.
    """

    def __init__(self, resolution=(720, 480), framerate=24, **kwargs):
        self.resolution = resolution
        self.framerate = framerate
        self.shutter_speed = 0
        self.exposure_speed = 0
        self.exposure_mode = "auto"
        self.awb_gains = (1.0, 1.0)
        self.awb_mode = "auto"

    def start_preview(self):
        pass

    def capture(self, output, format="jpeg"):
        width, height = self.resolution
        noise = np.frombuffer(os.urandom(width * height * 3), dtype=np.uint8)
        image = Image.fromarray(noise.reshape(height, width, 3))
        image.save(output, format=format.upper())

    def close(self):
        pass
