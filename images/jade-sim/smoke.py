#!/usr/bin/env python3
"""Recorrido automatico del simulador en cada bump: SeedQR, PSBT animado, firma verificada.

El firmado solo sale como QR animado en pantalla: se lee con el zbar y el decoder UR de la imagen.

    python3 images/jade-sim/smoke.py ghcr.io/johnysats/jade-sim:1.0.42 --shots /tmp/shots
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from smokelib import PSBT_FILE, SEED_FILE, Sim, make_psbt  # noqa: E402

# El firmware escribe la flash en /data, que la imagen no trae: lo pone el compose.
sim = Sim("jade-smoke", 6102, "/data/files",
          ["--user", "1000:1000", "--tmpfs", "/data:uid=1000,gid=1000"])

# El QR se ve atenuado (gris sobre negro): sin autocontrast zbar depende de la suerte.
READ_QR = b"""
import io, sys, time, urllib.request
from PIL import Image, ImageOps
from pyzbar import pyzbar
from ur.ur_decoder import URDecoder
from urtypes.crypto import PSBT
decoder, deadline = URDecoder(), time.monotonic() + 40
while not decoder.is_complete() and time.monotonic() < deadline:
    png = urllib.request.urlopen("http://127.0.0.1:6080/frame.png?scale=3", timeout=5).read()
    for code in pyzbar.decode(ImageOps.autocontrast(Image.open(io.BytesIO(png)).convert("L"))):
        decoder.receive_part(code.data.decode())
    time.sleep(0.1)
if decoder.is_complete() and decoder.is_success():
    sys.stdout.buffer.write(PSBT.from_cbor(decoder.result.cbor).data)
"""


def smoke():
    sim.wait_until(lambda: sim.state()["connected"], "el firmware arranco en QEMU", 120)
    sim.wait_stable(quiet=4, timeout=60)  # logo del arranque
    sim.shot("inicio")

    sim.camera(SEED_FILE)
    sim.press("next")  # Set Up Jade -> Scan SeedQR
    sim.scan("select")
    sim.shot("seed-cargada")

    sim.put_file(PSBT_FILE, make_psbt().serialize())
    sim.camera(PSBT_FILE)
    sim.press("next")  # Session -> Scan QR
    sim.scan("select", timeout=90)
    sim.shot("salida")
    sim.press("select")  # flecha: a la comision
    sim.press("next")  # de la X al tilde
    sim.shot("comision")
    sim.post("/api/button", key="select")
    time.sleep(3)
    sim.shot("qr-firmado")
    signed = sim.exec("python3", "-", data=READ_QR)
    sim.check(signed, "la pantalla muestra el QR firmado completo")
    sim.check_signed(signed)


sim.main(smoke)
