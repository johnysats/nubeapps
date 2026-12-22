"""El QR que muestra la pantalla, leido y guardado en /files.

Goldfish no tiene MicroSD ni USB: lo que sale del dispositivo (el PSBT firmado, la clave
publica de Connect wallet, una direccion) sale solo como QR en la pantalla, animado en UR si
no entra en uno. En el dispositivo real eso lo lee la webcam de la billetera; aca la misma
pantalla ya esta en el servidor, asi que el boton "Guardar el QR de la pantalla" la lee con
zbar, rearma el UR (fountain incluido) y deja el resultado en la carpeta compartida.
"""
import logging
import os
import threading
import time

from PIL import Image
from pyzbar import pyzbar
from ur.ur_decoder import URDecoder
from urtypes.bytes import Bytes as UR_Bytes
from urtypes.crypto import PSBT as UR_PSBT

from gfemu import screen

logger = logging.getLogger(__name__)

TIMEOUT = 45.0
# zbar lee mejor un QR con modulos de varios pixeles: la pantalla es de 240x320.
SCALE = 3


def decode(image):
    """Textos de los QR que hay en una captura de la pantalla."""
    big = image.convert("L").resize((image.width * SCALE, image.height * SCALE), Image.NEAREST)
    return [code.data.decode("utf-8", errors="replace") for code in pyzbar.decode(big, symbols=[pyzbar.ZBarSymbol.QRCODE])]


def _free_name(directory, name):
    stem, suffix = os.path.splitext(name)
    candidate, n = name, 1
    while os.path.exists(os.path.join(directory, candidate)):
        n += 1
        candidate = f"{stem}-{n}{suffix}"
    return candidate


class Readout:
    def __init__(self, directory):
        self.directory = directory
        self.status = ""
        self.saved = ""
        self.busy = False
        self._lock = threading.Lock()

    def state(self):
        with self._lock:
            return {"busy": self.busy, "status": self.status, "saved": self.saved}

    def _set(self, status, saved=None):
        with self._lock:
            self.status = status
            if saved is not None:
                self.saved = saved

    def start(self, source_name):
        with self._lock:
            if self.busy:
                return False
            self.busy = True
            self.saved = ""
        threading.Thread(target=self._run, args=(source_name,), daemon=True).start()
        return True

    def _run(self, source_name):
        try:
            self._read(source_name)
        except Exception as error:  # noqa: BLE001 -- un fallo aca no puede tumbar el servidor
            logger.exception("gfemu: fallo la lectura del QR de la pantalla")
            self._set(f"No pude leer el QR: {error}")
        finally:
            with self._lock:
                self.busy = False

    def _read(self, source_name):
        self._set("Buscando un QR en la pantalla...")
        decoder = None
        seq = -1
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            seq, image = screen.framebuffer.wait_for_next(seq, timeout=1.0)
            for text in decode(image):
                if not text.lower().startswith("ur:"):
                    self._save_text(text)
                    return
                if decoder is None:
                    decoder = URDecoder()
                decoder.receive_part(text)
                if decoder.is_complete():
                    self._save_ur(decoder, source_name)
                    return
                self._set(f"Leyendo el QR animado: {int(decoder.estimated_percent_complete() * 100)}%")
        self._set("No encontré un QR en la pantalla. Abrí la pantalla que lo muestra y volvé a probar.")

    def _write(self, name, data):
        name = _free_name(self.directory, name)
        path = os.path.join(self.directory, name)
        with open(path, "wb") as handle:
            handle.write(data)
        logger.info("gfemu: guardado %s (%d bytes)", name, len(data))
        self._set(f"Guardado en /files como {name}", saved=name)

    def _save_ur(self, decoder, source_name):
        if not decoder.is_success():
            self._set(f"El QR animado llegó dañado: {decoder.result_error()}")
            return
        result = decoder.result_message()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if result.type == "crypto-psbt":
            data = UR_PSBT.from_cbor(result.cbor).data
            stem = os.path.splitext(source_name)[0] if source_name else ""
            self._write(f"{stem}-signed.psbt" if stem else f"goldfish-{stamp}-signed.psbt", data)
        elif result.type == "bytes":
            self._write(f"goldfish-{stamp}.txt", UR_Bytes.from_cbor(result.cbor).data)
        else:
            self._write(f"goldfish-{stamp}.{result.type}.cbor", result.cbor)

    def _save_text(self, text):
        self._write(f"goldfish-qr-{time.strftime('%Y%m%d-%H%M%S')}.txt", text.encode() + b"\n")


readout = None


def init(directory):
    global readout
    readout = Readout(directory)
    return readout
