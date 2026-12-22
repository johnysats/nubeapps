"""El proceso del simulador: arrancarlo y "desenchufarlo".

Goldfish no guarda nada: la seed vive en RAM y desenchufar el cable la borra. En el
simulador eso es matar el proceso y arrancar otro, que es lo que hace el boton Desenchufar.
Si el firmware termina solo (Restart into the bootloader es un `exit(0)` en el sim), el
supervisor lo relanza: para el usuario es volver a enchufarlo.
"""
import logging
import os
import signal
import subprocess
import threading
import time

logger = logging.getLogger(__name__)

BINARY = "/usr/local/bin/goldfish_simulator"
DISPLAY = os.environ.get("GFEMU_DISPLAY", ":99")


class Device:
    def __init__(self, camera_path):
        self.camera_path = camera_path
        self._process = None
        self._lock = threading.Lock()
        # Parar y arrancar van juntos: con dos pedidos a la vez quedaban dos firmwares vivos.
        self._transition = threading.Lock()

    def start(self):
        with self._lock:
            self._process = subprocess.Popen(
                [BINARY],
                env={**os.environ, "DISPLAY": DISPLAY, "SIM_CAMERA": self.camera_path},
            )
        return self._process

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

    def unplug(self):
        """Lo mismo que sacar el cable: la seed y todo lo cargado se pierden."""
        with self._transition:
            self.stop()
            self.start()

    def watch(self):
        while True:
            with self._lock:
                process = self._process
            if process is None:
                time.sleep(0.5)
                continue
            code = process.wait()
            time.sleep(0.5)
            with self._transition:
                # Si lo paramos nosotros (desenchufar), start() ya puso el nuevo.
                if self._process is not process:
                    continue
                logger.warning("gfemu: el firmware termino con codigo %s, rearrancando", code)
                self.start()


device = None


def start(camera_path):
    global device
    device = Device(camera_path)
    device.start()
    threading.Thread(target=device.watch, daemon=True).start()
    return device
