#!/usr/bin/env python3
"""Notas de version de un bump automatico: release-notes.py <manifest> <version> <repo> <tag>

Lo corre el job "pin" de images.yml antes de escribir el "version:". No toca nada si la version ya
estaba publicada, si es un cambio del paquete (sufijo -N) o si las notas ya nombran la version
nueva, o sea que alguien las escribio a mano.
"""
import re
import sys

path, version, repo, tag = sys.argv[1:]
text = open(path, encoding="utf-8").read()
published = re.search(r'^version: "?([^"\n]*)', text, re.M).group(1)
block = re.search(r"^releaseNotes: .*\n(?:(?:[ \t].*)?\n)*", text, re.M)
if published == version or "-" in version or version in block.group(0):
    sys.exit()

url = f"https://github.com/{repo}/releases/tag/{tag}"
notes = f"""releaseNotes: >-
  Upstream update to {version}. What changed: {url}


  --- En español ---


  Actualización a {version}. Qué cambió: {url}
"""
if text[block.end():]:
    notes += "\n"
open(path, "w", encoding="utf-8").write(text[:block.start()] + notes + text[block.end():])
print(f"{path}: notas de {version}")
