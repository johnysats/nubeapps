# Lo que ejecuta MicroPython (no CPython) en lugar del simulate.py de upstream.
#
# El firmware ya va congelado en el binario. Lo unico que se agrega es cerrar los sockets del
# simulador a localhost: upstream escucha en 0.0.0.0, y en Umbrel todas las apps comparten una
# red. El 22849 es el lector de QR, el 8787 maneja la interfaz entera (para tests) y el 8789 es
# el USB: ninguno tiene autenticacion.
import sys

# Los modulos congelados se buscan en "", que MicroPython saca del path al correr un script. Y
# la carpeta de este archivo se va: sus .py son de CPython y taparian a los del firmware.
sys.path[:] = [""]

import socket

import tcphost


class LocalSocket:
    def __getattr__(self, name):
        return getattr(socket, name)

    def getaddrinfo(self, host, port):
        return socket.getaddrinfo("127.0.0.1", port)


tcphost.socket = LocalSocket()

import main

main.main()
