"""El lector de QR del dispositivo, alimentado con un archivo de /files o con la webcam.

Specter DIY no tiene una camara que vea imagenes: tiene un modulo lector que le manda por
puerto serie el contenido de cada QR, terminado en `\\r\\n`. El simulador expone ese puerto en
un socket TCP, asi que aca no se dibuja ningun QR: se manda el contenido.

| Archivo | Que le llega al dispositivo |
|---|---|
| PSBT (binario o base64) | base64, en partes `pMofN` si es largo |
| cualquier otro | el contenido tal cual (palabras, digitos de un SeedQR, descriptor) |

Con la **webcam** del navegador la pagina manda JPEG, se leen aca y lo leido va al dispositivo
sin tocar: un QR animado lo junta el firmware, igual que con el lector de verdad.

El gatillo del lector (ver device.py) dice cuando el dispositivo escanea. Tambien marca el
ritmo: con un QR animado el firmware lo suelta y lo vuelve a apretar despues de cada parte. Hay
que esperar esa senal, porque lee todo lo que haya en el puerto de una vez y dos partes juntas
serian una parte rota.
"""
import base64
import io
import logging
import os
import socket
import threading
import time

import zxingcpp
from PIL import Image

logger = logging.getLogger(__name__)

PORT = 22849  # b"YA" como numero: asi elige el puerto el mock de pyb.UART
EOL = b"\r\n"
PART_LEN = 300  # caracteres de base64 por parte: lo mismo que usa el firmware en los suyos
# Entre partes el gatillo se suelta ~30 ms: solo si queda suelto mas que esto dejo de escanear.
RELEASE_GRACE = 0.4
# Sin senal del firmware en este tiempo, se vuelve a mandar lo mismo.
RESEND = 4.0

# Cuadros de la webcam del navegador: lo que se acepta. Un JPEG de 800x600 pesa 40-100 KB.
WEBCAM_MAX_BYTES = 1 << 20
WEBCAM_MAX_SIDE = 1280
WEBCAM_STALE = 2.0
# Lo ultimo leido por la webcam deja de valer: ya no esta delante de la camara.
READ_HOLD = 1.0
SOURCES = ("file", "webcam")


def payloads_for(data):
    """El contenido de un archivo, partido en los QR que se le muestran al dispositivo."""
    if data[:5] == b"psbt\xff":
        data = base64.b64encode(data)
    data = data.strip()
    if data[:6] != b"cHNidP":
        return [data] if data else []
    data = b"".join(data.split())  # hay quien guarda el base64 cortado en renglones
    total = -(-len(data) // PART_LEN)
    if total == 1:
        return [data]
    return [
        b"p%dof%d %s" % (i + 1, total, data[i * PART_LEN:(i + 1) * PART_LEN])
        for i in range(total)
    ]


class Scanner:
    def __init__(self, directory):
        self.directory = directory
        self.selected = ""
        self.source = "file"
        self._cond = threading.Condition()
        self._pressed = False  # el gatillo del lector
        self._presses = 0  # cuantas veces se apreto: cada una es "listo para otro QR"
        self._released_at = 0.0
        self._webcam_at = 0.0
        self._read = None  # lo ultimo que leyo la webcam
        self._read_at = 0.0

    # --- lo que cuenta el firmware ---

    def trigger(self, pressed):
        with self._cond:
            if pressed and not self._pressed:
                self._presses += 1
            elif not pressed and self._pressed:
                self._released_at = time.monotonic()
            self._pressed = pressed
            self._cond.notify_all()

    def _scanning(self):
        return self._pressed or time.monotonic() - self._released_at < RELEASE_GRACE

    def scanning(self):
        with self._cond:
            return self._scanning()

    # --- que se le muestra ---

    def list_files(self):
        try:
            return sorted(
                name for name in os.listdir(self.directory)
                if not name.startswith(".") and os.path.isfile(os.path.join(self.directory, name))
            )
        except OSError:
            return []

    def select(self, name):
        # Solo el nombre: viene del navegador, y un "../" sacaria al lector de la carpeta.
        with self._cond:
            self.selected = os.path.basename(name or "")
            self.source = "file"
            self._cond.notify_all()

    def set_source(self, source):
        if source not in SOURCES:
            raise ValueError(source)
        with self._cond:
            self.source = source
            self._webcam_at = 0.0
            self._read = None
            self._cond.notify_all()

    def webcam_live(self):
        with self._cond:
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
        codes = zxingcpp.read_barcodes(gray, formats=zxingcpp.BarcodeFormat.QRCode)
        with self._cond:
            if self.source != "webcam":
                return "la camara no esta en modo webcam"
            self._webcam_at = time.monotonic()
            if codes and codes[0].bytes:
                self._read = bytes(codes[0].bytes)
                self._read_at = self._webcam_at
                self._cond.notify_all()
        return None

    def _next_payload(self, sent, index):
        """Lo proximo a mandar (con el lock tomado), o None si no hay nada nuevo."""
        if self.source == "webcam":
            fresh = time.monotonic() - self._read_at < READ_HOLD
            return self._read if fresh and self._read != sent else None
        if not self.selected:
            return None
        try:
            with open(os.path.join(self.directory, self.selected), "rb") as handle:
                parts = payloads_for(handle.read())
        except (OSError, ValueError):  # ValueError: un nombre con un byte nulo
            return None
        return parts[index % len(parts)] if parts else None

    # --- el cable serie ---

    def run(self):
        while True:
            with self._cond:
                self._cond.wait_for(self._scanning)
            try:
                self._session()
            except Exception:  # noqa: BLE001 -- sin este hilo no se escanea mas nada
                logger.exception("spemu: fallo el lector de QR")
                time.sleep(1)

    def _session(self):
        """Una pantalla de escaneo, desde que se abre hasta que el firmware suelta el gatillo."""
        index = 0
        sent = None
        while True:
            with self._cond:
                if not self._scanning():
                    return
                payload = self._next_payload(sent, index) if self._pressed else None
                if payload is None:
                    self._cond.wait(0.1)
                    continue
                presses = self._presses
            try:
                with socket.create_connection(("127.0.0.1", PORT), timeout=2) as uart:
                    uart.sendall(payload + EOL)
            except OSError as error:
                logger.warning("spemu: el lector de QR no responde: %s", error)
                time.sleep(1)
                continue
            sent = payload
            with self._cond:
                accepted = self._cond.wait_for(
                    lambda: self._presses != presses or not self._scanning(), RESEND
                )
            if accepted:
                index += 1
            else:
                sent = None


scanner = None


def init(directory):
    global scanner
    scanner = Scanner(directory)
    threading.Thread(target=scanner.run, daemon=True).start()
    return scanner
