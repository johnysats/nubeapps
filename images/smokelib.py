"""Lo comun de los smoke de seedsigner, jade y passport: contenedor, pantalla, PSBT y firma.

Los recorridos se guionan con botones, a ciegas: `Sim.press()` espera a que la pantalla cambie y
se quede quieta, y al final vale una sola cosa, `check_signed()`: que lo que salio del dispositivo
traiga una firma valida de la seed publica. Necesita `pillow` y `embit`.
"""
import argparse
import io
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from PIL import Image

# La seed de test mas conocida que existe: la misma que el LEEME deja en la carpeta compartida.
SEED = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
SEED_FILE = "ejemplo-seed-publica.txt"
PSBT_FILE = "smoke.psbt"


class Sim:
    def __init__(self, name, port, files_dir, docker_args=()):
        self.name = name
        self.base = f"http://127.0.0.1:{port}"
        self.port = port
        self.files_dir = files_dir
        self.docker_args = docker_args
        self.shots = None
        self.step = 0

    def main(self, recorrido):
        parser = argparse.ArgumentParser()
        parser.add_argument("image")
        parser.add_argument("--shots", help="directorio donde dejar las capturas de cada paso")
        parser.add_argument("--keep", action="store_true", help="no borrar el contenedor al final")
        arguments = parser.parse_args()
        self.shots = arguments.shots
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)
        subprocess.run(["docker", "run", "-d", "--name", self.name, "-p", f"127.0.0.1:{self.port}:6080",
                        *self.docker_args, arguments.image], check=True, stdout=subprocess.DEVNULL)
        try:
            recorrido()
            print("\nEl recorrido completo funciono.")
        except Exception as error:  # noqa: BLE001 -- que quede la captura y el log de cualquier fallo
            self.fail(f"{type(error).__name__}: {error}")
        finally:
            if not arguments.keep:
                subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)

    # --- resultado ---

    def fail(self, message):
        print(f"FALLO: {message}", file=sys.stderr)
        try:
            self.shot("fallo")
        except Exception:  # noqa: BLE001 -- el simulador puede no responder
            pass
        logs = subprocess.run(["docker", "logs", "--tail", "40", self.name], capture_output=True, text=True)
        print(logs.stdout + logs.stderr, file=sys.stderr)
        sys.exit(1)

    def check(self, condition, message):
        if not condition:
            self.fail(message)
        print(f"ok: {message}")

    # --- HTTP y archivos ---

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as response:
            return response.read()

    def post(self, path, **fields):
        data = urllib.parse.urlencode(fields).encode()
        with urllib.request.urlopen(self.base + path, data=data, timeout=10) as response:
            return response.read()

    def state(self):
        return json.loads(self.get("/api/state"))

    def exec(self, *command, data=b""):
        result = subprocess.run(["docker", "exec", "-i", self.name, *command], input=data, capture_output=True)
        if result.returncode:
            self.fail(f"docker exec {command[0]}: {result.stderr.decode(errors='replace')}")
        return result.stdout

    def put_file(self, name, content):
        """Sin volumen: el uid del runner de GitHub no es 1000."""
        self.exec("sh", "-c", f"cat > {self.files_dir}/{name}", data=content)

    def camera(self, name):
        self.post("/api/camera", file=name)
        state = self.state()
        self.check(state["resolved"] == name and not state["problem"], f"la camara apunta a {name}")

    # --- pantalla y botones ---

    def frame(self):
        return Image.open(io.BytesIO(self.get("/frame.png")))

    def shot(self, name):
        self.step += 1
        if self.shots:
            self.frame().save(f"{self.shots}/{self.step:02d}-{name}.png")

    def wait_until(self, condition, message, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if condition():
                    print(f"ok: {message}")
                    return
            except OSError:  # todavia no levanto
                pass
            time.sleep(0.3)
        self.fail(f"{message} (en {timeout}s)")

    def wait_stable(self, quiet=0.6, timeout=20):
        """Espera a que la pantalla lleve `quiet` segundos sin cambiar."""
        deadline = time.monotonic() + timeout
        previous, since = None, time.monotonic()
        while time.monotonic() < deadline:
            current = self.frame().tobytes()
            if current != previous:
                previous, since = current, time.monotonic()
            elif time.monotonic() - since >= quiet:
                return
            time.sleep(0.1)
        print(f"aviso: la pantalla no se quedo quieta en {timeout}s, sigo igual")

    def press(self, *keys, timeout=8):
        """Aprieta cada tecla y espera a que la pantalla reaccione y se asiente.

        No reintenta: una tecla repetida de mas elige otra opcion. Si no pasa nada, falla ahi.
        """
        for key in keys:
            before = self.frame().tobytes()
            self.post("/api/button", key=key)
            deadline = time.monotonic() + timeout
            while self.frame().tobytes() == before:
                if time.monotonic() > deadline:
                    self.fail(f"la pantalla no reacciono a la tecla {key}")
                time.sleep(0.05)
            self.wait_stable()

    def scan(self, key, timeout=40):
        """Abre la camara con `key` y espera a que el firmware lea y la cierre."""
        self.post("/api/button", key=key)
        self.wait_until(lambda: self.state()["camera_in_use"], "el dispositivo abrio la camara", 15)
        self.wait_until(lambda: not self.state()["camera_in_use"], "el dispositivo leyo el QR", timeout)
        self.wait_stable()

    # --- la firma ---

    def check_signed(self, data):
        """Lo unico que vale como prueba: una firma de la seed publica que verifica."""
        from embit import ec, script
        from embit.psbt import PSBT

        original = make_psbt()
        signed = PSBT.parse(data)
        self.check(signed.tx.txid() == original.tx.txid(), "el PSBT firmado es de la misma transaccion")
        (pubkey, _), = original.inputs[0].bip32_derivations.items()
        # Algunos dispositivos devuelven la firma suelta y otros el input ya finalizado.
        entry = signed.inputs[0]
        signature = entry.partial_sigs.get(pubkey)
        if signature is None and entry.final_scriptwitness:
            signature = entry.final_scriptwitness.items[0]
        self.check(signature, "trae la firma de la clave derivada de la seed cargada")
        sighash = original.tx.sighash_segwit(0, script.p2pkh(pubkey), 200_000)
        self.check(signature[-1] == 1 and pubkey.verify(ec.Signature.parse(signature[:-1]), sighash),
                   "la firma verifica (SIGHASH_ALL) contra la transaccion")


def make_psbt():
    """PSBT de mainnet gastable por la seed publica, native segwit, con salida de cambio."""
    from embit import bip32, bip39, script
    from embit.networks import NETWORKS
    from embit.psbt import PSBT, DerivationPath
    from embit.transaction import Transaction, TransactionInput, TransactionOutput

    root = bip32.HDKey.from_seed(bip39.mnemonic_to_seed(SEED), version=NETWORKS["main"]["xprv"])
    path = "m/84h/0h/0h"
    leaf, change = root.derive(path + "/0/0"), root.derive(path + "/1/0")
    psbt = PSBT(Transaction(
        vin=[TransactionInput(bytes.fromhex("11" * 32), 0)],
        vout=[
            TransactionOutput(120_000, script.address_to_scriptpubkey(
                "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4")),
            TransactionOutput(79_000, script.p2wpkh(change)),
        ],
    ))
    psbt.inputs[0].witness_utxo = TransactionOutput(200_000, script.p2wpkh(leaf))
    fingerprint = root.child(0).fingerprint  # en embit, el de un hijo es el de su padre
    psbt.inputs[0].bip32_derivations[leaf.to_public().key] = DerivationPath(
        fingerprint, bip32.parse_path(path + "/0/0"))
    psbt.outputs[1].bip32_derivations[change.to_public().key] = DerivationPath(
        fingerprint, bip32.parse_path(path + "/1/0"))
    return psbt
