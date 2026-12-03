"""Test the pinned backend installer offline, without executing downloaded code."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock
import zipfile


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install_backend.py"
spec = importlib.util.spec_from_file_location("install_backend", SCRIPT)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def archive_bytes(extra=(), include_model=True):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("release/realesrgan-ncnn-vulkan", b"fixture executable")
        if include_model:
            z.writestr("release/models/realesrgan-x4plus.bin", b"weights")
            z.writestr("release/models/realesrgan-x4plus.param", b"parameters")
        for name, data in extra:
            z.writestr(name, data)
    return out.getvalue()


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dac-install-test-")
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_supported_and_unsupported_platforms(self):
        for system, machine in (("Darwin", "arm64"), ("Darwin", "x86_64"),
                                ("Linux", "x86_64"), ("Windows", "AMD64")):
            with self.subTest(system=system, machine=machine):
                suffix, size, checksum = installer.select_asset(system, machine)
                self.assertTrue(suffix)
                self.assertGreater(size, 0)
                self.assertEqual(len(checksum), 64)
        with self.assertRaises(ValueError):
            installer.select_asset("Linux", "arm64")

    def test_download_checks_exact_size_and_hash(self):
        data = b"test archive data"
        target = self.root / "archive.zip"
        digest = hashlib.sha256(data).hexdigest()
        with mock.patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(data)):
            installer.download_archive("https://example.test/a.zip", target, digest, len(data))
        self.assertEqual(target.read_bytes(), data)
        target.unlink()
        for checksum, size in (("0" * 64, len(data)), (digest, len(data) + 1),
                               (digest, len(data) - 1)):
            with self.subTest(checksum=checksum, size=size):
                with mock.patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(data)):
                    with self.assertRaises(ValueError):
                        installer.download_archive("https://example.test/a.zip", target, checksum, size)
                self.assertFalse(target.exists())

    def test_download_does_not_delete_existing_target(self):
        target = self.root / "existing.zip"
        target.write_bytes(b"keep me")
        with mock.patch.object(installer.urllib.request, "urlopen", return_value=io.BytesIO(b"data")):
            with self.assertRaises(FileExistsError):
                installer.download_archive("https://example.test/a.zip", target, "0" * 64, 4)
        self.assertEqual(target.read_bytes(), b"keep me")

    def test_archive_with_valid_backend_and_models(self):
        archive = self.root / "good.zip"
        archive.write_bytes(archive_bytes())
        stage = self.root / "stage"
        stage.mkdir()
        result = installer.extract_archive(archive, stage)
        self.assertEqual(result, stage / "release")
        self.assertEqual((result / "models/realesrgan-x4plus.bin").read_bytes(), b"weights")
        if os.name != "nt":
            self.assertTrue(os.access(result / "realesrgan-ncnn-vulkan", os.X_OK))

    def test_archive_rejects_path_traversal_and_symlinks(self):
        symlink = zipfile.ZipInfo("release/link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        entries = (("../escaped", b"bad"), ("/absolute", b"bad"),
                   ("release/../../escaped", b"bad"), ("release/..\\escaped", b"bad"),
                   (symlink, b"../../escaped"))
        for index, entry in enumerate(entries):
            with self.subTest(entry=str(entry[0])):
                archive = self.root / (str(index) + ".zip")
                archive.write_bytes(archive_bytes((entry,)))
                stage = self.root / ("stage" + str(index))
                stage.mkdir()
                with self.assertRaises(ValueError):
                    installer.extract_archive(archive, stage)
        self.assertFalse((self.root / "escaped").exists())

    def test_archive_requires_model_and_rejects_duplicate_entries(self):
        for index, data in enumerate((archive_bytes(include_model=False),
                                      archive_bytes((("release/models/REALESRGAN-X4PLUS.BIN", b"bad"),)))):
            archive = self.root / (str(index) + ".zip")
            archive.write_bytes(data)
            stage = self.root / ("stage" + str(index))
            stage.mkdir()
            with self.assertRaises(ValueError):
                installer.extract_archive(archive, stage)

    def test_install_is_idempotent_and_refuses_incomplete_destination(self):
        dest = self.root / "backend"
        fixture = archive_bytes()
        def fake_download(url, target, checksum, size):
            target.write_bytes(fixture)
        with mock.patch.object(installer, "download_archive", side_effect=fake_download) as download:
            self.assertTrue(installer.install(dest, ("fixture", len(fixture), "0" * 64)))
            self.assertFalse(installer.install(dest, ("fixture", len(fixture), "0" * 64)))
            self.assertEqual(download.call_count, 1)
        self.assertEqual((dest / "models/realesrgan-x4plus.bin").read_bytes(), b"weights")
        (dest / "models/realesrgan-x4plus.bin").unlink()
        with self.assertRaises(FileExistsError):
            installer.install(dest, ("fixture", len(fixture), "0" * 64))
        self.assertEqual((dest / "models/realesrgan-x4plus.param").read_bytes(), b"parameters")
        (dest / "models/realesrgan-x4plus.bin").write_bytes(b"altered")
        with self.assertRaises((FileExistsError, ValueError)):
            installer.install(dest, ("fixture", len(fixture), "0" * 64))

    def test_failed_download_leaves_no_partial_install(self):
        dest = self.root / "backend"
        with mock.patch.object(installer, "download_archive", side_effect=ValueError("bad hash")):
            with self.assertRaises(ValueError):
                installer.install(dest, ("fixture", 1, "0" * 64))
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.root.glob(".dac-sharpen-install-*")))

    def test_unverified_existing_directory_is_not_executed_or_trusted(self):
        dest = self.root / "backend"
        (dest / "models").mkdir(parents=True)
        (dest / "realesrgan-ncnn-vulkan").write_bytes(b"untrusted binary")
        for ext in (".bin", ".param"):
            (dest / "models" / ("realesrgan-x4plus" + ext)).write_bytes(b"untrusted")
        with mock.patch.object(installer, "download_archive") as download:
            with self.assertRaises((FileExistsError, ValueError)):
                installer.install(dest, ("fixture", 1, "0" * 64))
        download.assert_not_called()
        self.assertEqual((dest / "realesrgan-ncnn-vulkan").read_bytes(), b"untrusted binary")

    def test_cli_reports_smoke_result_and_skip_as_unverified(self):
        dest = self.root / "backend"
        dest.mkdir()
        (dest / "realesrgan-ncnn-vulkan").write_bytes(b"fixture")
        cases = (([], {"status": "passed"}, 0, "smoke_passed", 1),
                 ([], {"status": "failed", "error": "GPU unavailable"}, 1, "smoke_failed", 1),
                 (["--skip-smoke"], {"status": "passed"}, 0, "installed_inference_unverified", 0))
        for flags, smoke_result, exit_code, status, calls in cases:
            with self.subTest(status=status):
                smoke = mock.Mock(return_value=smoke_result)
                checker = types.SimpleNamespace(smoke_test=smoke)
                output = io.StringIO()
                args = [str(SCRIPT), "--install-dir", str(dest), *flags]
                with mock.patch.object(sys, "argv", args), \
                     mock.patch.dict(sys.modules, {"check_backend": checker}), \
                     mock.patch.object(installer.platform, "system", return_value="Linux"), \
                     mock.patch.object(installer.platform, "machine", return_value="x86_64"), \
                     mock.patch.object(installer, "install", return_value=True), \
                     redirect_stdout(output):
                    result = installer.main()
                self.assertEqual(result, exit_code)
                self.assertEqual(json.loads(output.getvalue())["status"], status)
                self.assertEqual(smoke.call_count, calls)


if __name__ == "__main__":
    unittest.main()
