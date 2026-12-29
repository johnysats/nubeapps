#!/usr/bin/env python3
"""End-to-end check of the AnonPDF image, run by CI before publishing it.

Runs the test suites inside the image, then uses the app in a browser with the limits it has on
Umbrel: uploads a sample contract, applies the findings, downloads the result and checks that every
planted value is gone from the file and that the rest of the text is still there.

    python3 images/anonpdf/smoke.py ghcr.io/johnysats/anonpdf:1.0.0 --shots /tmp/shots

Needs `pymupdf` and `playwright` with Chromium.
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pymupdf
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
PORT = 6105
CONTAINER = "anonpdf-smoke"
URL = f"http://umbrel.local:{PORT}/"
SUITES = ("test_anonpdf.py", "test_statements.py")
# Same limits as nubeapps-anonpdf/docker-compose.yml.
LIMITS = ["--init", "--user", "1000:1000", "--read-only", "--tmpfs", "/tmp:size=64m,noexec,nosuid,nodev",
          "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--memory", "3g", "--pids-limit", "128",
          "-e", "ANONPDF_MAX_JOBS=1"]


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"ok: {message}", flush=True)


def wait_until_up():
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=5):
                return
        except OSError:
            time.sleep(1)
    raise AssertionError("the app did not answer")


def squash(text):
    return "".join(text.split()).casefold()


def everything(doc):
    """Page text plus every object and stream, so covered or hidden data counts as present."""
    parts = [page.get_text() for page in doc]
    for xref in range(1, doc.xref_length()):
        parts.append(doc.xref_object(xref))
        # An embedded font (the only streams with /Length1) lists its characters: "0123456789" is always there.
        if doc.xref_is_stream(xref) and doc.xref_get_key(xref, "Length1")[0] == "null":
            parts.append((doc.xref_stream(xref) or b"").decode("latin-1"))
    return squash("".join(parts)), squash("".join(parts[: doc.page_count]))


def browser_run(page):
    sample = HERE / "tests/corpus/contrato.pdf"
    manifest = json.loads(sample.with_suffix(".json").read_text())
    page.goto(URL)
    page.set_input_files("#file", str(sample))
    page.click("#submitBtn")
    page.wait_for_url("**/preview/**")
    page.click("#apply")
    page.wait_for_url("**/result/**")
    with page.expect_download() as download:
        page.click("a.btn")
    with pymupdf.open(download.value.path()) as doc:
        raw, text = everything(doc)
    with pymupdf.open(sample) as doc:
        original = squash("".join(p.get_text() for p in doc))
    planted = [item["value"] for item in manifest["redact"]]
    check(all(squash(v) in original for v in planted), f"the sample holds the {len(planted)} planted values")
    left = [v for v in planted if squash(v) in raw]
    check(not left, f"none of them is left anywhere in the downloaded file {left or ''}")
    lost = [i["value"] for i in manifest["keep"] if squash(i["value"]) not in text]
    check(not lost, f"the text that is not sensitive is still there {lost or ''}")
    status = "url => fetch(url).then(response => response.status)"
    before = page.evaluate(status, download.value.url)
    page.locator("form.delete button").click()
    page.wait_for_url(lambda url: "/result/" not in url)
    after = page.evaluate(status, download.value.url)
    check((before, after) == (200, 404), f"the server no longer has the document after deleting it ({before}, {after})")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    parser.add_argument("--shots", help="directory for the final screenshot")
    arguments = parser.parse_args()
    suites = [(name, subprocess.Popen(["docker", "run", "--rm", "-v", f"{HERE}:/src:ro", "-w", "/src", arguments.image,
                                       "python", name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
              for name in SUITES]
    failed = []
    for name, process in suites:  # side by side: about a minute each
        output = process.communicate()[0]
        print(f"{name}: {'ok' if process.returncode == 0 else 'FAILED'}", flush=True)
        if process.returncode:
            failed.append(name)
            lines = output.splitlines()
            print("\n".join([line for line in lines if line.startswith("FAIL")] + lines[-25:]))
    if failed:
        sys.exit(f"FAILED: {', '.join(failed)}")

    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    subprocess.run(["docker", "run", "-d", "--name", CONTAINER, *LIMITS, "-p", f"127.0.0.1:{PORT}:8002",
                    arguments.image], check=True, stdout=subprocess.DEVNULL)
    try:
        wait_until_up()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--host-resolver-rules=MAP umbrel.local 127.0.0.1"])
            page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 900})
            page.set_default_timeout(100_000)
            try:
                browser_run(page)
            finally:
                if arguments.shots:
                    page.screenshot(path=f"{arguments.shots}/final.png")
                browser.close()
        print("\nThe whole run worked.")
    except Exception as error:  # noqa: BLE001
        logs = subprocess.run(["docker", "logs", "--tail", "40", CONTAINER], capture_output=True, text=True)
        sys.exit(f"FAILED: {error}\n{logs.stdout}{logs.stderr}")
    finally:
        subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


if __name__ == "__main__":
    main()
