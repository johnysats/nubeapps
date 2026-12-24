#!/usr/bin/env python3
"""Recorrido automatico del simulador en cada bump: seed por la camara, PSBT, firma verificada.

    python3 images/seedsigner-sim/smoke.py ghcr.io/johnysats/seedsigner-sim:0.8.8 --shots /tmp/shots
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from smokelib import PSBT_FILE, SEED_FILE, Sim, make_psbt  # noqa: E402

sim = Sim("seedsigner-smoke", 6101, "/data/MicroSD")
OK = "KEY_PRESS"


def smoke():
    sim.wait_until(lambda: sim.frame().convert("L").getextrema()[1] > 200, "la pantalla muestra algo", 60)
    sim.wait_stable(quiet=3)  # el logo del arranque tambien se queda quieto
    sim.shot("inicio")

    sim.camera(SEED_FILE)
    sim.scan(OK)  # Scan
    sim.shot("seed-leida")
    sim.press(OK)  # Done
    sim.shot("seed-cargada")

    sim.put_file(PSBT_FILE, make_psbt().serialize())
    sim.camera(PSBT_FILE)
    sim.scan(OK)  # Scan transaction
    sim.shot("transaccion")
    sim.press(OK, OK, OK, OK)  # Review details, recipients, Will Send, Your Change
    sim.shot("firmar")
    sim.post("/api/button", key=OK)  # Approve transaction: el QR firmado es animado
    sim.wait_until(lambda: sim.state()["signed"], "el PSBT firmado aparecio en la carpeta", 20)
    sim.shot("qr-firmado")
    sim.check_signed(sim.get("/api/signed?file=" + sim.state()["signed"]))


sim.main(smoke)
