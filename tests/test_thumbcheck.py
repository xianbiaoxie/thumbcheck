"""Tests for thumbcheck. Run from the project root:

    python -m unittest discover -s tests -v

Test images are minimal PNG/JPEG byte streams built here by hand -
no fixture files and no image library needed.
"""

import binascii
import io
import json
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import thumbcheck
from thumbcheck import (
    PRESETS,
    ThumbcheckError,
    check_image,
    check_paths,
    get_image_size,
    main,
    parse_jpeg_size,
    parse_png_size,
)


def make_png(width: int, height: int, extra_bytes: int = 0) -> bytes:
    """Minimal valid-enough PNG: signature + IHDR (+ IEND)."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = binascii.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")
    return png + b"\x00" * extra_bytes


def make_jpeg(width: int, height: int, sof_marker: int = 0xC0,
              extra_bytes: int = 0) -> bytes:
    """Minimal JPEG: SOI + APP0 (JFIF) + SOF + EOI."""
    app0_payload = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    app0 = b"\xff\xe0" + struct.pack(">H", len(app0_payload) + 2) + app0_payload
    # SOF payload: precision, height, width, component count, 3 components.
    sof_payload = struct.pack(">BHHB", 8, height, width, 3) + bytes(
        [1, 0x22, 0, 2, 0x11, 1, 3, 0x11, 1]
    )
    sof = bytes([0xFF, sof_marker]) + struct.pack(
        ">H", len(sof_payload) + 2
    ) + sof_payload
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9" + b"\x00" * extra_bytes


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name: str, data: bytes) -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class TestHeaderParsing(TempDirTestCase):
    def test_png_dimensions(self):
        self.assertEqual(parse_png_size(make_png(1280, 720)), (1280, 720))
        self.assertEqual(parse_png_size(make_png(1080, 1920)), (1080, 1920))

    def test_jpeg_dimensions_baseline_and_progressive(self):
        self.assertEqual(parse_jpeg_size(make_jpeg(1146, 717)), (1146, 717))
        # SOF2 (0xC2) is progressive JPEG.
        self.assertEqual(
            parse_jpeg_size(make_jpeg(1080, 1440, sof_marker=0xC2)),
            (1080, 1440),
        )

    def test_get_image_size_uses_header_not_extension(self):
        # A JPEG saved with a .png name is still reported as jpeg.
        path = self.write("cover.png", make_jpeg(1280, 720))
        self.assertEqual(get_image_size(path), (1280, 720, "jpeg"))
        path = self.write("cover.jpg", make_png(800, 600))
        self.assertEqual(get_image_size(path), (800, 600, "png"))


class TestPresetChecking(TempDirTestCase):
    def test_exact_youtube_size_passes(self):
        path = self.write("ok.png", make_png(1280, 720))
        result = check_image(path, "youtube")
        self.assertTrue(result.ok, result.problems)
        self.assertEqual(result.width_shortfall, 0)
        self.assertEqual(result.height_shortfall, 0)
        self.assertEqual(result.aspect_diff_percent, 0.0)

    def test_larger_same_ratio_passes(self):
        path = self.write("big.jpg", make_jpeg(1920, 1080))
        self.assertTrue(check_image(path, "youtube").ok)

    def test_too_small_reports_shortfall(self):
        path = self.write("small.png", make_png(640, 360))  # right ratio, half size
        result = check_image(path, "youtube")
        self.assertFalse(result.ok)
        self.assertEqual(result.width_shortfall, 640)
        self.assertEqual(result.height_shortfall, 360)
        self.assertTrue(any("640px below" in p for p in result.problems))

    def test_wrong_aspect_ratio_reports_difference(self):
        path = self.write("square.png", make_png(1280, 1280))
        result = check_image(path, "youtube")
        self.assertFalse(result.ok)
        self.assertLess(result.aspect_diff_percent, -40)
        self.assertTrue(any("aspect ratio" in p for p in result.problems))

    def test_douyin_and_bilibili_presets(self):
        self.assertTrue(
            check_image(self.write("a.png", make_png(1080, 1440)), "douyin-3-4").ok
        )
        self.assertTrue(
            check_image(self.write("b.png", make_png(1080, 1920)), "douyin-9-16").ok
        )
        self.assertTrue(
            check_image(self.write("c.jpg", make_jpeg(1146, 717)), "bilibili").ok
        )
        # A 3:4 cover does not satisfy the 9:16 preset.
        self.assertFalse(
            check_image(self.write("d.png", make_png(1080, 1440)), "douyin-9-16").ok
        )

    def test_oversized_file_reports_bytes_over(self):
        # YouTube preset limit is 2 MiB; pad a valid PNG past it.
        path = self.write("fat.png", make_png(1280, 720, extra_bytes=2 * 1024 * 1024))
        result = check_image(path, "youtube")
        self.assertFalse(result.ok)
        self.assertGreater(result.bytes_over, 0)
        self.assertTrue(any("over the" in p for p in result.problems))
        # An explicit larger limit makes the same file pass.
        self.assertTrue(
            check_image(path, "youtube", max_bytes=10 * 1024 * 1024).ok
        )

    def test_presets_cover_required_platforms(self):
        for name in ("youtube", "douyin-3-4", "douyin-9-16", "bilibili"):
            self.assertIn(name, PRESETS)
        self.assertEqual(
            (PRESETS["youtube"].width, PRESETS["youtube"].height), (1280, 720)
        )
        self.assertEqual(
            (PRESETS["bilibili"].width, PRESETS["bilibili"].height), (1146, 717)
        )

    def test_unknown_preset_is_a_clear_error(self):
        path = self.write("ok.png", make_png(1280, 720))
        with self.assertRaises(ThumbcheckError):
            check_image(path, "myspace")


class TestBatchAndJson(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.write("good.png", make_png(1280, 720))
        self.write("small.jpg", make_jpeg(640, 360))
        self.write("notes.txt", b"not an image")
        self.write("sub/nested.png", make_png(1280, 720))

    def test_batch_directory_skips_non_images_and_subdirs(self):
        results = check_paths([self.dir], "youtube")
        self.assertEqual(
            sorted(Path(r.path).name for r in results), ["good.png", "small.jpg"]
        )
        self.assertEqual(sum(r.ok for r in results), 1)

    def test_batch_recursive(self):
        results = check_paths([self.dir], "youtube", recursive=True)
        self.assertEqual(len(results), 3)
        self.assertEqual(sum(r.ok for r in results), 2)

    def test_json_output_via_cli(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(self.dir), "--preset", "youtube", "--json"])
        self.assertEqual(code, 1)  # small.jpg fails
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["preset"], "youtube")
        self.assertEqual(payload["total"], 2)
        self.assertEqual(payload["passed"], 1)
        self.assertEqual(payload["failed"], 1)
        by_name = {Path(r["path"]).name: r for r in payload["results"]}
        self.assertTrue(by_name["good.png"]["ok"])
        self.assertEqual(by_name["small.jpg"]["width_shortfall"], 640)

    def test_table_output_and_exit_code_all_pass(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(self.dir / "good.png"), "--preset", "youtube"])
        self.assertEqual(code, 0)
        self.assertIn("OK", out.getvalue())
        self.assertIn("1/1 passed", out.getvalue())

    def test_list_presets(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--list-presets"])
        self.assertEqual(code, 0)
        self.assertIn("youtube", out.getvalue())
        self.assertIn("1280x720", out.getvalue())


class TestCorruptFiles(TempDirTestCase):
    def test_garbage_file(self):
        path = self.write("junk.png", b"this is not an image at all")
        with self.assertRaises(ThumbcheckError) as ctx:
            get_image_size(path)
        self.assertIn("unsupported image format", str(ctx.exception))
        result = check_image(path, "youtube")
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.error)

    def test_truncated_png(self):
        path = self.write("cut.png", make_png(1280, 720)[:12])
        with self.assertRaises(ThumbcheckError) as ctx:
            get_image_size(path)
        self.assertIn("truncated PNG", str(ctx.exception))

    def test_png_with_wrong_first_chunk(self):
        data = bytearray(make_png(1280, 720))
        data[12:16] = b"XXXX"
        with self.assertRaises(ThumbcheckError) as ctx:
            parse_png_size(bytes(data))
        self.assertIn("IHDR", str(ctx.exception))

    def test_truncated_jpeg_without_sof(self):
        # SOI + APP0 only: the frame header never arrives.
        path = self.write("cut.jpg", make_jpeg(1280, 720)[:20])
        with self.assertRaises(ThumbcheckError) as ctx:
            get_image_size(path)
        self.assertIn("SOF", str(ctx.exception))

    def test_empty_and_missing_files(self):
        empty = self.write("empty.png", b"")
        with self.assertRaises(ThumbcheckError) as ctx:
            get_image_size(empty)
        self.assertIn("empty file", str(ctx.exception))

        with self.assertRaises(ThumbcheckError) as ctx:
            get_image_size(self.dir / "does-not-exist.png")
        self.assertIn("file not found", str(ctx.exception))

        # In a batch, a missing file is a failed result, not a crash.
        result = check_image(self.dir / "does-not-exist.png", "youtube")
        self.assertFalse(result.ok)
        self.assertIn("file not found", result.error)


if __name__ == "__main__":
    unittest.main()
