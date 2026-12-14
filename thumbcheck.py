#!/usr/bin/env python3
"""thumbcheck - check cover / thumbnail images against platform presets.

Pure Python standard library. PNG and JPEG dimensions are read directly
from the file headers (PNG IHDR chunk, JPEG SOF marker); no image library
such as Pillow is needed, and the pixel data is never decoded.

Usage:
    python thumbcheck.py cover.png --preset youtube
    python thumbcheck.py ./covers/ --preset douyin-9-16 --recursive
    python thumbcheck.py ./covers/ --preset bilibili --json

Exit codes: 0 = every checked file passed, 1 = some file failed or could
not be read, 2 = command-line usage error (argparse).

Preset sizes are commonly used / commonly recommended specifications.
Platforms change their rules from time to time, so treat the presets as
a practical starting point, not a guarantee of acceptance.
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

__version__ = "0.1.0"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}

# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Preset:
    """One platform cover specification (commonly used size)."""

    name: str
    width: int          # recommended / minimum width in pixels
    height: int         # recommended / minimum height in pixels
    max_bytes: Optional[int] = None  # upload size limit, if commonly known
    note: str = ""

    @property
    def aspect(self) -> float:
        return self.width / self.height


_MB = 1024 * 1024

PRESETS: dict[str, Preset] = {
    "youtube": Preset(
        "youtube", 1280, 720, max_bytes=2 * _MB,
        note="YouTube thumbnail, 16:9, 2 MB upload limit",
    ),
    "douyin-3-4": Preset(
        "douyin-3-4", 1080, 1440, max_bytes=10 * _MB,
        note="Douyin (TikTok CN) vertical cover, 3:4",
    ),
    "douyin-9-16": Preset(
        "douyin-9-16", 1080, 1920, max_bytes=10 * _MB,
        note="Douyin (TikTok CN) vertical cover, 9:16",
    ),
    "bilibili": Preset(
        "bilibili", 1146, 717, max_bytes=5 * _MB,
        note="Bilibili video cover, about 16:10",
    ),
    "xiaohongshu-3-4": Preset(
        "xiaohongshu-3-4", 1080, 1440, max_bytes=10 * _MB,
        note="Xiaohongshu (RED) portrait cover, 3:4",
    ),
    "xiaohongshu-1-1": Preset(
        "xiaohongshu-1-1", 1080, 1080, max_bytes=10 * _MB,
        note="Xiaohongshu (RED) square cover, 1:1",
    ),
    "wechat-channels": Preset(
        "wechat-channels", 1080, 1260, max_bytes=10 * _MB,
        note="WeChat Channels cover, 6:7",
    ),
    "instagram-4-5": Preset(
        "instagram-4-5", 1080, 1350, max_bytes=10 * _MB,
        note="Instagram portrait post, 4:5",
    ),
    "square": Preset(
        "square", 1080, 1080, max_bytes=10 * _MB,
        note="Generic square cover, 1:1",
    ),
}

DEFAULT_ASPECT_TOLERANCE = 0.01  # 1% relative difference in aspect ratio


class ThumbcheckError(ValueError):
    """Raised when a file cannot be parsed as PNG or JPEG."""


# ---------------------------------------------------------------------------
# Header parsing (no pixel decoding)
# ---------------------------------------------------------------------------

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def parse_png_size(data: bytes) -> tuple[int, int]:
    """Return (width, height) from PNG bytes by reading the IHDR chunk."""
    if len(data) < 8 or data[:8] != _PNG_SIGNATURE:
        raise ThumbcheckError("not a PNG file (bad PNG signature)")
    # First chunk: 4-byte length, 4-byte type, then data. IHDR must be first
    # and its data starts with width and height as big-endian uint32.
    if len(data) < 24:
        raise ThumbcheckError("truncated PNG file (missing IHDR chunk)")
    ihdr_length = struct.unpack(">I", data[8:12])[0]
    chunk_type = data[12:16]
    if chunk_type != b"IHDR":
        raise ThumbcheckError(
            f"invalid PNG file (first chunk is {chunk_type!r}, expected b'IHDR')"
        )
    if ihdr_length < 13:
        raise ThumbcheckError(
            f"invalid PNG file (IHDR length {ihdr_length}, expected at least 13)"
        )
    width, height = struct.unpack(">II", data[16:24])
    if width == 0 or height == 0:
        raise ThumbcheckError(f"invalid PNG dimensions ({width}x{height})")
    return width, height


# JPEG Start-Of-Frame markers carry the frame dimensions. C4 (DHT),
# C8 (JPG) and CC (DAC) are in the same range but are not SOF markers.
_SOF_MARKERS = {
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
}
# Markers with no length field / no payload.
_STANDALONE_MARKERS = {0x01, 0xD8} | set(range(0xD0, 0xD8))  # TEM, SOI, RST0-7


def parse_jpeg_size(data: bytes) -> tuple[int, int]:
    """Return (width, height) from JPEG bytes by scanning for a SOF marker."""
    if len(data) < 2 or data[0] != 0xFF or data[1] != 0xD8:
        raise ThumbcheckError("not a JPEG file (missing FF D8 start marker)")

    pos = 2
    size = len(data)
    while pos < size:
        # Markers are introduced by 0xFF; encoders may add 0xFF padding.
        if data[pos] != 0xFF:
            raise ThumbcheckError(
                f"corrupt JPEG file (expected marker at byte {pos}, "
                f"found 0x{data[pos]:02X})"
            )
        while pos < size and data[pos] == 0xFF:
            pos += 1
        if pos >= size:
            break
        marker = data[pos]
        pos += 1

        if marker == 0x00:  # stuffed 0xFF inside scan data; keep scanning
            continue
        if marker == 0xD9:  # EOI reached before any frame header
            break
        if marker in _STANDALONE_MARKERS:
            continue
        if marker == 0xDA:  # SOS: compressed data starts, no SOF seen
            break

        if pos + 2 > size:
            raise ThumbcheckError(
                f"truncated JPEG file (marker FF {marker:02X} has no length)"
            )
        segment_length = struct.unpack(">H", data[pos:pos + 2])[0]
        if segment_length < 2:
            raise ThumbcheckError(
                f"corrupt JPEG file (marker FF {marker:02X} "
                f"has invalid length {segment_length})"
            )

        if marker in _SOF_MARKERS:
            # Payload: 1 byte precision, 2 bytes height, 2 bytes width.
            if segment_length < 7 or pos + 7 > size:
                raise ThumbcheckError(
                    "truncated JPEG file (incomplete SOF frame header)"
                )
            height = struct.unpack(">H", data[pos + 3:pos + 5])[0]
            width = struct.unpack(">H", data[pos + 5:pos + 7])[0]
            if width == 0 or height == 0:
                raise ThumbcheckError(
                    f"invalid JPEG dimensions ({width}x{height})"
                )
            return width, height

        pos += segment_length

    raise ThumbcheckError(
        "no JPEG frame header (SOF marker) found - file may be truncated"
    )


def get_image_size(path: str | Path) -> tuple[int, int, str]:
    """Return (width, height, format) for a PNG or JPEG file.

    ``format`` is ``"png"`` or ``"jpeg"``, decided by the file header,
    not by the file extension. Raises :class:`ThumbcheckError` with a
    human-readable message for unsupported or corrupt files.
    """
    p = Path(path)
    try:
        # Headers live at the start of the file; 1 MiB is far more than any
        # PNG IHDR or JPEG header segment chain needs in practice. If a
        # JPEG hides its SOF beyond that (very large EXIF/comment blocks),
        # fall back to reading the whole file once.
        with p.open("rb") as fh:
            data = fh.read(1024 * 1024)
    except FileNotFoundError:
        raise ThumbcheckError(f"file not found: {p}") from None
    except IsADirectoryError:
        raise ThumbcheckError(f"is a directory, not an image file: {p}") from None
    except OSError as exc:
        raise ThumbcheckError(f"cannot read {p}: {exc}") from None

    if not data:
        raise ThumbcheckError(f"empty file: {p}")

    if data[:8] == _PNG_SIGNATURE:
        width, height = parse_png_size(data)
        return width, height, "png"
    if data[:2] == b"\xff\xd8":
        try:
            width, height = parse_jpeg_size(data)
        except ThumbcheckError:
            if p.stat().st_size <= len(data):
                raise
            width, height = parse_jpeg_size(p.read_bytes())
        return width, height, "jpeg"
    raise ThumbcheckError(
        f"unsupported image format (only PNG and JPEG are supported): {p}"
    )


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------


@dataclass
class CheckResult:
    path: str
    preset: str
    ok: bool
    format: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    file_bytes: Optional[int] = None
    target_width: Optional[int] = None
    target_height: Optional[int] = None
    max_bytes: Optional[int] = None
    aspect_ratio: Optional[float] = None        # actual width / height
    target_aspect_ratio: Optional[float] = None
    aspect_diff_percent: Optional[float] = None  # relative, signed
    width_shortfall: int = 0    # pixels below the preset width (0 if fine)
    height_shortfall: int = 0   # pixels below the preset height (0 if fine)
    bytes_over: int = 0         # bytes above the size limit (0 if fine)
    problems: list[str] = field(default_factory=list)
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def _human_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KiB"
    return f"{n / (1024 * 1024):.2f} MiB"


def check_image(
    path: str | Path,
    preset: str | Preset,
    *,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    max_bytes: Optional[int] = None,
) -> CheckResult:
    """Check one image against a preset. Never raises for bad files;
    parse failures come back as ``ok=False`` with ``error`` set."""
    if isinstance(preset, str):
        if preset not in PRESETS:
            raise ThumbcheckError(
                f"unknown preset {preset!r} "
                f"(choose from: {', '.join(sorted(PRESETS))})"
            )
        preset_obj = PRESETS[preset]
    else:
        preset_obj = preset

    limit = preset_obj.max_bytes if max_bytes is None else max_bytes
    result = CheckResult(
        path=str(path),
        preset=preset_obj.name,
        ok=False,
        target_width=preset_obj.width,
        target_height=preset_obj.height,
        max_bytes=limit,
        target_aspect_ratio=round(preset_obj.aspect, 4),
    )

    p = Path(path)
    try:
        result.file_bytes = p.stat().st_size
        width, height, fmt = get_image_size(p)
    except ThumbcheckError as exc:
        result.error = str(exc)
        result.problems.append(str(exc))
        return result
    except FileNotFoundError:
        result.error = f"file not found: {p}"
        result.problems.append(result.error)
        return result
    except OSError as exc:
        result.error = f"cannot read {p}: {exc}"
        result.problems.append(result.error)
        return result

    result.format = fmt
    result.width = width
    result.height = height
    result.aspect_ratio = round(width / height, 4)
    diff = (width / height - preset_obj.aspect) / preset_obj.aspect
    result.aspect_diff_percent = round(diff * 100, 2)
    result.width_shortfall = max(0, preset_obj.width - width)
    result.height_shortfall = max(0, preset_obj.height - height)
    if limit is not None:
        result.bytes_over = max(0, result.file_bytes - limit)

    if abs(diff) > aspect_tolerance:
        result.problems.append(
            f"aspect ratio {width}:{height} ({width / height:.3f}) differs "
            f"from {preset_obj.name} target "
            f"{preset_obj.width}:{preset_obj.height} "
            f"({preset_obj.aspect:.3f}) by {diff * 100:+.1f}%"
        )
    if result.width_shortfall:
        result.problems.append(
            f"width {width}px is {result.width_shortfall}px below "
            f"the {preset_obj.width}px minimum"
        )
    if result.height_shortfall:
        result.problems.append(
            f"height {height}px is {result.height_shortfall}px below "
            f"the {preset_obj.height}px minimum"
        )
    if result.bytes_over:
        result.problems.append(
            f"file size {_human_bytes(result.file_bytes)} is "
            f"{_human_bytes(result.bytes_over)} over the "
            f"{_human_bytes(limit)} limit"
        )

    result.ok = not result.problems
    return result


def collect_images(paths: Iterable[str | Path], recursive: bool = False) -> list[Path]:
    """Expand files/directories into a sorted list of PNG/JPEG paths.

    Files passed explicitly are always included (even with an unusual
    extension, so a misnamed cover still gets a clear verdict); directory
    scans only pick up ``.png`` / ``.jpg`` / ``.jpeg`` files.
    """
    found: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            pattern = "**/*" if recursive else "*"
            found.extend(
                sorted(
                    q for q in p.glob(pattern)
                    if q.is_file() and q.suffix.lower() in IMAGE_EXTENSIONS
                )
            )
        else:
            found.append(p)
    return found


def check_paths(
    paths: Iterable[str | Path],
    preset: str | Preset,
    *,
    recursive: bool = False,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    max_bytes: Optional[int] = None,
) -> list[CheckResult]:
    """Check every file (expanding directories) against a preset."""
    return [
        check_image(
            p, preset,
            aspect_tolerance=aspect_tolerance, max_bytes=max_bytes,
        )
        for p in collect_images(paths, recursive=recursive)
    ]


# ---------------------------------------------------------------------------
# Reporting / CLI
# ---------------------------------------------------------------------------


def format_table(results: Sequence[CheckResult]) -> str:
    if not results:
        return "No PNG/JPEG files found."
    rows = []
    for r in results:
        size = f"{r.width}x{r.height}" if r.width else "-"
        target = f"{r.target_width}x{r.target_height}"
        fsize = _human_bytes(r.file_bytes) if r.file_bytes is not None else "-"
        status = "OK" if r.ok else "FAIL"
        detail = "; ".join(r.problems) if r.problems else "meets preset"
        rows.append((status, Path(r.path).name, size, target, fsize, detail))

    headers = ("STATUS", "FILE", "SIZE", "TARGET", "BYTES", "DETAIL")
    widths = [
        max(len(headers[i]), *(len(row[i]) for row in rows))
        for i in range(len(headers) - 1)
    ]

    def line(cells: Sequence[str]) -> str:
        return "  ".join(
            cells[i].ljust(widths[i]) for i in range(len(widths))
        ) + "  " + cells[-1]

    lines = [line(headers), line(tuple("-" * w for w in widths) + ("------",))]
    lines.extend(line(row) for row in rows)
    passed = sum(1 for r in results if r.ok)
    lines.append("")
    lines.append(f"{passed}/{len(results)} passed preset '{results[0].preset}'.")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="thumbcheck",
        description=(
            "Check PNG/JPEG cover images against platform presets "
            "(dimensions, aspect ratio, file size). Header-only parsing, "
            "no image library required."
        ),
    )
    parser.add_argument(
        "paths", nargs="*", metavar="PATH",
        help="image files and/or directories to check",
    )
    parser.add_argument(
        "--preset", default="youtube", choices=sorted(PRESETS),
        help="platform preset to check against (default: youtube)",
    )
    parser.add_argument(
        "--recursive", "-r", action="store_true",
        help="scan directories recursively",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="output JSON instead of a table",
    )
    parser.add_argument(
        "--tolerance", type=float, default=DEFAULT_ASPECT_TOLERANCE * 100,
        metavar="PERCENT",
        help="allowed aspect-ratio difference in percent (default: 1)",
    )
    parser.add_argument(
        "--max-size-mb", type=float, default=None, metavar="MB",
        help="override the preset file-size limit, in MiB (0 = no limit)",
    )
    parser.add_argument(
        "--list-presets", action="store_true",
        help="list available presets and exit",
    )
    parser.add_argument(
        "--version", action="version", version=f"thumbcheck {__version__}"
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_presets:
        for name in sorted(PRESETS):
            p = PRESETS[name]
            limit = _human_bytes(p.max_bytes) if p.max_bytes else "no limit"
            print(f"{name:<18} {p.width}x{p.height:<6} max {limit:<10} {p.note}")
        return 0

    if not args.paths:
        parser.error("give at least one image file or directory (or --list-presets)")

    if args.tolerance < 0:
        parser.error("--tolerance must not be negative")
    max_bytes: Optional[int] = None
    if args.max_size_mb is not None:
        if args.max_size_mb < 0:
            parser.error("--max-size-mb must not be negative")
        max_bytes = int(args.max_size_mb * _MB) or None
        if args.max_size_mb == 0:
            max_bytes = 10**18  # effectively no limit

    results = check_paths(
        args.paths,
        args.preset,
        recursive=args.recursive,
        aspect_tolerance=args.tolerance / 100,
        max_bytes=max_bytes,
    )

    if args.json:
        payload = {
            "preset": args.preset,
            "total": len(results),
            "passed": sum(1 for r in results if r.ok),
            "failed": sum(1 for r in results if not r.ok),
            "results": [r.to_dict() for r in results],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_table(results))

    if not results:
        return 1
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
