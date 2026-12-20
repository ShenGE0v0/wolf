#!/usr/bin/env python3
"""make_kling_standby.py - turn a Kling keyframe clip into the site's looping stand-by video.

The old v6 generator (tools/make_standby.py) is no longer on the playback path.
This tool takes a Kling-generated clip whose first/last keyframes match the end of
assets/dive.mp4, normalises it to the site's standby contract and bakes a smooth
periodic loop seam into the file itself:

  1920x1090, 24 fps CFR, H.264 High / yuv420p / tv BT.709, faststart, no audio.
  output frame 0 = Kling first frame + gentle cyclic seam blend.

Loop seam
---------
Kling closes the clip near its opening pose (first keyframe == intro reference,
last keyframe == +0.1% near-copy).  A raw <video loop> jump still lands on the
tiny residual difference.  We apply a short periodic Gaussian blend to frames
within --seam-radius of the wrap (both the tail and the head), using the input
frames cyclically.  The discontinuity is spread over ~2r+1 frames so the wrap
has no visible pop, while the hand-off frame stays within ~0.5/255 MAD of the
Kling first frame.  The actual video is looped by the native <video loop> attr.

Usage
-----
  python tools/make_kling_standby.py --input <kling.mp4>
  python tools/make_kling_standby.py --input <kling.mp4> --preview-out .upscale-work/kling/loop-preview.mp4
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import av
import cv2
import numpy as np

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
W, H = 1920, 1090
FPS = 24
VF_ENCODE = (
    "scale=in_range=pc:out_color_matrix=bt709:out_range=tv:"
    "flags=bicubic+accurate_rnd+full_chroma_int,"
    "format=yuv420p,"
    "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_ffmpeg(user: str | None) -> str:
    if user:
        p = Path(user).expanduser()
        if p.is_file():
            return str(p.resolve())
        found = shutil.which(user)
        if found:
            return str(Path(found).resolve())
        raise RuntimeError(f"--ffmpeg not found: {user}")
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
    raise RuntimeError("ffmpeg not found")


def mad(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a.astype(np.float32) - b.astype(np.float32))))


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    d = a.astype(np.float32) - b.astype(np.float32)
    mse = float(np.mean(d * d))
    return float("inf") if mse <= 1e-12 else float(10.0 * math.log10(255.0 * 255.0 / mse))


def load_reference_rgb(reference_png: Path | None, flag: str) -> np.ndarray:
    """Load an RGB reference image safely (including non-ASCII Windows paths) and normalise to WxH."""
    if not reference_png or not Path(reference_png).is_file():
        raise RuntimeError(f"{flag} needs --reference intro last-frame PNG")
    data = np.fromfile(str(reference_png), dtype=np.uint8)
    bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if bgr is None or bgr.size == 0:
        raise RuntimeError(f"failed to read reference image: {reference_png}")
    ref = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    if ref.shape[:2] != (H, W):
        ref = cv2.resize(ref, (W, H), interpolation=cv2.INTER_AREA)
    return ref


def build_encode_cmd(ffmpeg: str, out_mp4: Path, crf: int, preset: str, keyint: int) -> list[str]:
    return [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "warning", "-nostats",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-framerate", str(FPS), "-i", "pipe:0",
        "-an", "-vf", VF_ENCODE, "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-g", str(keyint), "-keyint_min", str(max(1, keyint // 2)),
        "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-movflags", "+faststart", "-r", str(FPS), str(out_mp4),
    ]


def decode_normalised(input_path: Path, fit: str, log) -> tuple[list[np.ndarray], dict]:
    """Decode every video frame, drop audio, map to 1920x1090 RGB24."""
    frames: list[np.ndarray] = []
    t0 = time.perf_counter()
    with av.open(str(input_path)) as cont:
        if not cont.streams.video:
            raise RuntimeError("input has no video stream")
        vs = cont.streams.video[0]
        cc = vs.codec_context
        sw, sh = int(cc.width), int(cc.height)
        rate = vs.average_rate or vs.base_rate
        src_fps = float(rate) if rate else None
        src_aspect = sw / float(sh)
        dst_aspect = W / float(H)
        mode = fit
        if mode == "auto":
            mode = "stretch" if abs(src_aspect / dst_aspect - 1.0) <= 0.02 else "cover"
        for fr in cont.decode(vs):
            rgb = fr.to_ndarray(format="rgb24")
            if rgb.shape != (sh, sw, 3):
                raise RuntimeError(f"unexpected decoded frame shape {rgb.shape}")
            if mode == "stretch":
                out = cv2.resize(rgb, (W, H), interpolation=cv2.INTER_LANCZOS4)
            else:
                scale = max(W / float(sw), H / float(sh))
                nw, nh = int(round(sw * scale)), int(round(sh * scale))
                resized = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LANCZOS4)
                x0 = (nw - W) // 2
                y0 = (nh - H) // 2
                out = resized[y0:y0 + H, x0:x0 + W]
            frames.append(np.ascontiguousarray(out, dtype=np.uint8))
    if not frames:
        raise RuntimeError("input decoded to zero frames")
    info = {
        "input": str(input_path), "input_sha256": sha256_file(input_path),
        "source_width": sw, "source_height": sh, "source_fps": src_fps,
        "source_aspect": round(src_aspect, 6), "target_aspect": round(dst_aspect, 6),
        "fit": mode, "decoded_frames": len(frames), "decode_seconds": round(time.perf_counter() - t0, 2),
    }
    log(f"decoded {len(frames)} frames from {sw}x{sh} fps={src_fps} -> {W}x{H} fit={mode}")
    return frames, info


def loop_blend(frames: list[np.ndarray], radius: int, sigma: float, log) -> tuple[list[np.ndarray], dict]:
    """Periodic Gaussian average only within +/-radius of the wrap seam."""
    n = len(frames)
    if radius <= 0:
        return frames, {"enabled": False, "radius": 0}
    if sigma <= 0:
        raise RuntimeError("--seam-sigma must be > 0")
    if n < 2 * radius + 3:
        raise RuntimeError("clip too short for chosen seam radius")
    offsets = np.arange(-radius, radius + 1, dtype=np.float32)
    weights = np.exp(-0.5 * (offsets / float(sigma)) ** 2)
    weights /= weights.sum()
    idxs = sorted(set(list(range(0, radius + 1)) + list(range(n - radius, n))))
    out = list(frames)  # shallow copy; untouched frames share arrays
    for i in idxs:
        acc = np.zeros((H, W, 3), dtype=np.float32)
        for off, wt in zip(offsets, weights):
            acc += np.float32(wt) * frames[(i + int(off)) % n].astype(np.float32)
        out[i] = np.clip(np.rint(acc), 0, 255).astype(np.uint8)
    seam_before = mad(frames[-1], frames[0])
    seam_after = mad(out[-1], out[0])
    adj_before = np.array([mad(frames[i], frames[(i + 1) % n]) for i in range(n)], dtype=np.float32)
    adj_after = np.array([mad(out[i], out[(i + 1) % n]) for i in range(n)], dtype=np.float32)
    info = {
        "enabled": True, "method": "periodic gaussian blend across wrap seam",
        "radius_frames": int(radius), "sigma_frames": float(sigma),
        "modified_frames": idxs, "gaussian_weights": [round(float(w), 8) for w in weights],
        "seam_mad_before": round(seam_before, 5), "seam_mad_after": round(seam_after, 5),
        "seam_psnr_before_db": round(psnr(frames[-1], frames[0]), 3),
        "seam_psnr_after_db": round(psnr(out[-1], out[0]), 3),
        "frame0_vs_kling_first_mad": round(mad(out[0], frames[0]), 5),
        "last_vs_kling_last_mad": round(mad(out[-1], frames[-1]), 5),
        "window_adjacent_mad_before_max": round(float(adj_before[idxs].max()), 5),
        "window_adjacent_mad_after_max": round(float(adj_after[idxs].max()), 5),
        "all_adjacent_mad_median_after": round(float(np.median(adj_after)), 5),
        "all_adjacent_mad_max_after": round(float(adj_after.max()), 5),
    }
    log(f"seam blend r={radius} sigma={sigma}: MAD {seam_before:.4f} -> {seam_after:.4f} (PSNR {info['seam_psnr_after_db']} dB); "
        f"B0 vs A0 MAD={info['frame0_vs_kling_first_mad']:.4f}; modified={len(idxs)} frames")
    return out, info


def cadence_loop(frames: list[np.ndarray], reference_png: Path | None, period: int, log) -> tuple[list[np.ndarray], dict]:
    """Build a cadence-aligned cyclic loop for Kling's 3-frame hold cadence.

    Kling 4.5 at 24 fps updates its generated pose every 3 frames (8 Hz), with
    two near-identical hold frames between jumps.  A 145-frame clip is
    2 + 47*3 + 2 frames: the first and last hold groups are incomplete.  Looping
    all 145 frames makes them merge into a 4-frame hold at the wrap, which is
    the visible stutter the smooth cross-dissolve could not fix (and the
    cross-dissolve itself added a slow reset).

    This mode drops the trailing incomplete group (raw f143/f144), replaces the
    incomplete leading hold with `period` copies of the exact intro reference,
    and keeps the 47 complete groups (raw f002..f142) untouched.  The result is
    144 frames = 48 complete 3-frame groups; the wrap from raw f142 -> reference
    lands on the next natural cadence boundary with no extra hold, no ghosting
    and no fade reset.  Frame 0 is the exact intro last frame.
    """
    p = int(period)
    if p < 2:
        raise RuntimeError("cadence period must be >= 2")
    if not reference_png or not Path(reference_png).is_file():
        raise RuntimeError("--cadence-loop needs --reference intro last-frame PNG")
    n = len(frames)
    if n < 2 * p:
        raise RuntimeError("clip too short for cadence loop")
    # Detect which inter-frame transitions are the cadence jumps (cheap small
    # grayscale MAD).  For this clip the jumps are f001->f002, f004->f005, ...
    small = []
    for fr in frames:
        g = cv2.cvtColor(fr, cv2.COLOR_RGB2GRAY)
        small.append(cv2.resize(g, (424, 240), interpolation=cv2.INTER_AREA).astype(np.float32))
    step = np.zeros(n, dtype=np.float32)
    for i in range(1, n):
        step[i] = float(np.abs(small[i] - small[i - 1]).mean())
    means = [float(step[r::p].mean()) if len(step[r::p]) else 0.0 for r in range(p)]
    phase = int(np.argmax(means))  # transitions i -> i+1 with i % p == phase
    # Smallest jump index (frame index i where frame i starts a new pose).
    first_jump = None
    for i in range(1, n):
        if i % p == phase and step[i] > max(0.8, float(np.median(step[1:])) * 2.5):
            first_jump = i
            break
    if first_jump is None:
        first_jump = phase if phase else p
    # Complete groups from first_jump onward; the trailing partial group is dropped.
    full_groups = (n - first_jump) // p
    if full_groups <= 0:
        raise RuntimeError(f"clip has no complete {p}-frame cadence groups after first jump f{first_jump}")
    full_end = first_jump + full_groups * p
    tail_drop = list(range(full_end, n))
    ref = load_reference_rgb(reference_png, "--cadence-loop")
    out = [ref.copy() for _ in range(p)] + [frames[i] for i in range(first_jump, full_end)]
    if len(out) % p:
        raise RuntimeError("cadence loop output is not a multiple of period")
    info = {
        "enabled": True, "method": "cadence-aligned cyclic seam: reference*p + complete source hold groups; trailing incomplete group dropped",
        "cadence_period": p, "detected_phase_transition_mod_period": phase,
        "detected_first_jump_frame": first_jump, "source_frames": n, "output_frames": len(out),
        "replaced_leading_frames": list(range(0, first_jump)), "reference_frames_used": p,
        "dropped_trailing_frames": tail_drop, "kept_source_range": [first_jump, full_end - 1],
        "output_hold_groups": len(out) // p, "raw_first_frame_vs_reference_mad": round(mad(out[0], ref), 5),
        "raw_last_frame_vs_reference_mad": round(mad(out[-1], ref), 5), "raw_seam_mad": round(mad(out[-1], out[0]), 5),
    }
    log(f"cadence loop p={p}: jump phase(mod p)={phase}, first_jump={first_jump}, keep f{first_jump}..f{full_end-1} ({full_end-first_jump} frames) + ref x{p} -> {len(out)} frames = {len(out)//p} x {p}-frame groups; dropped raw {tail_drop}")
    return out, info


def anchor_intro_reference(frames: list[np.ndarray], reference_png: Path | None, frames_each_end: int, log) -> tuple[list[np.ndarray], dict]:
    """Ease the loop's first/last frames to the intro's last frame.

    The intro ends on reference_png, while Kling's own f0/f144 are only a near
    match.  A hard video swap therefore pops along the character outlines and
    top water band.  At both ends of the loop, smoothly cross-dissolve from/to
    that exact reference over `frames_each_end` frames so the handoff and the
    native loop wrap land on identical pixels while retaining Kling motion in
    the body of the clip.
    """
    k = int(frames_each_end)
    if k <= 0:
        return frames, {"enabled": False, "frames_each_end": 0}
    ref = load_reference_rgb(reference_png, "--anchor-frames")
    n = len(frames)
    if n < 2 * k + 2:
        raise RuntimeError("clip too short for chosen anchor window")
    ref32 = ref.astype(np.float32)
    out = list(frames)
    start_ramp: list[float] = []
    end_ramp: list[float] = []

    def ease(t: float) -> float:
        return t * t * (3.0 - 2.0 * t)

    # Start: exact intro-last reference at f0, easing into Kling's own f(k).
    for i in range(k + 1):
        w = ease(i / float(k))
        out[i] = np.clip(np.rint((1.0 - w) * ref32 + w * frames[i].astype(np.float32)), 0, 255).astype(np.uint8)
        start_ramp.append(round(w, 5))
    # End: Kling's f(n-1-k), easing to the same exact reference at f(n-1).
    for j in range(k + 1):
        w = ease(j / float(k))
        idx = n - 1 - j
        out[idx] = np.clip(np.rint((1.0 - w) * ref32 + w * frames[idx].astype(np.float32)), 0, 255).astype(np.uint8)
        end_ramp.append(round(w, 5))

    info = {
        "enabled": True, "method": "smoothstep cross-dissolve to intro last-frame at head and tail",
        "anchor_png": str(reference_png), "frames_each_end": k, "modified_frames": list(range(0, k + 1)) + list(range(n - 1 - k, n)),
        "start_clip_weight_smoothstep": start_ramp,
        "end_clip_weight_smoothstep_from_last_backwards": end_ramp,
        "first_frame_vs_reference_mad": round(mad(out[0], ref), 5),
        "last_frame_vs_reference_mad": round(mad(out[-1], ref), 5),
        "seam_mad_after_anchor": round(mad(out[-1], out[0]), 5),
    }
    log(f"anchor blend k={k}: start MAD ref {info['first_frame_vs_reference_mad']:.4f}; end MAD ref {info['last_frame_vs_reference_mad']:.4f}; seam MAD {info['seam_mad_after_anchor']:.4f}")
    return out, info


def clean_white_spots(frames: list[np.ndarray], reference_png: Path | None, log) -> tuple[list[np.ndarray], dict]:
    """Remove pale detached Kling ghost blots floating on the original white left background.

    Only low-saturation, detached, small connected components lying on pure-white pixels of the
    original intro reference are replaced with the reference white.  Saturated hair, dark ink
    and the main character silhouette are never touched.  This is optional and harmless on a
    clean clip (it removes zero pixels).
    """
    ref = load_reference_rgb(reference_png, "--clean-white-spots")
    ref_mn = ref.min(2).astype(np.int16)
    ref_white = ref_mn > 235
    roi = np.zeros((H, W), dtype=bool)
    roi[0:int(H * 0.58), 0:int(W * 0.28)] = True
    out: list[np.ndarray] = []
    removed = []
    for i, frame in enumerate(frames):
        mn = frame.min(2).astype(np.int16)
        nonwhite = ((mn < 246) & roi).astype(np.uint8)
        n, labels, stats, _ = cv2.connectedComponentsWithStats(nonwhite, connectivity=8)
        cleaned = frame
        frame_area = 0
        if n > 1:
            big = int(np.argmax(stats[1:, cv2.CC_STAT_AREA])) + 1
            touched = False
            removed_mask = np.zeros((H, W), dtype=np.uint8)
            for k in range(1, n):
                if k == big:
                    continue
                x, y, w, h, area = [int(v) for v in stats[k]]
                if area < 20 or area > 20000:
                    continue
                component = labels == k
                vals = frame[component].astype(np.float32)
                mean_r, mean_g, mean_b = vals[:, 0].mean(), vals[:, 1].mean(), vals[:, 2].mean()
                sat = float((vals.max(1) - vals.min(1)).mean())
                # pale cyan ghost: bright green/blue, only moderately lowered red, low saturation
                if not (mean_r > 140 and mean_g > 235 and mean_b > 235 and sat < 100):
                    continue
                on_ref_white = component & ref_white
                if int(on_ref_white.sum()) < int(area * 0.95):
                    continue
                if not touched:
                    cleaned = frame.copy(); touched = True
                cleaned[on_ref_white] = ref[on_ref_white]
                removed_mask[component] = 1
                frame_area += int(on_ref_white.sum())
            if touched:
                # also feather away the very pale halo around the detached blots, but only over
                # reference-white background and only where the Kling frame is still pale/low-sat
                halo = cv2.dilate(removed_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))) > 0
                vals = frame.astype(np.int16)
                r, gg, bb = vals[..., 0], vals[..., 1], vals[..., 2]
                sat = vals.max(2) - vals.min(2)
                pale = (r > 140) & (gg > 232) & (bb > 232) & (sat < 110) & halo & ref_white
                if pale.any():
                    cleaned[pale] = ref[pale]
                    frame_area = int(np.count_nonzero((cleaned != frame).any(2)))
        out.append(cleaned)
        if frame_area:
            removed.append({"frame": i, "removed_px": frame_area})
    total = sum(r["removed_px"] for r in removed)
    info = {"enabled": True, "total_removed_px": total, "frames_touched": len(removed),
            "max_removed_px": max([r["removed_px"] for r in removed], default=0), "per_frame": removed}
    log(f"white-spot clean: removed {total} px across {len(removed)} frames (max {info['max_removed_px']} px/frame)")
    return out, info


def encode(ffmpeg: str, frames: list[np.ndarray], out_mp4: Path, crf: int, preset: str, keyint: int, log, stderr_path: Path | None = None) -> dict:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_encode_cmd(ffmpeg, out_mp4, crf, preset, keyint)
    err_log = stderr_path or out_mp4.with_suffix(".stderr.log")
    err_log.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    with open(err_log, "wb") as errf:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errf)
        assert proc.stdin is not None
        try:
            for i, frame in enumerate(frames):
                proc.stdin.write(frame.tobytes())
                if i % 24 == 0 or i == len(frames) - 1:
                    log(f"encode {i + 1}/{len(frames)}")
            proc.stdin.close()
        except BrokenPipeError:
            proc.wait()
            tail = err_log.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError("ffmpeg closed stdin early: " + tail)
        rc = proc.wait()
    if rc != 0:
        tail = err_log.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"ffmpeg exit {rc}: {tail}")
    if not out_mp4.is_file() or out_mp4.stat().st_size == 0:
        raise RuntimeError("ffmpeg produced no output")
    try:
        err_log.unlink()
    except OSError:
        pass
    return {"seconds": round(time.perf_counter() - t0, 2), "command": shlex.join(cmd), "size_bytes": out_mp4.stat().st_size}


def mp4_top_level_boxes(path: Path) -> list[str]:
    boxes = []
    with open(path, "rb") as fh:
        total = os.fstat(fh.fileno()).st_size
        pos = 0
        while pos + 8 <= total:
            fh.seek(pos)
            head = fh.read(8)
            if len(head) < 8:
                break
            size = int.from_bytes(head[:4], "big")
            typ = head[4:8].decode("latin1", "replace")
            if size == 1:
                ext = fh.read(8)
                if len(ext) < 8:
                    break
                size = int.from_bytes(ext, "big")
            elif size == 0:
                size = total - pos
            if size < 8:
                break
            boxes.append(typ)
            pos += size
    return boxes


def verify(out_mp4: Path, original: list[np.ndarray], looped: list[np.ndarray], reference_png: Path | None, log, cadence_period: int = 0) -> dict:
    decoded = []
    with av.open(str(out_mp4)) as cont:
        if not cont.streams.video:
            raise RuntimeError("encoded output has no video stream")
        vs = cont.streams.video[0]
        cc = vs.codec_context
        for fr in cont.decode(vs):
            decoded.append(fr.to_ndarray(format="rgb24"))
        meta = {
            "codec": cc.name, "profile": str(cc.profile), "pix_fmt": cc.pix_fmt,
            "width": int(cc.width), "height": int(cc.height), "fps": float(vs.average_rate) if vs.average_rate else None,
            "stream_duration_s": round(float(vs.duration * vs.time_base), 6) if vs.duration else None,
            "container_duration_s": round(float(cont.duration / 1e6), 6) if cont.duration else None,
            "audio_streams": sum(1 for s in cont.streams if s.type == "audio"),
            "streams": len(cont.streams), "declared_frames": int(vs.frames) if vs.frames else None,
            "decoded_frames": len(decoded), "bit_rate": int(cont.bit_rate) if cont.bit_rate else None,
        }
    boxes = mp4_top_level_boxes(out_mp4)
    faststart = "ftyp" in boxes and "moov" in boxes and "mdat" in boxes and boxes.index("moov") < boxes.index("mdat")
    n = len(decoded)
    errors = []
    if meta["codec"] != "h264": errors.append("codec != h264")
    if meta["width"] != W or meta["height"] != H: errors.append("dimensions mismatch")
    if meta["fps"] is None or abs(meta["fps"] - FPS) > 1e-3: errors.append("fps mismatch")
    if meta["decoded_frames"] != len(looped): errors.append("frame count mismatch")
    if meta["audio_streams"] != 0: errors.append("audio stream present")
    if not faststart: errors.append("not faststart")
    if meta["pix_fmt"] != "yuv420p": errors.append("pix_fmt != yuv420p")
    decoded_arr = decoded
    metrics = {}
    if n >= 2 and n == len(looped):
        # Seam on decoded output (codec adds a little noise, so compare with adjacent median/max).
        adj = np.array([mad(decoded_arr[i], decoded_arr[(i + 1) % n]) for i in range(n)], dtype=np.float32)
        metrics["decoded_seam_mad"] = round(float(adj[-1]), 5)
        metrics["decoded_seam_psnr_db"] = round(psnr(decoded_arr[-1], decoded_arr[0]), 3)
        metrics["decoded_adjacent_mad_median"] = round(float(np.median(adj[:-1])), 5)
        metrics["decoded_adjacent_mad_max"] = round(float(np.max(adj[:-1])), 5)
        metrics["decoded_seam_percentile"] = round(float((adj[:-1] < adj[-1]).mean() * 100), 2)
        metrics["encoded_vs_looped_mad_median"] = round(float(np.median([mad(decoded_arr[i], looped[i]) for i in range(0, n, max(1, n // 12))])), 4)
        metrics["encoded_f0_vs_kling_first_mad"] = round(float(mad(decoded_arr[0], original[0])), 4)
        metrics["encoded_flast_vs_kling_last_mad"] = round(float(mad(decoded_arr[-1], original[-1])), 4)
        metrics["seam_is_max_adjacent"] = bool(adj[-1] >= float(np.max(adj[:-1])) - 1e-9)
        if cadence_period and cadence_period > 1:
            p = int(cadence_period)
            cad_ids = [i for i in range(n) if i % p == p - 1]  # transition i->i+1 at hold-group end (incl. wrap)
            other_cad = [float(adj[i]) for i in cad_ids if i != n - 1]
            non_cad = [float(adj[i]) for i in range(n) if i not in set(cad_ids)]
            metrics["cadence_period"] = p
            metrics["cadence_stride_mad_median"] = round(float(np.median(other_cad)), 5) if other_cad else None
            metrics["cadence_stride_mad_max"] = round(float(np.max(other_cad)), 5) if other_cad else None
            metrics["cadence_non_jump_mad_median"] = round(float(np.median(non_cad)), 5) if non_cad else None
            metrics["seam_vs_cadence_median_ratio"] = round(float(adj[-1]) / max(1e-9, float(np.median(other_cad))), 3) if other_cad else None
            metrics["cadence_stride_percentile"] = round(float((np.array(other_cad) < float(adj[-1])).mean() * 100), 2) if other_cad else None
            if other_cad and adj[-1] > max(0.9, float(np.max(other_cad)) * 1.15):
                errors.append("cadence seam exceeds ordinary cadence stride jumps")
        elif adj[-1] > max(0.9, float(np.max(adj[:-1])) * 1.1):
            errors.append("decoded seam remains an outlier vs adjacent transitions")
    handoff = {}
    if reference_png and Path(reference_png).is_file() and n:
        ref = load_reference_rgb(reference_png, "verify")
        handoff = {
            "reference": str(reference_png),
            "reference_mad": round(mad(decoded_arr[0], ref), 4),
            "reference_psnr_db": round(psnr(decoded_arr[0], ref), 3),
            "note": "decoded output f0 vs intro last-frame reference on the 1920x1090 raster",
        }
        metrics["handoff_reference_mad"] = handoff["reference_mad"]
        metrics["handoff_reference_psnr_db"] = handoff["reference_psnr_db"]
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"), "output": str(out_mp4),
        "input": meta, "boxes": boxes, "faststart": faststart,
        "metrics": metrics, "handoff": handoff, "errors": errors,
    }
    log("verify: frames=%s codec=%s %sx%s fps=%s audio=%s boxes=%s" % (
        meta["decoded_frames"], meta["codec"], meta["width"], meta["height"], meta["fps"], meta["audio_streams"], ",".join(boxes)))
    if metrics:
        fmt = lambda val, spec=".4f": format(val, spec) if val is not None else "n/a"
        if cadence_period and cadence_period > 1:
            log("verify: frames=%d seam MAD=%s PSNR=%s dB | cadence stride median=%s max=%s non-jump median=%s seam/cadence-median=%s; f0 vs reference MAD=%s" % (
                n, fmt(metrics["decoded_seam_mad"]), fmt(metrics["decoded_seam_psnr_db"], ".2f"),
                fmt(metrics["cadence_stride_mad_median"]), fmt(metrics["cadence_stride_mad_max"]),
                fmt(metrics["cadence_non_jump_mad_median"]), fmt(metrics["seam_vs_cadence_median_ratio"], ".2f"),
                fmt(metrics.get("handoff_reference_mad"), ".3f")))
        else:
            log("verify: seam MAD=%s PSNR=%s dB percentile=%s adjacent median=%s max=%s; f0 vs reference MAD=%s" % (
                fmt(metrics["decoded_seam_mad"]), fmt(metrics["decoded_seam_psnr_db"], ".2f"),
                fmt(metrics["decoded_seam_percentile"], ".1f"), fmt(metrics["decoded_adjacent_mad_median"]),
                fmt(metrics["decoded_adjacent_mad_max"]), fmt(metrics.get("handoff_reference_mad"), ".3f")))
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(ROOT / ".upscale-work/kling/received/sample01.mp4"))
    ap.add_argument("--output", default=str(ROOT / "assets/standby.mp4"))
    ap.add_argument("--preview-out", default="", help="encode here only, do not touch assets")
    ap.add_argument("--work-dir", default=str(ROOT / ".upscale-work/kling/standby-build"))
    ap.add_argument("--reference", default=str(ROOT / "kling-input/first.png"), help="intro last-frame reference for handoff metrics")
    ap.add_argument("--fit", choices=["auto", "stretch", "cover"], default="auto")
    ap.add_argument("--seam-radius", type=int, default=4)
    ap.add_argument("--seam-sigma", type=float, default=1.8)
    ap.add_argument("--no-seam-blend", action="store_true")
    ap.add_argument("--anchor-frames", type=int, default=0, help="smoothstep dissolve this many frames at each end onto the intro-last --reference frame for a seamless video handoff (0=off)")
    ap.add_argument("--cadence-loop", action="store_true", help="build a cadence-aligned cyclic loop for Kling 3-frame hold cadence (replaces incomplete leading hold with reference, drops trailing incomplete group; overrides seam/anchor)")
    ap.add_argument("--cadence-period", type=int, default=3, help="source hold-group length for --cadence-loop (default 3 => 24fps/8Hz)")
    ap.add_argument("--clean-white-spots", action="store_true", help="erase pale detached Kling ghost blots on the original white background")
    ap.add_argument("--crf", type=int, default=18)
    ap.add_argument("--preset", default="slow")
    ap.add_argument("--keyint", type=int, default=48)
    ap.add_argument("--ffmpeg", default="")
    args = ap.parse_args(argv)
    if not (0 <= args.crf <= 51):
        raise SystemExit("--crf must be between 0 and 51")
    if args.keyint < 1:
        raise SystemExit("--keyint must be >= 1")
    if args.seam_radius < 0:
        raise SystemExit("--seam-radius must be >= 0")
    if not args.cadence_loop and not args.no_seam_blend and args.seam_radius > 0 and args.seam_sigma <= 0:
        raise SystemExit("--seam-sigma must be > 0")
    if args.anchor_frames < 0:
        raise SystemExit("--anchor-frames must be >= 0")
    work = Path(args.work_dir).expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    log_path = work / "render.log"

    with open(log_path, "a", encoding="utf-8") as fh:
        def log(msg: str) -> None:
            line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
            print(line, flush=True)
            fh.write(line + "\n")
            fh.flush()

        input_path = Path(args.input).expanduser().resolve()
        output_path = Path(args.output).expanduser().resolve()
        preview = Path(args.preview_out).expanduser().resolve() if args.preview_out else None
        final_path = preview or output_path
        ffmpeg = resolve_ffmpeg(args.ffmpeg)
        log("=" * 78)
        log(f"kling standby start | input={input_path} -> {final_path} | crf={args.crf} preset={args.preset}")
        frames, src_info = decode_normalised(input_path, args.fit, log)
        clean_info = {"enabled": False}
        if args.clean_white_spots:
            frames, clean_info = clean_white_spots(frames, Path(args.reference) if args.reference else None, log)
        cadence_info = {"enabled": False}
        if args.cadence_loop:
            looped, cadence_info = cadence_loop(frames, Path(args.reference) if args.reference else None, args.cadence_period, log)
            loop_info = {"enabled": False, "mode": "cadence-loop", "raw_seam_mad": cadence_info["raw_seam_mad"]}
            anchor_info = {"enabled": False, "frames_each_end": 0}
        else:
            if args.no_seam_blend:
                looped, loop_info = frames, {"enabled": False, "radius": 0, "seam_mad_before": round(mad(frames[-1], frames[0]), 5)}
            else:
                looped, loop_info = loop_blend(frames, args.seam_radius, args.seam_sigma, log)
            looped, anchor_info = anchor_intro_reference(looped, Path(args.reference) if args.reference else None, args.anchor_frames, log)
        anchored = looped
        tmp = final_path.with_suffix(final_path.suffix + ".tmp.mp4")
        if tmp.exists():
            tmp.unlink()
        committed = False
        try:
            enc = encode(ffmpeg, anchored, tmp, args.crf, args.preset, args.keyint, log, stderr_path=work / "ffmpeg.stderr.log")
            report = verify(tmp, frames, anchored, Path(args.reference) if args.reference else None, log, cadence_period=args.cadence_period if args.cadence_loop else 0)
            report["source"] = src_info
            report["cleanup"] = clean_info
            report["loop"] = loop_info
            report["anchor"] = anchor_info
            report["cadence"] = cadence_info
            report["encode"] = enc
            report["params"] = {"crf": args.crf, "preset": args.preset, "keyint": args.keyint, "fit": args.fit, "anchor_frames": args.anchor_frames, "cadence_loop": args.cadence_loop, "cadence_period": args.cadence_period}
            (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            if report["errors"]:
                log("FAILED: " + "; ".join(report["errors"]))
                return 2
            if preview:
                os.replace(tmp, preview)
                committed = True
                log(f"preview written {preview} ({preview.stat().st_size} bytes)")
            else:
                backup_dir = work / "backup"
                backup_dir.mkdir(exist_ok=True)
                if output_path.is_file():
                    prev = backup_dir / f"standby-before-kling-{datetime.now().strftime('%Y%m%d-%H%M%S')}.mp4"
                    shutil.copy2(output_path, prev)
                    log(f"backed up previous output -> {prev}")
                os.replace(tmp, output_path)
                committed = True
                log(f"published {output_path} ({output_path.stat().st_size} bytes), sha256={sha256_file(output_path)}")
            log("done")
            return 0
        finally:
            if not committed and tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass


if __name__ == "__main__":
    sys.exit(main())
