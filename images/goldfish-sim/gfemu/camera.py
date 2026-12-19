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

Dos detalles que no son obvios:

- **El mtime se fuerza a cambiar en cada cuadro.** El sim lo compara en segundos
  (`st_mtime`), y las partes de un QR animado cambian cada 200 ms: con el mtime real, cuatro
  de cada cinco cuadros no se cargarian nunca. Lo unico que mira es que sea distinto.
- **La vista de la camara es de 240x180 en grises**, la del board. El QR se dibuja ya a ese
  tamano con modulos de un numero entero de pixeles: si lo reescala el `fit()` del sim, los
  modulos quedan de distinto ancho y quirc falla de a ratos.
"""
import base64
import binascii
import logging
import os
import threading
import time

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


class Camera:
    """A que archivo apunta la camara, y el cuadro que se le publica al sim."""

    def __init__(self, directory, path):
        self.directory = directory
        self.path = path  # el $SIM_CAMERA del simulador
        self.selected = ""
        self.description = ""
        self._frames = []
        self._index = 0
        self._stamp = 1_000_000  # mtime ficticio: solo tiene que cambiar en cada cuadro
        self._lock = threading.Lock()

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
        name = os.path.basename(name or "")
        path = os.path.join(self.directory, name) if name else ""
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
            self.selected = name
            self.description = description
            self._frames = frames
            self._index = 0
        self._publish()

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
            # Sin archivo el sim no ve nada: es una camara tapada, no un error.
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
            return
        temporary = self.path + ".tmp.png"
        frame.save(temporary, format="PNG")
        os.utime(temporary, (stamp, stamp))
        # El rename es atomico: el sim nunca lee un PNG a medio escribir.
        os.replace(temporary, self.path)

    def run(self):
        while True:
            time.sleep(PART_INTERVAL)
            with self._lock:
                animated = len(self._frames) > 1
            if animated:
                try:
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
