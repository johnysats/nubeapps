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
la **webcam del navegador**. La pagina manda JPEG de 640x480 a ~6 fps. La camara es *pull* (un
cuadro por pedido), asi que el ultimo pedido dice si el dispositivo esta escaneando: con eso la
pagina apaga la webcam cuando deja de escanear y la vuelve a prender cuando vuelve.

El firmware emulado en QEMU pide ~1 cuadro por segundo: pasarle la webcam tal cual no sirve
para apuntar un QR, y un QR animado no llega nunca. Por eso los cuadros de la webcam pasan por
zbar aca, al ritmo del navegador, y el firmware recibe un QR **limpio** con lo leido, igual que
en el modo archivo: un QR de texto se redibuja, y un UR (animado o no) se junta entero con
`URDecoder` y se vuelve a codificar con partes de `MAX_UR_FRAGMENT`. Mientras se juntan las
partes el firmware recibe blanco: si viera las partes originales empezaria a armar un UR con
otra fragmentacion que la nuestra. Lo que zbar no lee (o no es texto imprimible, como un
Compact SeedQR binario) pasa como cuadro crudo.
"""
import io
import logging
import os
import threading
import time

import qrcode
from PIL import Image
from mnemonic import Mnemonic
from pyzbar import pyzbar
from ur.ur_decoder import URDecoder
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
# Un QR de texto leido por la webcam se le sigue mostrando al firmware este tiempo despues de
# la ultima vez que zbar lo vio: tiene que alcanzar al menos un pedido (~1 por segundo).
TEXT_HOLD = 2.5
# Sin pedidos por este tiempo, la proxima pantalla de escaneo empieza de cero (un UR ya leido
# no se le vuelve a pasar). Mas largo que IN_USE_WINDOW: QEMU a veces tarda mas de 1,5 s.
SESSION_GAP = 5.0


def _decode_qr(image):
    """Los QR de texto imprimible que zbar encuentra en una imagen en grises."""
    texts = []
    for code in pyzbar.decode(image, symbols=[pyzbar.ZBarSymbol.QRCODE]):
        try:
            text = code.data.decode("ascii").strip()
        except UnicodeDecodeError:
            continue  # binario: zbar lo transcodifica, mejor que el firmware vea el cuadro crudo
        if text and text.isprintable():
            texts.append(text)
    return texts


def _ur_scene(ur):
    # El encoder rellena la ultima parte con `append`: el CBOR que devuelve URDecoder es
    # `bytes` y lo hacia reventar, con el firmware viendo blanco para siempre.
    encoder = UREncoder(UR(ur.type, bytearray(ur.cbor)), MAX_UR_FRAGMENT)
    # Una vuelta completa: con fountain codes el firmware necesita al menos las partes puras,
    # y repetirlas en orden alcanza para que arme el mensaje.
    return [encoder.next_part().upper() for _ in range(max(encoder.fountain_encoder.seq_len(), 1))]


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
        self.source = "file"
        self._scene = None  # False: el archivo elegido no se puede mostrar
        self._shown = None  # el _version() del archivo de _scene
        self._webcam = None  # el ultimo cuadro de la webcam, ya en el formato del firmware
        self._webcam_at = 0.0
        self._read_at = 0.0
        self._reset_reading()
        self._lock = threading.Lock()

    def _reset_reading(self):
        """Olvida lo leido de la webcam: otra sesion de escaneo empieza de cero."""
        self._decoder = None  # URDecoder mientras se juntan las partes de un UR
        self._webcam_scene = None  # lo leido, ya listo para redibujarlo limpio
        self._decoded_at = 0.0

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
            self._reset_reading()

    def reading(self):
        """Que se leyo de la webcam: (porcentaje del UR que se esta juntando, si ya hay QR)."""
        with self._lock:
            progress = None
            if self._decoder is not None:
                progress = int(self._decoder.estimated_percent_complete() * 100)
            return progress, self._read_scene(time.monotonic()) is not None

    def _read_scene(self, now):
        """Lo leido de la webcam que todavia vale (con el lock tomado)."""
        if now - self._read_at > SESSION_GAP:
            self._reset_reading()  # una pantalla de escaneo nueva: lo de antes no cuenta
        scene = self._webcam_scene
        if scene is not None and scene.kind == "text" and now - self._decoded_at > TEXT_HOLD:
            scene = self._webcam_scene = None
        return scene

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
                gray = image.convert("L")
        except Exception:  # noqa: BLE001 -- cualquier cosa que Pillow no entienda
            return "JPEG ilegible"
        # zbar sobre el cuadro entero (no el achicado: los UR densos no se leerian), y fuera
        # del lock, que lo comparte el pedido de cuadro del firmware.
        texts = _decode_qr(gray)
        # La pagina ya manda el 4:3 de la camara; el resize es por si no.
        frame = gray.resize(CAMERA_SIZE, Image.BILINEAR).tobytes()
        with self._lock:
            if self.source != "webcam":
                return "la camara no esta en modo webcam"
            self._webcam = None if texts else frame  # con QR leido, el crudo no se usa
            self._webcam_at = time.monotonic()
            for text in texts:
                self._take(text)
        return None

    def _take(self, text):
        """Un QR leido de la webcam (con el lock tomado)."""
        if not text.lower().startswith("ur:"):
            self._decoder = None
            self._webcam_scene = Scene([text], "text")
            self._decoded_at = time.monotonic()
            return
        if self._webcam_scene is not None and self._webcam_scene.kind == "ur":
            return  # ya esta entero: se lo sigue mostrando hasta que termine el escaneo
        if self._decoder is None:
            self._decoder = URDecoder()
        try:
            self._decoder.receive_part(text)
        except Exception:  # noqa: BLE001 -- una parte rota no tiene que tirar el pedido HTTP
            logger.debug("parte UR ilegible", exc_info=True)
            return
        if not self._decoder.is_complete():
            return
        if self._decoder.is_success():
            self._webcam_scene = Scene(_ur_scene(self._decoder.result_message()), "ur")
            logger.info("webcam: UR %s completo", self._webcam_scene.parts[0].split("/")[0])
        else:
            logger.info("webcam: UR fallido: %s", self._decoder.result_error())
        self._decoder = None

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
            return Scene(_ur_scene(UR("crypto-psbt", UR_PSBT(data).to_cbor())), "psbt")

        text = data.decode("utf-8", errors="replace").strip()
        digits = _seedqr_digits(text)
        if digits:
            return Scene([digits], "seedqr")
        return Scene([text], "text")

    def next_frame(self) -> bytes:
        """Un frame de 320x240 en escala de grises, listo para el firmware."""
        # Una excepcion aca (una foto, un texto que no entra en un QR, un base64 roto) cortaba el
        # WebSocket con el firmware esperando su cuadro. Blanco es como enfocar una pared.
        try:
            return self._next_frame()
        except Exception:  # noqa: BLE001
            logger.exception("jxemu: no pude armar el cuadro de %s", self.selected)
            with self._lock:
                if self.source == "file":
                    self._scene = False  # no reintentar en cada cuadro: solo si el archivo cambia
            return _BLANK

    def _next_frame(self) -> bytes:
        with self._lock:
            now = time.monotonic()
            scene = self._read_scene(now)
            self._read_at = now
            if self.source == "webcam":
                if scene is None:
                    fresh = now - self._webcam_at < WEBCAM_STALE
                    usable = fresh and self._webcam and self._decoder is None
                    return self._webcam if usable else _BLANK
            else:
                version = _version(self.resolve())
                if self._scene is None or version != self._shown:
                    self._scene = None  # si el nuevo no se puede leer, no seguir con el viejo
                    self._shown = version
                    self._scene = self._build_scene()
                scene = self._scene
        if not scene:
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
