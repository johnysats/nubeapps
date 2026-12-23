#!/usr/bin/env python3
"""Recorrido automatico del simulador: reemplaza la prueba manual en cada bump de Goldfish.

Levanta la imagen, carga la seed publica por la camara virtual (SeedQR), le escanea un PSBT
(UR animado en tres partes), revisa las salidas, desliza para firmar, guarda el QR firmado
de la pantalla en /files y verifica con embit que la firma sea valida y de la clave derivada
de esa seed. Eso ejercita todo lo que puede romper un cambio de upstream: el arranque, la
pantalla, el tactil (toques y arrastre), la camara y la lectura del QR animado de salida.

    python3 images/goldfish-sim/smoke.py ghcr.io/johnysats/goldfish-sim:0.5.2

Necesita `pillow` y `embit`. Con --shots <dir> deja las capturas de cada paso, que es lo
que hay que mirar cuando falla. Los toques van por coordenadas relativas de la pantalla de
240x320: un cambio de layout de upstream lo rompe, que es justamente la senal que se busca.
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

PORT = 6098
BASE = f"http://127.0.0.1:{PORT}"
CONTAINER = "goldfish-smoke"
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


def tap(x, y, wait=0.0, attempts=4):
    """Toque en coordenadas relativas (0..1), como las manda la pagina.

    Reintenta hasta que la pantalla cambie. `wait` es para las pantallas que nunca se quedan
    quietas: mientras la camara escanea, el preview se mueve solo.
    """
    for _ in range(attempts):
        before = frame().tobytes()
        touch(x, y, "down")
        time.sleep(0.12)
        touch(x, y, "up")
        if wait:
            time.sleep(wait)
        wait_stable()
        if frame().tobytes() != before:
            return
    check(False, f"la pantalla reacciono al toque en ({x}, {y})")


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


# --- el recorrido -----------------------------------------------------------------------


def make_psbt():
    """PSBT de testnet gastable por la seed publica, native segwit, con salida de cambio."""
    from embit import bip32, bip39, script
    from embit.networks import NETWORKS
    from embit.psbt import PSBT, DerivationPath
    from embit.transaction import Transaction, TransactionInput, TransactionOutput

    net = NETWORKS["test"]
    root = bip32.HDKey.from_seed(bip39.mnemonic_to_seed(SEED), version=net["xprv"])
    path = "m/84h/1h/0h"
    account = root.derive(path)
    leaf, change = account.derive("m/0/0"), account.derive("m/1/0")

    transaction = Transaction(
        vin=[TransactionInput(bytes.fromhex("11" * 32), 0)],
        vout=[
            TransactionOutput(
                120_000,
                script.address_to_scriptpubkey("tb1qw508d6qejxtdg4y5r3zarvary0c5xw7kxpjzsx"),
            ),
            TransactionOutput(79_000, script.p2wpkh(change)),
        ],
    )
    psbt = PSBT(transaction)
    psbt.inputs[0].witness_utxo = TransactionOutput(200_000, script.p2wpkh(leaf))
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
    run("docker", "exec", "-i", CONTAINER, "sh", "-c", f"cat > /data/files/{name}", input=content)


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
        "--tmpfs", "/run/gfemu:uid=1000,gid=1000", "-p", f"127.0.0.1:{PORT}:6080",
        arguments.image)
    try:
        smoke()
    finally:
        if not arguments.keep:
            subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


def smoke():
    wait_for_start()
    wait_stable(timeout=40)

    # 1. La pantalla dibuja algo. Un firmware que no bootea deja el framebuffer negro.
    shot("inicio")
    extrema = frame().convert("L").getextrema()
    check(extrema[1] - extrema[0] > 60, "la pantalla muestra algo (no esta en negro)")
    check("ejemplo-seed-publica.txt" in state()["files"], "la ayuda se sembro en /files")

    # 2. La seed por la camara virtual, como SeedQR: Scan en la pantalla de inicio.
    original = make_psbt()
    put_file(PSBT_NAME, original.to_string())
    picked = json.loads(post("/api/camera", file="ejemplo-seed-publica.txt"))
    check(picked["scene"] == "SeedQR", "la camara muestra la seed como SeedQR")
    tap(0.5, 0.80, wait=3)  # Scan
    shot("seed-cargada")

    # 3. El PSBT: son tres partes, o sea que prueba el UR animado de entrada.
    picked = json.loads(post("/api/camera", file=PSBT_NAME))
    check(picked["scene"].startswith("PSBT"), f"la camara muestra el PSBT ({picked['scene']})")
    tap(0.5, 0.87, wait=5)  # Scan QR
    shot("revision")
    tap(0.5, 0.87)  # Check addresses
    shot("direccion-1")
    tap(0.5, 0.87)  # Next address
    shot("direccion-2-cambio")
    tap(0.5, 0.87)  # Continue
    shot("confirmar")

    # 4. Slide to sign: un arrastre, no un toque.
    before = frame().tobytes()
    touch(0.18, 0.78, "down")
    for x in (0.3, 0.45, 0.6, 0.75, 0.9, 0.96):
        time.sleep(0.08)
        touch(x, 0.78, "move")
    touch(0.96, 0.78, "up")
    time.sleep(2)
    check(frame().tobytes() != before, "el deslizador firmo")
    shot("firmado")

    # 5. El QR firmado de la pantalla, leido y guardado en /files.
    post("/api/readout")
    deadline = time.monotonic() + 60
    readout = state()["readout"]
    while readout["busy"] and time.monotonic() < deadline:
        time.sleep(1)
        readout = state()["readout"]
    check(readout["saved"] == "smoke.psbt-signed.psbt", f"se guardo el PSBT firmado ({readout['status']})")

    # 6. Lo unico que vale como prueba: que la firma sea de verdad. Goldfish devuelve un PSBT
    # minimo (solo la firma, para que el QR sea chico), asi que se verifica contra el original.
    from embit import ec
    from embit.psbt import PSBT
    from embit.script import p2pkh

    raw = run("docker", "exec", CONTAINER, "base64", "-w0", f"/data/files/{readout['saved']}").stdout
    check(state()["signed"] == readout["saved"]
          and get(f"/api/signed?file={readout['saved']}") == base64.b64decode(raw), "la pagina ofrece bajar ese archivo")
    signed = PSBT.parse(base64.b64decode(raw))
    check(signed.tx.txid() == original.tx.txid(), "el firmado es la misma transaccion")
    check(len(signed.inputs[0].partial_sigs) == 1, "trae la firma del input")
    key, signature = next(iter(signed.inputs[0].partial_sigs.items()))
    check(key in original.inputs[0].bip32_derivations, "la firma es de la clave derivada de la seed")
    sighash = original.sighash_segwit(0, p2pkh(key), original.inputs[0].witness_utxo.value)
    check(key.verify(ec.Signature.parse(signature[:-1]), sighash), "la firma es valida")

    # 7. Desenchufar: vuelve a la pantalla de inicio sin la seed.
    post("/api/unplug")
    time.sleep(4)
    wait_stable()
    shot("desenchufado")
    print("\nEl recorrido completo funciono.")


if __name__ == "__main__":
    main()
