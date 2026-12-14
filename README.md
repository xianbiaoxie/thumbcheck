# thumbcheck

Check video cover / thumbnail images against platform size presets —
before you upload and the platform crops or rejects them.

Pure Python standard library (3.10+). PNG and JPEG dimensions are read
directly from the file headers (PNG `IHDR` chunk, JPEG SOF marker), so
there is no Pillow / image-library dependency and pixel data is never
decoded. Checking a whole folder of covers is effectively instant.

## What it checks

For each image, against the chosen preset:

- **Aspect ratio** — within a tolerance (default 1%); reports how far
  off it is, in percent.
- **Minimum dimensions** — width and height at least the preset size;
  reports the exact shortfall in pixels (e.g. "width 640px is 640px
  below the 1280px minimum").
- **File size** — under the preset's upload limit; reports how many
  bytes over. Override with `--max-size-mb`.

The format is detected from the file header, not the extension, so a
JPEG saved as `cover.png` is still read correctly. Corrupt, truncated,
empty, or unsupported files produce a clear error message instead of a
traceback.

## Presets

Preset sizes are **commonly used / commonly recommended specifications**.
Platforms change their rules from time to time, so treat these as a
practical starting point, not a guarantee of acceptance. Run
`python thumbcheck.py --list-presets` to see them from the CLI.

| Preset | Size | Ratio | Max file size | Notes |
|---|---|---|---|---|
| `youtube` | 1280×720 | 16:9 | 2 MiB | YouTube thumbnail |
| `douyin-3-4` | 1080×1440 | 3:4 | 10 MiB | Douyin vertical cover |
| `douyin-9-16` | 1080×1920 | 9:16 | 10 MiB | Douyin vertical cover |
| `bilibili` | 1146×717 | ≈16:10 | 5 MiB | Bilibili video cover |
| `xiaohongshu-3-4` | 1080×1440 | 3:4 | 10 MiB | Xiaohongshu portrait cover |
| `xiaohongshu-1-1` | 1080×1080 | 1:1 | 10 MiB | Xiaohongshu square cover |
| `wechat-channels` | 1080×1260 | 6:7 | 10 MiB | WeChat Channels cover |
| `instagram-4-5` | 1080×1350 | 4:5 | 10 MiB | Instagram portrait post |
| `square` | 1080×1080 | 1:1 | 10 MiB | Generic square cover |

Larger images with the same aspect ratio pass (e.g. 1920×1080 passes
the `youtube` preset).

## Usage

```bash
# One file
python thumbcheck.py cover.png --preset youtube

# A whole directory (batch check), including subdirectories
python thumbcheck.py ./covers/ --preset douyin-9-16 --recursive

# Several files / directories at once
python thumbcheck.py a.png b.jpg ./more-covers/ --preset bilibili

# Machine-readable output for scripts and CI
python thumbcheck.py ./covers/ --preset youtube --json

# Loosen the aspect-ratio tolerance to 3%, raise the size limit
python thumbcheck.py cover.png --tolerance 3 --max-size-mb 5
```

Example table output:

```
STATUS  FILE       SIZE      TARGET    BYTES     DETAIL
------  ---------  --------  --------  --------  ------
OK      good.png   1280x720  1280x720  45 B      meets preset
FAIL    small.jpg  640x360   1280x720  41 B      width 640px is 640px below the 1280px minimum; height 360px is 360px below the 720px minimum

1/2 passed preset 'youtube'.
```

Exit codes: `0` = everything passed, `1` = something failed or could
not be read (or no images were found), `2` = command-line usage error.
That makes it easy to gate an upload script or CI step on cover quality.

`--json` output contains, per file: path, preset, `ok`, format, width,
height, file bytes, target size, aspect ratios and percent difference,
`width_shortfall`, `height_shortfall`, `bytes_over`, a `problems` list,
and `error` for unreadable files — plus `total` / `passed` / `failed`
summary counts.

## Use as a library

```python
from thumbcheck import check_image, check_paths, get_image_size

width, height, fmt = get_image_size("cover.png")   # e.g. (1280, 720, "png")

result = check_image("cover.png", "youtube")
print(result.ok, result.problems)

for result in check_paths(["./covers/"], "douyin-3-4", recursive=True):
    if not result.ok:
        print(result.path, result.problems)
```

`check_image` never raises for a bad file — parse failures come back as
`ok=False` with `error` set. `get_image_size` raises `ThumbcheckError`
with a human-readable message.

## Limitations

- **Only PNG and JPEG.** WebP, GIF, AVIF, etc. are reported as
  unsupported. (Most platform cover uploads are PNG/JPEG anyway.)
- **Only dimensions and file size.** thumbcheck does not look at image
  content or quality: it cannot tell you whether the cover is blurry,
  badly cropped, has unreadable text, or breaks a platform's content
  rules. A 1280×720 file upscaled from a tiny source will pass.
- Header parsing trusts the header: a file whose header claims
  1280×720 but whose pixel data is corrupt will pass the size check.
- Presets are commonly used specifications, not official guarantees;
  verify against the platform's current documentation for critical work.

## Tests

Standard-library `unittest`; test images are minimal PNG/JPEG byte
streams constructed in the test file, so no fixtures are needed:

```bash
python -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 3am Studio.
