#!/usr/bin/env python3
"""Recorrido automatico del simulador en cada bump: PIN, seed por SeedQR, PSBT, firma verificada.

    python3 images/passport-sim/smoke.py ghcr.io/johnysats/passport-sim:2.4.0 --shots /tmp/shots
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from smokelib import PSBT_FILE, SEED_FILE, Sim, make_psbt  # noqa: E402

sim = Sim("passport-smoke", 6103, "/data/work/microsd")
OK, BACK, DOWN = "y", "x", "d"  # los botones laterales son y / x


def blind(keys, wait=0.7):
    """Teclas en pantallas que nunca se quedan quietas (el cursor del PIN parpadea, el QR gira)."""
    for key in keys:
        sim.post("/api/button", key=key)
        time.sleep(wait)


def smoke():
    sim.wait_until(lambda: sim.frame().convert("L").getextrema()[1] > 200, "la pantalla muestra algo", 60)
    sim.wait_stable(quiet=2)
    sim.shot("bienvenida")

    sim.press(OK, OK, DOWN, OK, OK, OK, OK)  # Manual Setup, hasta "set your PIN"
    sim.shot("elegir-pin")
    sim.press(OK, OK)
    blind([OK, *"123456", OK])
    time.sleep(1)
    sim.shot("confirmar-pin")
    blind([*"123456", OK])
    sim.wait_stable()
    sim.shot("pin-listo")
    sim.press(OK, BACK, OK, OK)  # sin actualizar el firmware
    sim.shot("crear-seed")

    sim.camera(SEED_FILE)
    sim.press(DOWN, OK, OK, DOWN, DOWN, DOWN)  # Import Seed, Save Seed, SeedQR
    sim.shot("formato-seedqr")
    sim.scan(OK)
    sim.press(OK)
    sim.shot("palabras")
    sim.press(OK, OK, BACK, OK, OK)  # sin backup inicial
    sim.shot("menu")

    sim.put_file(PSBT_FILE, make_psbt().serialize())
    sim.camera(PSBT_FILE)
    sim.scan(OK)  # Sign with QR Code
    sim.shot("salida")
    sim.press(OK, OK, OK, OK)  # cambio, su direccion, comision
    sim.shot("firmar")
    blind([OK], wait=3)
    sim.shot("qr-firmado")
    blind([BACK])  # guardar el firmado en la MicroSD
    sim.wait_until(lambda: sim.state()["signed"], "el PSBT firmado aparecio en la MicroSD", 20)
    data = sim.get("/api/signed?file=" + sim.state()["signed"])
    # Por QR el firmware lo guarda en hexadecimal.
    sim.check_signed(data if data.startswith(b"psbt") else bytes.fromhex(data.decode()))


sim.main(smoke)
