import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "region_repair.py"


class RegionRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dac-region-test-")
        self.root = Path(self.tmp.name)
        self.src = self.root / "original.png"
        self.patch = self.root / "patch.png"
        # Include hidden RGB in transparent pixels; even these must be preserved outside the selection.
        base = Image.new("RGBA", (8, 7), (10, 20, 30, 255))
        base.putpixel((0, 0), (130, 60, 20, 0))
        base.save(self.src)
        Image.new("RGBA", (3, 2), (200, 40, 20, 255)).save(self.patch)
        self.output = self.root / "out.png"

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *extra):
        return subprocess.run([sys.executable, str(SCRIPT), "--original", str(self.src),
                               "--patch", str(self.patch), "--roi", "2,3,3,2", "--output", str(self.output), *extra],
                              capture_output=True, text=True)

    def test_mask_preserves_pixels_outside_and_zero_alpha_inside(self):
        mask_path = self.root / "mask.png"
        mask = Image.new("L", (3, 2), 255)
        mask.putpixel((0, 0), 0)
        mask.putpixel((1, 0), 128)
        mask.save(mask_path)
        src_bytes = self.src.read_bytes()
        result = self.cli("--mask", str(mask_path))
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual(info["patch_applied_pixels"], 5)
        self.assertEqual(self.src.read_bytes(), src_bytes)
        with Image.open(self.src) as a, Image.open(self.output) as b:
            for y in range(7):
                for x in range(8):
                    if not (2 <= x < 5 and 3 <= y < 5) or (x, y) == (2, 3):
                        self.assertEqual(a.getpixel((x, y)), b.getpixel((x, y)), (x, y))
            self.assertEqual(b.getpixel((4, 4)), (200, 40, 20, 255))
            self.assertNotEqual(b.getpixel((3, 3)), a.getpixel((3, 3)))
            self.assertNotEqual(b.getpixel((3, 3)), b.getpixel((4, 4)))
            self.assertEqual(b.getpixel((0, 0)), (130, 60, 20, 0))

    def test_crop_from_full_frame(self):
        canvas = Image.new("RGBA", (8, 7), (30, 40, 200, 255))
        canvas.paste((80, 200, 60, 255), (1, 1, 4, 3))
        canvas.save(self.patch)
        result = self.cli("--patch-roi", "1,1,3,2")
        self.assertEqual(result.returncode, 0, result.stderr)
        with Image.open(self.output) as out:
            self.assertEqual(out.getpixel((2, 3)), (80, 200, 60, 255))
            self.assertEqual(out.getpixel((1, 3)), (10, 20, 30, 255))

    def test_rejects_missing_or_mismatched_patch_profile(self):
        image = Image.new("RGBA", (8, 7), (10, 20, 30, 255))
        image.save(self.src, icc_profile=b"\0" * 16 + b"RGB " + b"\0" * 108)
        result = self.cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("only one is present", result.stderr)
        self.assertFalse(self.output.exists())

    def test_rejects_bad_geometry_and_preserves_existing_output(self):
        Image.new("RGB", (2, 2), (255, 0, 0)).save(self.patch)
        result = self.cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.output.exists())
        self.output.write_bytes(b"do-not-overwrite")
        result = self.cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.output.read_bytes(), b"do-not-overwrite")

    def test_rejects_out_of_bounds_mask_and_non_png(self):
        mask_path = self.root / "mask.png"
        Image.new("L", (2, 2), 255).save(mask_path)
        result = self.cli("--mask", str(mask_path))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.output.exists())
        result = self.cli("--roi", "7,6,3,2")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.output.exists())
        result = self.cli("--output", str(self.root / "out.jpg"))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "out.jpg").exists())

    def test_exif_orientation_uses_visible_coordinates(self):
        base = Image.new("RGB", (6, 4), (10, 20, 30))
        exif = Image.Exif()
        exif[274] = 6
        base.save(self.src, exif=exif)
        self.patch = self.root / "narrow-patch.png"
        Image.new("RGBA", (2, 2), (90, 100, 110, 255)).save(self.patch)
        result = self.cli("--roi", "1,3,2,2")
        self.assertEqual(result.returncode, 0, result.stderr)
        with Image.open(self.output) as out:
            self.assertEqual(out.size, (4, 6))
            self.assertEqual(out.getpixel((1, 3)), (90, 100, 110, 255))
            self.assertEqual(out.getpixel((0, 0)), (10, 20, 30, 255))
            self.assertNotEqual(out.getexif().get(274), 6)
if __name__ == "__main__":
    unittest.main()
