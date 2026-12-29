#!/usr/bin/env python3
"""Avisa por ntfy cuando la tienda publica una version nueva de una app.

Corre por cron en el server, no en el CI: el repo es publico y en ntfy.sh el topic es la credencial.
Mira los manifest ya publicados en main, o sea que avisa cuando umbrelOS ya puede actualizar.

  NTFY_ENV_FILE   archivo con la linea NTFY_TOPIC=... (obligatorio)
  STATE_FILE      ultimas versiones avisadas (la primera corrida solo lo llena, sin avisar)
"""
import json
import os
import re
import subprocess
import tempfile
import urllib.request

REPO = os.environ.get("REPO_URL", "https://github.com/johnysats/nubeapps.git")
NTFY = os.environ.get("NTFY_URL", "https://ntfy.sh")
STATE = os.path.expanduser(os.environ.get("STATE_FILE", "~/.local/state/nubeapps-notify.json"))


def field(name, text):
    return re.search(rf"^{name}: *[\"']?([^\"'\n]+)", text, re.M).group(1).strip()


with open(os.environ["NTFY_ENV_FILE"], encoding="utf-8") as f:
    topic = re.search(r"^(?:export )?NTFY_TOPIC=[\"']?([\w-]+)", f.read(), re.M).group(1)

# Clon minimo y no raw.githubusercontent.com, que a esta IP le contesta 429. Sin credenciales: el
# repo es publico, y asi no depende de un token que vence.
current, names = {}, {}
with tempfile.TemporaryDirectory() as tmp:
    subprocess.run(["git", "-c", "credential.helper=", "clone", "-q", "--depth=1", "--filter=blob:none",
                    "--sparse", REPO, tmp], check=True, timeout=120,
                   env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    subprocess.run(["git", "-C", tmp, "-c", "credential.helper=", "sparse-checkout", "set", "--no-cone",
                    "/versions.yml", "/nubeapps-*/umbrel-app.yml"], check=True, timeout=120)
    with open(f"{tmp}/versions.yml", encoding="utf-8") as f:
        apps = re.findall(r"^    app: *(\S+)", f.read(), re.M)
    for app in apps:
        with open(f"{tmp}/{app}/umbrel-app.yml", encoding="utf-8") as f:
            manifest = f.read()
        current[app], names[app] = field("version", manifest), field("name", manifest)

try:
    with open(STATE, encoding="utf-8") as f:
        known = json.load(f)
except FileNotFoundError:
    known = None

if known is not None:
    lines = [f"{names[a]}: {known[a]} → {v}" if a in known else f"{names[a]}: app nueva ({v})"
             for a, v in current.items() if known.get(a) != v]
    if lines:
        body = {"topic": topic, "title": "NubeApps: hay actualizaciones", "message": "\n".join(lines),
                "tags": ["package"], "click": "https://github.com/johnysats/nubeapps/commits/main"}
        # Si ntfy falla, corta aca sin guardar el estado: la corrida siguiente lo reintenta.
        urllib.request.urlopen(urllib.request.Request(NTFY, json.dumps(body).encode()), timeout=20).close()
        print("avisado:", "; ".join(lines))

if known != current:
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(current, f, indent=1)
    os.replace(STATE + ".tmp", STATE)
