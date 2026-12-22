"""Shim que corre el simulador de Specter DIY headless y lo sirve por web.

Upstream ya trae el simulador (`make unix`): el mismo firmware sobre el port unix de
MicroPython, en una ventana SDL de 480x800 con el mouse como pantalla tactil. El lector de QR
del dispositivo es un modulo serie, y el simulador lo expone como un socket TCP. spemu solo
agrega lo que hace falta para servirlo en Umbrel, sin tocar upstream:

    boot.py     lo que ejecuta MicroPython: cierra los sockets a localhost y arranca main
    device.py   el proceso del simulador, y lo que cuenta por stdout
    screen.py   la ventana capturada del Xvfb y publicada por long-poll
    remote.py   los toques de la pagina, que entran como mouse (para LVGL eso es el tactil)
    scanner.py  el lector de QR: un archivo de /files o la webcam del navegador
    signed.py   el PSBT firmado que se muestra como QR, guardado en /files
    webui.py    el servidor HTTP y la carcasa
"""
