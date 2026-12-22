#!/usr/bin/env python3
"""Punto de entrada del contenedor: arranca el simulador de Specter DIY headless.

Xvfb -> firmware (SDL) -> captura de la ventana -> HTTP. Los toques vuelven por el mismo
camino como eventos de mouse, que es lo que LVGL ya trata como pantalla tactil.
"""
import logging
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from spemu import device, scanner, screen, signed, webui  # noqa: E402

HELP_DIR = "/app/help"
# La MicroSD del dispositivo, que es tambien lo que muestra /files.
FILES_DIR = os.path.join(device.DATA_DIR, "sd")
DISPLAY = os.environ.get("SPEMU_DISPLAY", ":99")
PORT = int(os.environ.get("SPEMU_PORT", "6080"))
# Mas grande que la ventana de 480x800: sin window manager X la deja donde la pidio el
# cliente, y una ventana pegada al borde saldria cortada.
SCREEN_SIZE = "640x960x24"


def seed_help():
    """LEEME + seed de ejemplo la primera vez: una carpeta vacia no dice como se usa.

    Solo si no hay ningun archivo, asi que si el usuario ya guardo lo suyo (o borro el LEEME)
    no vuelve a aparecer.
    """
    try:
        os.makedirs(FILES_DIR, exist_ok=True)
        if any(not name.startswith(".") for name in os.listdir(FILES_DIR)):
            return
        for name in os.listdir(HELP_DIR):
            shutil.copyfile(os.path.join(HELP_DIR, name), os.path.join(FILES_DIR, name))
    except OSError as error:
        logging.warning("spemu: no pude dejar la ayuda en /files: %s", error)


def start_xvfb():
    # Un `docker restart` conserva el filesystem del contenedor pero no los procesos: el
    # lock del arranque anterior queda huerfano y Xvfb se niega a usar el display.
    try:
        os.remove(f"/tmp/.X{DISPLAY.lstrip(':')}-lock")
    except OSError:
        pass
    process = subprocess.Popen(
        ["Xvfb", DISPLAY, "-screen", "0", SCREEN_SIZE, "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # El firmware muere si no encuentra el display: se espera a que Xvfb acepte conexiones.
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("spemu: Xvfb no arranco")
        if subprocess.run(["xdpyinfo", "-display", DISPLAY], capture_output=True).returncode == 0:
            return process
        time.sleep(0.1)
    raise RuntimeError(f"spemu: Xvfb no respondio en {DISPLAY}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    seed_help()
    xvfb = start_xvfb()
    reader = scanner.init(FILES_DIR)
    output = signed.init(
        FILES_DIR, lambda: "webcam" if reader.source == "webcam" else reader.selected
    )
    device.start(reader.trigger, output.line)
    screen.wait_for_window()
    screen.start()
    webui.start(PORT)
    screen.run(lambda: xvfb.poll() is None)


if __name__ == "__main__":
    main()
