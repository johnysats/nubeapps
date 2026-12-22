"""El PSBT firmado que el dispositivo muestra como QR, guardado en /files.

El dispositivo real solo lo muestra en pantalla para que lo lea la billetera. El simulador
ademas imprime el contenido de cada QR que dibuja, asi que no hay que leer la pantalla. Sale en
el mismo formato en que entro: base64 si se escaneo asi (los archivos de /files), o partes
`UR:CRYPTO-PSBT` si la webcam leyo un UR. El BCUR viejo (`UR:BYTES`) no se guarda.
"""
import base64
import binascii
import logging
import os
import threading

from ur.ur_decoder import URDecoder
from urtypes.crypto import PSBT as UR_PSBT

logger = logging.getLogger(__name__)

SHOWN = b"QR on screen: "
UR_PREFIX = b"UR:CRYPTO-PSBT/"


class Signed:
    def __init__(self, directory, source_name):
        self.directory = directory
        self.saved = ""
        self._source_name = source_name  # funcion: de donde salio lo que se firmo
        self._decoder = None
        self._lock = threading.Lock()

    def line(self, line):
        """Una linea de la salida del firmware."""
        if line.startswith(SHOWN.rstrip()):
            text = line[len(SHOWN):]
            self._decoder = URDecoder()  # un QR nuevo en pantalla: si es un UR, vienen las partes
            if text.startswith(b"cHNidP"):
                try:
                    self._save(base64.b64decode(text, validate=True))
                except binascii.Error:
                    logger.warning("spemu: el QR de la pantalla no es un PSBT entero")
        elif self._decoder is not None and line.upper().startswith(UR_PREFIX):
            self._decoder.receive_part(line.decode("ascii"))
            if self._decoder.is_complete():
                decoder, self._decoder = self._decoder, None
                if decoder.is_success():
                    self._save(UR_PSBT.from_cbor(decoder.result_message().cbor).data)

    def _save(self, data):
        stem = os.path.splitext(self._source_name())[0] or "specter"
        with self._lock:
            name, n = f"{stem}-signed.psbt", 1
            path = os.path.join(self.directory, name)
            while os.path.exists(path):
                # El firmware redibuja el mismo QR varias veces: ese ya esta guardado.
                with open(path, "rb") as handle:
                    if handle.read() == data:
                        self.saved = name
                        return
                n += 1
                name = f"{stem}-signed-{n}.psbt"
                path = os.path.join(self.directory, name)
            # Entero o nada: con el disco lleno quedaria un PSBT cortado con cara de firmado.
            temporary = os.path.join(self.directory, ".signed.tmp")
            with open(temporary, "wb") as handle:
                handle.write(data)
            os.replace(temporary, path)
            self.saved = name
        logger.info("spemu: PSBT firmado en /files: %s", name)


signed = None


def init(directory, source_name):
    global signed
    signed = Signed(directory, source_name)
    return signed
