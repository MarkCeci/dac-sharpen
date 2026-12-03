#!/usr/bin/env python3
"""Install a pinned upstream Real-ESRGAN NCNN release and test inference.

The hard-coded SHA-256 values pin the release bytes; they are not upstream signatures.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import stat
import sys
import tempfile
import urllib.request
import zipfile

RELEASE = "v0.2.5.0"
BUILD = "20220424"
BASE_URL = "https://github.com/xinntao/Real-ESRGAN/releases/download/" + RELEASE
# Upstream currently publishes no checksums; these pin the bytes independently downloaded
# from the upstream GitHub release. This does not establish an upstream signature.
ASSETS = {
    # platform: (archive suffix, size, sha256)
    "darwin": ("macos", 51817124, "e0ad05580abfeb25f8d8fb55aaf7bedf552c375b5b4d9bd3c8d59764d2cc333a"),
    "linux": ("ubuntu", 46931474, "e5aa6eb131234b87c0c51f82b89390f5e3e642b7b70f2b9bbe95b6a285a40c96"),
    "windows": ("windows", 45474481, "abc02804e17982a3be33675e4d471e91ea374e65b70167abc09e31acb412802d"),
}
DEFAULT_DIR = Path.home() / ".local/share/dac-sharpen/realesrgan"
MAX_UNPACKED = 200 * 1024 * 1024
MAX_MEMBERS = 2000
MARKER = ".dac-sharpen-install.json"


def select_asset(system: str, machine: str) -> tuple[str, int, str]:
    system, machine = system.lower(), machine.lower()
    valid = {"darwin": {"arm64", "aarch64", "x86_64", "amd64"},
             "linux": {"x86_64", "amd64"},
             "windows": {"x86_64", "amd64"}}
    if system not in valid or machine not in valid[system]:
        raise ValueError(f"Unsupported system/architecture: {system}/{machine}; install a compatible backend manually")
    return ASSETS[system]


def download_archive(url: str, target: Path, expected_sha256: str, expected_size: int) -> None:
    """Stream the exact pinned release asset; reject changed bytes or size."""
    digest = hashlib.sha256()
    total = 0
    created = False
    request = urllib.request.Request(url, headers={"User-Agent": "dac-sharpen-installer/1"})
    try:
        with target.open("xb") as out:
            created = True
            with urllib.request.urlopen(request, timeout=60) as response:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > expected_size:
                        raise ValueError("Downloaded archive exceeds pinned size")
                    digest.update(chunk)
                    out.write(chunk)
        if total != expected_size or digest.hexdigest() != expected_sha256:
            raise ValueError("Downloaded archive size or SHA-256 does not match pinned release")
    except Exception:
        if created:
            target.unlink(missing_ok=True)
        raise


def extract_archive(archive: Path, staging: Path) -> Path:
    """Extract only ordinary files and directories, without traversal or links."""
    seen = set()
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        if len(members) > MAX_MEMBERS or sum(m.file_size for m in members) > MAX_UNPACKED:
            raise ValueError("Archive exceeds safe extraction limits")
        for member in members:
            name = member.filename
            path = PurePosixPath(name)
            mode = member.external_attr >> 16
            if (not name or "\\" in name or path.is_absolute() or ".." in path.parts
                    or any(":" in p for p in path.parts) or stat.S_ISLNK(mode)
                    or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR))):
                raise ValueError(f"Unsafe archive entry: {name!r}")
            key = "/".join(path.parts).casefold()
            if key in seen:
                raise ValueError(f"Duplicate archive entry: {name!r}")
            seen.add(key)
            dest = staging.joinpath(*path.parts)
            if member.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                with package.open(member) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
    binaries = list(staging.rglob("realesrgan-ncnn-vulkan")) + list(staging.rglob("realesrgan-ncnn-vulkan.exe"))
    if len(binaries) != 1 or not binaries[0].is_file():
        raise ValueError("Archive must contain exactly one Real-ESRGAN executable")
    root = binaries[0].parent
    if not all((root / "models" / ("realesrgan-x4plus" + ext)).is_file() for ext in (".bin", ".param")):
        raise ValueError("Archive is missing the expected x4 model")
    if os.name != "nt":
        binaries[0].chmod(0o755)
    return root


def install(install_dir: Path, asset: tuple[str, int, str]) -> bool:
    """Install into a new directory; return False if a complete install already exists."""
    install_dir = Path(install_dir).expanduser().absolute()
    names = ("realesrgan-ncnn-vulkan", "realesrgan-ncnn-vulkan.exe")
    if install_dir.exists() or install_dir.is_symlink():
        if not install_dir.is_dir() or install_dir.is_symlink():
            raise FileExistsError(f"Installation destination already exists: {install_dir}")
        marker = install_dir / MARKER
        try:
            record = json.loads(marker.read_text(encoding="utf-8"))
            if (record.get("release") != RELEASE or record.get("archive_sha256") != asset[2]
                    or record.get("files") != file_hashes(install_dir)):
                raise ValueError("installation marker or files do not match")
            binaries = [install_dir / name for name in names if (install_dir / name).is_file()]
            if len(binaries) != 1 or not all((install_dir / "models" / ("realesrgan-x4plus" + ext)).is_file()
                                                for ext in (".bin", ".param")):
                raise ValueError("installation is incomplete")
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise FileExistsError(f"Existing destination is not a verified dac-sharpen installation; "
                                  f"no files were overwritten or executed: {install_dir}") from exc
        return False
    install_dir.parent.mkdir(parents=True, exist_ok=True)
    suffix, size, sha256 = asset
    name = f"realesrgan-ncnn-vulkan-{BUILD}-{suffix}.zip"
    with tempfile.TemporaryDirectory(prefix=".dac-sharpen-install-", dir=install_dir.parent) as tmp:
        tmpdir = Path(tmp)
        archive = tmpdir / name
        download_archive(f"{BASE_URL}/{name}", archive, sha256, size)
        stage = tmpdir / "extract"
        stage.mkdir()
        root = extract_archive(archive, stage)
        record = {"release": RELEASE, "archive_sha256": sha256, "files": file_hashes(root)}
        (root / MARKER).write_text(json.dumps(record, indent=2), encoding="utf-8")
        # mkdir reserves the destination without ever replacing an existing directory.
        # An interrupted move leaves an unverified partial directory, which is never
        # overwritten or executed by a later run.
        install_dir.mkdir()
        for child in root.iterdir():
            destination = install_dir / child.name
            if destination.exists() or destination.is_symlink():
                raise FileExistsError(f"Installation file appeared unexpectedly: {destination}")
            child.rename(destination)
    return True


def file_hashes(root: Path) -> dict:
    """Record installed files so a repeat run never silently executes a changed backend."""
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("installation contains a symbolic link")
        if path.is_file() and path.name != MARKER:
            digest = hashlib.sha256()
            with path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            result[path.relative_to(root).as_posix()] = digest.hexdigest()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", type=Path, default=DEFAULT_DIR,
                        help="new backend directory (default: %(default)s)")
    parser.add_argument("--skip-smoke", action="store_true", help="skip inference test (installation remains unverified)")
    parser.add_argument("--timeout", type=float, default=120, help="smoke test timeout in seconds")
    args = parser.parse_args()
    result = {"backend": "realesrgan-ncnn-vulkan", "release": RELEASE,
              "install_dir": str(args.install_dir.expanduser().absolute())}
    try:
        if args.timeout <= 0:
            raise ValueError("timeout must be positive")
        asset = select_asset(platform.system(), platform.machine())
        result["installed"] = install(args.install_dir, asset)
        path = args.install_dir.expanduser().absolute()
        binary = next(path / n for n in ("realesrgan-ncnn-vulkan", "realesrgan-ncnn-vulkan.exe")
                      if (path / n).is_file())
        result.update(executable=str(binary), models=str(path / "models"))
        if args.skip_smoke:
            result["status"] = "installed_inference_unverified"
        else:
            from check_backend import smoke_test
            result["smoke"] = smoke_test(binary, path / "models", "realesrgan-x4plus", 4, args.timeout, None)
            result["status"] = "smoke_passed" if result["smoke"]["status"] == "passed" else "smoke_failed"
    except (OSError, ValueError, zipfile.BadZipFile, StopIteration) as exc:
        result.update(status="error", error=str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("smoke_passed", "installed_inference_unverified") else 1


if __name__ == "__main__":
    sys.exit(main())
