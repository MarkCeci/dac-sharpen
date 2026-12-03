#!/usr/bin/env python3
"""Apply a prepared image patch to a specified region without changing other pixels.

This does not generate, inpaint or recognize content.  The caller supplies a
properly aligned replacement patch (including any background needed to hide
old pixels). Input coordinates refer to pixels after EXIF orientation.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageOps, UnidentifiedImageError
from image_safety import ensure_rgb_profile, ensure_supported_depth


SUPPORTED_MODES = {"1", "L", "LA", "P", "RGB", "RGBA"}


def parse_box(value: str) -> tuple[int, int, int, int]:
    try:
        parts = tuple(int(n) for n in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected x,y,width,height as integers") from exc
    if len(parts) != 4 or parts[0] < 0 or parts[1] < 0 or parts[2] < 1 or parts[3] < 1:
        raise argparse.ArgumentTypeError("expected nonnegative x,y and positive width,height")
    return parts


def open_rgba(path: Path) -> tuple[Image.Image, bytes | None]:
    ensure_supported_depth(path)
    with Image.open(path) as source:
        ensure_supported_depth(path, source)
        if source.mode not in SUPPORTED_MODES:
            raise ValueError(f"unsupported {source.mode} mode in {path}; convert deliberately to 8-bit RGB/RGBA first")
        profile = source.info.get("icc_profile")
        ensure_rgb_profile(profile, path)
        corrected = ImageOps.exif_transpose(source)
        rgba = corrected.convert("RGBA")
        rgba.load()
    return rgba, profile


def within(box: tuple[int, int, int, int], image: Image.Image, name: str) -> None:
    x, y, w, h = box
    if x + w > image.width or y + h > image.height:
        raise ValueError(f"{name} {box} exceeds image size {image.size}")


def crop_xywh(image: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    x, y, w, h = box
    return image.crop((x, y, x + w, y + h))


def parse_args():
    parser = argparse.ArgumentParser(description=(
        "Apply an already prepared patch inside one rectangle. Pixels outside the rectangle "
        "remain unchanged in the EXIF-oriented RGBA representation. Does not generate or repair a patch."))
    parser.add_argument("--original", required=True, help="base image; never overwritten")
    parser.add_argument("--patch", required=True, help="already aligned RGB/RGBA patch image; never overwritten")
    parser.add_argument("--roi", required=True, type=parse_box, metavar="X,Y,W,H", help="target rectangle in the oriented base image")
    parser.add_argument("--patch-roi", type=parse_box, metavar="X,Y,W,H", help="optional rectangle to crop from the oriented patch source; must match target width/height exactly")
    parser.add_argument("--mask", help="optional L/RGBA mask sized exactly to target; black or transparent means preserve original, white or opaque means apply patch")
    parser.add_argument("--output", required=True, help="new PNG file; never overwrites any existing path")
    parser.add_argument("--allow-profile-mismatch", action="store_true", help="allow distinct embedded ICC profiles without conversion (may shift colors)")
    return parser.parse_args()


def run(args):
    original = Path(args.original).expanduser().resolve(strict=True)
    patch = Path(args.patch).expanduser().resolve(strict=True)
    mask = Path(args.mask).expanduser().resolve(strict=True) if args.mask else None
    target = Path(args.output).expanduser()
    if target.suffix.lower() != ".png":
        raise ValueError("output must be a PNG")
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"refusing to overwrite {target}")
    if target.resolve() in {p for p in (original, patch, mask) if p is not None}:
        raise ValueError("output cannot be one of the inputs")
    base, base_profile = open_rgba(original)
    foreground, patch_profile = open_rgba(patch)
    within(args.roi, base, "target ROI")
    if base_profile != patch_profile and not args.allow_profile_mismatch:
        raise ValueError("embedded ICC profiles differ or only one is present; convert to a common profile first or explicitly allow mismatch")
    if args.patch_roi is not None:
        within(args.patch_roi, foreground, "patch ROI")
        foreground = crop_xywh(foreground, args.patch_roi)
    x, y, w, h = args.roi
    if foreground.size != (w, h):
        raise ValueError(f"patch size {foreground.size} does not match target {(w, h)}; prepare an aligned patch or specify --patch-roi")
    opacity = foreground.getchannel("A")
    if mask:
        ensure_supported_depth(mask)
        with Image.open(mask) as input_mask:
            ensure_supported_depth(mask, input_mask)
            corrected = ImageOps.exif_transpose(input_mask)
            if corrected.size != (w, h):
                raise ValueError(f"mask size {corrected.size} does not match target {(w, h)}")
            # RGBA/LA and transparent palette masks use alpha; grayscale or RGB masks use luminance.
            if "A" in corrected.getbands():
                selection = corrected.getchannel("A")
            elif corrected.mode == "P" and "transparency" in corrected.info:
                selection = corrected.convert("RGBA").getchannel("A")
            else:
                selection = corrected.convert("L")
            selection.load()
        opacity = ImageChops.multiply(opacity, selection)
    foreground.putalpha(opacity)
    background = crop_xywh(base, args.roi)
    composite = Image.alpha_composite(background, foreground)
    # Even RGB values of fully transparent base pixels are retained when no patch is applied.
    affected = opacity.point(lambda a: 255 if a > 0 else 0)
    background.paste(composite, (0, 0), affected)
    base.paste(background, (x, y))
    target.parent.mkdir(parents=True, exist_ok=True)
    save_options = {"icc_profile": base_profile} if base_profile else {}
    output_file = target.open("xb")
    try:
        with output_file as f:
            base.save(f, format="PNG", **save_options)
    except Exception:
        # A failed save should not leave a file that appears to be a valid result.
        try:
            target.unlink()
        except OSError:
            pass
        raise
    print(json.dumps({"status": "ok", "output": str(target.resolve()), "size": list(base.size),
                      "target_roi_xywh": list(args.roi), "patch_applied_pixels": w * h - opacity.histogram()[0],
                      "original_icc_preserved": bool(base_profile),
                      "profiles_match": (base_profile == patch_profile) if base_profile and patch_profile else None,
                      "note": "EXIF orientation normalized; metadata other than ICC is not preserved. "
                              "Patch alpha blends over existing pixels, so old content must be covered by an opaque replacement where needed. "
                              "If profiles are absent or mismatched, RGB color appearance is not guaranteed. "
                              "Visual alignment, glyph accuracy, color, and result still need inspection."}, ensure_ascii=False, indent=2))


def main():
    args = parse_args()
    try:
        run(args)
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
