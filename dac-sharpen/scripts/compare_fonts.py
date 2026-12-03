#!/usr/bin/env python3
"""Render font specimens for manual comparison; never modify the reference."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont, ImageOps
from image_safety import ensure_supported_depth


def parse_font(spec):
    if "=" not in spec:
        raise ValueError("font must be LABEL=PATH or LABEL=PATH#FACE_INDEX")
    label, path_spec = spec.split("=", 1)
    if not label.strip() or not path_spec:
        raise ValueError("font label and path are required")
    index = 0
    match = re.search(r"#(\d+)$", path_spec)
    if match:
        index = int(match.group(1))
        path_spec = path_spec[:match.start()]
    return label, Path(path_spec).expanduser().resolve(strict=True), index


def parse_box(value):
    parts = tuple(int(x) for x in value.split(","))
    if len(parts) != 4 or min(parts[:2]) < 0 or min(parts[2:]) <= 0:
        raise ValueError("ROI must be x,y,width,height")
    return parts


def font_coverage(path, face, text):
    """Best-effort cmap coverage via Fontconfig; this is not shaping validation."""
    binary = shutil.which("fc-query")
    if not binary:
        return {"status": "unverified", "reason": "fc-query not installed"}
    try:
        proc = subprocess.run([binary, "-i", str(face), "-f", "%{charset}", str(path)],
                              capture_output=True, text=True, timeout=10, check=False)
        if proc.returncode or not proc.stdout.strip():
            return {"status": "unverified", "reason": "font charset query failed"}
        intervals = []
        for item in proc.stdout.split():
            lo, sep, hi = item.partition("-")
            intervals.append((int(lo, 16), int(hi if sep else lo, 16)))
        missing = list(dict.fromkeys(char for char in text
                         if not any(lo <= ord(char) <= hi for lo, hi in intervals)))
        return {"status": "missing_glyphs" if missing else "covered",
                "missing_characters": missing,
                "note": "Character-map coverage only; does not verify handwriting style or complex text shaping."}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"status": "unverified", "reason": "font charset query unavailable or timed out"}


def main():
    p = argparse.ArgumentParser(description="Render comparable font samples for human review; cannot prove a glyph matches the source.")
    p.add_argument("--text", required=True, help="exact text, including simplified/traditional characters")
    p.add_argument("--font", action="append", required=True, help="repeat LABEL=PATH[#FACE_INDEX] for candidate fonts")
    p.add_argument("--output", required=True, help="new PNG path; never overwrites")
    p.add_argument("--report", required=True, help="new JSON report path; never overwrites")
    p.add_argument("--reference", help="original text image for visual comparison")
    p.add_argument("--roi", help="reference crop x,y,width,height, after EXIF orientation")
    p.add_argument("--color", default="#dc2028", help="sample text color as #RRGGBB")
    args = p.parse_args()
    try:
        if not args.text or "\n" in args.text or len(args.text) > 100:
            raise ValueError("text must contain 1–100 characters on a single line")
        if args.roi and not args.reference:
            raise ValueError("--roi requires --reference")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", args.color):
            raise ValueError("--color must be #RRGGBB")
        fonts = [parse_font(v) for v in args.font]
        out, report = Path(args.output).expanduser().resolve(), Path(args.report).expanduser().resolve()
        protected = {f[1] for f in fonts}
        if args.reference:
            protected.add(Path(args.reference).expanduser().resolve(strict=True))
        if out == report or out in protected or report in protected or out.exists() or report.exists():
            raise ValueError("output and report must be distinct new paths, not input files")
        if out.suffix.lower() != ".png":
            raise ValueError("output must be a PNG")
        for parent in (out.parent, report.parent):
            parent.mkdir(parents=True, exist_ok=True)
        reference = None
        if args.reference:
            ensure_supported_depth(args.reference)
            with Image.open(args.reference) as img:
                ensure_supported_depth(args.reference, img)
                reference = ImageOps.exif_transpose(img).convert("RGBA")
            if args.roi:
                x, y, w, h = parse_box(args.roi)
                if x + w > reference.width or y + h > reference.height:
                    raise ValueError("reference ROI outside image")
                reference = reference.crop((x, y, x + w, y + h))
        width, row_h, header_h = 1300, 220, 36
        rows = len(fonts) + bool(reference)
        sheet = Image.new("RGB", (width, rows * (row_h + header_h) + 20), "white")
        d = ImageDraw.Draw(sheet)
        if reference:
            d.text((12, 6), "REFERENCE", fill="black")
            reference.thumbnail((width - 24, 160), Image.Resampling.LANCZOS)
            bg = Image.new("RGBA", reference.size, "white")
            bg.alpha_composite(reference)
            sheet.paste(bg.convert("RGB"), (12, header_h))
        base = (row_h + header_h) if reference else 0
        summaries = []
        for i, (label, path, face) in enumerate(fonts):
            font = ImageFont.truetype(str(path), 150, index=face)
            box = font.getbbox(args.text)
            if box is None:
                raise ValueError(f"font rendered no visible text: {label}")
            x0, y0, x1, y1 = box
            ink_w, ink_h = max(1, x1-x0), max(1, y1-y0)
            layer = Image.new("RGBA", (ink_w + 12, ink_h + 12), (0, 0, 0, 0))
            ImageDraw.Draw(layer).text((6-x0, 6-y0), args.text, font=font, fill=args.color)
            scale = min(1.0, (width - 24) / layer.width, row_h / layer.height)
            if scale < 1:
                layer = layer.resize((max(1, round(layer.width*scale)), max(1, round(layer.height*scale))), Image.Resampling.LANCZOS)
            y = base + i * (row_h + header_h)
            d.text((12, y + 6), label, fill="black")
            bg = Image.new("RGBA", layer.size, "white")
            bg.alpha_composite(layer)
            sheet.paste(bg.convert("RGB"), (12, y + header_h))
            summaries.append({"label": label, "font_path": str(path), "face_index": face,
                              "font_size_px": 150, "ink_bbox_px": list(box), "preview_scale": scale,
                              "glyph_coverage": font_coverage(path, face, args.text)})
        with out.open("xb") as f:
            sheet.save(f, format="PNG")
        payload = {"text": args.text, "reference": args.reference, "reference_roi_xywh": args.roi,
                   "candidates": summaries, "note": "Human review required: optional character-map coverage does not verify glyph shape, script style, width, size, weight or spacing; reference and candidates are not automatically matched for physical size, and text in a font is not the original logo."}
        with report.open("x", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(json.dumps({"preview": str(out), "report": str(report)}, ensure_ascii=False))
        return 0
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
