import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from kad_pdf import saved_pdf
from test_pdf import _sample


class StagedTest(unittest.TestCase):
    def test_hash(self):
        with TemporaryDirectory() as d:
            data = _sample()
            key = sha256(data).hexdigest()
            file = Path(d) / (key + ".pdf")
            file.write_bytes(data)
            self.assertEqual(saved_pdf(d, key), data)
            file.write_bytes(data + b"x")
            with self.assertRaises(ValueError):
                saved_pdf(d, key)

    def test_no_external_paths(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            data = _sample()
            key = sha256(data).hexdigest()
            f = root / "file.pdf"
            f.write_bytes(data)
            (root / (key + ".pdf")).symlink_to(f)
            for value in (key, "../file", "file", "0" * 64):
                with self.assertRaises(ValueError):
                    saved_pdf(d, value)
