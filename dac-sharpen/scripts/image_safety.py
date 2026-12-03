"""Reject encoded high-bit-depth sources before Pillow can silently reduce them."""
from pathlib import Path


def jpeg_precision(path):
    """Read JPEG SOF precision without decoding its pixels."""
    with Path(path).open("rb") as stream:
        if stream.read(2) != b"\xff\xd8":
            return None
        while True:
            marker = stream.read(1)
            if not marker:
                return None
            if marker != b"\xff":
                continue
            while marker == b"\xff":
                marker = stream.read(1)
            if not marker or marker in (b"\xd9", b"\xda"):
                return None
            number = marker[0]
            if number in (0x00, 0x01, 0xd8) or 0xd0 <= number <= 0xd7:
                continue
            length_bytes = stream.read(2)
            if len(length_bytes) != 2:
                return None
            length = int.from_bytes(length_bytes, "big")
            if length < 2:
                return None
            if number in {0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf}:
                precision = stream.read(1)
                return precision[0] if precision else None
            stream.seek(length - 2, 1)


def ensure_supported_depth(path, image=None):
    """Reject formats and frame layouts whose bit depth may be silently lost."""
    path = Path(path)
    with path.open("rb") as source:
        header = source.read(29)
    if header[:8] == b"\x89PNG\r\n\x1a\n" and len(header) >= 25 and header[12:16] == b"IHDR":
        depth = header[24]
        if depth > 8:
            raise ValueError(f"{path}: {depth}-bit PNG is unsupported; use a bit-depth-preserving workflow")
    if header[:2] == b"\xff\xd8":
        depth = jpeg_precision(path)
        if depth is None or depth > 8:
            raise ValueError(f"{path}: JPEG bit depth is unsupported or unverifiable; use a bit-depth-preserving workflow")
    if image is not None:
        if getattr(image, "format", None) not in {"PNG", "JPEG", "WEBP", "TIFF", "GIF", "BMP"}:
            raise ValueError(f"{path}: image format {getattr(image, 'format', None)} is unsupported; its bit depth cannot be safely verified")
        if getattr(image, "n_frames", 1) > 1:
            raise ValueError(f"{path}: multi-frame images are unsupported; use a frame-aware workflow")
    if image is not None and getattr(image, "format", None) == "TIFF":
        depth = image.tag_v2.get(258, ())
        values = depth if isinstance(depth, (tuple, list)) else (depth,)
        if any(isinstance(value, int) and value > 8 for value in values):
            raise ValueError(f"{path}: high-bit-depth TIFF is unsupported; use a bit-depth-preserving workflow")


def ensure_rgb_profile(profile, path):
    """RGBA/RGB output cannot carry a GRAY/CMYK or unrecognized ICC profile."""
    if profile is not None and (len(profile) < 20 or profile[16:20] != b"RGB "):
        raise ValueError(f"{path}: non-RGB or invalid ICC profile cannot be preserved in RGB output; convert with a color-managed tool first")
