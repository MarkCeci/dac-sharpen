#!/usr/bin/env python3
"""Run a reviewed batch with Real-ESRGAN NCNN, without overwriting inputs.

Prerequisites: a representative sample was visually reviewed; the model and
native scale are known; Pillow is installed. Each image receives an individual
process and validation. A smoke test is required on every batch invocation.
Visual correctness and perceptual quality still require per-image inspection.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from PIL import Image, UnidentifiedImageError

from check_backend import SCALES
from image_safety import ensure_rgb_profile, ensure_supported_depth

FORMATS = {".png", ".jpg", ".jpeg", ".webp"}


def under(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def inspect_image(path: Path) -> dict:
    ensure_supported_depth(path)
    with Image.open(path) as im:
        ensure_supported_depth(path, im)
        if im.mode not in {"1", "L", "LA", "P", "RGB", "RGBA"}:
            raise ValueError(f"{path}: unsupported image mode {im.mode}; use a color-managed conversion first")
        ensure_rgb_profile(im.info.get("icc_profile"), path)
        fmt = im.format
        original_mode = im.mode
        orientation = im.getexif().get(274, 1)
        size = list(im.size)
        icc = bool(im.info.get("icc_profile"))
        transparency = "A" in im.getbands() or "transparency" in im.info
        alpha = list(im.convert("RGBA").getchannel("A").getextrema()) if transparency else [255, 255]
        im.load()
    return {"size": size, "format": fmt, "mode": original_mode,
            "exif_orientation": orientation, "has_alpha_channel": transparency,
            "alpha_extrema": alpha, "icc_profile_present": icc}


def limited_timeout(per_call: float, deadline: float | None) -> float:
    if deadline is None:
        return per_call
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("batch time limit reached")
    return min(per_call, remaining)


def run_backend_smoke(args, deadline):
    script = Path(__file__).with_name("check_backend.py")
    duration = limited_timeout(min(args.timeout, 60.0), deadline)
    command = [sys.executable, str(script), "--model", args.model, "--scale", str(args.scale),
               "--smoke", "--timeout", str(duration)]
    if args.exe:
        command += ["--exe", args.exe]
    if args.models:
        command += ["--models", args.models]
    try:
        process = subprocess.run(command, capture_output=True, text=True, errors="replace",
                                 timeout=duration + (0 if deadline is not None else 5), check=False)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("backend self-test timed out") from exc
    try:
        report = json.loads(process.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"backend self-test returned unreadable results: {process.stderr[-1000:]}") from exc
    if process.returncode != 0 or report.get("status") != "smoke_passed":
        raise RuntimeError(f"backend self-test failed: {json.dumps(report, ensure_ascii=False)}")
    return report


def process_one(path, destination, backend, model, scale, timeout, deadline):
    item = {"input": str(path), "output": str(destination), "status": "failed"}
    if destination.exists() or destination.is_symlink():
        item["error"] = "output already exists; refusing overwrite"
        return item
    temp_name = None
    try:
        src = inspect_image(path)
        item["source"] = src
        if src["exif_orientation"] != 1:
            raise ValueError("EXIF orientation is not 1; normalize orientation before batch processing")
        fd, temp_name = tempfile.mkstemp(prefix=".dac-superres-", suffix=".png", dir=destination.parent)
        os.close(fd)
        command = [backend["executable"], "-i", str(path), "-o", temp_name,
                   "-m", backend["models"], "-n", model, "-s", str(scale)]
        try:
            completed = subprocess.run(command, capture_output=True, text=True, errors="replace",
                                       timeout=limited_timeout(timeout, deadline), check=False)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"image processing timed out after at most {timeout:g}s") from exc
        if completed.returncode != 0:
            raise RuntimeError(f"backend exit {completed.returncode}: "
                               f"{(completed.stderr or completed.stdout)[-1500:]}")
        produced = inspect_image(Path(temp_name))
        item["result"] = produced
        expected = [src["size"][0] * scale, src["size"][1] * scale]
        if produced["format"] != "PNG" or produced["size"] != expected:
            raise ValueError(f"invalid output format or dimensions; expected PNG {expected}, "
                             f"got {produced['format']} {produced['size']}")
        if src["alpha_extrema"][0] < 255:
            if not produced["has_alpha_channel"] or produced["alpha_extrema"][0] == 255:
                raise ValueError("transparent input lost its alpha transparency")
        os.link(temp_name, destination)  # atomically refuses to replace a destination
        item["status"] = "processed_needs_visual_review"
        item["warnings"] = ["Dimensions and alpha presence do not prove visual fidelity; "
                            "review text, edges and appearance for every image."]
        if src["icc_profile_present"] and not produced["icc_profile_present"]:
            item["warnings"].append("Output lacks the source ICC profile; check color management.")
    except (OSError, ValueError, RuntimeError, TimeoutError, UnidentifiedImageError,
            Image.DecompressionBombError) as exc:
        item["error"] = str(exc)
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
    return item


def main():
    parser = argparse.ArgumentParser(description="Batch real AI super-resolution after reviewing a sample. "
        "Runs backend smoke first, validates each output and never overwrites; visual review remains necessary.")
    parser.add_argument("--input-dir", required=True, help="directory of originals; direct image children only")
    parser.add_argument("--output-dir", required=True, help="output directory outside input-dir")
    parser.add_argument("--model", required=True, choices=sorted(SCALES), help="installed model name")
    parser.add_argument("--scale", required=True, type=int, choices=(2, 3, 4), help="model-native scale")
    parser.add_argument("--sample-reviewed", action="store_true", help="confirm a representative sample passed visual inspection")
    parser.add_argument("--exe", help="backend path or command; otherwise discovered by check_backend.py")
    parser.add_argument("--models", help="model folder; otherwise discovered by check_backend.py")
    parser.add_argument("--timeout", type=float, default=300, help="seconds allowed per image (and up to 60s for self-test)")
    parser.add_argument("--total-timeout", type=float, help="optional overall batch time limit in seconds")
    args = parser.parse_args()
    if not args.sample_reviewed:
        parser.error("review a representative result first, then supply --sample-reviewed")
    if args.scale not in SCALES[args.model]:
        parser.error(f"model {args.model} only supports native scale {SCALES[args.model]}")
    if not math.isfinite(args.timeout) or args.timeout <= 0 or (args.total_timeout is not None and
       (not math.isfinite(args.total_timeout) or args.total_timeout <= 0)):
        parser.error("timeouts must be positive finite seconds")
    try:
        input_dir = Path(args.input_dir).expanduser().resolve(strict=True)
        output_dir = Path(args.output_dir).expanduser().resolve()
        if not input_dir.is_dir():
            raise ValueError("input-dir must be an existing directory")
        if under(output_dir, input_dir):
            raise ValueError("output-dir must be outside input-dir; recursive output is forbidden")
        entries = sorted(input_dir.iterdir(), key=lambda p: p.name.casefold())
        files = [f for f in entries if not f.is_symlink() and f.is_file() and f.suffix.lower() in FORMATS]
        ignored = [f.name for f in entries if f not in files]
        if not files:
            raise ValueError("no supported non-symlink images found")
        output_dir.mkdir(parents=True, exist_ok=True)
        report_path = output_dir / "batch-superres-report.json"
        deadline = time.monotonic() + args.total_timeout if args.total_timeout is not None else None
        report = {"status": "running", "model": args.model, "scale": args.scale,
                  "sample_reviewed": True, "source_dir": str(input_dir),
                  "output_dir": str(output_dir), "ignored_entries": ignored, "records": [],
                  "notice": "Automated checks do not establish text/logo accuracy or visual quality; "
                            "inspect every output. AI super-resolution can infer details."}
        with report_path.open("x", encoding="utf-8") as report_file:
            report_file.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            report_file.flush()
            try:
                backend = run_backend_smoke(args, deadline)
                report["backend"] = backend
                for file in files:
                    destination = output_dir / f"{file.stem}-superres-{args.model}-{args.scale}x.png"
                    if deadline is not None and time.monotonic() >= deadline:
                        report["records"].append({"input": str(file), "output": str(destination),
                                                  "status": "failed", "error": "batch time limit reached"})
                        continue
                    report["records"].append(process_one(file, destination, backend,
                                                          args.model, args.scale, args.timeout, deadline))
                report["success_count"] = sum(x["status"] == "processed_needs_visual_review" for x in report["records"])
                report["failure_count"] = len(report["records"]) - report["success_count"]
                report["status"] = "complete" if report["failure_count"] == 0 else "completed_with_failures"
            except (OSError, RuntimeError, TimeoutError) as exc:
                report["status"] = "backend_failed"
                report["error"] = str(exc)
                if not report["records"]:
                    report["records"] = [
                        {"input": str(file),
                         "output": str(output_dir / f"{file.stem}-superres-{args.model}-{args.scale}x.png"),
                         "status": "not_processed", "error": "backend self-test failed"}
                        for file in files
                    ]
                report["success_count"] = 0
                report["failure_count"] = len(report["records"])
            finally:
                report_file.seek(0)
                report_file.truncate()
                json.dump(report, report_file, ensure_ascii=False, indent=2)
                report_file.write("\n")
        print(json.dumps({"status": report["status"], "report": str(report_path),
                          "success_count": report.get("success_count", 0),
                          "failure_count": report.get("failure_count", len(files))}, ensure_ascii=False, indent=2))
        return 0 if report["status"] == "complete" else 1
    except (OSError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
