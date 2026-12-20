#!/usr/bin/env python3
"""Regression tests for cache ownership guards in tools/upscale_video.py.

Stdlib only; never runs ffmpeg or Real-ESRGAN. The executable/model checks are
satisfied with empty dummy files in a temporary directory and every test stops
at argument/cache validation before touching any real media or repository files.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_module():
    spec = importlib.util.spec_from_file_location("upscale_video_under_test", ROOT / "tools" / "upscale_video.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _png_bytes(width: int = 8, height: int = 6, color=(10, 20, 30)) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    rows = b"".join(b"\x00" + bytes(color) * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


class CacheSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_module()
        self._tmp = tempfile.TemporaryDirectory(prefix="dive-cache-test-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_frame(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_png_bytes())

    def _staging(self, name: str) -> Path:
        staging = self.tmp / name
        staging.mkdir()
        self._write_frame(staging / "frame_000001.png")
        self.mod.write_cache_marker(staging, "frames")
        return staging

    def _main_args(self, work: Path, frames: Path, upscaled: Path) -> list[str]:
        esrgan = self.tmp / "fake-esrgan"
        (esrgan / "models").mkdir(parents=True, exist_ok=True)
        exe_name = "realesrgan-ncnn-vulkan.exe" if os.name == "nt" else "realesrgan-ncnn-vulkan"
        (esrgan / exe_name).write_bytes(b"dummy")
        return [
            "--input", str(ROOT / "assets" / "dive.mp4"),
            "--output", str(self.tmp / "out" / "out.mp4"),
            "--ffmpeg", str(ROOT / "tools" / "serve.mjs"),
            "--esrgan-dir", str(esrgan),
            "--work-dir", str(work),
            "--log-dir", str(work / "logs"),
            "--frames-dir", str(frames),
            "--upscaled-dir", str(upscaled),
        ]

    def _run_main(self, args: list[str]) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = self.mod.main(args)
        return rc, err.getvalue()

    def test_marker_roundtrip_and_inspect_ignores_marker(self) -> None:
        frames = self.tmp / "frames"
        self._write_frame(frames / "frame_000001.png")
        self._write_frame(frames / "frame_000002.png")
        self.assertEqual(self.mod.inspect_frames_dir(frames, 8, 6), (2, None))
        self.mod.write_cache_marker(frames, "frames")
        self.assertEqual(self.mod.inspect_frames_dir(frames, 8, 6), (2, None))
        self.assertEqual(
            self.mod.read_cache_marker(frames),
            {"magic": "dive-upscale-cache-v1", "kind": "frames", "tool": "tools/upscale_video.py", "version": 1},
        )

    def test_ensure_accepts_new_and_empty_dirs(self) -> None:
        new_dir = self.tmp / "new-cache"
        self.mod.ensure_cache_dir_usable(new_dir, "frames", "--frames-dir")
        self.assertFalse(new_dir.exists())
        empty = self.tmp / "empty"
        empty.mkdir()
        self.mod.ensure_cache_dir_usable(empty, "frames", "--frames-dir")

    def test_ensure_refuses_unowned_nonempty_dir(self) -> None:
        sentinel = self.tmp / "sentinel"
        sentinel.mkdir()
        (sentinel / "important.txt").write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(self.mod.PipelineError, "ownership marker"):
            self.mod.ensure_cache_dir_usable(sentinel, "frames", "--frames-dir")
        self.assertEqual((sentinel / "important.txt").read_text(encoding="utf-8"), "keep")

    def test_ensure_refuses_kind_mismatch_and_bad_markers(self) -> None:
        owned = self.tmp / "owned"
        owned.mkdir()
        self.mod.write_cache_marker(owned, "frames")
        with self.assertRaisesRegex(self.mod.PipelineError, "points to a 'frames' cache"):
            self.mod.ensure_cache_dir_usable(owned, "upscaled", "--upscaled-dir")
        for name, content in (("corrupt", "{not json"), ("wrongmagic", json.dumps({"magic": "other", "kind": "frames"}))):
            directory = self.tmp / name
            directory.mkdir()
            (directory / "keep.txt").write_text("keep", encoding="utf-8")
            (directory / self.mod.CACHE_MARKER_NAME).write_text(content, encoding="utf-8")
            with self.assertRaisesRegex(self.mod.PipelineError, "ownership marker"):
                self.mod.ensure_cache_dir_usable(directory, "frames", "--frames-dir")
            self.assertTrue((directory / "keep.txt").is_file())

    def test_swap_dir_refuses_unowned_nonempty_target(self) -> None:
        target = self.tmp / "unowned-target"
        target.mkdir()
        (target / "keep.txt").write_text("precious", encoding="utf-8")
        staging = self._staging("stage-1")
        with self.assertRaisesRegex(self.mod.PipelineError, "unowned non-empty directory"):
            self.mod.swap_dir(staging, target)
        self.assertEqual((target / "keep.txt").read_text(encoding="utf-8"), "precious")
        self.assertTrue(staging.is_dir())

    def test_swap_dir_replaces_owned_and_empty_targets(self) -> None:
        owned = self.tmp / "owned-target"
        owned.mkdir()
        self.mod.write_cache_marker(owned, "frames")
        (owned / "old.txt").write_text("old", encoding="utf-8")
        staging = self._staging("stage-2")
        self.mod.swap_dir(staging, owned)
        self.assertTrue((owned / "frame_000001.png").is_file())
        self.assertFalse((owned / "old.txt").exists())
        self.assertFalse(staging.exists())
        empty = self.tmp / "empty-target"
        empty.mkdir()
        staging2 = self._staging("stage-3")
        self.mod.swap_dir(staging2, empty)
        self.assertTrue((empty / "frame_000001.png").is_file())
        self.assertIsNotNone(self.mod.read_cache_marker(empty))

    def test_swap_dir_refuses_wrong_kind_and_file_targets(self) -> None:
        wrong = self.tmp / "wrong-kind-target"
        wrong.mkdir()
        self.mod.write_cache_marker(wrong, "upscaled")
        (wrong / "keep.txt").write_text("keep", encoding="utf-8")
        staging = self._staging("stage-4")
        with self.assertRaisesRegex(self.mod.PipelineError, "unowned non-empty directory"):
            self.mod.swap_dir(staging, wrong)
        self.assertTrue((wrong / "keep.txt").is_file())
        target_file = self.tmp / "afile.txt"
        target_file.write_text("file", encoding="utf-8")
        with self.assertRaisesRegex(self.mod.PipelineError, "non-directory"):
            self.mod.swap_dir(staging, target_file)
        self.assertEqual(target_file.read_text(encoding="utf-8"), "file")

    def test_swap_dir_refuses_staging_without_valid_marker(self) -> None:
        target = self.tmp / "empty-target"
        target.mkdir()
        staging = self.tmp / "stage-nomarker"
        staging.mkdir()
        self._write_frame(staging / "frame_000001.png")
        with self.assertRaisesRegex(self.mod.PipelineError, "valid frames cache marker"):
            self.mod.swap_dir(staging, target)
        self.assertTrue(staging.is_dir())
        self.assertEqual(list(target.iterdir()), [])

    def test_main_refuses_sentinel_frames_dir_without_side_effects(self) -> None:
        sentinel = self.tmp / "sentinel"
        sentinel.mkdir()
        (sentinel / "important.txt").write_text("keep", encoding="utf-8")
        work = self.tmp / "w1"
        rc, err = self._run_main(self._main_args(work, sentinel, self.tmp / "up1"))
        self.assertEqual(rc, 2)
        self.assertIn("--frames-dir", err)
        self.assertIn("Refusing to use a non-empty directory", err)
        self.assertEqual((sentinel / "important.txt").read_text(encoding="utf-8"), "keep")
        self.assertFalse(work.exists())
        self.assertFalse((self.tmp / "out").exists())

    def test_main_refuses_unmarked_legacy_cache_without_deleting(self) -> None:
        legacy = self.tmp / "legacy-cache"
        self._write_frame(legacy / "frame_000001.png")
        self._write_frame(legacy / "frame_000002.png")
        rc, err = self._run_main(self._main_args(self.tmp / "w2", legacy, self.tmp / "up2"))
        self.assertEqual(rc, 2)
        self.assertIn("ownership marker", err)
        self.assertTrue((legacy / "frame_000001.png").is_file())
        self.assertTrue((legacy / "frame_000002.png").is_file())

    def test_main_refuses_sentinel_upscaled_dir(self) -> None:
        upscaled = self.tmp / "up-sentinel"
        upscaled.mkdir()
        (upscaled / "keep.txt").write_text("up", encoding="utf-8")
        rc, err = self._run_main(self._main_args(self.tmp / "w3", self.tmp / "new-frames", upscaled))
        self.assertEqual(rc, 2)
        self.assertIn("--upscaled-dir", err)
        self.assertIn("ownership marker", err)
        self.assertTrue((upscaled / "keep.txt").is_file())

    def test_main_refuses_workdir_overlap_and_nested_cache_dirs(self) -> None:
        work_same = self.tmp / "w-same"
        work_same.mkdir()
        rc, err = self._run_main(self._main_args(work_same, work_same, self.tmp / "up4"))
        self.assertEqual(rc, 2)
        self.assertIn("must not be or contain --work-dir", err)
        self.assertEqual(list(work_same.iterdir()), [])
        parent = self.tmp / "parent-empty"
        parent.mkdir()
        rc, err = self._run_main(self._main_args(parent / "work", parent, self.tmp / "up5"))
        self.assertEqual(rc, 2)
        self.assertIn("must not be or contain --work-dir", err)
        self.assertEqual(list(parent.iterdir()), [])
        same = self.tmp / "same-dirs"
        same.mkdir()
        rc, err = self._run_main(self._main_args(self.tmp / "w6", same, same))
        self.assertEqual(rc, 2)
        self.assertIn("distinct, non-nested", err)
        self.assertEqual(list(same.iterdir()), [])
        rc, err = self._run_main(self._main_args(self.tmp / "w7", same, same / "nested"))
        self.assertEqual(rc, 2)
        self.assertIn("distinct, non-nested", err)
        rc, err = self._run_main(self._main_args(self.tmp / "w8", ROOT, self.tmp / "up8"))
        self.assertEqual(rc, 2)
        self.assertIn("Refusing to use a non-empty directory", err)


if __name__ == "__main__":
    unittest.main()
