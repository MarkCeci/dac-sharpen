"""Behavioral tests for image inspection using generated, disposable fixtures."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "inspect_restore.py"


class InspectRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dac-sharpen-inspect-test-")
        self.root = Path(self.temp.name)
        self.original = self.root / "original.png"
        self.restored = self.root / "restored.png"
        self.output = self.root / "evidence"

    def tearDown(self):
        self.temp.cleanup()

    def run_inspector(self, *extra):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--original", str(self.original),
             "--restored", str(self.restored), "--output-dir", str(self.output), *extra],
            capture_output=True, text=True, check=False,
        )

    def make_rgba_pair(self):
        source = Image.new("RGBA", (20, 10), (0, 0, 0, 0))
        ImageDraw.Draw(source).rectangle((4, 2, 9, 6), fill=(240, 100, 40, 255))
        source.save(self.original)
        target = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
        ImageDraw.Draw(target).rectangle((8, 4, 19, 13), fill=(230, 90, 30, 255))
        target.save(self.restored)

    def test_exif_rotation_and_region_mapping(self):
        # EXIF 6 rotates the encoded 60x30 image to 30x60 before coordinates apply.
        self.original = self.root / "original.jpg"
        encoded = Image.new("RGB", (60, 30), (255, 255, 255))
        exif = Image.Exif()
        exif[274] = 6
        encoded.save(self.original, exif=exif)
        Image.new("RGB", (60, 120), (255, 255, 255)).save(self.restored)
        proc = self.run_inspector("--roi", "approx:3,5,10,15", "--roi", "explicit:3,5,10,15:7,11,19,29")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads((self.output / "report.json").read_text())
        self.assertEqual(data["original"]["encoded_size"], [60, 30])
        self.assertEqual(data["original"]["oriented_size"], [30, 60])
        self.assertEqual(data["scale_xy"], [2, 2])
        self.assertEqual(data["regions"][0]["restored_box_xywh"], [6, 10, 20, 30])
        self.assertEqual(data["regions"][0]["mapping"], "approximate_normalized_mapping")
        self.assertEqual(data["regions"][1]["restored_box_xywh"], [7, 11, 19, 29])
        self.assertEqual(data["regions"][1]["mapping"], "explicit")
        self.assertTrue((self.output / "roi_approx_light.png").is_file())

    def test_alpha_backgrounds_and_explicit_color_samples(self):
        self.make_rgba_pair()
        proc = self.run_inspector("--color-roi", "flat:4,2,6,5:8,4,12,10")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads((self.output / "report.json").read_text())
        self.assertEqual(data["original"]["transparent_pixels"], 170)
        self.assertEqual(data["original"]["alpha_extrema"], [0, 255])
        self.assertEqual(data["color_regions"][0]["original"]["median_rgb"], [240, 100, 40])
        self.assertEqual(data["color_regions"][0]["restored"]["median_rgb"], [230, 90, 30])
        with Image.open(self.output / "overview_light.png") as light:
            self.assertEqual(light.getpixel((20, 42)), (255, 255, 255))
        with Image.open(self.output / "overview_dark.png") as dark:
            self.assertEqual(dark.getpixel((20, 42)), (32, 32, 32))

    def test_alpha_bands_distinguish_nearly_opaque_pixels(self):
        # 254 is common even across a solid interior and is not, alone, an edge defect.
        source = Image.new("RGBA", (4, 1), (0, 0, 0, 0))
        source.putdata([(0, 0, 0, 0), (1, 2, 3, 128), (4, 5, 6, 254), (7, 8, 9, 255)])
        source.save(self.original)
        Image.new("RGBA", (8, 2), (255, 255, 255, 255)).save(self.restored)
        proc = self.run_inspector()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads((self.output / "report.json").read_text())
        self.assertEqual(data["original"]["alpha_bands"], {
            "0": 1, "1_to_249": 1, "250_to_254": 1, "255": 1,
        })
        self.assertEqual(data["original"]["partially_transparent_pixels"], 2)
        self.assertTrue(any("250–254" in note and "not by itself an edge defect" in note for note in data["notes"]))

    def test_refuses_to_overwrite_and_preserves_inputs(self):
        self.make_rgba_pair()
        old_original = hashlib.sha256(self.original.read_bytes()).hexdigest()
        old_restored = hashlib.sha256(self.restored.read_bytes()).hexdigest()
        self.output.mkdir()
        existing = self.output / "overview_light.png"
        existing.write_bytes(b"existing data")
        proc = self.run_inspector()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("refusing to overwrite", proc.stderr)
        self.assertEqual(existing.read_bytes(), b"existing data")
        self.assertEqual(hashlib.sha256(self.original.read_bytes()).hexdigest(), old_original)
        self.assertEqual(hashlib.sha256(self.restored.read_bytes()).hexdigest(), old_restored)
        self.assertFalse((self.output / "report.json").exists())

    def test_color_roi_requires_both_coordinates(self):
        self.make_rgba_pair()
        proc = self.run_inspector("--color-roi", "unpaired:4,2,6,5")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("require explicit original and result boxes", proc.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
