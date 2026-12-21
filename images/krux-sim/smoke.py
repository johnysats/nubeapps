#!/usr/bin/env python3
"""Recorrido automatico del simulador: reemplaza la prueba manual en cada bump de Krux.

Levanta la imagen, carga la seed publica por la camara virtual, le escanea un PSBT animado
(pXofN en dos partes), lo firma **a QR** y lee ese QR de la pantalla para verificar con
embit que la firma es de la clave derivada de la seed. Llega hasta el QR firmado a
proposito: el ultimo bug que se escapo fue justo ese paso ("module 'qrcode' has no
attribute 'encode'", 3142d34), con todo lo anterior andando.

    python3 images/krux-sim/smoke.py ghcr.io/johnysats/krux-sim:26.11.0

Necesita `pillow` y `embit`. El QR firmado se decodifica con el pyzbar de la imagen (el
mock `sensor` de upstream ya lo usa), asi que no hace falta zbar en el host. Con
--shots <dir> deja las capturas de cada paso, que es lo que hay que mirar cuando falla.
"""
import argparse
import io
import json
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image

PORT = 6097
BASE = f"http://127.0.0.1:{PORT}"
CONTAINER = "krux-smoke"
# La seed de test mas conocida que existe: la misma que el LEEME deja en la MicroSD.
SEED = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
FINGERPRINT = "73c5da0a"
PSBT_NAME = "smoke-psbt.txt"
# Splash del logo antes del aviso de R&D: es una imagen quieta, que wait_stable() sola
# tomaria por la pantalla final.
BOOT_SECONDS = 10

# Lee el QR animado de la pantalla desde adentro del contenedor, hasta juntar todas las
# partes pXofN (o un QR suelto). Imprime la lista de textos como JSON.
READ_QR = """
import io, json, sys, time, urllib.request
from PIL import Image
from pyzbar.pyzbar import decode
parts, total = {}, None
deadline = time.monotonic() + float(sys.argv[1])
while time.monotonic() < deadline:
    png = urllib.request.urlopen("http://127.0.0.1:6080/frame.png", timeout=5).read()
    for result in decode(Image.open(io.BytesIO(png)).convert("L")):
        text = result.data.decode()
        head, _, body = text.partition(" ")
        if head.startswith("p") and "of" in head and body:
            index, total = (int(n) for n in head[1:].split("of"))
            parts[index] = body
        else:
            parts, total = {1: text}, 1
    if total and len(parts) == total:
        break
    time.sleep(0.1)
print(json.dumps([parts[i] for i in sorted(parts)] if total and len(parts) == total else []))
"""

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
        frame().save(f"{shots_dir}/{step_number:02d}-{name}.png")


def wait_stable(timeout=20.0, quiet=0.5):
    """Espera a que la pantalla deje de cambiar (cargar la clave o parsear el PSBT tarda)."""
    deadline = time.monotonic() + timeout
    previous = None
    while time.monotonic() < deadline:
        current = frame().tobytes()
        if current == previous:
            return
        previous = current
        time.sleep(quiet)


def tap(x, y, wait=0.0, attempts=6):
    """Toque en coordenadas relativas a la ventana (0..1), como las manda la pagina.

    Reintenta hasta que la pantalla cambie: un toque que cae mientras el firmware todavia
    dibuja se pierde. `wait` es para las pantallas de camara, que nunca se quedan quietas.
    """
    for _ in range(attempts):
        before = frame().tobytes()
        post("/api/touch", x=f"{x:.4f}", y=f"{y:.4f}", action="down")
        time.sleep(0.12)
        post("/api/touch", x=f"{x:.4f}", y=f"{y:.4f}", action="up")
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
    """PSBT de mainnet gastable por la seed publica, native segwit, con salida de cambio.

    Mainnet porque es la red por defecto de Krux: con testnet la clave cargada (m/84h/0h/0h)
    no reconoce el input como propio.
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
    """Deja un archivo en la MicroSD del contenedor (sin volumen: el uid del runner varia)."""
    run("docker", "exec", "-i", CONTAINER, "sh", "-c", f"cat > /data/sd/{name}", input=content)


def read_screen_qr(timeout=30):
    """Las partes del QR que muestra la pantalla, en orden; [] si no se juntaron todas."""
    result = run("docker", "exec", "-i", CONTAINER, "python3", "-", str(timeout), input=READ_QR)
    return json.loads(result.stdout)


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
    run("docker", "run", "-d", "--name", CONTAINER, "-p", f"127.0.0.1:{PORT}:6080",
        arguments.image)
    try:
        smoke()
    finally:
        if not arguments.keep:
            subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


def smoke():
    wait_for_start()
    time.sleep(BOOT_SECONDS)
    wait_stable(timeout=40)
    print("ok: el simulador arranco")

    # 1. La pantalla dibuja algo. Un firmware que no bootea deja el framebuffer negro.
    shot("arranque")
    extrema = frame().convert("L").getextrema()
    check(extrema[1] - extrema[0] > 60, "la pantalla muestra algo (no esta en negro)")

    # 2. El aviso de R&D: un toque lo pasa y despues hay que aceptar "I understand".
    # Prueba el tactil (tap() ya falla solo si la pantalla no reacciona).
    tap(0.5, 0.50)
    shot("aviso")
    tap(0.5, 0.40)  # I understand
    shot("menu")
    print("ok: el tactil navega (se acepto el aviso de R&D)")

    # 3. Cargar la seed por la camara virtual: Load Mnemonic > QR Code > Go > Load Wallet.
    put_file(PSBT_NAME, make_psbt().to_string())
    state = post("/api/camera", file="ejemplo-seed-publica.txt")
    check(b"ejemplo-seed-publica.txt" in state, "la camara apunta a la seed de ejemplo")
    tap(0.5, 0.27)  # Load Mnemonic
    shot("load-mnemonic")
    tap(0.5, 0.28, wait=4)  # QR Code
    shot("palabras")
    tap(0.66, 0.77)  # Go
    shot("resumen-clave")
    tap(0.5, 0.41)  # Load Wallet
    shot("clave-cargada")

    # 4. Escanear el PSBT: son dos partes pXofN, o sea que tambien prueba el QR animado.
    post("/api/camera", file=PSBT_NAME)
    tap(0.5, 0.655)  # Sign
    tap(0.5, 0.31)  # PSBT
    shot("cargar-psbt")
    tap(0.5, 0.32, wait=5)  # Load from camera
    shot("revision-montos")
    tap(0.5, 0.5)  # Spend
    tap(0.5, 0.5)  # Change
    tap(0.5, 0.5)  # al menu de firma
    shot("firmar")

    # 5. Firmar a QR: es lo que reventaba en 3142d34 con todo lo anterior andando.
    tap(0.5, 0.44)  # Sign to QR code
    shot("qr-firmado")
    parts = read_screen_qr()
    check(parts, "la pantalla muestra el QR firmado completo")

    # 6. Lo unico que vale como prueba: que ese QR traiga una firma valida de nuestra clave.
    from embit import ec, script
    from embit.psbt import PSBT

    signed = PSBT.from_string("".join(parts))
    signatures = signed.inputs[0].partial_sigs
    check(bool(signatures), f"el PSBT firmado ({len(parts)} partes) trae la firma del input")

    original = make_psbt()
    (pubkey, derivation), = original.inputs[0].bip32_derivations.items()
    check(derivation.fingerprint.hex() == FINGERPRINT, f"la derivacion es de {FINGERPRINT}")
    check(pubkey in signatures, "la firma es de la clave derivada de la seed cargada")

    # Y que la firma verifique de verdad contra el sighash del input, no solo que exista.
    der = signatures[pubkey]
    sighash = original.tx.sighash_segwit(0, script.p2pkh(pubkey), 200_000)
    check(der[-1] == 1 and pubkey.verify(ec.Signature.parse(der[:-1]), sighash),
          "la firma verifica (SIGHASH_ALL) contra la transaccion")
    print("\nEl recorrido completo funciono.")


if __name__ == "__main__":
    main()
