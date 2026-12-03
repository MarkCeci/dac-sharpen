#!/usr/bin/env python3
"""Create non-destructive previews of localized color and transparency changes.

Both operations require an explicit edit rectangle. They do not detect logos,
verify text, infer official colors or guarantee an artifact-free result.
"""
import argparse
from collections import deque
import json
from pathlib import Path
import sys

from PIL import Image, ImageOps
from image_safety import ensure_rgb_profile, ensure_supported_depth


def box_arg(value):
    try:
        box = tuple(int(v) for v in value.split(','))
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Use x,y,width,height integers') from exc
    if len(box) != 4 or box[0] < 0 or box[1] < 0 or box[2] <= 0 or box[3] <= 0:
        raise argparse.ArgumentTypeError('Use nonnegative x,y and positive width,height')
    return box


def inside(box, size, label):
    x, y, w, h = box
    if x + w > size[0] or y + h > size[1]:
        raise ValueError(f'{label} exceeds oriented image dimensions {size}')


def read_image(path):
    ensure_supported_depth(path)
    with Image.open(path) as im:
        ensure_supported_depth(path, im)
        if im.mode not in {'1', 'L', 'LA', 'P', 'RGB', 'RGBA'}:
            raise ValueError(f'Unsupported image mode {im.mode}; high-bit-depth or CMYK images require a deliberate conversion using a suitable tool')
        icc = im.info.get('icc_profile')
        ensure_rgb_profile(icc, path)
        oriented = ImageOps.exif_transpose(im)
        rgba = oriented.convert('RGBA')
        rgba.load()
    return rgba, icc


def opaque_median(img, box):
    x, y, w, h = box
    part = img.crop((x, y, x+w, y+h))
    part.thumbnail((600, 600), Image.Resampling.NEAREST)
    channels = [[0] * 256 for _ in range(3)]
    n = 0
    for r, g, b, a in part.getdata():
        if a >= 250:
            for hist, val in zip(channels, (r, g, b)):
                hist[val] += 1
            n += 1
    if not n:
        raise ValueError('Color sample has no near-opaque pixels (alpha >= 250)')
    medians = []
    for hist in channels:
        total = 0
        for value, count in enumerate(hist):
            total += count
            if total >= (n + 1)//2:
                medians.append(value)
                break
    return medians, n


def match_color(image, reference, source_box, reference_box, edit_box, tolerance):
    inside(source_box, image.size, 'source sample')
    inside(reference_box, reference.size, 'reference sample')
    inside(edit_box, image.size, 'edit ROI')
    source, sn = opaque_median(image, source_box)
    target, tn = opaque_median(reference, reference_box)
    delta = [target[i] - source[i] for i in range(3)]
    out = image.copy()
    pix = out.load()
    x, y, w, h = edit_box
    changed = 0
    squared_tol = tolerance * tolerance
    for iy in range(y, y+h):
        for ix in range(x, x+w):
            r, g, b, a = pix[ix, iy]
            if a == 0 or sum((c-s)**2 for c, s in zip((r,g,b), source)) > squared_tol:
                continue
            rgb = tuple(max(0, min(255, c + d)) for c, d in zip((r,g,b), delta))
            if rgb != (r,g,b):
                pix[ix, iy] = (*rgb, a)
                changed += 1
    return out, {'source_median_rgb': source, 'reference_median_rgb': target,
                 'source_sample_count': sn, 'reference_sample_count': tn,
                 'delta_rgb': delta, 'rgb_distance_tolerance': tolerance,
                 'changed_pixels': changed,
                 'note': 'RGB samples are approximate, not official brand colors; '
                         'inspect matching regions and result visually.'}


def clean_edge(image, edit_box, alpha_max, max_area):
    inside(edit_box, image.size, 'edit ROI')
    x0, y0, w, h = edit_box
    if w*h > 1_000_000:
        raise ValueError('ROI is too large for conservative component inspection; choose a smaller ROI')
    alpha = image.getchannel('A')
    px = alpha.load()
    visited = set()
    to_clear = []
    examined = 0
    # A component contains pixels with alpha 1..alpha_max only. Any adjacent
    # stronger-alpha pixel or crossing the ROI boundary protects the component.
    for y in range(y0, y0+h):
        for x in range(x0, x0+w):
            if (x, y) in visited or not (0 < px[x,y] <= alpha_max):
                continue
            queue = deque([(x,y)])
            visited.add((x,y))
            component = []
            protected = False
            while queue:
                cx, cy = queue.popleft()
                component.append((cx,cy))
                if len(component) > max_area:
                    protected = True
                for dy in (-1,0,1):
                    for dx in (-1,0,1):
                        if dx == 0 and dy == 0:
                            continue
                        nx, ny = cx+dx, cy+dy
                        if nx < 0 or ny < 0 or nx >= image.width or ny >= image.height:
                            continue
                        a = px[nx,ny]
                        if nx < x0 or ny < y0 or nx >= x0+w or ny >= y0+h:
                            if a > 0:
                                protected = True
                            continue
                        if a > alpha_max:
                            protected = True
                        elif a > 0 and (nx,ny) not in visited:
                            visited.add((nx,ny))
                            queue.append((nx,ny))
            examined += 1
            if not protected and len(component) <= max_area:
                to_clear.extend(component)
    out = image.copy()
    data = out.load()
    for x,y in to_clear:
        data[x,y] = (0,0,0,0)
    return out, {'alpha_max': alpha_max, 'max_component_area': max_area,
                 'components_examined': examined, 'changed_pixels': len(to_clear),
                 'note': 'Only isolated low-alpha components were removed. Thin '
                         'isolated marks can still be intentional; review against '
                         'original on both light and dark backgrounds. Stronger '
                         'or opaque color fringes are not removed.'}


def safe_paths(input_paths, output, report):
    inputs = [Path(p).expanduser().resolve(strict=True) for p in input_paths]
    dest = Path(output).expanduser().resolve()
    rep = Path(report).expanduser().resolve()
    if dest.suffix.lower() != '.png':
        raise ValueError('Output must be PNG to preserve transparency')
    if dest in inputs or rep in inputs or dest == rep:
        raise ValueError('Output/report must not overwrite input or each other')
    for p in (dest, rep):
        if p.exists() or p.is_symlink():
            raise FileExistsError(f'Refusing to overwrite {p}')
        if not p.parent.is_dir():
            raise ValueError(f'Output parent does not exist: {p.parent}')
    return inputs, dest, rep


def write_results(image, icc, dest, report_path, report):
    created = []
    try:
        with dest.open('xb') as f:
            created.append(dest)
            kwargs = {'icc_profile': icc} if icc else {}
            image.save(f, format='PNG', **kwargs)
        with report_path.open('x', encoding='utf-8') as f:
            created.append(report_path)
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.write('\n')
    except Exception:
        for p in created:
            p.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description='Make local, non-destructive color or transparent-edge previews. Check results visually; never assumes official colors.')
    sub = parser.add_subparsers(dest='operation', required=True)
    color = sub.add_parser('match-color', help='Shift similar RGB pixels inside an explicitly selected rectangle')
    color.add_argument('--input', required=True)
    color.add_argument('--reference', required=True)
    color.add_argument('--source-roi', type=box_arg, required=True, help='uniform sample from input: x,y,w,h')
    color.add_argument('--reference-roi', type=box_arg, required=True, help='corresponding uniform reference sample: x,y,w,h')
    color.add_argument('--edit-roi', type=box_arg, required=True, help='bounded edit area x,y,w,h on input')
    color.add_argument('--tolerance', type=int, default=30, help='RGB Euclidean distance from source sample, 0..441 (default 30)')
    color.add_argument('--assume-same-profile', action='store_true', help='explicitly allow RGB comparison when ICC profiles differ')
    clean = sub.add_parser('clean-edge', help='Conservatively remove isolated faint components inside a specified ROI')
    clean.add_argument('--input', required=True)
    clean.add_argument('--edit-roi', type=box_arg, required=True, help='bounded inspection area x,y,w,h')
    clean.add_argument('--alpha-max', type=int, default=16, help='maximum alpha of isolated candidates, 1..64 (default 16)')
    clean.add_argument('--max-area', type=int, default=1, help='maximum candidate component pixels, 1..64 (default 1)')
    for subparser in (color, clean):
        subparser.add_argument('--output', required=True, help='new PNG preview path; never overwrites')
        subparser.add_argument('--report', required=True, help='new JSON report path; never overwrites')
    args = parser.parse_args()
    try:
        input_paths = [args.input] + ([args.reference] if args.operation == 'match-color' else [])
        paths, output, report_path = safe_paths(input_paths, args.output, args.report)
        image, icc = read_image(paths[0])
        if args.operation == 'match-color':
            if not 0 <= args.tolerance <= 441:
                raise ValueError('tolerance must be between 0 and 441')
            reference, ref_icc = read_image(paths[1])
            if icc != ref_icc and not args.assume_same_profile:
                raise ValueError('ICC profiles differ or only one exists; convert to a common profile or explicitly use --assume-same-profile')
            result, details = match_color(image, reference, args.source_roi, args.reference_roi, args.edit_roi, args.tolerance)
        else:
            if not 1 <= args.alpha_max <= 64 or not 1 <= args.max_area <= 64:
                raise ValueError('alpha-max and max-area must be between 1 and 64')
            result, details = clean_edge(image, args.edit_roi, args.alpha_max, args.max_area)
        report = {'operation': args.operation, 'input': str(paths[0]), 'output': str(output),
                  'size': list(result.size), 'edit_roi_xywh': list(args.edit_roi),
                  'icc_preserved': bool(icc), 'details': details,
                  'limitations': 'Preview only; no text, logo or visual-fidelity validation. Other image metadata may not be retained.'}
        if len(paths) == 2:
            report['reference'] = str(paths[1])
            report['icc_profiles_match'] = (icc == ref_icc) if icc and ref_icc else None
            report['color_profile_note'] = ('ICC profiles absent or incomplete; matching RGB values do not prove matching displayed colors.'
                                            if not icc or not ref_icc else
                                            'Embedded ICC profile data were compared; no profile conversion was performed.')
        write_results(result, icc, output, report_path, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2

if __name__ == '__main__':
    sys.exit(main())
