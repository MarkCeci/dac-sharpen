import importlib.util
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def png16_rgb(path):
    def chunk(name, payload):
        return struct.pack(">I", len(payload)) + name + payload + struct.pack(">I", zlib.crc32(name + payload) & 0xffffffff)
    ihdr = struct.pack(">IIBBBBB", 2, 2, 16, 2, 0, 0, 0)
    row = b"\0" + struct.pack(">HHH", 1000, 2000, 3000) * 2
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(row * 2)) + chunk(b"IEND", b""))


class HighBitDepthTest(unittest.TestCase):
    def test_common_png16_rgb_is_not_silently_downconverted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, patch, reference = root / "source.png", root / "patch.png", root / "ref.png"
            png16_rgb(source)
            with Image.open(source) as image:
                self.assertEqual(image.mode, "RGB")  # Pillow hides encoded 16-bit depth.
            Image.new("RGBA", (2, 2), (255, 0, 0, 255)).save(patch)
            Image.new("RGBA", (2, 2), (0, 0, 0, 0)).save(reference)
            original = source.read_bytes()
            cases = [
                ("region_repair.py", ["--original", source, "--patch", patch, "--roi", "0,0,2,2", "--output", root / "region.png"]),
                ("color_edge.py", ["clean-edge", "--input", source, "--edit-roi", "0,0,2,2", "--output", root / "color.png", "--report", root / "color.json"]),
                ("inspect_restore.py", ["--original", source, "--restored", reference, "--output-dir", root / "compare"]),
                ("vectorize_logo.py", ["--input", source, "--output", root / "out.svg", "--color", "#ff0000"]),
            ]
            for script, args in cases:
                proc = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True)
                self.assertNotEqual(proc.returncode, 0, script)
                self.assertIn("16-bit PNG", proc.stderr, script)
            export = subprocess.run([sys.executable, str(SCRIPTS / "export_assets.py"), "--input", str(source), "--output-dir", str(root / "export")], capture_output=True, text=True)
            self.assertNotEqual(export.returncode, 0)
            self.assertIn("16-bit PNG", (root / "export" / "export-report.json").read_text())
            self.assertEqual(source.read_bytes(), original)

    def test_high_depth_tiff_rejected(self):
        sys.path.insert(0, str(SCRIPTS))
        try:
            spec = importlib.util.spec_from_file_location("image_safety", SCRIPTS / "image_safety.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "high.tif"
                Image.new("I;16", (2, 2), 4000).save(p)
                with Image.open(p) as image:
                    with self.assertRaisesRegex(ValueError, "high-bit-depth TIFF"):
                        module.ensure_supported_depth(p, image)
        finally:
            sys.path.pop(0)

    def test_ppm_high_depth_is_not_assumed_to_be_eight_bit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, patch = root / "rgb16.ppm", root / "patch.png"
            source.write_bytes(b"P6\n2 2\n65535\n" + struct.pack(">HHH", 1000, 2000, 3000) * 4)
            Image.new("RGB", (2, 2), "red").save(patch)
            proc = subprocess.run([sys.executable, str(SCRIPTS / "region_repair.py"),
                                   "--original", str(source), "--patch", str(patch),
                                   "--roi", "0,0,2,2", "--output", str(root / "out.png")],
                                  capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("unsupported", proc.stderr)
            self.assertFalse((root / "out.png").exists())

    def test_gray_icc_cannot_be_carried_into_rgba_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, patch = root / "gray.png", root / "patch.png"
            Image.new("L", (2, 2), 128).save(source, icc_profile=b"\0" * 16 + b"GRAY" + b"\0" * 108)
            Image.new("RGB", (2, 2), "red").save(patch)
            cases = [
                ("region_repair.py", ["--original", source, "--patch", patch, "--roi", "0,0,2,2", "--output", root / "r.png"]),
                ("color_edge.py", ["clean-edge", "--input", source, "--edit-roi", "0,0,2,2", "--output", root / "c.png", "--report", root / "c.json"]),
            ]
            for script, args in cases:
                proc = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True)
                self.assertNotEqual(proc.returncode, 0, script)
                self.assertIn("non-RGB", proc.stderr, script)

    def test_jpeg_encoded_precision_is_checked(self):
        sys.path.insert(0, str(SCRIPTS))
        try:
            import image_safety
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "example.jpg"
                Image.new("RGB", (2, 2), "red").save(p)
                self.assertEqual(image_safety.jpeg_precision(p), 8)
                data = bytearray(p.read_bytes())
                at = data.find(b"\xff\xc0")
                self.assertGreater(at, 0)
                data[at + 4] = 12
                p.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "JPEG bit depth"):
                    image_safety.ensure_supported_depth(p)
        finally:
            sys.path.pop(0)


if __name__ == "__main__":
    unittest.main()
