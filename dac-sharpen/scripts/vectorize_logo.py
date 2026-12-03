#!/usr/bin/env python3
"""Convert simple, explicitly colored flat artwork into an approximate SVG.

The image's pixels are classified against supplied RGB swatches. Default mode
preserves the binary pixel mask as disjoint rectangles. Optional contour mode
uses OpenCV boundary polygons, optionally simplified; it is an approximation.
Neither mode interprets text, preserves partial alpha, or recovers originals.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

try:
    import numpy as np
    from PIL import Image, ImageOps, UnidentifiedImageError
except ImportError as exc:
    print(f"error: vectorize_logo requires Pillow and NumPy: {exc}", file=sys.stderr)
    sys.exit(2)
from image_safety import ensure_rgb_profile, ensure_supported_depth

MAX_PIXELS = 2_000_000
MAX_COLORS = 8
MAX_RECTS = 100_000
MAX_CONTOUR_PIXELS = 500_000
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def color_arg(value):
    if not HEX.fullmatch(value):
        raise argparse.ArgumentTypeError("colors must be #RRGGBB")
    return value.lower()


def runs_to_rectangles(mask, remaining):
    """Represent a binary pixel mask exactly by disjoint axis-aligned rectangles."""
    active = {}
    rectangles = []
    for y, row in enumerate(mask):
        # False padding ensures both transitions are paired even at image borders.
        transitions = np.flatnonzero(np.diff(np.pad(row.astype(np.int8), (1, 1))))
        current = set(zip(transitions[::2].tolist(), transitions[1::2].tolist()))
        for interval in active.keys() - current:
            start_y = active.pop(interval)
            rectangles.append((interval[0], start_y, interval[1], y))
        for interval in current - active.keys():
            active[interval] = y
        if len(rectangles) + len(active) > remaining:
            raise ValueError(f"vectorization exceeds {MAX_RECTS} rectangles; use a simpler or smaller image")
    height = mask.shape[0]
    for (x1, x2), start_y in active.items():
        rectangles.append((x1, start_y, x2, height))
    if len(rectangles) > remaining:
        raise ValueError(f"vectorization exceeds {MAX_RECTS} rectangles; use a simpler or smaller image")
    return rectangles


def contour_paths(mask, simplify, remaining):
    """Approximate a mask with nested boundary paths and even-odd hole filling."""
    try:
        import cv2
    except ImportError as exc:
        raise ValueError(f"contour mode requires OpenCV (cv2): {exc}") from exc
    if mask.size > MAX_CONTOUR_PIXELS:
        raise ValueError(f"contour mode is limited to {MAX_CONTOUR_PIXELS} pixels")
    # Four-times pixel grid reduces subpixel bias when tracing pixel-center borders.
    scale = 4
    grid = np.pad(np.repeat(np.repeat(mask.astype(np.uint8), scale, axis=0), scale, axis=1), 1)
    contours, _ = cv2.findContours(grid, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    paths, vertex_count = [], 0
    for contour in contours:
        if simplify > 0:
            contour = cv2.approxPolyDP(contour, simplify * scale, True)
        pts = contour.reshape((-1, 2))
        if len(pts) < 3:
            raise ValueError("contour simplification collapsed a small feature; reduce --simplify")
        vertex_count += len(pts)
        if vertex_count > remaining:
            raise ValueError(f"contour has more than {MAX_RECTS} vertices; simplify the source")
        coords = [((int(x) - 1) / scale, (int(y) - 1) / scale) for x, y in pts]
        def fmt(v):
            return f"{v:.2f}".rstrip("0").rstrip(".")
        path = "M" + " L".join(f"{fmt(x)} {fmt(y)}" for x, y in coords) + "Z"
        paths.append(path)
    return paths, vertex_count


def run(args):
    if not args.color or len(args.color) > MAX_COLORS:
        raise ValueError(f"provide 1–{MAX_COLORS} distinct --color values")
    if len(set(args.color)) != len(args.color):
        raise ValueError("duplicate colors are not allowed")
    if not (0 <= args.tolerance <= 441):
        raise ValueError("--tolerance must be between 0 and 441")
    if not (1 <= args.alpha_threshold <= 255):
        raise ValueError("--alpha-threshold must be between 1 and 255")
    if not (0 <= args.simplify <= 2):
        raise ValueError("--simplify must be between 0 and 2 input pixels")
    if args.mode == "pixels" and args.simplify != 0:
        raise ValueError("--simplify is only available with --mode contours")
    source = Path(args.input).expanduser().resolve(strict=True)
    dest = Path(args.output).expanduser()
    if dest.suffix.lower() != ".svg":
        raise ValueError("output must be an .svg file")
    if dest.exists() or dest.is_symlink() or source == dest.resolve():
        raise FileExistsError(f"refusing to overwrite {dest}")
    ensure_supported_depth(source)
    with Image.open(source) as img:
        ensure_supported_depth(source, img)
        ensure_rgb_profile(img.info.get("icc_profile"), source)
        if img.width * img.height > MAX_PIXELS:
            raise ValueError(f"input exceeds {MAX_PIXELS} pixels; prepare a smaller source first")
        if not ("A" in img.getbands() or "transparency" in img.info):
            raise ValueError("input must have a transparent exterior; use an image with an alpha channel")
        oriented = ImageOps.exif_transpose(img)
        rgba = np.asarray(oriented.convert("RGBA"), dtype=np.uint8)
    height, width = rgba.shape[:2]
    alpha = rgba[:, :, 3]
    visible = alpha >= args.alpha_threshold
    if not bool(np.any(alpha == 0)):
        raise ValueError("no fully transparent pixels found; transparent exterior is required")
    if not bool(np.any(visible)):
        raise ValueError("no visible pixels meet the alpha threshold")
    rgb = rgba[:, :, :3].astype(np.int32)
    # Assign a pixel to its nearest supplied color. Class masks are exclusive.
    best = np.full((height, width), np.iinfo(np.int32).max, dtype=np.int32)
    index = np.full((height, width), -1, dtype=np.int8)
    for i, color in enumerate(args.color):
        swatch = np.array([int(color[k:k + 2], 16) for k in (1, 3, 5)], dtype=np.int32)
        delta = rgb - swatch
        dist = np.sum(delta * delta, axis=2, dtype=np.int32)
        replace = dist < best
        index[replace] = i
        best[replace] = dist[replace]
    matched = visible & (best <= args.tolerance * args.tolerance)
    unmatched = int(np.count_nonzero(visible & ~matched))
    if unmatched and not args.allow_unmatched:
        raise ValueError(f"{unmatched} visible pixels do not match the supplied colors; add swatches, adjust tolerance, or explicitly use --allow-unmatched")
    if not np.any(matched):
        raise ValueError("no visible pixels match supplied colors")
    shapes = []
    classes = []
    total = 0
    for i, color in enumerate(args.color):
        mask = matched & (index == i)
        count = int(np.count_nonzero(mask))
        if not count:
            classes.append({"color": color, "pixels": 0, "segments_or_vertices": 0})
            continue
        if args.mode == "contours":
            paths, count_paths = contour_paths(mask, args.simplify, MAX_RECTS - total)
            d = " ".join(paths)
        else:
            rects = runs_to_rectangles(mask, MAX_RECTS - total)
            count_paths = len(rects)
            # Disjoint rectangular subpaths reproduce the binary mask without filling holes.
            d = " ".join(f"M{x1} {y1}H{x2}V{y2}H{x1}Z" for x1, y1, x2, y2 in rects)
        total += count_paths
        shapes.append(f'<path fill="{color}" fill-rule="evenodd" d="{d}"/>')
        classes.append({"color": color, "pixels": count, "segments_or_vertices": count_paths})
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}">\n' + "\n".join(shapes) + "\n</svg>\n")
    dest.parent.mkdir(parents=True, exist_ok=True)
    file = dest.open("x", encoding="utf-8")
    try:
        with file:
            file.write(svg)
    except Exception:
        try:
            os.unlink(dest)
        except OSError:
            pass
        raise
    print(json.dumps({"status": "ok", "output": str(dest.resolve()), "source_size": [width, height], "mode": args.mode, "simplify_pixels": args.simplify,
                      "colors": classes, "unmatched_visible_pixels_dropped": unmatched,
                      "partly_transparent_pixels_binarized": int(np.count_nonzero((alpha > 0) & (alpha < 255))),
                      "note": "Approximate vector of explicitly classified pixels, not an original or editable text. "
                              "Pixel mode preserves pixel stair-steps; contour mode uses approximate polygons and may change fine strokes. "
                              "Alpha is thresholded and colors are replaced by supplied swatches; gradients and texture are lost. "
                              "Inspect against the input at intended use size; embedded color profiles are not converted."},
                     ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Trace a simple transparent flat-color image as SVG paths. It does not recover an official vector or editable text.")
    parser.add_argument("--input", required=True, help="source with transparent pixels; EXIF orientation is normalized")
    parser.add_argument("--output", required=True, help="new SVG; never overwrites existing files")
    parser.add_argument("--color", action="append", type=color_arg, required=True, metavar="'#RRGGBB'", help="known color to preserve; repeat for each color (1–8)")
    parser.add_argument("--tolerance", type=int, default=32, help="Euclidean RGB distance for nearest swatch, 0–441 (default: 32)")
    parser.add_argument("--alpha-threshold", type=int, default=128, help="pixels below this alpha become transparent; 1–255 (default: 128)")
    parser.add_argument("--mode", choices=("pixels", "contours"), default="pixels", help="pixels: pixel-accurate stair-stepped paths; contours: approximate OpenCV boundary polygons with nested holes (requires cv2, max 500k pixels)")
    parser.add_argument("--simplify", type=float, default=0, help="contours mode only: Douglas-Peucker tolerance in input pixels, 0–2; may alter fine details (default: 0)")
    parser.add_argument("--allow-unmatched", action="store_true", help="explicitly discard visible pixels outside supplied color tolerances")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
