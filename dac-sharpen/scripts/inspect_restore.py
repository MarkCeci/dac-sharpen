#!/usr/bin/env python3
"""Produce inspection evidence for an original image and a restoration.

This creates preview images and a diagnostic JSON report; it never modifies the
source or restoration. Coordinates are in pixels after EXIF orientation.
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps
from image_safety import ensure_supported_depth


NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
MAX_PREVIEW_EDGE = 900


def parse_box(value):
    try:
        values = tuple(int(part) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("box coordinates must be integers") from exc
    if len(values) != 4 or values[0] < 0 or values[1] < 0 or values[2] <= 0 or values[3] <= 0:
        raise argparse.ArgumentTypeError("box must be x,y,width,height with nonnegative x/y and positive size")
    return values


def parse_region(value, explicit_pair=False):
    parts = value.split(":")
    if len(parts) not in (2, 3) or not NAME_RE.fullmatch(parts[0]):
        raise argparse.ArgumentTypeError("use NAME:x,y,width,height[:x,y,width,height]; NAME must use ASCII letters, digits, - or _")
    if explicit_pair and len(parts) != 3:
        raise argparse.ArgumentTypeError("color regions require explicit original and result boxes")
    return parts[0], parse_box(parts[1]), parse_box(parts[2]) if len(parts) == 3 else None


def ensure_inside(box, size, label):
    x, y, width, height = box
    if x + width > size[0] or y + height > size[1]:
        raise ValueError(f"{label} region {box} exceeds oriented image size {size}")


def approximate_box(box, original_size, result_size):
    x, y, width, height = box
    x1 = round(x * result_size[0] / original_size[0])
    y1 = round(y * result_size[1] / original_size[1])
    x2 = round((x + width) * result_size[0] / original_size[0])
    y2 = round((y + height) * result_size[1] / original_size[1])
    x1 = min(x1, result_size[0] - 1)
    y1 = min(y1, result_size[1] - 1)
    x2 = min(result_size[0], max(x1 + 1, x2))
    y2 = min(result_size[1], max(y1 + 1, y2))
    return x1, y1, x2 - x1, y2 - y1


def crop_box(image, box):
    x, y, width, height = box
    return image.crop((x, y, x + width, y + height))


def read_image(path):
    ensure_supported_depth(path)
    with Image.open(path) as im:
        ensure_supported_depth(path, im)
        info = {
            "encoded_size": list(im.size),
            "encoded_mode": im.mode,
            "format": im.format,
            "exif_orientation": im.getexif().get(274, 1),
            "icc_profile_present": bool(im.info.get("icc_profile")),
            "has_alpha_or_transparency": "A" in im.getbands() or "transparency" in im.info,
        }
        oriented = ImageOps.exif_transpose(im)
        rgba = oriented.convert("RGBA")
        rgba.load()
    info["oriented_size"] = list(rgba.size)
    alpha = rgba.getchannel("A")
    info["alpha_extrema"] = list(alpha.getextrema())
    counts = alpha.histogram()
    info["transparent_pixels"] = counts[0]
    info["partially_transparent_pixels"] = sum(counts[1:255])
    info["alpha_bands"] = {
        "0": counts[0],
        "1_to_249": sum(counts[1:250]),
        "250_to_254": sum(counts[250:255]),
        "255": counts[255],
    }
    return rgba, info


def box_statistics(image, box):
    sample = crop_box(image, box)
    sample.thumbnail((600, 600), Image.Resampling.NEAREST)
    hist = [[0] * 256 for _ in range(3)]
    count = 0
    for red, green, blue, alpha in sample.getdata():
        if alpha >= 250:
            for channel, value in zip(hist, (red, green, blue)):
                channel[value] += 1
            count += 1

    def percentile(channel, fraction):
        goal = max(1, math.ceil(count * fraction))
        cumulative = 0
        for val, amount in enumerate(channel):
            cumulative += amount
            if cumulative >= goal:
                return val
        return 255

    return {
        "box_xywh": list(box),
        "sample_size": list(sample.size),
        "near_opaque_sample_pixels": count,
        "median_rgb": [percentile(channel, 0.5) for channel in hist] if count else None,
        "rgb_interquartile_range": [[percentile(channel, 0.25), percentile(channel, 0.75)] for channel in hist] if count else None,
    }


def pair_preview(original, result, background):
    # Identical preview frames, preserving each image's own aspect ratio.
    width, height = original.size
    scale = min(MAX_PREVIEW_EDGE / width, MAX_PREVIEW_EDGE / height)
    frame_w = max(1, round(width * scale))
    frame_h = max(1, round(height * scale))
    header, margin = 26, 12
    page = Image.new("RGB", (frame_w * 2 + margin * 3, frame_h + header + margin * 2), (225, 225, 225))
    draw = ImageDraw.Draw(page)
    for index, (im, label) in enumerate(((original, "Original"), (result, "Restored"))):
        left = margin + index * (frame_w + margin)
        draw.text((left, margin // 2), label, fill=(20, 20, 20))
        frame = Image.new("RGBA", (frame_w, frame_h), background + (255,))
        fit = min(frame_w / im.width, frame_h / im.height)
        rendered = im.resize((max(1, round(im.width * fit)), max(1, round(im.height * fit))), Image.Resampling.LANCZOS)
        frame.alpha_composite(rendered, ((frame_w - rendered.width) // 2, (frame_h - rendered.height) // 2))
        page.paste(frame.convert("RGB"), (left, header + margin))
    return page


def save_exclusive(image, path):
    with path.open("xb") as f:
        image.save(f, format="PNG")


def run(args):
    original_path = Path(args.original).expanduser().resolve(strict=True)
    result_path = Path(args.restored).expanduser().resolve(strict=True)
    output_dir = Path(args.output_dir).expanduser().resolve()
    if original_path == result_path:
        raise ValueError("original and restored must be different files")
    regions = [parse_region(x) for x in args.roi]
    colors = [parse_region(x, explicit_pair=True) for x in args.color_roi]
    names = [x[0] for x in regions]
    if len(set(names)) != len(names):
        raise ValueError("ROI names must be unique")
    color_names = [x[0] for x in colors]
    if len(set(color_names)) != len(color_names):
        raise ValueError("color ROI names must be unique")
    original, original_info = read_image(original_path)
    result, result_info = read_image(result_path)
    mapped = []
    for name, box, result_box in regions:
        ensure_inside(box, original.size, f"original ROI {name}")
        mapped_box = result_box or approximate_box(box, original.size, result.size)
        ensure_inside(mapped_box, result.size, f"restored ROI {name}")
        mapped.append((name, box, mapped_box, result_box is not None))
    for name, box, result_box in colors:
        ensure_inside(box, original.size, f"original color ROI {name}")
        ensure_inside(result_box, result.size, f"restored color ROI {name}")

    filenames = ["overview_light.png", "overview_dark.png", "report.json"]
    filenames += [f"roi_{name}_{bg}.png" for name, _, _, _ in mapped for bg in ("light", "dark")]
    for filename in filenames:
        path = output_dir / filename
        if path.exists() or path.is_symlink() or path.resolve() in (original_path, result_path):
            raise FileExistsError(f"refusing to overwrite {path}; choose a new output directory")
    output_dir.mkdir(parents=True, exist_ok=True)

    for suffix, background in (("light", (255, 255, 255)), ("dark", (32, 32, 32))):
        save_exclusive(pair_preview(original, result, background), output_dir / f"overview_{suffix}.png")
        for name, box, result_box, _ in mapped:
            save_exclusive(pair_preview(crop_box(original, box), crop_box(result, result_box), background), output_dir / f"roi_{name}_{suffix}.png")

    report = {
        "original": {"path": str(original_path), **original_info},
        "restored": {"path": str(result_path), **result_info},
        "scale_xy": [result.width / original.width, result.height / original.height],
        "aspect_ratio_changed": abs(original.width / original.height - result.width / result.height) > 1e-6,
        "regions": [{"name": name, "original_box_xywh": list(box), "restored_box_xywh": list(result_box), "mapping": "explicit" if explicit else "approximate_normalized_mapping"} for name, box, result_box, explicit in mapped],
        "color_regions": [{"name": name, "original": box_statistics(original, box), "restored": box_statistics(result, result_box)} for name, box, result_box in colors],
        "notes": [
            "Compare corresponding color regions only; choose similar, mostly uniform areas. RGB values are approximate and not official colors.",
            "RGB samples are taken without color-profile conversion, exclude alpha below 250, and may be downsampled. Check ICC profiles and visual appearance separately.",
            "A normalized ROI mapping assumes matching framing; AI redraws may shift layout. Use explicit restored coordinates when possible.",
            "Alpha values 250–254 are nearly opaque; a large count, including alpha 254, is not by itself an edge defect. Examine local crops on light and dark backgrounds.",
            "Previews and statistics do not verify text, glyphs, logos, perceptual quality, or authenticity; inspect them manually.",
        ],
        "files": filenames,
    }
    with (output_dir / "report.json").open("x", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(json.dumps({"output_dir": str(output_dir), "report": str(output_dir / "report.json"), "files": filenames}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Create same-frame comparison previews, alpha diagnostics and optional local color samples. Does not verify text or logos.")
    parser.add_argument("--original", required=True, help="original image path")
    parser.add_argument("--restored", required=True, help="restored image path")
    parser.add_argument("--output-dir", required=True, help="directory for generated evidence; refuses to overwrite existing output names")
    parser.add_argument("--roi", action="append", default=[], metavar="NAME:X,Y,W,H[:X,Y,W,H]", help="crop comparison; original pixel coordinates after EXIF orientation, optional explicit restored box; otherwise normalized mapping is approximate. Include edge ROIs to inspect fringe/debris hidden by the overview")
    parser.add_argument("--color-roi", action="append", default=[], metavar="NAME:X,Y,W,H:X,Y,W,H", help="corresponding original/restored uniform color boxes; both sets of coordinates required; repeatable")
    args = parser.parse_args()
    try:
        run(args)
    except (OSError, ValueError, argparse.ArgumentTypeError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    main()
