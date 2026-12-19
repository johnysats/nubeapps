"""Control remoto: los toques que llegan por HTTP entran como mouse en el Xvfb.

El simulador de upstream registra el mouse de `lv_x11` como dispositivo de entrada, asi que para
LVGL el mouse *es* la pantalla tactil del dispositivo. No hace falta ningun mock: alcanza con
mover el puntero y apretar el boton dentro de la ventana.
"""
import os
import subprocess
import threading
import time

from gfemu import screen

DISPLAY = os.environ.get("GFEMU_DISPLAY", ":99")
# Duracion minima de una pulsacion. lv_x11 no encola eventos: en cada vuelta de su timer
# (~30 ms) mira el ultimo estado del mouse, asi que un click del navegador -- down y up con
# milisegundos de diferencia -- se veia ya suelto y el toque se perdia entero.
MIN_PRESS = 0.08

_lock = threading.Lock()
_pressed_at = 0.0


def _xdotool(*args):
    try:
        subprocess.run(
            ["xdotool", *args],
            env={**os.environ, "DISPLAY": DISPLAY},
            check=True,
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as error:
        print("gfemu: xdotool fallo:", error)


def touch(relative_x, relative_y, action):
    """La pagina manda la posicion relativa (0..1): el tamano en pantalla depende del zoom.

    `down`/`move`/`up` por separado, no un tap: asi un arrastre en la pagina es un arrastre
    en el dispositivo (el "slide to sign" y el panel de brillo se arrastran) y mantener
    apretado se comporta como mantener apretado.
    """
    x, y, width, height = screen.geometry
    # El puntero se mueve en coordenadas del framebuffer X, no de la ventana.
    position = (
        str(x + min(max(int(relative_x * width), 0), width - 1)),
        str(y + min(max(int(relative_y * height), 0), height - 1)),
    )
    global _pressed_at
    # Un pedido a la vez: el servidor HTTP atiende en paralelo y un `up` no puede adelantarse
    # al `down` que lo precede.
    with _lock:
        if action == "down":
            _xdotool("mousemove", *position, "mousedown", "1")
            _pressed_at = time.monotonic()
        elif action == "move":
            _xdotool("mousemove", *position)
        elif action == "up":
            held = time.monotonic() - _pressed_at
            if held < MIN_PRESS:
                time.sleep(MIN_PRESS - held)
            _release(position, x, y, width, height)


def _release(position, x, y, width, height):
    # Despues de soltar, el puntero se va a la esquina de abajo a la derecha: el sim dibuja un
    # punto donde esta el mouse (para ver el dedo en su ventana de escritorio) y quedaria
    # encima de la UI. Fuera de la ventana no sirve: sin boton apretado X no le manda el
    # movimiento, y el punto se queda donde fue el ultimo toque.
    _xdotool("mousemove", *position, "mouseup", "1",
             "mousemove", str(x + width - 1), str(y + height - 1))
