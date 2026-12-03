import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

from PIL import Image

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "vectorize_logo.py"


class VectorizeLogoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dac-vector-test-")
        self.root = Path(self.tmp.name)
        self.src = self.root / "logo.png"
        self.out = self.root / "logo.svg"
        im = Image.new("RGBA", (12, 12), (0, 0, 0, 0))
        for y in range(1, 10):
            for x in range(1, 10):
                # ring with transparent hole
                if x in (1, 9) or y in (1, 9):
                    im.putpixel((x, y), (220, 35, 40, 255))
        im.putpixel((4, 4), (50, 100, 200, 255))
        im.putpixel((10, 10), (50, 100, 200, 255))
        im.save(self.src)

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *extra):
        return subprocess.run([sys.executable, str(SCRIPT), "--input", str(self.src),
                               "--output", str(self.out), "--color", "#dc2328", "--color", "#3264c8",
                               "--tolerance", "0", *extra], capture_output=True, text=True)

    def test_multicolor_holes_and_exact_canvas_render(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual(info["source_size"], [12, 12])
        self.assertEqual(info["unmatched_visible_pixels_dropped"], 0)
        self.assertEqual([c["pixels"] for c in info["colors"]], [32, 2])
        svg = self.out.read_bytes()
        self.assertIn(b'fill-rule="evenodd"', svg)
        # Independently recover the disjoint rectangle coverage from the SVG paths.
        root = ET.fromstring(svg)
        self.assertEqual(root.get("viewBox"), "0 0 12 12")
        image = Image.new("RGBA", (12, 12), (0, 0, 0, 0))
        for path in root:
            self.assertEqual(path.get("fill-rule"), "evenodd")
            color = path.get("fill")
            rgba = tuple(int(color[i:i+2], 16) for i in (1, 3, 5)) + (255,)
            matches = list(re.finditer(r"M(\d+) (\d+)H(\d+)V(\d+)H(\d+)Z", path.get("d")))
            self.assertEqual(" ".join(m.group(0) for m in matches), path.get("d"))
            for match in matches:
                x1, y1, x2, y2, close_x = match.groups()
                self.assertEqual(x1, close_x)
                image.paste(rgba, (int(x1), int(y1), int(x2), int(y2)))
        with Image.open(self.src) as source:
            self.assertEqual(list(image.getdata()), list(source.getdata()))
            self.assertEqual(image.getpixel((5, 5))[3], 0)
            self.assertEqual(image.getpixel((0, 0))[3], 0)

    def test_unmatched_pixels_fail_unless_explicit(self):
        with Image.open(self.src) as image:
            im = image.copy()
        im.putpixel((5, 5), (1, 2, 3, 255))
        im.save(self.src)
        result = self.cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.out.exists())
        result = self.cli("--allow-unmatched")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["unmatched_visible_pixels_dropped"], 1)

    def test_contour_paths_preserve_holes_and_separate_colors(self):
        try:
            import cv2  # optional runtime dependency for contour mode
        except ImportError:
            self.skipTest("contour mode requires OpenCV")
        result = self.cli("--mode", "contours", "--simplify", "0.25")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["source_size"], [12, 12])
        self.assertEqual(report["mode"], "contours")
        root = ET.fromstring(self.out.read_bytes())
        paths = {p.get("fill"): p.get("d") for p in root}
        self.assertEqual(paths["#dc2328"].count("M"), 2)  # outside and its nested hole
        self.assertEqual(paths["#3264c8"].count("M"), 2)  # two distinct blue islands
        def fill_contains(path, x, y):
            hits = 0
            for subpath in re.findall(r"M([^Z]+)Z", path):
                points = [tuple(map(float, point.split())) for point in subpath.split(" L")]
                inside = False
                for a, b in zip(points, points[1:] + points[:1]):
                    if (a[1] > y) != (b[1] > y):
                        if x < (b[0]-a[0])*(y-a[1])/(b[1]-a[1])+a[0]:
                            inside = not inside
                hits += inside
            return hits % 2 == 1
        self.assertTrue(fill_contains(paths["#dc2328"], 1.5, 5.5))
        self.assertFalse(fill_contains(paths["#dc2328"], 5.5, 5.5))
        self.assertFalse(fill_contains(paths["#dc2328"], 0.5, 0.5))
        self.assertTrue(fill_contains(paths["#3264c8"], 4.5, 4.5))

    def test_no_overwrite_and_alpha_required(self):
        self.out.write_text("do-not-overwrite", encoding="utf-8")
        result = self.cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "do-not-overwrite")
        self.out.unlink()
        Image.new("RGB", (12, 12), (220, 35, 40)).save(self.src)
        result = self.cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.out.exists())

    def test_limits_and_alpha_threshold(self):
        Image.new("RGBA", (2001, 1000), (0, 0, 0, 0)).save(self.src)
        result = self.cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("exceeds", result.stderr)
        self.assertFalse(self.out.exists())
        im = Image.new("RGBA", (5, 5), (0, 0, 0, 0))
        im.putpixel((1, 1), (220, 35, 40, 127))
        im.putpixel((2, 2), (220, 35, 40, 128))
        im.save(self.src)
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["colors"][0]["pixels"], 1)
        self.assertEqual(report["partly_transparent_pixels_binarized"], 2)


if __name__ == "__main__":
    unittest.main()
