"""El proceso del simulador: arranque, reinicio, reset de fabrica y lo que cuenta por stdout.

El firmware imprime dos cosas que le sirven al shim:

- `Pin ... set to OFF` / `ON`: el gatillo del lector de QR (invertido: OFF es escaneando).
- `QR on screen: ...` y el contenido de cada QR que dibuja.

Esa salida no se copia al log del contenedor: lleva el contenido de los QR, que puede ser una
seed. SPEMU_VERBOSE=1 la muestra, para depurar.
"""
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time

logger = logging.getLogger(__name__)

BINARY = "/usr/local/bin/specter_simulator"
BOOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "boot.py")
DATA_DIR = os.environ.get("SPEMU_DATA_DIR", "/data")
DISPLAY = os.environ.get("SPEMU_DISPLAY", ":99")
VERBOSE = os.environ.get("SPEMU_VERBOSE") == "1"
# La memoria interna del dispositivo. `sd` no esta: es la MicroSD del usuario.
STATE_DIRS = ("flash", "qspi", "ramdisk")

_TRIGGER = re.compile(rb"^Pin \S+ set to (ON|OFF)$")


class Device:
    def __init__(self, on_trigger, on_line):
        self._on_trigger = on_trigger
        self._on_line = on_line
        self._process = None
        self._lock = threading.Lock()
        # Parar y arrancar van juntos: con dos pedidos a la vez quedaban dos firmwares vivos.
        self._transition = threading.Lock()

    def start(self):
        with self._lock:
            self._process = subprocess.Popen(
                [BINARY, BOOT, DATA_DIR],
                cwd="/tmp",
                env={**os.environ, "DISPLAY": DISPLAY, "SDL_VIDEODRIVER": "x11",
                     "SDL_RENDER_DRIVER": "software"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
            )
            threading.Thread(target=self._read, args=(self._process,), daemon=True).start()

    def _read(self, process):
        for raw in process.stdout:
            line = raw.rstrip(b"\r\n")
            if VERBOSE:
                print("specter:", line.decode(errors="replace"))
            try:
                trigger = _TRIGGER.match(line)
                if trigger:
                    self._on_trigger(trigger.group(1) == b"OFF")
                else:
                    self._on_line(line)
            except Exception:  # noqa: BLE001 -- si este hilo muere, el firmware se traba al imprimir
                logger.exception("spemu: fallo procesando la salida del firmware")
        self._on_trigger(False)

    def stop(self):
        with self._lock:
            process = self._process
            self._process = None
        if process is None or process.poll() is not None:
            return
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def restart(self):
        with self._transition:
            self.stop()
            self.start()

    def factory_reset(self):
        """Borra la memoria interna y rearranca: el dispositivo vuelve a estrenar."""
        with self._transition:
            self.stop()
            for name in STATE_DIRS:
                shutil.rmtree(os.path.join(DATA_DIR, name), onexc=self._reset_error)
            self.start()

    @staticmethod
    def _reset_error(_function, path, error):
        # En Umbrel ramdisk es un tmpfs: se vacia, pero el punto de montaje no se puede borrar.
        if not isinstance(error, FileNotFoundError) and not os.path.ismount(path):
            logger.error("spemu: el reset no pudo borrar %s: %s", path, error)

    def watch(self):
        """Relanza el firmware si termina solo: su reboot() en el simulador es un sys.exit()."""
        while True:
            with self._lock:
                process = self._process
            if process is None:
                time.sleep(0.5)
                continue
            code = process.wait()
            time.sleep(1)  # si muere al arrancar, no relanzarlo en un bucle apretado
            with self._transition:
                # Si lo paramos nosotros (reinicio, reset), start() ya puso el nuevo.
                if self._process is not process:
                    continue
                logger.info("spemu: el firmware termino con codigo %s, rearrancando", code)
                self.start()


device = None


def start(on_trigger, on_line):
    global device
    device = Device(on_trigger, on_line)
    device.start()
    threading.Thread(target=device.watch, daemon=True).start()
    return device
