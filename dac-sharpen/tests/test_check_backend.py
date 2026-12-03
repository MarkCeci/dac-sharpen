"""Exercise backend discovery and smoke tests without a GPU or real model weights."""
import json
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_backend.py"


class BackendCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dac-backend-test-")
        self.root = Path(self.tmp.name)
        self.models = self.root / "models"
        self.models.mkdir()
        # These are placeholders only.  The test executable never opens weights.
        for suffix in ("bin", "param"):
            (self.models / ("realesrgan-x4plus." + suffix)).write_bytes(b"fixture")
        self.exe = self.root / "fake-realesrgan"
        self.addCleanup(self.tmp.cleanup)

    def set_fake_output(self, corrupt=False):
        code = (
            f"#!{sys.executable}\n"
            "import sys\n"
            "from PIL import Image\n"
            "a = sys.argv\n"
            "image = Image.open(a[a.index('-i') + 1]).convert('RGB')\n"
            "scale = int(a[a.index('-s') + 1])\n"
            "size = (image.width * scale, image.height * scale)\n"
        )
        code += ("image = Image.new('RGB', size, (0, 0, 0))\n" if corrupt else
                 "image = image.resize(size)\n")
        code += "image.save(a[a.index('-o') + 1])\n"
        self.exe.write_text(code, encoding="utf-8")
        self.exe.chmod(0o755)

    def run_check(self, *args):
        command = [sys.executable, str(SCRIPT), "--exe", str(self.exe),
                   "--models", str(self.models), *args]
        # A developer's local configuration must not affect the tests.
        env = os.environ.copy()
        env.pop("DAC_SHARPEN_REALESRGAN", None)
        env.pop("DAC_SHARPEN_MODELS", None)
        proc = subprocess.run(command, text=True, capture_output=True, env=env, timeout=30)
        return proc, json.loads(proc.stdout)

    def test_scale_mismatch_is_rejected_before_backend_runs(self):
        # The nonexistent executable ensures the mismatch is caught first.
        proc, report = self.run_check("--model", "realesrgan-x4plus", "--scale", "2", "--smoke")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(report["status"], "error")
        self.assertIn("requires native scale", report["error"])

    def test_successful_synthetic_inference(self):
        self.set_fake_output()
        proc, report = self.run_check("--smoke", "--work-dir", str(self.root))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(report["status"], "smoke_passed")
        self.assertEqual(report["smoke"]["size"], [384, 384])
        self.assertLess(report["smoke"]["mean_rgb_error"], 35)
        self.assertFalse(list(self.root.glob("dac-sharpen-smoke-*")))

    def test_corrupt_image_is_rejected_even_when_process_exits_zero(self):
        self.set_fake_output(corrupt=True)
        proc, report = self.run_check("--smoke", "--work-dir", str(self.root))
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(report["status"], "smoke_failed")
        self.assertEqual(report["smoke"]["returncode"], 0)
        self.assertGreater(report["smoke"]["mean_rgb_error"], 35)

    def test_missing_model_fails_without_running_backend(self):
        self.set_fake_output()
        (self.models / "realesrgan-x4plus.bin").unlink()
        proc, report = self.run_check("--smoke")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(report["status"], "error")
        self.assertTrue(any(x.endswith(".bin") for x in report["missing_files"]))
        self.assertNotIn("smoke", report)

    def test_discovers_windows_installed_executable(self):
        spec = importlib.util.spec_from_file_location("check_backend_discovery_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        installed = self.root / ".local/share/dac-sharpen/realesrgan/realesrgan-ncnn-vulkan.exe"
        installed.parent.mkdir(parents=True)
        installed.touch()
        with mock.patch.object(module.Path, "home", return_value=self.root), \
             mock.patch.object(module.shutil, "which", return_value=None), \
             mock.patch.object(module.sys, "platform", "win32"), \
             mock.patch.dict(os.environ, {"DAC_SHARPEN_REALESRGAN": ""}):
            self.assertEqual(module.find_executable(None), installed.resolve())


if __name__ == "__main__":
    unittest.main()
