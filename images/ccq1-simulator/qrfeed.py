#!/usr/bin/env python3
# Camara virtual del Q1: por archivos o por la webcam del navegador.
#
# El escaner simulado del firmware (unix/variant/sim_scanner.py) no abre ninguna camara:
# mientras la pantalla de escaneo esta abierta hace polling de work/qrdata.txt y toma cada
# linea del archivo como un QR ya decodificado. Este modulo traduce dos cosas a ese archivo:
#
# - "el usuario solto un archivo en la carpeta QR-Camara de la MicroSD" (fuente "file"), asi
#   el flujo por QR se hace desde /files igual que el de la MicroSD. Como el firmware recibe
#   el contenido ya decodificado, no hay limite de tamano ni hace falta partirlo en BBQr.
# - los cuadros de la webcam del navegador (fuente "webcam", solo por HTTPS): cada cuadro se
#   pasa por zbar y cada QR nuevo se escribe como una linea.
#
# Decisiones que no son obvias:
#
# - sim_scanner.py compara el mtime en segundos y por igualdad contra el que vio la ultima
#   vez: cada escritura tiene que dejar un mtime distinto al anterior, o se pierde.
# - Se sabe si el dispositivo esta escaneando por el atime: el firmware solo abre el archivo
#   (y solo cuando cambio el mtime) con la pantalla de escaneo abierta. Cada escritura deja
#   atime = 0, y si el firmware lo lee el atime salta a la hora real (relatime). Con la fuente
#   webcam, mientras no hay QR que entregar se escribe un archivo vacio por segundo (el
#   firmware no hace nada con cero lineas) para seguir sabiendolo: con eso la pagina apaga la
#   webcam del navegador cuando el dispositivo deja de escanear y la vuelve a prender sola.
# - Una escritura no se pisa hasta que el firmware la leyo (o paso un segundo, y entonces no
#   esta escaneando): si dos llegaran dentro de su polling de 250 ms, la primera se perderia.

import base64
import io
import os
import sys
import threading
import time

from PIL import Image
from pyzbar import pyzbar

WORK = os.environ.get("QRFEED_WORK", "/sim/firmware/unix/work")
WATCH_DIR = os.path.join(WORK, "MicroSD", "QR-Camara")
OUT = os.path.join(WORK, "qrdata.txt")   # nombre fijo, lo define sim_scanner.py
SKIP = {"LEEME.txt", "README.txt"}
POLL = 0.2
SOURCES = ("file", "webcam")

# Cuadros de la webcam del navegador: lo que se acepta. Un JPEG de 640x480 pesa 30-80 KB.
WEBCAM_MAX_BYTES = 1 << 20
WEBCAM_MAX_SIDE = 1280
WEBCAM_STALE = 2.0
# El firmware revisa el archivo cada 250 ms; con un sondeo por segundo, 2,5 s sin leerlo
# quiere decir que cerro el escaner.
PROBE_INTERVAL = 1.0
IN_USE_WINDOW = 2.5
# El mismo QR queda delante de la webcam muchos cuadros seguidos: se entrega una vez, y otra
# si sigue a la vista despues de este tiempo, por si el firmware se perdio la primera (las
# partes de un BBQr animado dan la vuelta y vuelven a entrar).
REPEAT_AFTER = 3.0


def log(msg):
    print(">>> qrfeed: %s" % msg, flush=True)


def newest():
    # (nombre, mtime, tamano) del archivo mas reciente de la carpeta, o None si esta vacia
    best = None
    try:
        names = os.listdir(WATCH_DIR)
    except OSError:
        return None
    for name in names:
        if name.startswith(".") or name in SKIP:
            continue
        path = os.path.join(WATCH_DIR, name)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if not os.path.isfile(path):
            continue
        key = (st.st_mtime, name, st.st_size)
        if best is None or key > best[0]:
            best = (key, path)
    return best


def to_lines(data):
    # Cada linea que escribimos es un QR leido. Casi siempre es una sola.
    if data[:5] == b"psbt\xff":
        return [base64.b64encode(data).decode()]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        # binario que no es PSBT: el firmware igual reconoce base64 y hex
        return [base64.b64encode(data).decode()]

    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("#")]
    joined = "".join(lines)
    # Un PSBT en texto suele venir cortado en varias lineas: es un QR solo, no uno por linea.
    if joined.startswith("cHNidP") or joined[:10].lower() == "70736274ff":
        return [joined]
    return lines


class Feed:
    def __init__(self):
        self.source = "file"
        self._lock = threading.Lock()
        self._pending = []          # QR de la webcam que todavia no se escribieron
        self._sent = {}             # QR de la webcam -> cuando se entrego
        self._webcam_at = 0.0
        self._read_at = 0.0
        self._written_at = 0.0
        self._unread = False        # la ultima escritura todavia no la leyo el firmware
        try:
            self._mtime = int(os.stat(OUT).st_mtime)
        except OSError:
            self._mtime = 0

    # --- lo que pide la pagina -----------------------------------------------------------

    def set_source(self, source):
        if source not in SOURCES:
            raise ValueError(source)
        with self._lock:
            self.source = source
            self._pending = []
            self._sent = {}
            self._webcam_at = 0.0

    def webcam_live(self):
        with self._lock:
            return self.source == "webcam" and time.monotonic() - self._webcam_at < WEBCAM_STALE

    def camera_in_use(self):
        """Si el dispositivo esta en la pantalla de escaneo (leyo el archivo hace poco)."""
        self._note_read()
        with self._lock:
            return time.monotonic() - self._read_at < IN_USE_WINDOW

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
            # Con el escaner cerrado lo que se escriba nadie lo lee: no se decodifica, asi un
            # QR que ya estaba a la vista entra apenas se abre el escaner.
            if self._webcam_at - self._read_at >= IN_USE_WINDOW:
                return None
        codes = pyzbar.decode(gray, symbols=[pyzbar.ZBarSymbol.QRCODE])
        with self._lock:
            for code in codes:
                # Una linea por QR: el firmware lee el archivo por lineas.
                text = code.data.decode("utf-8", errors="replace").replace("\r", "").replace("\n", " ").strip()
                if text and text not in self._pending and text not in self._sent:
                    self._pending.append(text)
        return None

    # --- el archivo que lee el firmware --------------------------------------------------

    def _note_read(self):
        try:
            st = os.stat(OUT)
        except OSError:
            return
        if st.st_atime != 0:  # se escribio con atime = 0: el firmware lo abrio
            with self._lock:
                self._unread = False
                self._read_at = time.monotonic()

    def write(self, lines):
        tmp = OUT + ".tmp"
        with open(tmp, "w") as fd:
            fd.write("".join(line + "\n" for line in lines))
        os.replace(tmp, OUT)
        # Distinto del anterior y cerca de la hora real (no hace falta que crezca).
        now = int(time.time())
        with self._lock:
            self._mtime = now if now != self._mtime else now + 1
            os.utime(OUT, (0, self._mtime))
            self._written_at = time.monotonic()
            self._unread = True

    def tick(self):
        """Lo que hace falta con la fuente webcam: entregar QR o sondear el escaner."""
        self._note_read()
        now = time.monotonic()
        with self._lock:
            if self.source != "webcam":
                return
            free = not self._unread or now - self._written_at >= PROBE_INTERVAL
            if not free:
                return
            lines, self._pending = self._pending, []
            if not lines and now - self._written_at < PROBE_INTERVAL:
                return
            self._sent = {text: at for text, at in self._sent.items() if now - at < REPEAT_AFTER}
            self._sent.update((text, now) for text in lines)
        self.write(lines)  # vacio = sondeo
        if lines:
            log("webcam -> %d QR (%d bytes)" % (len(lines), sum(len(x) for x in lines)))


feed = Feed()


def run():
    os.makedirs(WATCH_DIR, exist_ok=True)
    # Lo que ya estaba al arrancar no se escanea: solo lo que el usuario sube ahora.
    seen = newest()
    seen = seen[0] if seen else None

    log("mirando %s" % WATCH_DIR)
    while True:
        time.sleep(POLL)
        try:
            feed.tick()
        except OSError as exc:
            log("no pude escribir %s: %s" % (OUT, exc))

        found = newest()
        if not found or found[0] == seen:
            continue
        seen, path = found

        try:
            with open(path, "rb") as fd:
                data = fd.read()
            lines = to_lines(data)
        except OSError as exc:
            log("no pude leer %s: %s" % (path, exc))
            continue
        if not lines:
            log("%s esta vacio, no hay nada que escanear" % os.path.basename(path))
            continue

        feed.write(lines)
        log("%s -> %d QR (%d bytes)" % (os.path.basename(path), len(lines),
                                        sum(len(x) for x in lines)))


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        sys.exit(0)
