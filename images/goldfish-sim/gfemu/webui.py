"""Carcasa web: la pantalla por long-poll y los controles por POST.

El frame se sirve suelto, uno por pedido: una conexion infinita tipo MJPEG se atasca en los
reverse proxies que haya en el medio y deja los clicks encolados detras. Va en PNG y no en
JPEG: la pantalla es de 240x320 y la pagina la agranda pixel a pixel, donde los artefactos
del JPEG se notan (y ensucian el QR que lee la webcam de quien lo escanee desde el monitor).
"""
import io
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from gfemu import camera, device, filecheck, readout, remote, screen, signedfile

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


def _png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        logger.debug("gfemu-web: " + fmt, *args)

    def handle_one_request(self):
        # La pagina abandona el long-poll cada vez que se recarga o se cambia de pestana; sin
        # esto cada abandono deja un traceback de BrokenPipeError en el log.
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send(self, body: bytes, content_type: str, status=200, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status=200):
        self._send(json.dumps(value).encode(), "application/json", status=status)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            self._send((STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/frame.png":
            # Con ?seq=N espera a que cambie (long-poll de la pagina); sin seq, el actual.
            query = parse_qs(url.query)
            if "seq" in query:
                try:
                    last_seq = int(query["seq"][0])
                except ValueError:
                    last_seq = -1
                seq, image = screen.framebuffer.wait_for_next(last_seq, timeout=1.5)
            else:
                seq, image = screen.framebuffer.current()
            self._send(_png(image), "image/png", headers=[("X-Frame-Seq", str(seq))])
        elif url.path == "/api/state":
            self._json(self._state())
        elif url.path == "/api/signed":
            data = signedfile.read(camera.camera.directory, (parse_qs(url.query).get("file") or [""])[0])
            if data is None:
                self._send(b"not found", "text/plain", status=404)
            else:  # el nombre lo pone la pagina, con el atributo download
                self._send(data, "application/octet-stream", headers=[("Content-Disposition", "attachment")])
        else:
            self._send(b"not found", "text/plain", status=404)

    def do_HEAD(self):
        # Sin esto BaseHTTPRequestHandler responde 501 a cualquier healthcheck con HEAD.
        self._send(b"", "text/html; charset=utf-8")

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        if length > camera.WEBCAM_MAX_BYTES:
            self.close_connection = True  # el cuerpo no se lee: no se puede reusar la conexion
            self._json({"error": "pedido demasiado grande"}, status=413)
            return
        body = self.rfile.read(length)

        if path == "/api/camera/frame":
            # Un cuadro de la webcam del navegador, JPEG crudo (no un formulario).
            error = camera.camera.webcam_frame(body)
            self._json({"error": error} if error else {"ok": True}, status=400 if error else 200)
            return

        form = parse_qs(body.decode(errors="replace"))

        if path == "/api/touch":
            action = (form.get("action") or ["down"])[0]
            if action not in ("down", "move", "up"):
                self._json({"error": "accion desconocida"}, status=400)
                return
            try:
                x = float((form.get("x") or ["0"])[0])
                y = float((form.get("y") or ["0"])[0])
            except ValueError:
                self._json({"error": "coordenadas invalidas"}, status=400)
                return
            remote.touch(x, y, action)
            self._json({"ok": True})
        elif path == "/api/camera":
            source = (form.get("source") or [""])[0]
            if source:
                try:
                    camera.camera.set_source(source)
                except ValueError:
                    self._json({"error": "fuente desconocida"}, status=400)
                    return
            else:
                camera.camera.select((form.get("file") or [""])[0])
            self._json(self._state())
        elif path == "/api/readout":
            # Con la webcam el PSBT no salio del archivo elegido: que no lleve su nombre.
            readout.readout.start("" if camera.camera.source == "webcam" else camera.camera.selected)
            self._json(self._state())
        elif path == "/api/unplug":
            device.device.unplug()
            self._json({"ok": True})
        else:
            self._send(b"not found", "text/plain", status=404)

    def _problem(self):
        selected = camera.camera.selected
        path = selected and os.path.join(camera.camera.directory, selected)
        # "error": la escena no se pudo armar por algo que filecheck no mira.
        failed = "binary" if camera.camera.description == "error" else None
        return filecheck.problem(path, images=True) or failed

    def _state(self):
        return {
            "files": camera.camera.list_files(),
            "selected": camera.camera.selected,
            "scene": camera.camera.description,
            "problem": self._problem(),
            "source": camera.camera.source,
            "webcam_live": camera.camera.webcam_live(),
            "camera_in_use": camera.camera.camera_in_use(),
            "readout": readout.readout.state(),
            "signed": signedfile.newest(camera.camera.directory),
        }


def start(port: int):
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("gfemu: interfaz web escuchando en :%s", port)
    return server
