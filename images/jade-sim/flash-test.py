#!/usr/bin/env python3
"""update_flash() de start.py: el firmware se renueva y los datos del usuario no se pierden.

Solo stdlib, con flashes sinteticas: python3 images/jade-sim/flash-test.py
"""
import errno
import os
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

# start.py importa jxemu, que pide Pillow, zbar y compania; aca no hacen falta.
stub = types.ModuleType("jxemu")
stub.camera = stub.device = stub.webui = None
sys.modules["jxemu"] = stub
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import start  # noqa: E402

SIZE = 0x20000
TABLE = {"nvs": (0xA000, 0x4000), "ota_0": (0x10000, 0x8000), "nvs_key": (0x1F000, 0x1000)}


def flash(fill, table=None):
    """Una flash con cada particion llena de `fill` + su nombre."""
    data = bytearray(b"\xff" * SIZE)
    for index, (name, (offset, size)) in enumerate((table or TABLE).items()):
        struct.pack_into("<HBBII16s", data, 0x9000 + index * 32, 0x50AA, 1, 2, offset, size, name.encode())
        data[offset:offset + size] = ((fill + name).encode() * size)[:size]
    return bytes(data)


def part(data, name, table=None):
    offset, size = (table or TABLE)[name]
    return data[offset:offset + size]


class UpdateFlash(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.image = os.path.join(self.folder, "image.bin")
        self.saved = os.path.join(self.folder, "saved.bin")

    def update(self, image, saved=None):
        for path, data in ((self.image, image), (self.saved, saved)):
            if data is not None:
                with open(path, "wb") as handle:
                    handle.write(data)
        start.update_flash(self.image, self.saved)
        return self.read()

    def read(self):
        self.assertFalse(os.path.exists(self.saved + ".tmp"), "quedo el temporal")
        with open(self.saved, "rb") as handle:
            return handle.read()

    def test_instalacion_nueva(self):
        self.assertEqual(self.update(flash("nuevo")), flash("nuevo"))

    def test_renueva_firmware_y_conserva_datos(self):
        result = self.update(flash("nuevo"), flash("viejo"))
        self.assertEqual(part(result, "ota_0"), part(flash("nuevo"), "ota_0"))
        for name in ("nvs", "nvs_key"):
            self.assertEqual(part(result, name), part(flash("viejo"), name))

    def test_datos_que_cambian_de_lugar(self):
        moved = dict(TABLE, nvs=(0x18000, 0x4000))
        result = self.update(flash("nuevo", moved), flash("viejo"))
        self.assertEqual(part(result, "nvs", moved), part(flash("viejo"), "nvs"))

    def test_segundo_arranque_no_reescribe(self):
        self.update(flash("nuevo"), flash("viejo"))
        with mock.patch.object(start.os, "replace") as replace:
            start.update_flash(self.image, self.saved)
        replace.assert_not_called()

    def test_flash_irreconocible_queda_intacta(self):
        without_key = {name: where for name, where in TABLE.items() if name != "nvs_key"}
        resized = dict(TABLE, nvs=(0xA000, 0x2000))
        for label, image, saved in (
            ("truncada", flash("nuevo"), flash("viejo")[:5000]),
            ("vacia", flash("nuevo"), b""),
            ("sin tabla", flash("nuevo"), b"\xff" * SIZE),
            ("la guardada no tiene nvs_key", flash("nuevo"), flash("viejo", without_key)),
            ("la imagen no tiene nvs_key", flash("nuevo", without_key), flash("viejo")),
            ("nvs de otro tamano", flash("nuevo", resized), flash("viejo")),
        ):
            with self.subTest(label):
                self.assertEqual(self.update(image, saved), saved)

    def test_disco_lleno_sigue_con_la_guardada(self):
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(start.os, "fsync", side_effect=full):
            self.assertEqual(self.update(flash("nuevo"), flash("viejo")), flash("viejo"))

    def test_disco_lleno_en_instalacion_nueva_falla(self):
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(start.os, "fsync", side_effect=full), self.assertRaises(OSError):
            self.update(flash("nuevo"))
        self.assertFalse(os.path.exists(self.saved), "una flash a medias pareceria guardada")


if __name__ == "__main__":
    unittest.main()
