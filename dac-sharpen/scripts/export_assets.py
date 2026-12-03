#!/usr/bin/env python3
"""Plan physical/pixel dimensions and export images without overwriting inputs.

This is a final delivery/resampling utility, not an AI upscaler. It never adds
credible missing detail and it does not vectorize images.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import sys

from PIL import Image, ImageColor, ImageOps, UnidentifiedImageError
from image_safety import ensure_rgb_profile, ensure_supported_depth

SUPPORTED = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
PAIR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[xX,]\s*(\d+(?:\.\d+)?)\s*$")


def parse_pair(value: str, integers: bool = False) -> tuple[float, float]:
    match = PAIR.match(value)
    if not match:
        raise argparse.ArgumentTypeError("use WIDTHxHEIGHT, for example 2400x3200")
    vals = tuple(float(x) for x in match.groups())
    if any(not math.isfinite(v) or v <= 0 for v in vals):
        raise argparse.ArgumentTypeError("width and height must be positive")
    if integers and any(not v.is_integer() for v in vals):
        raise argparse.ArgumentTypeError("pixel width and height must be integers")
    return vals


def target_size(pixels, millimeters, dpi):
    if pixels:
        return tuple(int(x) for x in pixels)
    if millimeters:
        if dpi is None or dpi <= 0 or not math.isfinite(dpi):
            raise ValueError("--physical-mm requires a positive --dpi")
        # Round upwards: never underspecify the requested print box.
        return tuple(math.ceil(x * dpi / 25.4) for x in millimeters)
    return None


def fit_size(source, target):
    if target is None:
        return source
    ratio = min(target[0] / source[0], target[1] / source[1])
    return (max(1, min(target[0], round(source[0] * ratio))),
            max(1, min(target[1], round(source[1] * ratio))))


def parse_background(value):
    if value is None:
        return None
    try:
        rgb = ImageColor.getrgb(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("background must be a Pillow color such as '#ffffff'") from exc
    if len(rgb) != 3:
        raise argparse.ArgumentTypeError("background must be an opaque RGB color")
    return rgb


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def process(source: Path, destination: Path, target, requested_dpi, fmt,
            background, quality, max_pixels):
    if source.resolve() == destination.resolve():
        raise ValueError("input and output are the same file")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("destination already exists; refusing overwrite")
    ensure_supported_depth(source)
    with Image.open(source) as original:
        ensure_supported_depth(source, original)
        original.load()
        fmt_in = original.format
        source_mode = original.mode
        source_size = list(original.size)
        orientation = original.getexif().get(274, 1)
        profile = original.info.get("icc_profile")
        ensure_rgb_profile(profile, source)
        im = ImageOps.exif_transpose(original)
        if im.mode not in ("RGB", "RGBA", "L", "LA", "P", "1"):
            raise ValueError(f"unsupported image mode {im.mode}; preserve high-bit-depth/CMYK using another tool")
        im = im.convert("RGBA") if ("A" in im.getbands() or "transparency" in original.info) else im.convert("RGB")
        source_alpha_range = im.getchannel("A").getextrema() if im.mode == "RGBA" else (255, 255)
        oriented = im.size
        actual = fit_size(oriented, target)
        if actual[0] * actual[1] > max_pixels:
            raise ValueError(f"target exceeds {max_pixels} pixel safety limit; adjust --max-megapixels")
        if actual != im.size:
            im = im.resize(actual, Image.Resampling.LANCZOS)
        alpha_range = im.getchannel("A").getextrema() if im.mode == "RGBA" else (255, 255)
        flattened = False
        if fmt == "JPEG":
            if alpha_range[0] < 255:
                if background is None:
                    raise ValueError("transparent input needs explicit --background for JPEG")
                canvas = Image.new("RGBA", im.size, background + (255,))
                im = Image.alpha_composite(canvas, im).convert("RGB")
                flattened = True
            else:
                im = im.convert("RGB")
        save_kwargs = {}
        # A palette image can carry an RGB profile; grayscale profiles do not apply after RGB conversion.
        copied_profile = bool(profile and source_mode in ("RGB", "RGBA", "P"))
        if copied_profile:
            save_kwargs["icc_profile"] = profile
        if requested_dpi:
            save_kwargs["dpi"] = (requested_dpi, requested_dpi)
        if fmt == "JPEG":
            save_kwargs.update(quality=quality, subsampling=0)
        # 'xb' makes overwrite protection atomic even with concurrent writers.
        try:
            with destination.open("xb") as f:
                try:
                    im.save(f, format=fmt, **save_kwargs)
                except Exception:
                    f.close()
                    destination.unlink(missing_ok=True)
                    raise
        except FileExistsError as exc:
            raise FileExistsError("destination already exists; refusing overwrite") from exc
    warnings = []
    if target and list(actual) != list(target):
        warnings.append("aspect ratio differs: fit output does not fill both target dimensions; no crop or distortion")
    if actual[0] > oriented[0] or actual[1] > oriented[1]:
        warnings.append("upscaled with Lanczos interpolation only; no new real detail is recovered")
    if profile and not copied_profile:
        warnings.append("input ICC profile was not copied after color-mode conversion")
    return {
        "input": str(source), "output": str(destination), "status": "ok",
        "input_format": fmt_in, "input_mode": source_mode, "encoded_size": source_size,
        "exif_orientation": orientation, "oriented_size": list(oriented),
        "target_box_px": list(target) if target else None, "output_size_px": list(actual),
        "resampling": "Lanczos interpolation" if actual != oriented else "none",
        "input_has_transparency": source_alpha_range[0] < 255,
        "output_has_transparency": fmt == "PNG" and alpha_range[0] < 255,
        "jpeg_flattened": flattened,
        "jpeg_background_rgb": list(background) if flattened else None,
        "dpi_metadata": requested_dpi, "icc_profile_copied": copied_profile,
        "physical_size_mm_at_dpi": [round(v / requested_dpi * 25.4, 2) for v in actual] if requested_dpi else None,
        "warnings": warnings,
    }


def main():
    p = argparse.ArgumentParser(description="Plan/export non-destructive raster deliverables, singly or as a non-recursive batch. Resizing uses interpolation and does not reconstruct missing details.")
    p.add_argument("--input", required=True, help="input image or directory; batches scan direct children only")
    p.add_argument("--output-dir", required=True, help="output directory; for batch it must be outside the input directory")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--pixels", type=lambda x: parse_pair(x, True), metavar="WIDTHxHEIGHT", help="maximum pixel bounding box, fit without cropping")
    group.add_argument("--physical-mm", type=parse_pair, metavar="WIDTHxHEIGHT", help="maximum print box in mm; requires --dpi")
    p.add_argument("--dpi", type=float, help="DPI for physical sizing and output metadata; does not add image detail")
    p.add_argument("--format", choices=("png", "jpg"), default="png", help="output raster format (default png)")
    p.add_argument("--background", type=parse_background, help="opaque RGB background for transparent JPEG inputs, e.g. '#ffffff'")
    p.add_argument("--jpeg-quality", type=int, default=95, help="JPEG quality 1..100 (default 95)")
    p.add_argument("--max-megapixels", type=float, default=120.0, help="maximum output megapixels per image (default 120)")
    args = p.parse_args()
    try:
        if args.dpi is not None and (not math.isfinite(args.dpi) or args.dpi <= 0):
            raise ValueError("DPI must be positive and finite")
        if not 1 <= args.jpeg_quality <= 100:
            raise ValueError("JPEG quality must be between 1 and 100")
        if not math.isfinite(args.max_megapixels) or args.max_megapixels <= 0:
            raise ValueError("max megapixels must be positive and finite")
        target = target_size(args.pixels, args.physical_mm, args.dpi)
        source = Path(args.input).expanduser().resolve(strict=True)
        destination_dir = Path(args.output_dir).expanduser().resolve()
        if source.is_dir():
            if is_relative_to(destination_dir, source):
                raise ValueError("batch output directory must be outside the input directory")
            files = sorted((f for f in source.iterdir() if f.is_file() and f.suffix.lower() in SUPPORTED), key=lambda f: f.name.casefold())
            if not files:
                raise ValueError("no supported images found in input directory")
        elif source.is_file():
            files = [source]
        else:
            raise ValueError("input is not a file or directory")
        destination_dir.mkdir(parents=True, exist_ok=True)
        report_path = destination_dir / "export-report.json"
        if report_path.exists() or report_path.is_symlink():
            raise FileExistsError("export-report.json already exists; choose a new output directory")
        records = []
        for file in files:
            destination = destination_dir / (file.stem + "-export." + args.format)
            try:
                records.append(process(file, destination, target, args.dpi,
                                       "JPEG" if args.format == "jpg" else "PNG",
                                       args.background, args.jpeg_quality,
                                       int(args.max_megapixels * 1_000_000)))
            except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
                records.append({"input": str(file), "output": str(destination),
                                "status": "failed", "error": str(exc)})
        report = {"method": "Lanczos interpolation / format conversion; not AI super-resolution",
                  "target_box_px": list(target) if target else None,
                  "requested_physical_mm": list(args.physical_mm) if args.physical_mm else None,
                  "requested_dpi": args.dpi, "records": records,
                  "success_count": sum(x["status"] == "ok" for x in records),
                  "failure_count": sum(x["status"] != "ok" for x in records)}
        with report_path.open("x", encoding="utf-8") as out:
            json.dump(report, out, ensure_ascii=False, indent=2)
            out.write("\n")
        print(json.dumps({"report": str(report_path), "success_count": report["success_count"],
                          "failure_count": report["failure_count"]}, ensure_ascii=False, indent=2))
        return 0 if report["failure_count"] == 0 else 1
    except (OSError, ValueError) as exc:
        p.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
