#!/usr/bin/env python3
"""Inspect a Real-ESRGAN NCNN backend and optionally run a disposable smoke test."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


SCALES = {
    "realesrgan-x4plus": (4,),
    "realesrgan-x4plus-anime": (4,),
    "realesrnet-x4plus": (4,),
    "realesr-animevideov3": (2, 3, 4),
}


def find_executable(value: str | None) -> Path | None:
    configured = value or os.environ.get("DAC_SHARPEN_REALESRGAN")
    if configured:
        path = shutil.which(configured) if os.path.sep not in configured else configured
        return Path(path).expanduser().resolve() if path else None
    found = shutil.which("realesrgan-ncnn-vulkan")
    if found:
        return Path(found).resolve()
    binary_name = "realesrgan-ncnn-vulkan.exe" if sys.platform == "win32" else "realesrgan-ncnn-vulkan"
    stable = Path.home() / ".local/share/dac-sharpen/realesrgan" / binary_name
    if stable.is_file():
        return stable.resolve()
    cached = (Path.home() / ".codex/tmp/realesrgan-macos-20220424/bin"
              / "realesrgan-ncnn-vulkan")
    return cached.resolve() if cached.is_file() else None


def fail(result: dict, reason: str, exit_code: int = 1) -> int:
    result["status"] = "error"
    result["error"] = reason
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return exit_code


def smoke_test(binary: Path, models: Path, model: str, scale: int,
               timeout: float, work_dir: str | None) -> dict:
    try:
        from PIL import Image, ImageChops, ImageDraw, ImageStat, UnidentifiedImageError
    except ImportError as exc:
        return {"status": "failed", "error": f"Pillow unavailable: {exc}"}

    # The asymmetrical test chart makes gross coordinate or tiling corruption visible.
    # A passing smoke test does not establish visual fidelity for arbitrary inputs.
    try:
        with tempfile.TemporaryDirectory(prefix="dac-sharpen-smoke-", dir=work_dir) as tmp:
            directory = Path(tmp)
            input_path = directory / "input.png"
            output_path = directory / "output.png"
            source = Image.new("RGB", (96, 96), (246, 241, 227))
            draw = ImageDraw.Draw(source)
            draw.rectangle((4, 4, 42, 42), fill=(222, 48, 35))
            draw.rectangle((53, 7, 91, 36), fill=(27, 116, 225))
            draw.rectangle((8, 54, 35, 91), fill=(34, 175, 84))
            draw.rectangle((48, 52, 90, 90), fill=(45, 42, 50))
            draw.rectangle((57, 61, 80, 68), fill=(254, 220, 64))
            source.save(input_path)
            command = [str(binary), "-i", str(input_path), "-o", str(output_path),
                       "-m", str(models), "-n", model, "-s", str(scale), "-t", "64"]
            try:
                proc = subprocess.run(command, capture_output=True, text=True,
                                      errors="replace", timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                return {"status": "failed", "error": f"smoke test timed out after {timeout:g}s"}
            except OSError as exc:
                return {"status": "failed", "error": f"cannot launch backend: {exc}"}

            result = {"returncode": proc.returncode,
                      "diagnostics": (proc.stderr or proc.stdout)[-3000:]}
            if proc.returncode != 0:
                result.update(status="failed", error="backend execution failed; see diagnostics")
                return result
            try:
                with Image.open(output_path) as image:
                    image.load()
                    size = list(image.size)
                    if image.size != (96 * scale, 96 * scale):
                        result.update(status="failed", size=size,
                                      error="incorrect output size")
                        return result
                    reduced = image.convert("RGB").resize(source.size, Image.Resampling.LANCZOS)
            except (OSError, UnidentifiedImageError) as exc:
                result.update(status="failed", error=f"missing or undecodable output: {exc}")
                return result

            mean_error = sum(ImageStat.Stat(ImageChops.difference(source, reduced)).mean) / 3
            result.update(size=size, tile_size=64, mean_rgb_error=round(mean_error, 2),
                          test_limit="Checks one synthetic chart for gross corruption only; "
                                     "it cannot establish fidelity or detect every tiling error.")
            if mean_error > 35:
                result.update(status="failed", error="large mismatch in synthetic chart; "
                                                        "possible corruption or incompatible model")
            else:
                result["status"] = "passed"
            return result
    except OSError as exc:
        return {"status": "failed", "error": f"cannot create temporary test files: {exc}"}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check Real-ESRGAN NCNN installation and optionally run a disposable test. "
                    "Without --smoke this does not establish that inference works.")
    parser.add_argument("--exe", help="executable path or command on PATH; overrides "
                                     "DAC_SHARPEN_REALESRGAN")
    parser.add_argument("--models", help="directory containing .bin and .param files; "
                                        "overrides DAC_SHARPEN_MODELS")
    parser.add_argument("--model", choices=sorted(SCALES), default="realesrgan-x4plus")
    parser.add_argument("--scale", type=int, choices=(2, 3, 4), default=4)
    parser.add_argument("--smoke", action="store_true", help="run a synthetic inference test")
    parser.add_argument("--work-dir", help="existing parent directory for disposable smoke files")
    parser.add_argument("--timeout", type=float, default=60, help="smoke timeout in seconds")
    args = parser.parse_args()

    result = {"backend": "realesrgan-ncnn-vulkan", "model": args.model,
              "scale": args.scale, "smoke_requested": args.smoke}
    if args.timeout <= 0:
        return fail(result, "timeout must be positive", 2)
    if args.scale not in SCALES[args.model]:
        return fail(result, f"model {args.model} requires native scale "
                            f"{', '.join(map(str, SCALES[args.model]))}; "
                            f"do not use {args.scale}x with this model", 2)
    binary = find_executable(args.exe)
    if not binary or not binary.is_file() or not os.access(binary, os.X_OK):
        return fail(result, "executable not found or not executable; specify --exe")
    configured_models = args.models or os.environ.get("DAC_SHARPEN_MODELS")
    models = (Path(configured_models).expanduser().resolve() if configured_models
              else binary.parent / "models")
    weight_name = (f"{args.model}-x{args.scale}"
                   if args.model == "realesr-animevideov3" else args.model)
    missing = [str(models / (weight_name + ext)) for ext in (".bin", ".param")
               if not (models / (weight_name + ext)).is_file()]
    result.update(executable=str(binary), models=str(models), weight_name=weight_name)
    if missing:
        result["missing_files"] = missing
        return fail(result, "model weights or parameter file missing; specify --models")
    if not args.smoke:
        result.update(status="files_found_inference_unverified",
                      note="Run --smoke to test inference; file presence is not proof of GPU access.")
    else:
        test = smoke_test(binary, models, args.model, args.scale, args.timeout, args.work_dir)
        result["smoke"] = test
        result["status"] = "smoke_passed" if test["status"] == "passed" else "smoke_failed"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("files_found_inference_unverified", "smoke_passed") else 1


if __name__ == "__main__":
    sys.exit(main())
