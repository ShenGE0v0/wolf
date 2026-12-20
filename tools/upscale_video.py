#!/usr/bin/env python3
"""upscale_video.py - parameterized Real-ESRGAN (ncnn-vulkan) video upscaling pipeline.

Stages
  1. Extract every source video frame 1:1 to 8-bit RGB PNG (frame_000001.png, ...).
  2. Batch-upscale frames with realesrgan-ncnn-vulkan (resumable, cached per model + scale).
  3. Encode upscaled frames at source fps as H.264 yuv420p (libx264) and stream-copy source AAC.
  4. Validate the temporary output (frames / size / fps / duration / color tags / audio packets)
     and atomically replace the destination only after every check passes.

Only the Python standard library is strictly required. PyAV ('av') is used when available for
precise probing and validation, and the script falls back to parsing ffmpeg output otherwise.
ffmpeg is auto-detected from imageio_ffmpeg first, then PATH, or pass --ffmpeg.

Examples
  python tools/upscale_video.py --model realesr-animevideov3 --scale 2 --tile 128
  python tools/upscale_video.py --max-frames 3 --work-dir .upscale-work/smoke \
      --frames-dir .upscale-work/smoke/frames-src \
      --upscaled-dir .upscale-work/smoke/upscaled \
      --output .upscale-work/smoke/dive-smoke-3f.mp4
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from fractions import Fraction
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow", "placebo")
CACHE_MARKER_NAME = ".dive-upscale-cache.json"
CACHE_MARKER_MAGIC = "dive-upscale-cache-v1"
CACHE_MARKER_TOOL = "tools/upscale_video.py"
CACHE_MARKER_VERSION = 1

# libavutil enum -> ffmpeg option names (only the common tags; None = unspecified)
COLOR_RANGE = {0: None, 1: "tv", 2: "pc"}
COLOR_SPACE = {0: None, 1: "bt709", 4: "fcc", 5: "bt470bg", 6: "smpte170m", 7: "smpte240m",
               8: "ycgco", 9: "bt2020nc", 10: "bt2020c", 11: "smpte2085", 12: "chroma-derived-nc",
               13: "chroma-derived-cl", 14: "ictcp"}
COLOR_PRIMARIES = {0: None, 1: "bt709", 4: "bt470m", 5: "bt470bg", 6: "smpte170m", 7: "smpte240m",
                   8: "film", 9: "bt2020", 10: "smpte428", 11: "smpte431", 12: "smpte432", 22: "jedec-p22"}
COLOR_TRC = {0: None, 1: "bt709", 4: "gamma22", 5: "gamma28", 6: "smpte170m", 7: "smpte240m", 8: "linear",
             9: "log", 10: "log100", 11: "log316", 12: "iec61966-2-4", 13: "iec61966-2-1", 14: "bt2020-10",
             15: "bt2020-12", 16: "smpte2084", 17: "smpte428", 18: "arib-std-b67"}


class PipelineError(RuntimeError):
    pass


class ValidationError(PipelineError):
    pass


class Logger:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")

    def log(self, message: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        print(line, flush=True)
        self._fh.write(line + "\n")
        self._fh.flush()

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass


def _fmt_secs(seconds: float) -> str:
    return f"{seconds:.2f}s"


def _get_av():
    try:
        import av  # type: ignore
        return av
    except Exception:
        return None


def _fraction_from_av(rate) -> Fraction | None:
    if rate is None:
        return None
    try:
        if int(rate.denominator) == 0:
            return None
        return Fraction(int(rate.numerator), int(rate.denominator))
    except Exception:
        return None


def seek_video_meta_in_ffmpeg_stderr(txt: str) -> dict | None:
    for line in txt.splitlines():
        if ": Video:" not in line:
            continue
        m = re.search(r"Video:\s*([A-Za-z0-9_]+).*?,\s*([A-Za-z0-9_]+)(?:\(([^)]*)\))?,\s*(\d+)x(\d+)", line)
        if not m:
            continue
        codec, pix_fmt, color_tuple, width, height = m.groups()
        meta = {
            "codec": codec, "pix_fmt": pix_fmt, "width": int(width), "height": int(height),
            "color_range_name": None, "colorspace_name": None, "color_primaries_name": None, "color_trc_name": None,
        }
        parts = [p.strip().lower() for p in (color_tuple or "").split(",") if p.strip()]
        for tok in parts:
            if tok in ("tv", "pc"):
                meta["color_range_name"] = tok
            elif tok == "bt709":
                meta["colorspace_name"] = meta["color_primaries_name"] = meta["color_trc_name"] = "bt709"
            elif tok.startswith("bt2020"):
                meta["colorspace_name"] = "bt2020nc"
                meta["color_primaries_name"] = meta["color_trc_name"] = "bt2020"
            elif tok in ("smpte170m", "bt470bg"):
                meta["colorspace_name"] = meta["color_primaries_name"] = tok
                meta["color_trc_name"] = tok
        fm = re.search(r"(\d+(?:\.\d+)?)\s*fps", line)
        meta["fps"] = Fraction(fm.group(1)).limit_denominator(1001) if fm else None
        meta["duration"] = None
        meta["nb_frames_declared"] = None
        meta["bit_rate"] = None
        return meta
    return None


def _probe_with_ffmpeg(ffmpeg: str, path: Path) -> dict:
    res = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    txt = (res.stderr or "") + "\n" + (res.stdout or "")
    if "Input #0" not in txt:
        raise PipelineError(f"ffmpeg could not read media file: {path}\n{txt[-1200:]}")
    info = {"path": str(path), "size": path.stat().st_size, "backend": "ffmpeg",
            "has_video": False, "has_audio": False, "video": None, "audio": None, "container_duration": None}
    dm = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", txt)
    if dm:
        h, mnt, sec = dm.groups()
        info["container_duration"] = int(h) * 3600 + int(mnt) * 60 + float(sec)
    vmeta = seek_video_meta_in_ffmpeg_stderr(txt)
    if vmeta:
        info["video"] = vmeta
        info["has_video"] = True
    am = re.search(r"Audio:\s*([A-Za-z0-9_]+).*?(\d+)\s*Hz,\s*([^,\n]+)", txt)
    if am:
        codec, sr, layout = am.groups()
        layout = layout.strip()
        channels = 2 if layout == "stereo" else (1 if layout == "mono" else None)
        if channels is None:
            cm = re.search(r"(\d+)\s*channels", layout)
            channels = int(cm.group(1)) if cm else None
        info["audio"] = {"codec": codec, "sample_rate": int(sr), "channels": channels, "layout": layout}
        info["has_audio"] = True
    return info


def probe_media(ffmpeg: str, path: Path) -> dict:
    av = _get_av()
    if av is None:
        return _probe_with_ffmpeg(ffmpeg, path)
    try:
        with av.open(str(path)) as container:
            vs = next((s for s in container.streams if s.type == "video"), None)
            as_ = next((s for s in container.streams if s.type == "audio"), None)
            if vs is None:
                raise PipelineError(f"No video stream found in {path}")
            vc = vs.codec_context
            fps = _fraction_from_av(getattr(vs, "average_rate", None)) or _fraction_from_av(getattr(vs, "guessed_rate", None))
            vdur = None
            if getattr(vs, "duration", None) is not None and vs.time_base is not None:
                try:
                    vdur = float(vs.duration * vs.time_base)
                except Exception:
                    vdur = None
            cr, cs, cp, ct = (int(vc.color_range or 0), int(vc.colorspace or 0),
                              int(vc.color_primaries or 0), int(vc.color_trc or 0))
            video = {
                "codec": vc.name, "pix_fmt": str(vc.pix_fmt), "width": int(vc.width), "height": int(vc.height),
                "fps": fps, "duration": vdur, "nb_frames_declared": int(vs.frames) if getattr(vs, "frames", 0) else None,
                "bit_rate": int(vc.bit_rate) if getattr(vc, "bit_rate", None) else None,
                "color_range": cr, "colorspace": cs, "color_primaries": cp, "color_trc": ct,
                "color_range_name": COLOR_RANGE.get(cr), "colorspace_name": COLOR_SPACE.get(cs),
                "color_primaries_name": COLOR_PRIMARIES.get(cp), "color_trc_name": COLOR_TRC.get(ct),
            }
            audio = None
            if as_ is not None:
                ac = as_.codec_context
                channels = int(ac.channels) if getattr(ac, "channels", None) else None
                layout_name = None
                try:
                    layout_name = str(ac.layout.name) if ac.layout is not None else None
                except Exception:
                    pass
                if channels is None and layout_name == "stereo":
                    channels = 2
                audio = {
                    "codec": ac.name, "sample_rate": int(ac.sample_rate) if ac.sample_rate else None,
                    "channels": channels, "layout": layout_name,
                    "bit_rate": int(ac.bit_rate) if getattr(ac, "bit_rate", None) else None,
                    "duration": (float(as_.duration * as_.time_base)
                                 if getattr(as_, "duration", None) is not None and as_.time_base is not None else None),
                }
            return {
                "path": str(path), "size": path.stat().st_size, "backend": "av",
                "has_video": True, "has_audio": audio is not None, "video": video, "audio": audio,
                "container_duration": (float(container.duration) / 1_000_000.0
                                       if getattr(container, "duration", None) is not None else None),
            }
    except PipelineError:
        raise
    except Exception as exc:
        raise PipelineError(f"Failed to probe media file {path}: {exc}") from exc


# --------------------------------------------------------------------------- PNG / frame cache helpers

def inspect_png(path: Path, expected_w: int | None = None, expected_h: int | None = None,
                allowed_color_types: tuple[int, ...] = (2, 6)) -> tuple[int, int] | None:
    """Cheap structural PNG check: signature, IHDR (8-bit RGB/RGBA), dimensions, trailing IEND."""
    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
        if size < 45:
            return None
        with open(path, "rb") as fh:
            head = fh.read(33)
            fh.seek(-12, os.SEEK_END)
            tail = fh.read(12)
        if len(head) < 33 or head[:8] != PNG_SIGNATURE or head[8:16] != b"\x00\x00\x00\rIHDR":
            return None
        if tail[4:8] != b"IEND" or tail[:4] != b"\x00\x00\x00\x00":
            return None
        w, h = struct.unpack(">II", head[16:24])
        bit_depth, color_type = head[24], head[25]
        if bit_depth != 8 or color_type not in allowed_color_types or w <= 0 or h <= 0:
            return None
        if expected_w is not None and w != expected_w:
            return None
        if expected_h is not None and h != expected_h:
            return None
        return w, h
    except OSError:
        return None


def inspect_frames_dir(frames_dir: Path, expected_w: int, expected_h: int) -> tuple[int | None, str | None]:
    """Return (count, None) when frames_dir holds a contiguous, structurally valid frame_000001..N RGB PNG set."""
    if not frames_dir.exists():
        return None, "directory missing"
    if not frames_dir.is_dir():
        return None, "not a directory"
    entries = sorted((p for p in frames_dir.iterdir() if p.name != CACHE_MARKER_NAME), key=lambda p: p.name)
    if not entries:
        return None, "directory empty"
    for idx, entry in enumerate(entries, start=1):
        if not entry.is_file() or entry.name != f"frame_{idx:06d}.png":
            return None, f"unexpected entry {entry.name} (expected frame_{idx:06d}.png)"
        if inspect_png(entry, expected_w, expected_h, allowed_color_types=(2,)) is None:
            return None, f"invalid or wrong-size RGB PNG: {entry.name}"
    return len(entries), None


# --------------------------------------------------------------------------- cache ownership

def write_cache_marker(directory: Path, kind: str) -> None:
    """Mark a directory as a cache owned by this tool so it may be safely replaced later."""
    marker = {
        "magic": CACHE_MARKER_MAGIC,
        "kind": kind,
        "tool": CACHE_MARKER_TOOL,
        "version": CACHE_MARKER_VERSION,
    }
    marker_path = directory / CACHE_MARKER_NAME
    tmp_path = directory / f".{CACHE_MARKER_NAME}.tmp-{os.getpid()}"
    payload = json.dumps(marker, ensure_ascii=False, sort_keys=True) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, marker_path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def read_cache_marker(directory: Path) -> dict | None:
    marker_path = directory / CACHE_MARKER_NAME
    try:
        if marker_path.is_symlink() or not marker_path.is_file() or marker_path.stat().st_size > 4096:
            return None
        data = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("magic") != CACHE_MARKER_MAGIC:
        return None
    if data.get("kind") not in ("frames", "upscaled"):
        return None
    if data.get("tool") != CACHE_MARKER_TOOL or data.get("version") != CACHE_MARKER_VERSION:
        return None
    return data


def is_empty_dir(directory: Path) -> bool:
    try:
        next(directory.iterdir())
        return False
    except StopIteration:
        return True
    except OSError:
        return False


def ensure_cache_dir_usable(directory: Path, kind: str, flag: str) -> None:
    """Only a new, empty, or owned cache directory may be used as a cache target."""
    if directory.is_symlink():
        raise PipelineError(f"{flag} must not be a symlink: {directory}")
    if not directory.exists():
        return
    if not directory.is_dir():
        raise PipelineError(f"{flag} exists but is not a directory: {directory}")
    marker = read_cache_marker(directory)
    if marker is not None:
        if marker.get("kind") != kind:
            raise PipelineError(
                f"{flag} points to a {marker.get('kind')!r} cache, expected {kind!r}: {directory}"
            )
        return
    if is_empty_dir(directory):
        return
    raise PipelineError(
        f"Refusing to use a non-empty directory without the {CACHE_MARKER_NAME} ownership marker "
        f"as {flag} cache: {directory}. Choose a new or empty directory, or remove that legacy/custom "
        f"directory manually after confirming its contents."
    )


def is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def swap_dir(staging: Path, target: Path) -> None:
    """Replace target with staging only when target is empty or carries our cache marker."""
    if staging.is_symlink() or not staging.is_dir():
        raise PipelineError(f"Refusing to promote invalid staging directory: {staging}")
    staging_marker = read_cache_marker(staging)
    if staging_marker is None or staging_marker.get("kind") != "frames":
        raise PipelineError(f"Refusing to promote staging directory without a valid frames cache marker: {staging}")
    stale = None
    if target.is_symlink():
        raise PipelineError(f"Refusing to replace a symlink cache target: {target}")
    if target.exists():
        if not target.is_dir():
            raise PipelineError(f"Refusing to replace a non-directory cache target: {target}")
        marker = read_cache_marker(target)
        owned = marker is not None and marker.get("kind") == "frames"
        if not owned and not is_empty_dir(target):
            raise PipelineError(f"Refusing to replace unowned non-empty directory: {target}")
        stale = target.with_name(f".{target.name}.stale-{os.getpid()}-{int(time.time() * 1000)}")
        os.rename(target, stale)
    try:
        os.rename(staging, target)
    except Exception:
        if stale is not None and stale.exists() and not target.exists():
            try:
                os.rename(stale, target)
            except Exception:
                pass
        raise
    if stale is not None:
        shutil.rmtree(stale, ignore_errors=True)


# --------------------------------------------------------------------------- subprocess with logging

def run_logged(cmd: list[str], log_path: Path, label: str, cwd: str | None = None) -> tuple[int, float]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.perf_counter()
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=cwd)
    except OSError as exc:
        raise PipelineError(f"Failed to launch {label}: {exc} (command: {subprocess.list2cmdline(cmd)})") from exc
    tty = bool(getattr(sys.stdout, "isatty", lambda: False)())
    last_pct = -1
    with open(log_path, "wb") as fh:
        fh.write(("$ " + subprocess.list2cmdline(cmd) + "\n").encode("utf-8"))
        fh.flush()
        try:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                fh.write(chunk)
                fh.flush()
                if tty:
                    pcts = re.findall(rb"(\d{1,3}(?:\.\d+)?)%", chunk)
                    if pcts:
                        pct = int(float(pcts[-1]))
                        if pct != last_pct:
                            sys.stdout.write(f"\r  [{label}] {pct}%   ")
                            sys.stdout.flush()
                            last_pct = pct
            rc = proc.wait()
        except BaseException:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            raise
        finally:
            try:
                proc.stdout.close()  # type: ignore[union-attr]
            except Exception:
                pass
            if tty and last_pct >= 0:
                sys.stdout.write("\n")
                sys.stdout.flush()
    return rc, time.perf_counter() - start


def log_tail(log_path: Path, max_chars: int = 1200) -> str:
    try:
        txt = log_path.read_bytes().decode("utf-8", errors="replace").replace("\r", "\n")
        lines = [ln for ln in txt.splitlines() if ln.strip()]
        return "\n".join(lines[-12:])[-max_chars:]
    except Exception:
        return "(log unavailable)"


# --------------------------------------------------------------------------- audio / frame counting

def audio_packet_hashes(path: Path) -> list[str] | None:
    av = _get_av()
    if av is None:
        return None
    hashes: list[str] = []
    try:
        with av.open(str(path)) as container:
            a = next((s for s in container.streams if s.type == "audio"), None)
            if a is None:
                return []
            for packet in container.demux(a):
                if packet.size and packet.size > 0:
                    hashes.append(hashlib.sha256(bytes(packet)).hexdigest())
    except Exception as exc:
        raise PipelineError(f"Failed to read audio packets from {path}: {exc}") from exc
    return hashes


def ffmpeg_audio_stream_hash(ffmpeg: str, path: Path) -> str | None:
    try:
        res = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
                              "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-hash", "sha256", "-"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    if res.returncode != 0:
        return None
    m = re.search(r"SHA256=([0-9a-fA-F]+)", (res.stdout or "") + (res.stderr or ""))
    return m.group(1).lower() if m else None


def count_video_frames(ffmpeg: str, path: Path) -> int:
    av = _get_av()
    if av is not None:
        try:
            count = 0
            with av.open(str(path)) as container:
                vs = next((s for s in container.streams if s.type == "video"), None)
                if vs is None:
                    raise ValidationError(f"No video stream in {path}")
                for _frame in container.decode(vs):
                    count += 1
            return count
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(f"Failed decoding video frames from {path}: {exc}") from exc
    res = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
                          "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise ValidationError(f"ffmpeg failed while counting video frames in {path}: {res.stderr[-800:]}")
    matches = re.findall(r"frame=\s*(\d+)", res.stderr or "")
    if not matches:
        raise ValidationError(f"Could not parse decoded frame count for {path}")
    return int(matches[-1])


# --------------------------------------------------------------------------- stage 1: extraction

def build_extract_cmd(ffmpeg: str, input_path: Path, staging: Path, src_video: dict, limit: int | None) -> list[str]:
    in_range = src_video.get("color_range_name") or "tv"
    matrix = {"bt709": "bt709", "bt2020nc": "bt2020", "bt2020c": "bt2020", "smpte170m": "smpte170m",
              "bt470bg": "bt470bg", "fcc": "fcc", "smpte240m": "smpte240m"}.get(src_video.get("colorspace_name") or "", "bt709")
    vf = (f"scale=in_range={in_range}:in_color_matrix={matrix}:out_range=pc:"
          f"flags=bicubic+accurate_rnd+full_chroma_int,format=rgb24")
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "info", "-i", str(input_path),
           "-map", "0:v:0", "-an", "-sn", "-dn", "-fps_mode", "passthrough", "-vf", vf, "-pix_fmt", "rgb24"]
    if limit is not None:
        cmd += ["-frames:v", str(limit)]
    cmd += ["-start_number", "1", str(staging / "frame_%06d.png")]
    return cmd


# --------------------------------------------------------------------------- stage 3: encoding

def build_encode_cmd(ffmpeg: str, input_path: Path, upscaled_dir: Path, temp_path: Path, src_video: dict,
                     fps: Fraction, target_frames: int, crf: int, preset: str, has_audio: bool, partial: bool) -> list[str]:
    matrix = {"bt709": "bt709", "bt2020nc": "bt2020", "bt2020c": "bt2020", "smpte170m": "smpte170m",
              "bt470bg": "bt470bg", "fcc": "fcc", "smpte240m": "smpte240m"}.get(src_video.get("colorspace_name") or "", "bt709")
    setparams_cs = src_video.get("colorspace_name") or "bt709"
    out_range = src_video.get("color_range_name") or "tv"
    # The PNG decoder tags frames as sRGB; setparams must force the source tags back onto
    # the encoded frames, otherwise libx264 writes transfer=iec61966-2-1 despite the CLI flags.
    primaries = src_video.get("color_primaries_name") or "bt709"
    trc = src_video.get("color_trc_name") or "bt709"
    vf = (f"scale=in_range=pc:out_color_matrix={matrix}:out_range={out_range}:"
          f"flags=bicubic+accurate_rnd+full_chroma_int,format=yuv420p,"
          f"setparams=range={out_range}:color_primaries={primaries}:color_trc={trc}:colorspace={setparams_cs}")
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "info", "-stats",
           "-framerate", str(fps), "-start_number", "1", "-i", str(upscaled_dir / "frame_%06d.png"),
           "-i", str(input_path),
           "-map", "0:v:0"]
    if has_audio:
        cmd += ["-map", "1:a:0"]
    cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-vf", vf,
            "-r", str(fps), "-fps_mode", "cfr", "-frames:v", str(target_frames)]
    for key, flag in (("color_range_name", "-color_range"), ("colorspace_name", "-colorspace"),
                      ("color_primaries_name", "-color_primaries"), ("color_trc_name", "-color_trc")):
        val = src_video.get(key)
        if val:
            cmd += [flag, val]
    if has_audio:
        cmd += ["-c:a", "copy"]
    cmd += ["-sn", "-dn", "-map_chapters", "-1", "-movflags", "+faststart"]
    if partial:
        cmd += ["-t", f"{target_frames / float(fps):.6f}"]
    cmd += [str(temp_path)]
    return cmd


# --------------------------------------------------------------------------- validation

def validate_output(ffmpeg: str, output_path: Path, input_path: Path, src_probe: dict,
                    expected_w: int, expected_h: int, expected_frames: int, expected_fps: Fraction,
                    partial: bool) -> dict:
    errors: list[str] = []
    if not output_path.is_file() or output_path.stat().st_size <= 0:
        raise ValidationError(f"Encoded output is missing or empty: {output_path}")
    out_info = probe_media(ffmpeg, output_path)
    ov = out_info.get("video")
    sv = src_probe["video"]
    if not ov:
        raise ValidationError("Encoded output has no video stream")
    if ov.get("codec") != "h264":
        errors.append(f"video codec is {ov.get('codec')}, expected h264")
    if ov.get("pix_fmt") != "yuv420p":
        errors.append(f"pixel format is {ov.get('pix_fmt')}, expected yuv420p")
    if (ov.get("width"), ov.get("height")) != (expected_w, expected_h):
        errors.append(f"dimensions are {ov.get('width')}x{ov.get('height')}, expected {expected_w}x{expected_h}")
    if ov.get("fps") != expected_fps:
        errors.append(f"fps is {ov.get('fps')}, expected {expected_fps}")
    for key in ("color_range_name", "colorspace_name", "color_primaries_name", "color_trc_name"):
        want = sv.get(key)
        got = ov.get(key)
        if want is not None and got != want:
            errors.append(f"{key} is {got}, expected {want} (source tag must be preserved)")
    try:
        decoded_frames = count_video_frames(ffmpeg, output_path)
    except PipelineError as exc:
        errors.append(str(exc))
        decoded_frames = None
    if decoded_frames is not None and decoded_frames != expected_frames:
        errors.append(f"decoded frame count is {decoded_frames}, expected {expected_frames}")
    expected_vdur = expected_frames / float(expected_fps)
    vdur = ov.get("duration")
    if vdur is None:
        if out_info.get("backend") != "ffmpeg":
            errors.append("video stream duration is missing")
    elif abs(vdur - expected_vdur) > 0.02:
        errors.append(f"video stream duration is {vdur:.6f}s, expected {expected_vdur:.6f}s")
    cdur = out_info.get("container_duration")
    dur_tol = 0.05 if partial else 0.03
    if cdur is None:
        errors.append("container duration is missing")
    elif abs(cdur - expected_vdur) > dur_tol:
        errors.append(f"container duration is {cdur:.6f}s, expected about {expected_vdur:.6f}s (tolerance {dur_tol}s)")

    audio_result: dict = {"source_has_audio": bool(src_probe.get("has_audio"))}
    if src_probe.get("has_audio"):
        sa = src_probe.get("audio")
        oa = out_info.get("audio")
        if not oa:
            errors.append("output has no audio stream")
        else:
            for key in ("codec", "sample_rate", "channels"):
                if oa.get(key) != sa.get(key):
                    errors.append(f"audio {key} is {oa.get(key)}, expected {sa.get(key)}")
            src_hashes = audio_packet_hashes(input_path)
            out_hashes = audio_packet_hashes(output_path)
            if src_hashes is not None and out_hashes is not None:
                n = len(out_hashes)
                if partial:
                    ok = 0 < n <= len(src_hashes) and out_hashes == src_hashes[:n]
                    mode = "prefix"
                else:
                    ok = out_hashes == src_hashes
                    mode = "full"
                if not ok:
                    first_bad = next((i for i in range(min(n, len(src_hashes))) if out_hashes[i] != src_hashes[i]),
                                     min(n, len(src_hashes)))
                    errors.append(f"audio packets are not an identical {mode} copy of the source AAC packets "
                                  f"(source packets={len(src_hashes)}, output packets={n}, first mismatch={first_bad})")
                else:
                    audio_result.update({"copy_verified": mode, "bit_exact": True, "packets_in": len(src_hashes),
                                         "packets_out": n, "method": "PyAV packet sha256"})
            else:
                src_h = ffmpeg_audio_stream_hash(ffmpeg, input_path)
                out_h = ffmpeg_audio_stream_hash(ffmpeg, output_path)
                if not partial and src_h and out_h:
                    if src_h != out_h:
                        errors.append("ffmpeg audio stream hash differs from source (AAC stream was not copied 1:1)")
                    else:
                        audio_result.update({"copy_verified": "full", "bit_exact": True, "method": "ffmpeg -f hash sha256"})
                else:
                    audio_result.update({"copy_verified": "metadata-only", "bit_exact": None,
                                         "method": "PyAV unavailable; stream presence/codec parameters compared"})
    elif out_info.get("has_audio"):
        errors.append("output unexpectedly has an audio stream while source has none")

    if errors:
        raise ValidationError("Output validation failed: " + " | ".join(errors))
    return {
        "decoded_frames": decoded_frames, "container_duration": cdur, "video_duration": vdur,
        "width": ov.get("width"), "height": ov.get("height"), "fps": str(ov.get("fps")),
        "codec": ov.get("codec"), "pix_fmt": ov.get("pix_fmt"),
        "color_range": ov.get("color_range_name"), "colorspace": ov.get("colorspace_name"),
        "color_primaries": ov.get("color_primaries_name"), "color_trc": ov.get("color_trc_name"),
        "video_bit_rate": ov.get("bit_rate"), "audio": out_info.get("audio"), "audio_copy": audio_result,
        "file_size": output_path.stat().st_size, "probe_backend": out_info.get("backend"),
    }


# --------------------------------------------------------------------------- CLI

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Real-ESRGAN ncnn frame-by-frame video upscaler with resumable cache "
                                             "and H.264/AAC-copy muxing.")
    p.add_argument("--input", default=str(PROJECT_ROOT / "assets" / "dive.mp4"), help="source video (never modified)")
    p.add_argument("--output", default=None,
                   help="destination .mp4 (default: <project>/out/dive-upscaled-<scale>x.mp4); written via temp + atomic replace")
    p.add_argument("--model", default="realesr-animevideov3", help="realesrgan-ncnn-vulkan model name (default: realesr-animevideov3)")
    p.add_argument("--scale", type=int, default=2, choices=(2, 3, 4), help="upscale factor (default: 2)")
    p.add_argument("--tile", type=int, default=128, help="tile size passed to ncnn -t (0 = auto, otherwise >=32; default: 128)")
    p.add_argument("--gpu", default="0", help="GPU id passed to ncnn -g, or 'auto' to let ncnn choose (default: 0)")
    p.add_argument("--work-dir", default=str(PROJECT_ROOT / ".upscale-work"), help="cache/log root (default: <project>/.upscale-work)")
    p.add_argument("--frames-dir", default=None, help="extracted RGB PNG frames (default: <work-dir>/frames-src); existing non-empty dirs must carry this tool's cache marker")
    p.add_argument("--upscaled-dir", default=None, help="upscaled PNG cache (default: <work-dir>/upscaled-<model>-x<scale>); existing non-empty dirs must carry this tool's cache marker")
    p.add_argument("--crf", type=int, default=17, help="libx264 CRF, 0-51 (default: 17)")
    p.add_argument("--preset", default="slow", choices=PRESETS, help="libx264 preset (default: slow)")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg executable (default: imageio_ffmpeg bundled binary, then PATH)")
    p.add_argument("--esrgan-dir", default=str(PROJECT_ROOT / ".upscale-work" / "realesrgan"),
                   help="directory containing realesrgan-ncnn-vulkan.exe and models/ (default: <project>/.upscale-work/realesrgan)")
    p.add_argument("--log-dir", default=None, help="log directory (default: <work-dir>/logs)")
    p.add_argument("--max-frames", type=int, default=None,
                   help="only process the first N frames (smoke/partial clip; audio is trimmed to the clip; default: all frames)")
    return p.parse_args(argv)


def resolve_path(raw: str | None, base: Path, default: Path | None = None) -> Path | None:
    if raw is None:
        return default
    p = Path(raw).expanduser()
    return (base / p).resolve() if not p.is_absolute() else p.resolve()


def resolve_ffmpeg(user: str | None) -> str:
    if user:
        p = Path(user).expanduser()
        if p.is_file():
            return str(p.resolve())
        found = shutil.which(user)
        if found:
            return str(Path(found).resolve())
        raise PipelineError(f"--ffmpeg not found: {user}")
    env = os.environ.get("FFMPEG_BINARY")
    if env and Path(env).is_file():
        return str(Path(env).resolve())
    try:
        import imageio_ffmpeg  # type: ignore
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(Path(exe).resolve())
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return str(Path(found).resolve())
    raise PipelineError("ffmpeg not found: install imageio-ffmpeg, put ffmpeg on PATH, or pass --ffmpeg <path>")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cwd = Path.cwd()
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + f"_{os.getpid()}"
    logger: Logger | None = None
    timings = {"probe": 0.0, "extract": 0.0, "infer": 0.0, "encode": 0.0, "validate": 0.0}
    t_start = time.perf_counter()
    try:
        # ------------------------------ resolve & validate arguments
        if args.max_frames is not None and args.max_frames <= 0:
            raise PipelineError("--max-frames must be a positive integer")
        if not (0 <= args.crf <= 51):
            raise PipelineError("--crf must be between 0 and 51")
        if not (args.tile == 0 or args.tile >= 32):
            raise PipelineError("--tile must be 0 (auto) or >= 32")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", args.model) or ".." in args.model:
            raise PipelineError(f"Invalid --model name: {args.model!r}")
        if str(args.gpu).lower() != "auto" and not re.fullmatch(r"\d+(?:,\d+)*", str(args.gpu)):
            raise PipelineError(f"Invalid --gpu specification: {args.gpu!r}")
        work_dir = resolve_path(args.work_dir, cwd)
        assert work_dir is not None
        input_path = resolve_path(args.input, cwd)
        assert input_path is not None
        if not input_path.is_file():
            raise PipelineError(f"Input video not found: {input_path}")
        output_path = resolve_path(args.output, cwd, default=(PROJECT_ROOT / "out" / f"dive-upscaled-{args.scale}x.mp4"))
        assert output_path is not None
        if output_path.suffix.lower() != ".mp4":
            raise PipelineError(f"--output must end with .mp4: {output_path}")
        if output_path == input_path.resolve() or (output_path.exists() and os.path.samefile(output_path, input_path)):
            raise PipelineError("Refusing to overwrite the input/source video; choose a different --output path")
        frames_dir = resolve_path(args.frames_dir, cwd, default=(work_dir / "frames-src"))
        assert frames_dir is not None
        upscaled_dir = resolve_path(args.upscaled_dir, cwd, default=(work_dir / f"upscaled-{args.model}-x{args.scale}"))
        assert upscaled_dir is not None
        log_dir = resolve_path(args.log_dir, cwd, default=(work_dir / "logs"))
        assert log_dir is not None
        esrgan_dir = resolve_path(args.esrgan_dir, cwd)
        assert esrgan_dir is not None
        esrgan_exe = esrgan_dir / ("realesrgan-ncnn-vulkan.exe" if os.name == "nt" else "realesrgan-ncnn-vulkan")
        if not esrgan_exe.is_file():
            raise PipelineError(f"Real-ESRGAN ncnn executable not found: {esrgan_exe}")
        models_dir = esrgan_dir / "models"
        if not models_dir.is_dir():
            raise PipelineError(f"Real-ESRGAN models directory not found: {models_dir}")
        ffmpeg = resolve_ffmpeg(args.ffmpeg)
        for cache_dir, kind, flag in ((frames_dir, "frames", "--frames-dir"),
                                      (upscaled_dir, "upscaled", "--upscaled-dir")):
            ensure_cache_dir_usable(cache_dir, kind, flag)
            for protected, label in (
                (PROJECT_ROOT, "the project root"),
                (input_path, "--input"),
                (output_path, "--output"),
                (work_dir, "--work-dir"),
                (log_dir, "--log-dir"),
                (esrgan_dir, "--esrgan-dir"),
            ):
                if is_within(protected, cache_dir):
                    raise PipelineError(f"{flag} must not be or contain {label}: {cache_dir}")
        if is_within(frames_dir, upscaled_dir) or is_within(upscaled_dir, frames_dir):
            raise PipelineError(f"--frames-dir and --upscaled-dir must be distinct, non-nested directories: "
                                f"{frames_dir} <-> {upscaled_dir}")
        log_dir.mkdir(parents=True, exist_ok=True)
        logger = Logger(log_dir / f"pipeline_{run_id}.log")
        logger.log(f"run_id={run_id}")
        logger.log(f"input={input_path}")
        logger.log(f"output={output_path}")
        logger.log(f"model={args.model} scale={args.scale} tile={args.tile} gpu={args.gpu} crf={args.crf} preset={args.preset}"
                   + (f" max_frames={args.max_frames}" if args.max_frames else ""))
        logger.log(f"frames_dir={frames_dir}")
        logger.log(f"upscaled_dir={upscaled_dir}")
        logger.log(f"ffmpeg={ffmpeg}")
        logger.log(f"esrgan={esrgan_exe}")

        # ------------------------------ probe source
        tp = time.perf_counter()
        src = probe_media(ffmpeg, input_path)
        timings["probe"] = time.perf_counter() - tp
        if not src.get("has_video"):
            raise PipelineError(f"No video stream found in input: {input_path}")
        sv = src["video"]
        src_w, src_h = int(sv["width"]), int(sv["height"])
        fps = sv.get("fps")
        if fps is None:
            raise PipelineError("Could not determine source frame rate")
        src_total = sv.get("nb_frames_declared")
        if args.max_frames is not None:
            target_frames = min(args.max_frames, src_total) if src_total else args.max_frames
            partial = True if not src_total else target_frames < src_total
        else:
            target_frames = src_total if src_total else None
            partial = False
        logger.log(f"source: {src_w}x{src_h} {sv.get('pix_fmt')} fps={fps} frames={src_total or 'unknown'} "
                   f"video_dur={sv.get('duration')} container_dur={src.get('container_duration')} "
                   f"tags=({sv.get('color_range_name')}, {sv.get('colorspace_name')}, {sv.get('color_primaries_name')}, {sv.get('color_trc_name')}) "
                   f"audio={src.get('audio')}")
        logger.log(f"plan: target_frames={target_frames or 'derive-from-extraction'} partial_clip={partial}")

        # ------------------------------ stage 1: extract frames
        logger.log("== stage 1: extract frames ==")
        existing_count, existing_reason = inspect_frames_dir(frames_dir, src_w, src_h)
        reuse = False
        if existing_count is not None:
            if args.max_frames is not None:
                reuse = existing_count >= target_frames
            elif src_total is not None:
                reuse = existing_count == src_total
            else:
                target_frames = existing_count
                reuse = True
        if reuse:
            logger.log(f"reuse valid extracted frames: {existing_count} frame(s) in {frames_dir}")
            if args.max_frames is not None and existing_count > target_frames:
                logger.log(f"using first {target_frames} of {existing_count} cached frames for this partial run")
        else:
            if existing_count is None and frames_dir.exists():
                logger.log(f"existing frames cache not reusable ({existing_reason}); it will be replaced")
            frames_dir.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=f".{frames_dir.name}.extract-", dir=str(frames_dir.parent)))
            try:
                limit = target_frames if args.max_frames is not None else (src_total if src_total else None)
                cmd = build_extract_cmd(ffmpeg, input_path, staging, sv, limit)
                extract_log = log_dir / f"extract_{run_id}.log"
                logger.log(f"extracting frames -> {frames_dir} (limit={limit if limit is not None else 'all'})")
                rc, dt = run_logged(cmd, extract_log, "extract")
                timings["extract"] = dt
                if rc != 0:
                    raise PipelineError(f"ffmpeg frame extraction failed with exit code {rc}. log: {extract_log}\n{log_tail(extract_log)}")
                count, reason = inspect_frames_dir(staging, src_w, src_h)
                if count is None:
                    raise PipelineError(f"Extracted frames failed validation ({reason}); log: {extract_log}")
                if args.max_frames is not None:
                    if src_total is not None and count != target_frames:
                        raise PipelineError(f"Extracted {count} frames, expected {target_frames}; log: {extract_log}")
                    if src_total is None:
                        target_frames = count
                        partial = count == args.max_frames  # source may be exactly max-frames long
                else:
                    if src_total is not None and count != src_total:
                        raise PipelineError(f"Extracted {count} frames but source declares {src_total} frames; log: {extract_log}")
                    target_frames = count
                write_cache_marker(staging, "frames")
                swap_dir(staging, frames_dir)
                logger.log(f"extracted {count} RGB PNG frames in {_fmt_secs(dt)} (expected target={target_frames})")
            finally:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
        assert target_frames is not None and target_frames > 0

        # ------------------------------ stage 2: Real-ESRGAN batch inference (resumable)
        logger.log("== stage 2: Real-ESRGAN ncnn batch inference ==")
        exp_w, exp_h = src_w * args.scale, src_h * args.scale
        if exp_w % 2 or exp_h % 2:
            logger.log(f"warning: upscaled size {exp_w}x{exp_h} is not even; yuv420p/libx264 may fail")
        required_names = [f"frame_{i:06d}.png" for i in range(1, target_frames + 1)]
        missing: list[Path] = []
        for name in required_names:
            src_frame = frames_dir / name
            if not src_frame.is_file():
                raise PipelineError(f"Extracted frame missing from cache: {src_frame}")
            out_frame = upscaled_dir / name
            if inspect_png(out_frame, exp_w, exp_h, allowed_color_types=(2, 6)) is None:
                missing.append(src_frame)
        reused_up = target_frames - len(missing)
        inferred = 0
        infer_dt = 0.0
        if not missing:
            logger.log(f"reuse {reused_up}/{target_frames} valid upscaled frames in {upscaled_dir}; inference skipped")
        else:
            # Re-check right before the first write: the directory may have changed since argument validation.
            ensure_cache_dir_usable(upscaled_dir, "upscaled", "--upscaled-dir")
            upscaled_dir.mkdir(parents=True, exist_ok=True)
            write_cache_marker(upscaled_dir, "upscaled")
            logger.log(f"upscaled cache: {reused_up} valid, {len(missing)} missing -> running ncnn on {len(missing)} frame(s)")
            stage_in = Path(tempfile.mkdtemp(prefix=f".{upscaled_dir.name}.in-", dir=str(upscaled_dir.parent)))
            stage_out = Path(tempfile.mkdtemp(prefix=f".{upscaled_dir.name}.out-", dir=str(upscaled_dir.parent)))
            try:
                for src_frame in missing:
                    dst = stage_in / src_frame.name
                    try:
                        os.link(src_frame, dst)
                    except OSError:
                        shutil.copy2(src_frame, dst)
                cmd = [str(esrgan_exe), "-i", str(stage_in), "-o", str(stage_out), "-m", str(models_dir),
                       "-n", args.model, "-s", str(args.scale), "-t", str(args.tile), "-f", "png"]
                if str(args.gpu).lower() != "auto":
                    cmd += ["-g", str(args.gpu)]
                esrgan_log = log_dir / f"esrgan_{run_id}.log"
                logger.log(f"command: {subprocess.list2cmdline(cmd)}")
                rc, infer_dt = run_logged(cmd, esrgan_log, "esrgan")
                timings["infer"] += infer_dt
                salvaged = 0
                for src_frame in missing:
                    produced = stage_out / src_frame.name
                    dest = upscaled_dir / src_frame.name
                    if inspect_png(produced, exp_w, exp_h, allowed_color_types=(2, 6)) is not None:
                        os.replace(produced, dest)
                        salvaged += 1
                    elif produced.exists():
                        logger.log(f"discarding invalid/partial ncnn output: {produced.name}")
                if rc != 0:
                    raise PipelineError(f"Real-ESRGAN ncnn failed with exit code {rc} "
                                        f"({salvaged}/{len(missing)} frames salvaged for resume). log: {esrgan_log}\n{log_tail(esrgan_log)}")
                if salvaged != len(missing):
                    raise PipelineError(f"Real-ESRGAN ncnn produced {salvaged}/{len(missing)} valid {exp_w}x{exp_h} PNG frames "
                                        f"(exit 0). log: {esrgan_log}\n{log_tail(esrgan_log)}")
                inferred = salvaged
                logger.log(f"inference OK: {inferred} frame(s) upscaled to {exp_w}x{exp_h} in {_fmt_secs(infer_dt)}")
            finally:
                shutil.rmtree(stage_in, ignore_errors=True)
                shutil.rmtree(stage_out, ignore_errors=True)
        # final cache sanity check
        bad_cache = [n for n in required_names if inspect_png(upscaled_dir / n, exp_w, exp_h, (2, 6)) is None]
        if bad_cache:
            raise PipelineError(f"Upscaled cache incomplete/invalid after inference: {len(bad_cache)} bad frame(s), "
                                f"first={bad_cache[0]} in {upscaled_dir}")

        # ------------------------------ stage 3: encode + mux into temporary file
        logger.log("== stage 3: encode H.264 yuv420p + AAC stream copy ==")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = output_path.parent / f".{output_path.stem}.tmp-{run_id}{output_path.suffix}"
        encode_log = log_dir / f"encode_{run_id}.log"
        encode_cmd = build_encode_cmd(ffmpeg, input_path, upscaled_dir, temp_path, sv, fps, target_frames,
                                      args.crf, args.preset, bool(src.get("has_audio")), partial)
        logger.log(f"command: {subprocess.list2cmdline(encode_cmd)}")
        committed = False
        try:
            rc, dt = run_logged(encode_cmd, encode_log, "encode")
            timings["encode"] = dt
            if rc != 0:
                raise PipelineError(f"ffmpeg encode failed with exit code {rc}. log: {encode_log}\n{log_tail(encode_log)}")
            logger.log(f"encode finished in {_fmt_secs(dt)}; validating temporary output")
            tv = time.perf_counter()
            validation = validate_output(ffmpeg, temp_path, input_path, src, exp_w, exp_h, target_frames, fps, partial)
            timings["validate"] = time.perf_counter() - tv
            os.replace(temp_path, output_path)
            committed = True
            logger.log(f"validation passed; atomically replaced output: {output_path}")
        finally:
            if not committed and temp_path.exists():
                try:
                    temp_path.unlink()
                    logger.log(f"removed incomplete temporary output: {temp_path.name}")
                except OSError as exc:
                    logger.log(f"warning: could not remove temporary output {temp_path}: {exc}")

        # ------------------------------ summary
        total_dt = time.perf_counter() - t_start
        if logger is not None:
            logger.log("== summary ==")
            logger.log(f"frames: source_total={src_total} processed={target_frames} partial={partial} "
                       f"extracted_reused={bool(reuse)} upscaled_reused={reused_up} upscaled_new={inferred}")
            logger.log(f"output: {output_path} size={validation['file_size']} bytes")
            vdur_str = f"{validation['video_duration']:.6f}s" if validation["video_duration"] is not None else "n/a"
            cdur_str = f"{validation['container_duration']:.6f}s" if validation["container_duration"] is not None else "n/a"
            logger.log(f"video: {validation['codec']} {validation['pix_fmt']} {validation['width']}x{validation['height']} "
                       f"fps={validation['fps']} decoded_frames={validation['decoded_frames']} "
                       f"video_dur={vdur_str} container_dur={cdur_str}")
            logger.log(f"color: range={validation['color_range']} space={validation['colorspace']} "
                       f"primaries={validation['color_primaries']} trc={validation['color_trc']}")
            logger.log(f"audio: {validation['audio']} copy={validation['audio_copy']}")
            logger.log(f"timings: probe={_fmt_secs(timings['probe'])} extract={_fmt_secs(timings['extract'])} "
                       f"infer={_fmt_secs(timings['infer'])} encode={_fmt_secs(timings['encode'])} "
                       f"validate={_fmt_secs(timings['validate'])} total={_fmt_secs(total_dt)}")
            logger.log(f"logs: {log_dir} (pipeline_{run_id}.log, extract_*.log, esrgan_{run_id}.log, encode_{run_id}.log)")
        summary = {
            "run_id": run_id, "input": str(input_path), "output": str(output_path),
            "model": args.model, "scale": args.scale, "tile": args.tile, "gpu": args.gpu,
            "crf": args.crf, "preset": args.preset, "max_frames": args.max_frames,
            "partial": partial, "target_frames": target_frames, "source_frames_declared": src_total,
            "reused_extracted_frames": bool(reuse), "reused_upscaled_frames": reused_up, "newly_upscaled_frames": inferred,
            "frames_dir": str(frames_dir), "upscaled_dir": str(upscaled_dir),
            "source": src, "validation": validation, "timings_seconds": {**timings, "total": total_dt},
            "logs": {"pipeline": str(log_dir / f"pipeline_{run_id}.log"), "extract": str(log_dir / f"extract_{run_id}.log"),
                     "esrgan": str(log_dir / f"esrgan_{run_id}.log"), "encode": str(log_dir / f"encode_{run_id}.log")},
        }
        summary_path = log_dir / f"summary_{run_id}.json"
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"SUMMARY_JSON={summary_path}")
        return 0
    except KeyboardInterrupt:
        print("Interrupted by user; partial temporary artifacts cleaned, completed cache frames kept for resume.", file=sys.stderr)
        if logger is not None:
            logger.log("interrupted by user (KeyboardInterrupt)")
        return 130
    except PipelineError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        if logger is not None:
            logger.log(f"FAILED: {exc}")
        return 2
    except Exception as exc:  # unexpected: keep traceback in log and fail loudly
        import traceback
        tb = traceback.format_exc()
        print(f"UNEXPECTED ERROR: {exc}\n{tb}", file=sys.stderr)
        if logger is not None:
            logger.log("UNEXPECTED ERROR: " + tb)
        return 1
    finally:
        if logger is not None:
            logger.close()


if __name__ == "__main__":
    sys.exit(main())
