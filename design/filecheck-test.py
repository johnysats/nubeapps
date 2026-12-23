"""Checks filecheck.py (is the chosen file something the camera can show?) and that its seven
copies are identical. Standard library only: python3 design/filecheck-test.py
"""
import base64
import glob
import importlib.util
import os
import tempfile

root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
copies = sorted(glob.glob(os.path.join(root, "images/*-sim/*/filecheck.py")))
assert len(copies) == 7, copies
assert len({open(path).read() for path in copies}) == 1, "the seven copies differ"
spec = importlib.util.spec_from_file_location("filecheck", copies[0])
filecheck = importlib.util.module_from_spec(spec)
spec.loader.exec_module(filecheck)

# Global map with a 300-byte value (3-byte length), then an empty input map and output map.
psbt = b"psbt\xff" + b"\x01\x00" + b"\xfd\x2c\x01" + b"\x07" * 300 + b"\x00" + b"\x00" + b"\x00"
b64 = base64.b64encode(psbt)
seed = b"abandon " * 11 + b"about\n"
cases = [
    ("ok.psbt", psbt, {}, None),
    ("b64.psbt", b64, {}, None),
    ("wrapped.psbt", b"\n".join(b64[i:i + 64] for i in range(0, len(b64), 64)) + b"\n", {}, None),
    ("cut.psbt", psbt[:200], {}, "psbt"),
    ("cut-length.psbt", psbt[:8], {}, "psbt"),
    ("magic-only.psbt", b"psbt\xff", {}, "psbt"),
    ("garbage.psbt", b"psbt\xffnot a psbt", {}, "psbt"),
    ("cut-b64.psbt", b64[:200], {}, "psbt"),
    ("bad-b64.psbt", b"cHNidP8!!", {}, "psbt"),
    ("text.psbt", b"hola, esto no es un PSBT", {}, "psbt"),
    ("text.PSBT", b"hola", {}, "psbt"),
    ("seed.psbt", seed, {"max_text": 2331}, "psbt"),
    ("random.psbt", b"\xff" * 16, {"raw_sizes": (16, 32)}, "psbt"),
    ("hex.psbt", psbt.hex().encode() + b"\n", {}, None),
    ("cut-hex.psbt", psbt.hex().encode()[:200], {}, "psbt"),
    ("ur.psbt", b"UR:CRYPTO-PSBT/HDCXLKAHSSQZWFVSLOFZOX", {}, None),
    ("seed.txt", seed, {"max_text": 2331}, None),
    ("LEEME.txt", b"hola", {}, "readme"),
    ("empty.txt", b" \n", {}, "empty"),
    ("photo.jpg", b"\xff\xd8\xff\xe0", {}, "binary"),
    ("compact.bin", b"\xff" * 16, {"raw_sizes": (16, 32)}, None),
    ("compact.bin", b"\xff" * 17, {"raw_sizes": (16, 32)}, "binary"),
    ("long.txt", b"a" * 3000, {"max_text": 2953}, "long"),
    ("long.txt", b"a" * 3001, {}, None),
]
with tempfile.TemporaryDirectory() as folder:
    for name, data, options, want in cases:
        path = os.path.join(folder, name)
        with open(path, "wb") as handle:
            handle.write(data)
        got = filecheck.problem(path, **options)
        assert got == want, f"{name} {options}: {got!r}, expected {want!r}"
    # The answer is cached, but a file uploaded again under the same name is read again.
    path = os.path.join(folder, "cut.psbt")
    assert filecheck.problem(path) == "psbt"
    with open(path, "wb") as handle:
        handle.write(psbt)
    assert filecheck.problem(path) is None
    os.remove(path)
    assert filecheck.problem(path) == "missing"
assert filecheck.problem(None) is None
print(f"filecheck: {len(cases) + 4} checks ok")
