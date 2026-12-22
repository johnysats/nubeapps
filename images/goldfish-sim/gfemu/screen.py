"""Pantalla: captura la ventana X11 del simulador y la publica para el long-poll.

Como en kern, el firmware de Goldfish es un binario nativo que dibuja (con lv_x11 de
LVGL): no hay un PIL.Image al que engancharse desde adentro. Corre contra un Xvfb y la pantalla
se saca del framebuffer X -- sin VNC, porque una conexion infinita se
atasca en los reverse proxies y deja los clicks encolados detras.
"""
import os
import re
import subprocess
import threading
import time

from PIL import ImageGrab

# Techo de refresco. Alcanza para no perder cuadros del QR animado del PSBT firmado (cada
# uno dura 150-300 ms); la comparacion contra el frame anterior evita publicar (y comprimir)
# lo que el usuario no va a ver.
MAX_FPS = 12

DISPLAY = os.environ.get("GFEMU_DISPLAY", ":99")
WINDOW_NAME = "RP2350 signer (sim)"


class FrameBuffer:
    """Ultimo frame + numero de secuencia, para el long-poll de /frame.jpg."""

    def __init__(self, image):
        self._cond = threading.Condition()
        self._image = image
        self._seq = 0

    def put(self, image):
        with self._cond:
            self._image = image
            self._seq += 1
            self._cond.notify_all()

    def current(self):
        with self._cond:
            return self._seq, self._image

    def wait_for_next(self, last_seq, timeout=5.0):
        """Devuelve (seq, image); si no hubo cambios en `timeout` repite el actual."""
        with self._cond:
            if self._seq == last_seq:
                self._cond.wait(timeout)
            return self._seq, self._image


framebuffer = None
geometry = (0, 0, 0, 0)  # x, y, ancho, alto de la ventana dentro del framebuffer X


def wait_for_window(timeout=30.0):
    """Geometria de la ventana. Sin window manager, X la deja donde la pidio el cliente."""
    global geometry
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            info = subprocess.run(
                ["xwininfo", "-display", DISPLAY, "-name", WINDOW_NAME],
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            info = ""
        match = re.search(
            r"Absolute upper-left X:\s+(-?\d+).*?"
            r"Absolute upper-left Y:\s+(-?\d+).*?"
            r"Width:\s+(\d+).*?Height:\s+(\d+)",
            info,
            re.S,
        )
        if match:
            geometry = tuple(int(value) for value in match.groups())
            return geometry
        time.sleep(0.3)
    raise RuntimeError(f"gfemu: la ventana '{WINDOW_NAME}' no aparecio en {timeout:.0f}s")


def grab():
    x, y, width, height = geometry
    return ImageGrab.grab(bbox=(x, y, x + width, y + height), xdisplay=DISPLAY)


def start():
    global framebuffer
    framebuffer = FrameBuffer(grab())
    return framebuffer


def run(display_alive):
    """Bucle principal: framebuffer X -> frame publicado."""
    previous = None
    while True:
        started = time.monotonic()
        try:
            image = grab()
            # Comparar los bytes es mas barato que codificar un JPEG que nadie pidio: el
            # simulador dibuja continuamente aunque la pantalla no cambie.
            raw = image.tobytes()
            if raw != previous:
                previous = raw
                framebuffer.put(image)
        except OSError as error:  # el servidor X se cae o el simulador se esta reiniciando
            if not display_alive():
                raise SystemExit("gfemu: Xvfb se cayo")  # el restart del compose lo levanta
            print("gfemu: no pude capturar la pantalla:", error)
            time.sleep(1)
        sleep = 1 / MAX_FPS - (time.monotonic() - started)
        if sleep > 0:
            time.sleep(sleep)
