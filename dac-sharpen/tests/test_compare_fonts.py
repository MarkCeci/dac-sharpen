import json
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare_fonts.py"
FONT_CANDIDATES = [
    Path("/System/Library/Fonts/Helvetica.ttc"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
]
FONT = next((p for p in FONT_CANDIDATES if p.is_file()), None)


class CoverageTest(unittest.TestCase):
    def test_charset_coverage_is_best_effort_and_flags_missing(self):
        spec = importlib.util.spec_from_file_location("compare_fonts", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(SCRIPT.parent))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.pop(0)
        with patch.object(module.shutil, "which", return_value=None):
            self.assertEqual(module.font_coverage(Path("x"), 0, "醫")["status"], "unverified")
        with patch.object(module.shutil, "which", return_value="fc-query"), \
             patch.object(module.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "20-7f 91ab", "")):
            self.assertEqual(module.font_coverage(Path("x"), 0, "A醫")["status"], "covered")
            self.assertEqual(module.font_coverage(Path("x"), 0, "A華")["missing_characters"], ["華"])


@unittest.skipUnless(FONT, "requires a local TrueType font")
class FontComparisonTest(unittest.TestCase):
    def test_reference_roi_preview_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "reference.png"
            Image.new("RGBA", (60, 40), (255, 255, 255, 0)).save(source)
            original = source.read_bytes()
            preview, report = root / "preview.png", root / "report.json"
            result = subprocess.run([sys.executable, str(SCRIPT), "--text", "ABC",
                                     "--font", f"candidate={FONT}#0",
                                     "--reference", str(source), "--roi", "5,4,50,30",
                                     "--output", str(preview), "--report", str(report)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(report.read_text())
            self.assertEqual(data["text"], "ABC")
            self.assertEqual(data["candidates"][0]["face_index"], 0)
            self.assertGreater(data["candidates"][0]["ink_bbox_px"][2], 0)
            self.assertEqual(source.read_bytes(), original)
            with Image.open(preview) as im:
                self.assertEqual(im.format, "PNG")
                self.assertGreater(im.height, 400)

    def test_bad_roi_and_existing_output_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output, report = root / "source.png", root / "out.png", root / "report.json"
            Image.new("RGB", (20, 20), "white").save(source)
            common = [sys.executable, str(SCRIPT), "--text", "A", "--font", f"one={FONT}",
                      "--reference", str(source), "--output", str(output), "--report", str(report)]
            result = subprocess.run(common + ["--roi", "10,10,20,20"], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(output.exists())
            output.write_bytes(b"keep")
            result = subprocess.run(common, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
