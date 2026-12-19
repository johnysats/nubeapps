"""Shim que corre el simulador de escritorio de Goldfish headless y lo sirve por web.

Upstream ya trae el simulador (`firmware/src/sim/`): la misma app del dispositivo en una
ventana X11 de 240x320, con el mouse como pantalla tactil y una camara que "ve" un archivo de
imagen. gfemu solo agrega lo que hace falta para servirlo en Umbrel, sin tocar upstream:

    device.py   el proceso del simulador: arranque y "desenchufar" (rearrancar sin memoria)
    screen.py   la ventana capturada del Xvfb y publicada por long-poll
    remote.py   los toques de la pagina, que entran como mouse (para LVGL eso es el tactil)
    camera.py   la camara virtual: un archivo de /files convertido en la imagen que ve el sim
    readout.py  el QR que muestra la pantalla (PSBT firmado, xpub), leido y guardado en /files
    webui.py    el servidor HTTP y la carcasa
"""
