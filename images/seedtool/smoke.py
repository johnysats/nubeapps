#!/usr/bin/env python3
"""Recorrido automatico de Bitcoin Seed Tool en cada bump: carga la seed publica y mira que derive bien.

Entra por HTTP con un nombre que no es localhost, como en Umbrel: sin contexto seguro la pagina
solo arranca si `compat.js` y los cambios al CSP siguen funcionando con el HTML nuevo.

    python3 images/seedtool/smoke.py ghcr.io/johnysats/seedtool:2.4.2 --shots /tmp/shots

Necesita `playwright` con Chromium.
"""
import argparse
import subprocess
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

PORT = 6104
CONTAINER = "seedtool-smoke"
URL = f"http://umbrel.local:{PORT}/"
SEED = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
# La primera direccion de esa seed en m/84'/0'/0'/0/0: es el vector de test de la BIP-84.
ADDRESS = "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu"


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"ok: {message}")


def get(path):
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=5) as response:
                return response.read()
        except OSError:  # nginx todavia no levanto
            time.sleep(0.5)
    raise AssertionError("la app no respondio")


def smoke(page, errors):
    download = get("/download")
    check(len(download) > 1_000_000 and b"/extra/" not in download,
          "la descarga es el archivo de upstream, sin lo que inyecta la app")

    page.goto(URL + "#/seed", wait_until="load")
    check(not page.evaluate("isSecureContext"), "la pagina se abrio sin contexto seguro, como en Umbrel")
    page.locator("#seedtoolLangToggle").wait_for(state="visible")
    print("ok: la pagina arranco y se ve el selector de idioma")

    page.locator('.nube-lang__opt[data-lang="es"]').click()
    page.wait_for_function("document.documentElement.lang === 'es'")
    words_tab = page.get_by_role("button", name="Enter words", exact=True)
    words_tab.wait_for(state="hidden")
    print("ok: la pagina se traduce al espanol")
    page.locator('.nube-lang__opt[data-lang="en"]').click()

    words_tab.click()
    boxes = page.locator("input:visible")
    boxes.nth(11).wait_for()
    check(boxes.count() == 12, "hay 12 casillas para las palabras")
    for index, word in enumerate(SEED.split()):
        boxes.nth(index).fill(word)
    page.get_by_role("button", name="Load Seed").click()
    page.locator(f"text={ADDRESS} >> visible=true").first.wait_for()
    print("ok: deriva la direccion correcta de la seed publica")
    check(not errors, f"sin errores de JavaScript {errors or ''}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("--shots", help="directorio donde dejar la captura final")
    arguments = parser.parse_args()
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    subprocess.run(["docker", "run", "-d", "--name", CONTAINER, "--read-only", "--tmpfs", "/var/cache/nginx",
                    "--tmpfs", "/var/run", "-p", f"127.0.0.1:{PORT}:80", arguments.image],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--host-resolver-rules=MAP umbrel.local 127.0.0.1"])
            page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 1400})
            page.set_default_timeout(20_000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                smoke(page, errors)
            finally:
                if arguments.shots:
                    try:
                        page.screenshot(path=f"{arguments.shots}/final.png")
                    except Exception as error:  # noqa: BLE001 -- que no tape el fallo de verdad
                        print(f"aviso: sin captura: {error}")
                browser.close()
        print("\nEl recorrido completo funciono.")
    except Exception as error:  # noqa: BLE001
        logs = subprocess.run(["docker", "logs", "--tail", "40", CONTAINER], capture_output=True, text=True)
        sys.exit(f"FALLO: {error}\n{logs.stdout}{logs.stderr}")
    finally:
        subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


if __name__ == "__main__":
    main()
