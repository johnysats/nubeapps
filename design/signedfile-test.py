"""Checks signedfile.py (the signed PSBT the page offers) and that its six copies are identical.
Standard library only: python3 design/signedfile-test.py
"""
import base64
import glob
import importlib
import os
import sys
import tempfile

root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
copies = sorted(glob.glob(os.path.join(root, "images/*-sim/*/signedfile.py")))
assert len(copies) == 6, copies
assert len({open(path).read() for path in copies}) == 1, "the six copies differ"
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(root, "images/kern-sim"))
signedfile = importlib.import_module("kxsim.signedfile")

psbt = b"psbt\xff" + b"\x01\x00\x01\x07\x00" + b"\x00" + b"\x00"
now = signedfile.START
cases = [
    # name, content, seconds since the app started, offered
    ("pago-signed.psbt", psbt, 1, True),
    ("pago-signed-2.psbt", psbt, 1, True),
    ("pago-signed-001.psbt", psbt, 1, True),
    ("pago.signed.ab12cd34.psbt", psbt, 1, True),
    ("signed-1.txt", base64.b64encode(psbt) + b"\n", 1, True),
    ("signed-pago.psbt", psbt, 1, True),
    ("transactions/QR-signed-001.psbt", psbt.hex().encode(), 1, True),
    ("unsigned.psbt", psbt, 1, False),
    ("pago.psbt", psbt, 1, False),
    ("mensaje-signed.txt", b"hola", 1, False),
    ("cortado-signed.psbt", psbt[:9], 1, False),
    ("viejo-signed.psbt", psbt, -60, False),
]
for name, content, age, offered in cases:
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        os.utime(path, (now + age, now + age))
        assert signedfile.newest(folder) == (name if offered else ""), name
        assert signedfile.read(folder, name) == (content if offered else None), name

with tempfile.TemporaryDirectory() as parent:
    folder = os.path.join(parent, "sd")
    os.makedirs(folder)
    for name, age in (("../afuera-signed.psbt", 9), ("a-signed.psbt", 1), ("b-signed.psbt", 2), ("seed.txt", 3)):
        with open(os.path.join(folder, name), "wb") as handle:
            handle.write(psbt)
        os.utime(os.path.join(folder, name), (now + age, now + age))
    assert signedfile.newest(folder) == "b-signed.psbt", "the newest one"
    # The page may still be offering the previous one: it refreshes every few seconds.
    assert signedfile.read(folder, "a-signed.psbt") == psbt, "an older one of this session"
    for name in ("", "seed.txt", "../afuera-signed.psbt", os.path.join(folder, "b-signed.psbt")):
        assert signedfile.read(folder, name) is None, name
    os.remove(os.path.join(folder, "b-signed.psbt"))
    assert signedfile.newest(folder) == "a-signed.psbt", "deleted from the folder"
assert signedfile.newest("/nonexistent") == ""
print(f"signedfile: {len(cases)} files, ordering and foreign names ok; the six copies are identical")
