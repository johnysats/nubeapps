#!/usr/bin/env python3
# Servidor web del simulador en el puerto 6080: la pagina y noVNC (estaticos), la API de la
# camara y el WebSocket del VNC, que se le pasa tal cual a websockify (puerto 6081, solo
# localhost).
#
# Antes websockify servia todo en 6080, pero no tiene donde colgar una API, y la camara por
# webcam necesita recibir cuadros. Poner la API en otro puerto obligaria a tocar el nginx de
# ccq1-web, que comparten ocho apps; asi el ruteo de afuera no cambia.
#
# Tambien corre la camara virtual (qrfeed.run) en un hilo.

import json
import socket
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import qrfeed

PORT = 6080
WEBSOCKIFY = ("127.0.0.1", 6081)
WEB_ROOT = "/usr/share/novnc"


def _pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for sock in (src, dst):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass  # un renglon por cuadro de la webcam taparia los logs del firmware

    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            self._websocket()
        elif urlparse(self.path).path == "/api/state":
            self._json(self._state())
        else:
            super().do_GET()

    def _websocket(self):
        # El pedido de upgrade se reenvia entero y despues los bytes van y vienen sin tocar:
        # el cliente no manda nada hasta recibir el 101, asi que rfile no tiene nada leido.
        try:
            upstream = socket.create_connection(WEBSOCKIFY, timeout=5)
        except OSError:
            self.send_error(502)
            return
        upstream.settimeout(None)
        head = self.requestline + "\r\n"
        head += "".join("%s: %s\r\n" % (k, v) for k, v in self.headers.items()) + "\r\n"
        upstream.sendall(head.encode("latin-1"))
        back = threading.Thread(target=_pipe, args=(upstream, self.connection), daemon=True)
        back.start()
        _pipe(self.connection, upstream)
        back.join()
        upstream.close()
        self.close_connection = True

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        if length > qrfeed.WEBCAM_MAX_BYTES:
            self.close_connection = True  # el cuerpo no se lee: no se puede reusar la conexion
            self._json({"error": "pedido demasiado grande"}, status=413)
            return
        body = self.rfile.read(length)

        if path == "/api/camera/frame":
            # Un cuadro de la webcam del navegador, JPEG crudo (no un formulario).
            error = qrfeed.feed.webcam_frame(body)
            self._json({"error": error} if error else {"ok": True}, status=400 if error else 200)
        elif path == "/api/camera":
            source = (parse_qs(body.decode(errors="replace")).get("source") or [""])[0]
            try:
                qrfeed.feed.set_source(source)
            except ValueError:
                self._json({"error": "fuente desconocida"}, status=400)
                return
            self._json(self._state())
        else:
            self._json({"error": "no existe"}, status=404)

    def _state(self):
        return {
            "source": qrfeed.feed.source,
            "webcam_live": qrfeed.feed.webcam_live(),
            "camera_in_use": qrfeed.feed.camera_in_use(),
        }

    def _json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main():
    threading.Thread(target=qrfeed.run, daemon=True).start()
    server = ThreadingHTTPServer(("", PORT), partial(Handler, directory=WEB_ROOT))
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
