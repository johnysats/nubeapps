#!/usr/bin/env python3
"""Recorrido automatico de Dove: reemplaza la prueba manual en cada bump.

Levanta la imagen junto a un Bitcoin Core propio y al simulador de Goldfish, y maneja la
pagina con Chromium como lo haria una persona: vincula la clave escaneando su QR con la webcam,
elige el nodo propio en Settings, encuentra el pago, arma una transaccion, se la muestra a
Goldfish en la pantalla, lee con la webcam la firma de la pantalla de Goldfish y la transmite. El
final lo dice el nodo: la transaccion esta en su mempool, con el monto y el destino pedidos.

El nodo corre un signet privado (`-signetchallenge=51`) con la cadena de smoke-chain.hex.gz: Dove
marca toda clave de prueba como signet y no sincroniza con el genesis de regtest. Son 101 bloques
minados una vez; el primero le paga a la seed publica y los otros 100 lo dejan gastable.

    python3 images/dove/smoke.py dove:test ghcr.io/johnysats/goldfish-sim:<version>

Necesita `playwright` (con su chromium), `embit`, `pillow`, `numpy` y `zxing-cpp`. Con --shots
<dir> deja las capturas de cada paso, que es lo que hay que mirar cuando falla.
"""
import argparse
import base64
import gzip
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
from playwright.sync_api import expect, sync_playwright

NET, DOVE, GOLDFISH, NODE = "dove-smoke", "dove-smoke-app", "dove-smoke-goldfish", "dove-smoke-node"
DOVE_URL = "http://127.0.0.1:6097"  # localhost cuenta como contexto seguro: hay webcam sin HTTPS
GOLDFISH_URL = "http://127.0.0.1:6096"
NODE_IMAGE = "bitcoin/bitcoin:31"
VOLUME = "dove-smoke-data"
RPC = ("dove", "smoke-password")
SEED = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
STRANGER = "tb1qw508d6qejxtdg4y5r3zarvary0c5xw7kxpjzsx"
AMOUNT = 30_000

shots_dir = None
step_number = 0


def run(*args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kwargs).stdout.strip()


def check(condition, message):
    if not condition:
        print(f"FALLO: {message}", file=sys.stderr)
        for name in (DOVE, GOLDFISH, NODE):
            logs = subprocess.run(["docker", "logs", "--tail", "15", name], capture_output=True, text=True)
            print(f"--- {name}\n{logs.stdout}{logs.stderr}", file=sys.stderr)
        sys.exit(1)
    print(f"ok: {message}", flush=True)


def wait_for(what, message, timeout=60, every=0.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = what()
            if value:
                return value
        except (urllib.error.URLError, OSError, subprocess.CalledProcessError):
            pass
        time.sleep(every)
    check(False, message)


def shot(page, name):
    global step_number
    step_number += 1
    if shots_dir:
        os.makedirs(shots_dir, exist_ok=True)
        page.screenshot(path=f"{shots_dir}/{step_number:02d}-{name}.png", full_page=False)


# --- el nodo ----------------------------------------------------------------------------


def cli(*args):
    return run("docker", "exec", NODE, "bitcoin-cli", "-signet", f"-rpcuser={RPC[0]}", f"-rpcpassword={RPC[1]}", *args)


def load_chain():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "smoke-chain.hex.gz")
    blocks = gzip.open(path, "rt").read().split()
    # todos en un solo docker exec: uno por bloque tarda medio minuto
    script = f'while read b; do bitcoin-cli -signet -rpcuser={RPC[0]} -rpcpassword={RPC[1]} submitblock "$b"; done'
    run("docker", "exec", "-i", NODE, "sh", "-c", script, input="\n".join(blocks) + "\n")
    check(cli("getblockcount") == str(len(blocks)), f"el nodo tiene los {len(blocks)} bloques de prueba")


# --- Goldfish ---------------------------------------------------------------------------


def goldfish(path, **fields):
    data = urllib.parse.urlencode(fields).encode() if fields else None
    with urllib.request.urlopen(GOLDFISH_URL + path, data=data, timeout=10) as response:
        return response.read()


def goldfish_screen():
    return goldfish("/frame.png")


def touch(*points):
    """Toque (un punto) o arrastre (varios), en coordenadas relativas de su pantalla."""
    for i, (x, y) in enumerate(points):
        goldfish("/api/touch", x=x, y=y, action="move" if i else "down")
        time.sleep(0.12)
    goldfish("/api/touch", x=points[-1][0], y=points[-1][1], action="up")
    time.sleep(1.5)


def goldfish_shot(name):
    global step_number
    step_number += 1
    if shots_dir:
        with open(f"{shots_dir}/{step_number:02d}-goldfish-{name}.png", "wb") as f:
            f.write(goldfish_screen())


def show_to_goldfish(page, selector, seconds):
    """La camara de Goldfish mirando el QR (animado) que Dove tiene en la pagina."""
    element = page.locator(selector)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qr = Image.open(io.BytesIO(element.screenshot())).convert("L")
        qr.thumbnail((340, 340))
        view = Image.new("L", (480, 360), 255)
        view.paste(qr, ((480 - qr.width) // 2, (360 - qr.height) // 2))
        jpeg = io.BytesIO()
        view.save(jpeg, "JPEG", quality=92)
        request = urllib.request.Request(GOLDFISH_URL + "/api/camera/frame", data=jpeg.getvalue())
        urllib.request.urlopen(request, timeout=10).read()
        time.sleep(0.12)


# --- la webcam del navegador ------------------------------------------------------------

# Una webcam apuntada a lo que devuelva smokeWebcam(): un lienzo de 1280x720 con la imagen en el
# medio. Lo demas (getUserMedia, el video, los JPEG al servidor) es el camino real.
WEBCAM = """
navigator.mediaDevices.getUserMedia = async () => {
  const canvas = Object.assign(document.createElement("canvas"), { width: 1280, height: 720 });
  const ctx = canvas.getContext("2d");
  const stream = canvas.captureStream(15);
  const track = stream.getVideoTracks()[0];
  (async () => {
    while (track.readyState === "live") {
      const image = new Image();
      image.src = "data:image/png;base64," + await window.smokeWebcam();
      await image.decode();
      ctx.fillStyle = "#555";
      ctx.fillRect(0, 0, 1280, 720);
      const scale = Math.min(640 / image.width, 640 / image.height);
      ctx.drawImage(image, 640 - image.width * scale / 2, 360 - image.height * scale / 2, image.width * scale, image.height * scale);
      await new Promise((r) => setTimeout(r, 60));
    }
    window.webcamOff = (window.webcamOff || 0) + 1;
  })();
  return stream;
};
"""


def qr_png(text):
    import numpy
    import zxingcpp

    code = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    image = Image.fromarray(numpy.array(zxingcpp.write_barcode_to_image(code, scale=8))).convert("L")
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


# --- el recorrido -----------------------------------------------------------------------


def account():
    from embit import bip32, bip39
    from embit.networks import NETWORKS

    root = bip32.HDKey.from_seed(bip39.mnemonic_to_seed(SEED), version=NETWORKS["test"]["xprv"])
    key = root.derive("m/84h/1h/0h").to_public()
    return f"[{root.child(0).fingerprint.hex()}/84h/1h/0h]{key.to_base58()}", key


def smoke(page):
    from embit import script
    from embit.networks import NETWORKS

    export, key = account()
    ours = script.p2wpkh(key.derive("m/0/0"))
    webcam = {"shows": lambda: qr_png(export)}
    page.expose_function("smokeWebcam", lambda: base64.b64encode(webcam["shows"]()).decode())
    page.add_init_script(WEBCAM)

    # 1. Fondos: 50 BTC de mentira en la primera direccion de la seed publica.
    wait_for(lambda: cli("getblockcount"), "el nodo arranco")
    load_chain()

    # 2. Vincular escaneando la clave.
    wait_for(lambda: urllib.request.urlopen(DOVE_URL, timeout=3), "Dove responde")
    page.goto(DOVE_URL)
    shot(page, "bienvenida")
    page.click("#wz-next")
    page.click('[data-type="single"]')
    page.click("#link-scan")
    expect(page.locator("#wz-password")).to_be_visible(timeout=20_000)
    check(True, "la clave se vinculo por la webcam")
    # page.evaluate y no wait_for_function: la CSP de la pagina no deja evaluar texto en un bucle
    wait_for(lambda: page.evaluate("window.webcamOff") == 1, "la webcam se apago al terminar", 5)
    check(True, "la webcam se apago al terminar")
    page.click("#wz-skip")
    address = ours.address(NETWORKS["test"])
    expect(page.locator("#done-addr")).to_contain_text(address[:4])
    check(page.inner_text("#done-addr").replace(" ", "").replace("\n", "") == address, "la primera direccion es la de la seed")
    shot(page, "direccion")
    page.click("#wz-next")

    # 3. El nodo propio, con el acceso directo de Umbrel (aca, con la direccion del nodo de prueba).
    page.click("#conn")
    page.check('[name="set-mode"][value="own"]')
    page.click("#umbrel-nodes button:nth-child(1)")
    check(page.input_value("#set-url") == "tcp://10.21.21.10:50001", "acceso directo a Electrs")
    page.click("#umbrel-nodes button:nth-child(2)")
    url = page.input_value("#set-url")
    check(url == "bitcoind://user:password@10.21.21.8:8332", "acceso directo al nodo Bitcoin")
    shot(page, "servidor")
    page.fill("#set-url", url.replace("user:password@10.21.21.8:8332", f"{RPC[0]}:{RPC[1]}@{NODE}:38332"))
    page.uncheck("#set-tor")
    page.click("#set-save")
    expect(page.locator("#set-ok")).to_be_visible(timeout=30_000)
    shot(page, "servidor-guardado")
    page.locator("#v-settings .back").click()
    if page.locator("#v-settings").is_visible():
        page.locator("#v-settings .back").click()
    expect(page.locator("#bal")).to_have_text("₿5,000,000,000", timeout=60_000)
    check(True, "encontro el pago en el nodo propio")
    shot(page, "saldo")

    # Al Tor de Dove no le sirve una carpeta que otros puedan escribir.
    mode = run("docker", "exec", DOVE, "stat", "-c", "%a", "/data")
    check(mode == "700", f"la carpeta de datos quedo privada, como la pide Tor ({mode})")

    long_command()

    # 4. Armar la transaccion.
    page.click("#w-send")
    page.fill("#s-to", STRANGER)
    page.fill("#s-amount", str(AMOUNT))
    page.fill("#s-fee", "2")
    page.locator("#s-form .actions button").click()
    expect(page.locator("#sign-qr")).to_be_visible(timeout=15_000)
    shot(page, "para-firmar")

    # 5. Goldfish: la seed, el PSBT de la pantalla de Dove, revisar y deslizar para firmar.
    goldfish("/api/camera", file="ejemplo-seed-publica.txt")
    touch((0.5, 0.80))
    time.sleep(3)
    goldfish("/api/camera", source="webcam")
    touch((0.5, 0.87))
    show_to_goldfish(page, "#sign-qr", 12)
    goldfish_shot("revision")
    for name in ("direccion-1", "direccion-2", "confirmar"):
        touch((0.5, 0.87))
        goldfish_shot(name)
    touch(*[(x, 0.78) for x in (0.18, 0.3, 0.45, 0.6, 0.75, 0.9, 0.96)])
    goldfish_shot("firmado")

    # 6. La firma, leida de la pantalla de Goldfish.
    webcam["shows"] = goldfish_screen
    page.evaluate("""window.__TAURI__.event.listen("preview", ({ payload }) => {
      const grey = atob(payload.grey);
      window.brightest = Math.max(window.brightest || 0, ...Array.from({ length: 999 }, (_, i) => grey.charCodeAt(i * 76)));
    })""")
    page.click("#sign-scan")
    wait_for(lambda: page.evaluate("window.brightest > 200"), "la pagina muestra lo que ve la webcam", 15, 0.2)
    check(True, "la pagina muestra lo que ve la webcam")
    shot(page, "leyendo-la-firma")
    expect(page.locator("#v-ready")).to_be_visible(timeout=60_000)
    check(True, "Dove acepto la firma de Goldfish")
    shot(page, "firmada")

    # 7. Transmitir por el nodo. El boton Broadcast va primero por Tor a la red signet de verdad,
    # que no conoce esta cadena: se llama al mismo comando que "Send through your server".
    txid = page.evaluate("window.__TAURI__.core.invoke('broadcast_signed', { via: 'server' })")
    check(json.loads(cli("getrawmempool")) == [txid], "la transaccion llego al nodo")
    outputs = json.loads(cli("getrawtransaction", txid, "true"))["vout"]
    wanted = script.address_to_scriptpubkey(STRANGER).data.hex()
    paid = [round(o["value"] * 1e8) for o in outputs if o["scriptPubKey"]["hex"] == wanted]
    check(paid == [AMOUNT], "el nodo tiene la transaccion, con el monto y el destino pedidos")

    # 8. Lo guardado sobrevive a un reinicio.
    run("docker", "restart", "-t", "3", DOVE)
    wait_for(lambda: urllib.request.urlopen(DOVE_URL, timeout=3), "Dove volvio")
    page.goto(DOVE_URL)
    expect(page.locator("#v-wallet")).to_be_visible(timeout=15_000)
    check(True, "la billetera sigue despues de reiniciar")
    shot(page, "reiniciada")


def long_command():
    """Un comando de mas de 20 s contesta 202, y su resultado aguanta que se corte la conexion."""
    def api(path, body=None, timeout=30):
        request = urllib.request.Request(f"{DOVE_URL}/api/{path}", data=body, headers={"X-Dove": "1"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.load(response)

    # con el nodo en pausa, pedirle las comisiones queda esperando
    run("docker", "pause", NODE)
    try:
        status, job = api("invoke/fee_rates", b"{}")
        check(status == 202, "un comando largo contesta 202")
        try:
            api(f"result/{job}", timeout=2)  # la conexion se corta a mitad de la espera
            check(False, "el pedido tenia que quedar esperando")
        except TimeoutError:
            pass
    finally:
        run("docker", "unpause", NODE)
    first = wait_for(lambda: [a for a in [api(f"result/{job}")] if a[0] == 200], "el resultado llego despues del corte")
    check(first == [api(f"result/{job}")], "y se puede volver a pedir")


def clean():
    subprocess.run(["docker", "rm", "-fv", DOVE, GOLDFISH, NODE], capture_output=True)
    subprocess.run(["docker", "network", "rm", NET], capture_output=True)
    subprocess.run(["docker", "volume", "rm", VOLUME], capture_output=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("goldfish_image")
    parser.add_argument("--shots", help="directorio donde dejar las capturas de cada paso")
    parser.add_argument("--keep", action="store_true", help="no borrar los contenedores al final")
    arguments = parser.parse_args()
    global shots_dir
    shots_dir = arguments.shots

    clean()
    run("docker", "network", "create", NET)
    # La carpeta como la crea umbrelOS: de 1000:1000 y escribible por el grupo.
    run("docker", "run", "--rm", "--user", "0", "-v", f"{VOLUME}:/data", arguments.image, "chmod", "775", "/data")
    run("docker", "run", "-d", "--name", NODE, "--network", NET, NODE_IMAGE, "-signet", "-signetchallenge=51", "-maxtipage=999999999", "-dnsseed=0", "-listen=0", "-server", "-rpcbind=0.0.0.0",
        "-rpcallowip=0.0.0.0/0", f"-rpcuser={RPC[0]}", f"-rpcpassword={RPC[1]}", "-blockfilterindex=1", "-txindex=1", "-fallbackfee=0.0001")
    run("docker", "run", "-d", "--name", DOVE, "--network", NET, "--user", "1000:1000", "--read-only",
        "--tmpfs", "/run/dove:uid=1000,gid=1000", "-p", "127.0.0.1:6097:8080", "-v", f"{VOLUME}:/data", arguments.image)
    run("docker", "run", "-d", "--name", GOLDFISH, "--network", NET, "--user", "1000:1000",
        "--tmpfs", "/run/gfemu:uid=1000,gid=1000", "-p", "127.0.0.1:6096:6080", arguments.goldfish_image)
    try:
        with sync_playwright() as playwright:
            page = playwright.chromium.launch().new_page(viewport={"width": 1000, "height": 900})
            page.on("pageerror", lambda e: print(f"error de la pagina: {e}", file=sys.stderr))
            try:
                smoke(page)
            except BaseException:
                shot(page, "FALLO")
                raise
        print("\nEl recorrido completo funciono.")
    finally:
        if not arguments.keep:
            clean()


if __name__ == "__main__":
    main()
