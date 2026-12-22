"""Camara virtual: un archivo de /files convertido en la imagen que "ve" el simulador.

El simulador de upstream ya tiene camara de archivo: lee la imagen de `$SIM_CAMERA` y la
vuelve a cargar cuando le cambia el mtime (`platform_camera_frame()` en
`firmware/src/sim/main.cpp`). gfemu solo traduce "el archivo que elegiste en la pagina" a esa
imagen, en el formato que el firmware espera:

| Archivo | Que se le muestra |
|---|---|
| PSBT (binario o base64) | UR `crypto-psbt` animado, una parte por cuadro (BBQr no lo acepta) |
| texto de 12 o 24 palabras BIP39 | SeedQR estandar (4 digitos por palabra) |
| texto corto (direccion, xpub) | un QR con el texto tal cual |
| texto largo (descriptor multisig) | UR `bytes` animado |
| imagen (foto de las palabras escritas, un QR) | la imagen tal cual: el sim la encuadra |

Con la pagina abierta por HTTPS hay una segunda fuente: la **webcam del navegador**. La pagina
manda cuadros JPEG de 480x360 (`POST /api/camera/frame`) y se escriben tal cual en la misma
imagen: el sim lee JPEG igual que PNG (stb_image mira el contenido, no la extension). 480x360
y no 240x180: es el tamano de la foto "mas nitida" que el sim recorta al leer palabras
escritas a mano (CAM_ZOOM 2), asi que mandar menos le quitaria detalle a esa lectura.

Dos detalles que no son obvios:

- **El mtime se fuerza a cambiar en cada cuadro.** El sim lo compara en segundos
  (`st_mtime`), y las partes de un QR animado cambian cada 200 ms: con el mtime real, cuatro
  de cada cinco cuadros no se cargarian nunca. Lo unico que mira es que sea distinto.
- **La vista de la camara es de 240x180 en grises**, la del board. El QR se dibuja ya a ese
  tamano con modulos de un numero entero de pixeles: si lo reescala el `fit()` del sim, los
  modulos quedan de distinto ancho y quirc falla de a ratos.
- **Se sabe si el sim esta mirando la camara por el atime.** `platform_camera_frame()` solo
  corre con una pantalla de escaneo abierta, y solo abre la imagen cuando le cambio el mtime.
  Cada cuadro se escribe con atime == mtime (ficticio, de 1970), y el tmpfs es `relatime`:
  si el sim lo lee, el atime salta a la hora real. Con eso la pagina apaga la webcam del
  navegador cuando el dispositivo deja de escanear (si no, la luz de la camara queda prendida)
  y la vuelve a prender sola: mientras no llegan cuadros se publica uno de espera cada medio
  segundo, y si el sim lo lee es que volvio a escanear.
"""
import base64
import binascii
import io
import logging
import os
import threading
import time
from pathlib import Path

import qrcode
from mnemonic import Mnemonic
from PIL import Image, ImageDraw
from ur.ur import UR
from ur.ur_encoder import UREncoder
from urtypes.bytes import Bytes as UR_Bytes
from urtypes.crypto import PSBT as UR_PSBT

logger = logging.getLogger(__name__)

# La vista de la camara del board (FIT_W x FIT_H en firmware/src/sim/fit.h).
FRAME_SIZE = (240, 180)
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
# Bytes por parte del UR. Con ~120 el QR queda en version 8-9 (49-53 modulos) y entra a 3 px
# por modulo en los 180 px de alto. El firmware acepta hasta 128 partes (UR_MAX_FRAGMENTS),
# asi que en un PSBT grande la parte crece para no pasarse.
UR_FRAGMENT = 120
UR_MAX_PARTS = 120
# Texto que entra en un QR estatico legible a esta resolucion.
MAX_STATIC_TEXT = 150
# Un dispositivo real anima a ~5 cuadros por segundo; el escaner del sim no sigue mucho mas.
PART_INTERVAL = 0.2
# Cuadros de la webcam: lo que se acepta del navegador. Un JPEG de 480x360 pesa 20-60 KB.
WEBCAM_MAX_BYTES = 1 << 20
WEBCAM_MAX_SIDE = 1280
# Sin cuadros nuevos en este tiempo (webcam en pausa, pestana cerrada o en segundo plano) se
# publica la imagen de espera: si no, el sim seguiria viendo el ultimo cuadro congelado.
WEBCAM_STALE = 2.0
SOURCES = ("file", "webcam")
# El sim esta escaneando si leyo la imagen hace menos que esto. Lee cada cuadro nuevo apenas
# cambia el mtime, asi que con cuadros a 2-6 por segundo esto alcanza con margen.
IN_USE_WINDOW = 1.5
# Sin cuadros de la webcam, cada cuanto se le cambia la imagen de espera para ver si la lee.
PROBE_INTERVAL = 0.5


def _is_psbt(data: bytes) -> bool:
    return data[:5] == b"psbt\xff" or data.lstrip()[:6] == b"cHNidP"


def _seedqr_digits(text: str):
    """Indices BIP39 en 4 digitos (SeedQR estandar), o None si no es un mnemonico."""
    words = text.split()
    if len(words) not in (12, 24):
        return None
    wordlist = Mnemonic("english").wordlist
    try:
        return "".join(f"{wordlist.index(word.lower()):04d}" for word in words)
    except ValueError:
        return None


def _ur_parts(ur_type, cbor, size):
    fragment = max(UR_FRAGMENT, -(-size // UR_MAX_PARTS))
    encoder = UREncoder(UR(ur_type, cbor), fragment)
    return [encoder.next_part().upper() for _ in range(max(encoder.fountain_encoder.seq_len(), 1))]


def scene_for(path):
    """(lista de imagenes 240x180 en grises, descripcion corta) para un archivo."""
    name = os.path.basename(path)
    if os.path.splitext(name)[1].lower() in IMAGE_SUFFIXES:
        # La foto va entera: el sim la encuadra en la vista de la camara como lo haria el board.
        return [Image.open(path).convert("L")], "imagen"

    with open(path, "rb") as handle:
        data = handle.read()

    if _is_psbt(data):
        if data[:5] != b"psbt\xff":
            # Los exportadores cortan el base64 en lineas de 64: sin los blancos.
            try:
                data = base64.b64decode(b"".join(data.split()), validate=True)
            except binascii.Error:
                return [_message(f"{name}: base64 invalido")], "error"
        parts = _ur_parts("crypto-psbt", UR_PSBT(data).to_cbor(), len(data))
        return [_qr(part) for part in parts], f"PSBT, {len(parts)} partes"

    try:
        text = data.decode("utf-8").strip()
    except UnicodeDecodeError:
        return [_message(f"{name}: binario no reconocido")], "error"
    if not text:
        return [_message(f"{name}: esta vacio")], "error"

    digits = _seedqr_digits(text)
    if digits:
        return [_qr(digits)], "SeedQR"
    if len(text) <= MAX_STATIC_TEXT:
        return [_qr(text)], "texto"
    raw = text.encode()
    parts = _ur_parts("bytes", UR_Bytes(raw).to_cbor(), len(raw))
    return [_qr(part) for part in parts], f"texto, {len(parts)} partes"


def _qr(payload):
    """El QR centrado en la vista, con modulos de un numero entero de pixeles."""
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=0)
    code.add_data(payload)
    code.make(fit=True)
    matrix = code.get_matrix()
    modules = len(matrix)
    # Margen claro alrededor: la quiet zone, como el `fit_qr()` del propio sim.
    box = max(1, (FRAME_SIZE[1] - 8) // modules)
    if box < 2:
        logger.warning("gfemu: un QR de %d modulos es demasiado denso para la camara", modules)
    frame = Image.new("L", FRAME_SIZE, 235)
    draw = ImageDraw.Draw(frame)
    left = (FRAME_SIZE[0] - modules * box) // 2
    top = (FRAME_SIZE[1] - modules * box) // 2
    for row, cells in enumerate(matrix):
        for column, dark in enumerate(cells):
            if dark:
                x, y = left + column * box, top + row * box
                draw.rectangle((x, y, x + box - 1, y + box - 1), fill=20)
    return frame


def _message(text):
    """Un cartel en la vista: lo que ve el usuario en el preview de la camara."""
    frame = Image.new("L", FRAME_SIZE, 60)
    draw = ImageDraw.Draw(frame)
    lines, line = [], ""
    for word in text.split():
        if len(line) + len(word) + 1 > 34:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    lines.append(line)
    y = FRAME_SIZE[1] // 2 - len(lines) * 7
    for line in lines:
        draw.text((10, y), line, fill=230)
        y += 14
    return frame


def _version(path):
    """Cambia si el archivo es otro, o el mismo con contenido nuevo (resubido desde /files)."""
    try:
        return path and (path, os.path.getmtime(path), os.path.getsize(path))
    except OSError:  # borrado justo ahora
        return None


class Camera:
    """A que archivo apunta la camara, y el cuadro que se le publica al sim."""

    def __init__(self, directory, path):
        self.directory = directory
        self.path = path  # el $SIM_CAMERA del simulador
        self.selected = ""
        self.description = ""
        self._frames = []
        self._shown = None  # el _version() del archivo de _frames
        self._index = 0
        self._stamp = 1_000_000  # mtime ficticio: solo tiene que cambiar en cada cuadro
        self._lock = threading.Lock()
        self.source = "file"
        self._webcam_at = 0.0  # cuando llego el ultimo cuadro de la webcam (monotonic)
        self._read_at = 0.0  # cuando se vio por ultima vez que el sim leyo la imagen
        self._probe_at = 0.0
        self._write_lock = threading.Lock()  # escriben el hilo de los cuadros y el del HTTP

    def list_files(self):
        """Nombres de la carpeta, del mas reciente al mas viejo."""
        try:
            names = [
                name for name in os.listdir(self.directory)
                if not name.startswith(".") and os.path.isfile(os.path.join(self.directory, name))
            ]
        except OSError:
            return []

        def mtime(name):  # el archivo puede desaparecer desde /files entre el listado y el orden
            try:
                return os.path.getmtime(os.path.join(self.directory, name))
            except OSError:
                return 0.0

        return sorted(names, key=mtime, reverse=True)

    def select(self, name):
        # Solo el nombre: el `file=` viene del navegador y un "../" o una ruta absoluta
        # sacaria la camara de la carpeta compartida.
        self._load(os.path.basename(name or ""))

    def _load(self, name, reload=False):
        path = os.path.join(self.directory, name) if name else ""
        version = _version(path)
        # Nada de lo que pase aca puede tumbar el servidor: un archivo borrado a mitad, una
        # imagen corrupta o un texto que no entra en un QR son un cartel en la camara.
        try:
            if not name:
                frames, description = [], ""
            elif not os.path.isfile(path):
                frames, description = [_message(f"{name} ya no esta en /files")], "error"
            else:
                frames, description = scene_for(path)
        except Exception as error:  # noqa: BLE001
            logger.exception("gfemu: no pude armar la escena de %s", name)
            frames, description = [_message(f"{name}: {error}")], "error"
        with self._lock:
            if reload and (self.source != "file" or self.selected != name):
                return  # mientras se releia eligieron otra cosa
            # Elegir un archivo es apuntar la camara a el: vuelve a la fuente archivo.
            self.source = "file"
            self.selected = name
            self.description = description
            self._frames = frames
            self._shown = version
            self._index = 0
        self._publish()

    def set_source(self, source):
        if source not in SOURCES:
            raise ValueError(source)
        if source == "file":
            self.select(self.selected)
            return
        with self._lock:
            self.source = "webcam"
            self._frames = []
            self._webcam_at = 0.0
            self._probe_at = 0.0
        self._probe()  # hasta que llegue el primer cuadro, la imagen de espera

    def camera_in_use(self):
        """Si el sim esta en una pantalla de escaneo (leyo la imagen hace poco)."""
        self._note_read()
        with self._lock:
            return time.monotonic() - self._read_at < IN_USE_WINDOW

    def _note_read(self):
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return
        if st.st_atime > st.st_mtime:  # se escribio con atime == mtime: el sim la leyo
            with self._lock:
                self._read_at = time.monotonic()

    def _probe(self):
        """La imagen de espera de la webcam: si el sim la lee, esta escaneando."""
        with self._lock:
            self._stamp += 1
            stamp = self._stamp
            self._probe_at = time.monotonic()
        frame = _message("Encendiendo la webcam...")
        self._write(stamp, lambda temporary: frame.save(temporary, format="PNG"))

    def webcam_live(self):
        with self._lock:
            return self.source == "webcam" and time.monotonic() - self._webcam_at < WEBCAM_STALE

    def webcam_frame(self, data):
        """Un cuadro de la webcam del navegador. Devuelve un error, o None si se publico.

        El cuerpo viene del navegador: se acepta solo un JPEG chico, y se le leen las
        dimensiones antes de pasarselo al sim, que lo decodifica con stb_image.
        """
        if len(data) > WEBCAM_MAX_BYTES:
            return "cuadro demasiado grande"
        if data[:3] != b"\xff\xd8\xff":
            return "no es un JPEG"
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.format != "JPEG" or max(image.size) > WEBCAM_MAX_SIDE:
                    return "JPEG fuera de tamano"
        except Exception:  # noqa: BLE001 -- cualquier cosa que Pillow no entienda
            return "JPEG ilegible"
        with self._lock:
            if self.source != "webcam":
                return "la camara no esta en modo webcam"
            self._webcam_at = time.monotonic()
            self._stamp += 1
            stamp = self._stamp
        self._write(stamp, lambda temporary: Path(temporary).write_bytes(data))
        return None

    def _cover(self):
        """Sin imagen el sim no ve nada: es una camara tapada, no un error."""
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass

    def _write(self, stamp, save):
        with self._write_lock:
            self._note_read()  # antes de pisarla: si leyo esta imagen, se pierde al reemplazarla
            temporary = self.path + ".tmp"
            save(temporary)
            os.utime(temporary, (stamp, stamp))
            # El rename es atomico: el sim nunca lee una imagen a medio escribir.
            os.replace(temporary, self.path)

    def _publish(self):
        with self._lock:
            if not self._frames:
                frame = None
            else:
                frame = self._frames[self._index % len(self._frames)]
                self._index += 1
            self._stamp += 1
            stamp = self._stamp
        if frame is None:
            self._cover()
            return
        self._write(stamp, lambda temporary: frame.save(temporary, format="PNG"))

    def run(self):
        while True:
            time.sleep(PART_INTERVAL)
            now = time.monotonic()
            with self._lock:
                animated = len(self._frames) > 1
                selected = self.selected if self.source == "file" else ""
                shown = self._shown
                # Sin cuadros de la webcam (pausada, pestana cerrada): la imagen de espera, que
                # ademas tapa el ultimo cuadro para que el sim no lo siga viendo congelado.
                probe = (self.source == "webcam" and now - self._webcam_at > WEBCAM_STALE
                         and now - self._probe_at >= PROBE_INTERVAL)
            try:
                if probe:
                    self._probe()
                elif selected and _version(os.path.join(self.directory, selected)) != shown:
                    self._load(selected, reload=True)  # lo resubieron con el mismo nombre
                elif animated:
                    self._publish()
            except OSError as error:
                logger.warning("gfemu: no pude publicar el cuadro de la camara: %s", error)


camera = None


def start(directory, run_dir):
    """Arranca el publicador de cuadros y devuelve la ruta que se le pasa al sim."""
    global camera
    os.makedirs(run_dir, exist_ok=True)
    camera = Camera(directory, os.path.join(run_dir, "camera.png"))
    camera.select("")
    threading.Thread(target=camera.run, daemon=True).start()
    return camera.path
