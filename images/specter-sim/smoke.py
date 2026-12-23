#!/usr/bin/env python3
"""Recorrido automatico del simulador: reemplaza la prueba manual en cada bump de Specter DIY.

Levanta la imagen, pone un PIN, carga la seed publica por el lector de QR, le escanea un PSBT
en dos partes, lo firma, y verifica con embit que el PSBT que quedo en /files tenga una firma
valida y de la clave derivada de esa seed. Despues reinicia y repite todo por la webcam, con un
SeedQR binario y un UR animado. Eso ejercita lo que puede romper un cambio de
upstream: el arranque, la pantalla, el tactil, el lector serie y lo que el firmware imprime.

    python3 images/specter-sim/smoke.py ghcr.io/johnysats/specter-sim:1.10.5

Necesita `pillow` y `embit`. Con --shots <dir> deja las capturas de cada paso, que es lo
que hay que mirar cuando falla. Los toques van en pixeles de la pantalla de 480x800: un cambio
de layout de upstream lo rompe, que es justamente la senal que se busca.
"""
import argparse
import base64
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image

PORT = 6099
BASE = f"http://127.0.0.1:{PORT}"
CONTAINER = "specter-smoke"
# La seed de test mas conocida que existe: la misma que el LEEME deja en /files.
SEED = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
PSBT_NAME = "smoke.psbt.txt"

shots_dir = None
step_number = 0


# --- utilidades -------------------------------------------------------------------------


def run(*args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kwargs)


def get(path, timeout=10):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as response:
        return response.read()


def post(path, **fields):
    data = urllib.parse.urlencode(fields).encode()
    with urllib.request.urlopen(BASE + path, data=data, timeout=10) as response:
        return response.read()


def frame():
    return Image.open(io.BytesIO(get("/frame.png")))


def shot(name):
    """Captura numerada del paso, para poder mirar donde se cayo el recorrido."""
    global step_number
    step_number += 1
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)
        frame().save(f"{shots_dir}/{step_number:02d}-{name}.png")


def wait_stable(timeout=20.0, quiet=0.5):
    """Espera a que la pantalla deje de cambiar (cargar una seed o parsear un PSBT tarda)."""
    deadline = time.monotonic() + timeout
    previous = None
    while time.monotonic() < deadline:
        current = frame().tobytes()
        if current == previous:
            return
        previous = current
        time.sleep(quiet)


def touch(x, y, action):
    post("/api/touch", x=f"{x:.4f}", y=f"{y:.4f}", action=action)


def tap(x, y, attempts=4):
    """Toque en pixeles de la pantalla. Reintenta hasta que la pantalla cambie."""
    for _ in range(attempts):
        before = frame().tobytes()
        touch(x / 480, y / 800, "down")
        touch(x / 480, y / 800, "up")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if frame().tobytes() != before:
                wait_stable()
                return
            time.sleep(0.1)
    check(False, f"la pantalla reacciono al toque en ({x}, {y})")


def scan(x, y, name):
    """Toca un boton que abre el lector, con un archivo adelante, y espera a que lo lea."""
    post("/api/camera", file="")  # tapado: asi se ve que el dispositivo se puso a escanear
    touch(x / 480, y / 800, "down")
    touch(x / 480, y / 800, "up")
    wait_for(lambda: state()["camera_in_use"], f"el dispositivo se puso a escanear ({name})")
    post("/api/camera", file=name)
    wait_for(lambda: not state()["camera_in_use"], f"el dispositivo leyo {name}")
    wait_stable()


def wait_for(condition, message, timeout=20):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.1)
    check(condition(), message)


def check(condition, message):
    if not condition:
        print(f"FALLO: {message}", file=sys.stderr)
        print(container_logs(), file=sys.stderr)
        sys.exit(1)
    print(f"ok: {message}")


def container_logs():
    result = subprocess.run(
        ["docker", "logs", "--tail", "40", CONTAINER], capture_output=True, text=True
    )
    return result.stdout + result.stderr


# Corre adentro del contenedor, que tiene lo que hace falta para generar los QR. Hace de pagina
# con la webcam abierta: manda cuadros JPEG mientras el dispositivo escanea.
WEBCAM = """
import base64, io, json, sys, time, urllib.request
import numpy, zxingcpp
from PIL import Image
from ur.ur import UR
from ur.ur_encoder import UREncoder
from urtypes.crypto import PSBT

BASE = "http://127.0.0.1:6080"


def jpeg(content):
    code = zxingcpp.create_barcode(content, zxingcpp.BarcodeFormat.QRCode)
    qr = Image.fromarray(numpy.array(zxingcpp.write_barcode_to_image(code, scale=6))).convert("L")
    qr.thumbnail((420, 420))
    frame = Image.new("L", (800, 600), 120)
    frame.paste(qr.rotate(8, expand=True, fillcolor=200), (190, 60))
    buffer = io.BytesIO()
    frame.save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


def scanning():
    return json.loads(urllib.request.urlopen(BASE + "/api/state").read())["camera_in_use"]


if sys.argv[1] == "seedqr":
    frames = [jpeg(bytes(16))]  # Compact SeedQR de la seed publica: 128 bits en cero
else:
    encoder = UREncoder(UR("crypto-psbt", PSBT(base64.b64decode(sys.argv[2])).to_cbor()), 60)
    frames = [jpeg(encoder.next_part().upper()) for _ in range(12)]
deadline, n = time.monotonic() + 30, 0
while scanning() and time.monotonic() < deadline:
    urllib.request.urlopen(BASE + "/api/camera/frame", data=frames[n % len(frames)]).read()
    n += 1
    time.sleep(0.16)
sys.exit("el dispositivo no termino de escanear" if scanning() else 0)
"""


def webcam_scan(x, y, *what):
    touch(x / 480, y / 800, "down")
    touch(x / 480, y / 800, "up")
    wait_for(lambda: state()["camera_in_use"], f"el dispositivo se puso a escanear ({what[0]})")
    result = subprocess.run(["docker", "exec", "-i", CONTAINER, "python3", "-", *what],
                            input=WEBCAM, capture_output=True, text=True)
    check(result.returncode == 0, f"leyo la webcam ({what[0]}) {result.stderr[-300:]}")
    wait_stable()


# --- el recorrido -----------------------------------------------------------------------


def make_psbt():
    """PSBT de mainnet gastable por la seed publica, native segwit, con salida de cambio.

    Mainnet porque es la red por defecto del dispositivo.
    """
    from embit import bip32, bip39, script
    from embit.networks import NETWORKS
    from embit.psbt import PSBT, DerivationPath
    from embit.transaction import Transaction, TransactionInput, TransactionOutput

    net = NETWORKS["main"]
    root = bip32.HDKey.from_seed(bip39.mnemonic_to_seed(SEED), version=net["xprv"])
    path = "m/84h/0h/0h"
    account = root.derive(path)
    leaf, change = account.derive("m/0/0"), account.derive("m/1/0")

    transaction = Transaction(
        vin=[TransactionInput(bytes.fromhex("11" * 32), 0)],
        vout=[
            TransactionOutput(
                120_000,
                script.address_to_scriptpubkey("bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"),
            ),
            TransactionOutput(79_000, script.p2wpkh(change)),
        ],
    )
    psbt = PSBT(transaction)
    psbt.inputs[0].witness_utxo = TransactionOutput(200_000, script.p2wpkh(leaf))
    # `fingerprint` de un hijo en embit es el de su padre: el de la raiz.
    fingerprint = root.child(0).fingerprint
    psbt.inputs[0].bip32_derivations[leaf.to_public().key] = DerivationPath(
        fingerprint, bip32.parse_path(path + "/0/0")
    )
    psbt.outputs[1].bip32_derivations[change.to_public().key] = DerivationPath(
        fingerprint, bip32.parse_path(path + "/1/0")
    )
    return psbt


def put_file(name, content):
    """Deja un archivo en /files del contenedor (sin volumen: el uid del runner varia)."""
    run("docker", "exec", "-i", CONTAINER, "sh", "-c", f"cat > /data/sd/{name}", input=content)


def state():
    return json.loads(get("/api/state"))


def wait_for_start(timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            get("/api/state", timeout=3)
            return
        except (urllib.error.URLError, OSError, TimeoutError):
            time.sleep(1)
    check(False, f"el simulador respondio en {timeout}s")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("--shots", help="directorio donde dejar las capturas de cada paso")
    parser.add_argument("--keep", action="store_true", help="no borrar el contenedor al final")
    arguments = parser.parse_args()

    global shots_dir
    shots_dir = arguments.shots

    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    run("docker", "run", "-d", "--name", CONTAINER, "--user", "1000:1000",
        "-p", f"127.0.0.1:{PORT}:6080", arguments.image)
    try:
        smoke()
    finally:
        if not arguments.keep:
            subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


def check_signature(name, original):
    """Lo unico que vale como prueba: que la firma sea de verdad."""
    from embit import ec
    from embit.psbt import PSBT
    from embit.script import p2pkh

    raw = run("docker", "exec", CONTAINER, "base64", "-w0", f"/data/sd/{name}").stdout
    check(get(f"/api/signed?file={name}") == base64.b64decode(raw), "la pagina ofrece bajar ese archivo")
    signed = PSBT.parse(base64.b64decode(raw))
    check(signed.tx.txid() == original.tx.txid(), "el firmado es la misma transaccion")
    check(len(signed.inputs[0].partial_sigs) == 1, "trae la firma del input")
    key, signature = next(iter(signed.inputs[0].partial_sigs.items()))
    check(key in original.inputs[0].bip32_derivations, "la firma es de la clave derivada de la seed")
    sighash = original.sighash_segwit(0, p2pkh(key), original.inputs[0].witness_utxo.value)
    check(key.verify(ec.Signature.parse(signature[:-1]), sighash), "la firma es valida")


def smoke():
    wait_for_start()
    wait_stable(timeout=40)

    # 1. La pantalla dibuja algo. Un firmware que no arranca deja la ventana gris o negra.
    shot("inicio")
    extrema = frame().convert("L").getextrema()
    check(extrema[1] - extrema[0] > 60, "la pantalla muestra algo (no esta en negro)")
    check("ejemplo-seed-publica.txt" in state()["files"], "la ayuda se sembro en /files")
    listening = run("docker", "exec", CONTAINER, "cat", "/proc/net/tcp").stdout
    opened = {line.split()[1] for line in listening.splitlines()[1:] if line.split()[3] == "0A"}
    check(f"0100007F:{22849:04X}" in opened, "el lector de QR escucha en localhost")
    check([a for a in opened if not a.startswith("0100007F:")] == [f"00000000:{6080:04X}"],
          "hacia afuera solo esta abierto el puerto de la pagina")

    # 2. PIN vacio, dos veces: el teclado se mezcla en cada pantalla y no hay donde tocar.
    tap(240, 735)
    tap(240, 735)
    shot("menu-inicial")
    initial_menu = frame().tobytes()

    # 3. La seed por el lector: Import recovery phrase, Scan QR code, Confirm.
    original = make_psbt()
    put_file(PSBT_NAME, original.to_string())
    tap(240, 310)
    scan(240, 132, "ejemplo-seed-publica.txt")
    shot("seed-leida")
    tap(355, 735)  # Confirm
    shot("menu-principal")

    # 4. El PSBT: son dos partes, o sea que prueba el QR animado de entrada.
    scan(240, 440, PSBT_NAME)
    shot("revision")
    check(state()["signed"] == "", "todavia no hay nada firmado")
    tap(355, 735)  # Confirm
    shot("firmado")
    wait_for(lambda: state()["signed"], "el PSBT firmado quedo en /files")
    saved = state()["signed"]
    check(saved == "smoke.psbt-signed.psbt", f"con el nombre del original ({saved})")

    check_signature(saved, original)

    # 5. Reiniciar: la seed vivia en RAM y el PIN no. Vuelve a pedirlo (una vez, no dos) y
    # despues esta el menu de un dispositivo sin clave.
    post("/api/restart")
    time.sleep(4)
    wait_stable()
    shot("reiniciado")
    check(frame().tobytes() != initial_menu, "despues de reiniciar pide el PIN")
    tap(240, 735)
    check(frame().tobytes() == initial_menu, "despues del PIN no hay ninguna seed cargada")

    # 6. Lo mismo por la webcam: un QR binario, y un UR animado que ademas vuelve como UR.
    post("/api/camera", source="webcam")
    tap(240, 310)
    webcam_scan(240, 132, "seedqr")
    shot("webcam-seed")
    tap(355, 735)
    webcam_scan(240, 440, "psbt", original.to_string())
    shot("webcam-revision")
    tap(355, 735)
    wait_for(lambda: state()["signed"] == "webcam-signed.psbt", "el PSBT de la webcam quedo en /files")
    check_signature("webcam-signed.psbt", original)
    print("\nEl recorrido completo funciono.")


if __name__ == "__main__":
    main()
