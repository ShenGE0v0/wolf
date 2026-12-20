#!/usr/bin/env python3
"""make_standby.py - render assets/standby.mp4 (10.4167 s seamless stand-by loop).

Output: 1920x1090, 24 fps CFR, 250 frames = 10.416667 s, H.264 High / yuv420p /
tv-range BT.709, no audio track, faststart, libx264 preset slow, CRF 19.

Everything that moves is taken from the native source frames f122..f144 of
assets/dive.mp4 (PyAV rgb24 decode -> Lanczos-4 downscale).  Only the subtle
upper-right caustic shimmer and the sparse bubble sprites are procedural
overlays; they are periodic over exactly 250 frames (t = 0 s == t = 10.4167 s).

Timeline (0-based output frames, one continuous periodic cycle with no holds or resets):
  f0           : src f144; direct cut target for the intro's last frame. Native loop wraps f249 -> f0.
  f1..f5       : smoothstep fade f144 -> f135, k = 1..5 / 6
  f6..f239     : 9 uninterrupted 26-frame sway periods, each source frame shown exactly once
                 (SWAY_SEQ 135..122..134, native 24 fps cadence, no nearest-neighbour duplicates)
  f240..f249   : single native blink f135..f144 (closed eyes around f137..f142); f249=f144
  overlays     : caustic and bubbles run through the whole loop with periodic phases;
                 their phases are offset so f0 is the quietest point (no fade-to-zero/restart)

Examples
  python tools/make_standby.py                         # full render + verification
  python tools/make_standby.py --max-frames 24         # quick 1 s preview (no publish)
  python tools/make_standby.py --verify-only           # re-run verification on output
  python tools/make_standby.py --crf 20 --output assets/standby.mp4
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shlex
import shutil
import struct
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import cv2
import av

try:  # UTF-8 console on Windows
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
W, H = 1920, 1090
FPS = 24
N_OUT = 250
SWAY_PERIOD = 26                # one source frame per output frame: native cadence, no duplicates
SWAY_SEQ = list(range(135, 121, -1)) + list(range(123, 135))  # 26 entries: 135..122, 123..134
BLINK_SEQ = list(range(135, 145))
FADE_FROM, FADE_TO = 144, 135
SRC_IDS = list(range(122, 145))
CAUSTIC_RGB_GAIN = (0.78, 1.0, 0.58)  # relative channel gains, peak is the green channel

# Pure periodic loop (0-based output): one continuous cycle of 250 frames.  The browser
# cuts directly from the intro's last frame to this same-pose frame 0 and plays at once;
# on every later wrap the motion/overlays continue across the seam without any reset.
LOOP_FADE_FRAMES = 6            # f0=f144; f1..f5 smoothstep blends; f6=sway start (f135)
SWAY_START = 6
SWAY_PERIODS = 9                # f6..f239: 9 x 26-frame native sway periods
BLINK_START = 240               # f240..f249: native blink f135..f144, f249=f144
CAUSTIC_SHIFT_FRAMES = 129      # quietest periodic caustic phase; keeps the seam continuous
# All bubbles are born/die together at the loop hub (phase 0/1), so frame 0 has no visible
# bubbles; n_cycles=1/2 staggers their visible windows across the rest of the loop.
BUBBLE_SHIFT_FRAMES = 0

VF_CAUSTIC_ENCODE = (
    "scale=in_range=pc:out_color_matrix=bt709:out_range=tv:"
    "flags=bicubic+accurate_rnd+full_chroma_int,"
    "format=yuv420p,"
    "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
)

COLOR_RANGE_NAMES = {0: "unspecified", 1: "tv", 2: "pc"}
COLOR_SPACE_NAMES = {0: "unspecified", 1: "bt709", 2: "fcc", 4: "fcc", 5: "bt470bg", 6: "smpte170m",
                     7: "smpte240m", 8: "ycgco", 9: "bt2020nc", 10: "bt2020c"}
COLOR_PRIMARIES_NAMES = {0: "unspecified", 1: "bt709", 4: "bt470m", 5: "bt470bg", 6: "smpte170m",
                         7: "smpte240m", 8: "film", 9: "bt2020"}
COLOR_TRC_NAMES = {0: "unspecified", 1: "bt709", 4: "gamma22", 5: "gamma28", 6: "smpte170m",
                   7: "smpte240m", 8: "linear", 13: "iec61966-2-1", 14: "bt2020-10", 15: "bt2020-12",
                   16: "smpte2084", 17: "smpte428", 18: "arib-std-b67"}


# --------------------------------------------------------------------------- utils
def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def ss(u: float) -> float:
    u = min(1.0, max(0.0, float(u)))
    return u * u * (3.0 - 2.0 * u)


def mad_u8(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a.astype(np.float32) - b.astype(np.float32))))


def psnr_u8(a: np.ndarray, b: np.ndarray) -> float:
    d = a.astype(np.float32) - b.astype(np.float32)
    mse = float(np.mean(d * d))
    return float("inf") if mse <= 1e-12 else float(10.0 * math.log10(255.0 * 255.0 / mse))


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
    raise RuntimeError("ffmpeg not found: put it on PATH, install imageio-ffmpeg or pass --ffmpeg")


# --------------------------------------------------------------------------- timeline
def sway_src(j: int) -> int:
    """one-to-one native ping-pong: every output frame advances to the next source frame."""
    return SWAY_SEQ[j % SWAY_PERIOD]


def sway_sample_positions() -> list[int]:
    return [sway_src(j) for j in range(SWAY_PERIOD)]


def build_timeline() -> list[dict]:
    tl: list[dict] = []

    def add_base(fid: int, segment: str, period_pos=None):
        tl.append({"out": len(tl), "kind": "base", "src": [int(fid)], "alpha": None,
                   "segment": segment, "period_pos": period_pos})

    def add_blend(a_id: int, b_id: int, alpha: float, segment: str):
        tl.append({"out": len(tl), "kind": "blend", "src": [int(a_id), int(b_id)],
                   "alpha": float(alpha), "segment": segment, "period_pos": None})

    # f0: post-blink f144 (site pauses this exact frame under the 0.38 s handoff fade).
    add_base(144, "loop_head_f144")
    # f1..f5: smoothstep f144 -> f135, k=1..5 / 6; f6 is the pure f135 sway start.
    for k in range(1, LOOP_FADE_FRAMES):
        add_blend(144, 135, ss(k / float(LOOP_FADE_FRAMES)), "loop_fade_f1_f5")
    # f6..f229: 7 uninterrupted 32-frame sway periods (no holds, no overlay resets).
    sway_end = SWAY_START + SWAY_PERIODS * SWAY_PERIOD
    for f in range(SWAY_START, sway_end):
        j = (f - SWAY_START) % SWAY_PERIOD
        add_base(sway_src(j), f"sway_period{(f - SWAY_START) // SWAY_PERIOD + 1}", j)
    # f240..f249: single native blink f135..f144; f249=f144 connects straight to loop f0.
    for fid in BLINK_SEQ:
        add_base(fid, "blink_f240_f249")

    assert len(tl) == N_OUT == 250
    assert [t["out"] for t in tl] == list(range(N_OUT))
    assert tl[0]["src"] == [144] and tl[0]["kind"] == "base"
    assert all(tl[f]["kind"] == "blend" for f in range(1, LOOP_FADE_FRAMES))
    assert abs(tl[1]["alpha"] - ss(1 / LOOP_FADE_FRAMES)) < 1e-12 and abs(tl[LOOP_FADE_FRAMES - 1]["alpha"] - ss(5 / 6)) < 1e-12
    assert tl[SWAY_START]["src"] == [135] and tl[SWAY_START + SWAY_PERIOD - 1]["src"] == [134]
    for cyc in range(1, SWAY_PERIODS):
        assert tl[SWAY_START + cyc * SWAY_PERIOD]["src"] == [135] and tl[SWAY_START + cyc * SWAY_PERIOD + SWAY_PERIOD - 1]["src"] == [134]
    assert sway_end == BLINK_START
    assert [tl[BLINK_START + k]["src"][0] for k in range(10)] == BLINK_SEQ
    assert tl[N_OUT - 1]["src"] == [144] and tl[N_OUT - 1]["kind"] == "base"
    return tl


def timeline_segments(tl: list[dict]) -> list[dict]:
    segs: list[dict] = []
    for t in tl:
        if segs and segs[-1]["segment"] == t["segment"]:
            segs[-1]["out_end"] = t["out"]
        else:
            segs.append({"segment": t["segment"], "out_start": t["out"], "out_end": t["out"]})
    return segs


def make_base_frame(spec: dict, src: dict[int, np.ndarray]) -> np.ndarray:
    if spec["kind"] == "base":
        return src[spec["src"][0]]
    a = np.float32(spec["alpha"])
    A = src[spec["src"][0]].astype(np.float32)
    B = src[spec["src"][1]].astype(np.float32)
    return np.clip(np.rint(A * (1.0 - a) + B * a), 0, 255).astype(np.uint8)


# --------------------------------------------------------------------------- source
def decode_source(input_path: Path, log) -> tuple[dict[int, np.ndarray], dict]:
    t0 = time.perf_counter()
    cont = av.open(str(input_path))
    vs = cont.streams.video[0]
    cc = vs.codec_context
    info = {
        "path": str(input_path),
        "width": int(cc.width), "height": int(cc.height),
        "pix_fmt": cc.pix_fmt, "codec": cc.name, "profile": str(cc.profile),
        "average_rate": str(vs.average_rate), "time_base": str(vs.time_base),
        "declared_frames": int(vs.frames) if vs.frames else None,
        "color_range": COLOR_RANGE_NAMES.get(int(cc.color_range), str(cc.color_range)),
        "colorspace": COLOR_SPACE_NAMES.get(int(cc.colorspace), str(cc.colorspace)),
        "color_primaries": COLOR_PRIMARIES_NAMES.get(int(cc.color_primaries), str(cc.color_primaries)),
        "color_trc": COLOR_TRC_NAMES.get(int(cc.color_trc), str(cc.color_trc)),
        "decode": "PyAV frame.to_ndarray(format='rgb24') -> cv2.resize INTER_LANCZOS4 to 1920x1090",
    }
    log(f"source: {info['width']}x{info['height']} {info['codec']}/{info['profile']} {info['pix_fmt']} "
        f"rate={info['average_rate']} frames={info['declared_frames']} "
        f"tags={info['color_range']}/{info['colorspace']}/{info['color_primaries']}/{info['color_trc']}")
    src: dict[int, np.ndarray] = {}
    need = set(SRC_IDS)
    last = max(need)
    total_decoded = 0
    for i, frame in enumerate(cont.decode(vs)):
        total_decoded = i + 1
        if i in need:
            rgb = frame.to_ndarray(format="rgb24")
            if rgb.shape != (info["height"], info["width"], 3):
                raise RuntimeError(f"unexpected source frame shape {rgb.shape} at f{i}")
            src[i] = cv2.resize(rgb, (W, H), interpolation=cv2.INTER_LANCZOS4)
        if i >= last:
            break
    cont.close()
    missing = [k for k in SRC_IDS if k not in src]
    if missing:
        raise RuntimeError(f"source frames missing: {missing}")
    info["decoded_until"] = total_decoded - 1
    info["frames_used"] = len(src)
    info["decode_seconds"] = round(time.perf_counter() - t0, 3)
    log(f"source decoded f122..f144 ({len(src)} frames -> {W}x{H} RGB) in {info['decode_seconds']}s")
    return src, info


# --------------------------------------------------------------------------- character / water layers
SEG_BOUNDARY_PTS = [(0, 0), (800, 0), (790, 200), (740, 400), (700, 520), (660, 620),
                    (640, 700), (625, 800), (630, 900), (640, 1000), (650, 1090)]
SEG_BBOX = (1920, 1090)


def _segment_character_frame(im: np.ndarray, xb: np.ndarray, xs: np.ndarray) -> np.ndarray:
    """GrabCut matte: character (white body + cyan hair + dark lineart) vs white sky / blue water."""
    R, G, B = [im[..., i].astype(np.int16) for i in range(3)]
    mx = im.max(2).astype(np.int16)
    white = (R > 170) & (G > 170) & (B > 170)
    dark = mx < 110
    blue = (B > 170) & (G > 120) & (R < 130)
    _, lab, _, _ = cv2.connectedComponentsWithStats(white.astype(np.uint8), connectivity=4)
    bgwhite_label = int(lab[150, 50])
    fg = ((white & (xs < 850) & (lab != bgwhite_label)) | (dark & (xs < 850)) | (blue & (xs < 500))) & ~((xs > xb + 55) | (lab == bgwhite_label))
    bg = (xs > xb + 55) | (lab == bgwhite_label)
    trim = np.full(im.shape[:2], cv2.GC_PR_BGD, np.uint8)
    trim[fg] = cv2.GC_FGD
    trim[bg] = cv2.GC_BGD
    bgm = np.zeros((1, 65), np.float64)
    fgm = np.zeros((1, 65), np.float64)
    cv2.grabCut(cv2.cvtColor(im, cv2.COLOR_RGB2BGR), trim, None, bgm, fgm, 5, cv2.GC_INIT_WITH_MASK)
    m = ((trim == cv2.GC_FGD) | (trim == cv2.GC_PR_FGD)).astype(np.uint8)
    n, l, s, _ = cv2.connectedComponentsWithStats(m, connectivity=4)
    keep = np.zeros_like(m)
    for k in range(1, n):
        if s[k, 4] >= 120 and not (s[k, 0] > 780 and s[k, 1] < 90):  # drop detached wave sliver at top-right
            keep[l == k] = 1
    return keep


def _build_character_layers(src: dict[int, np.ndarray], work_dir: Path, log) -> tuple[dict[int, np.ndarray], dict]:
    """Separate the animated character from the water background.

    The character (face/body/hair/ribbons) is matted per source frame; the background is
    rebuilt once from f144 with the character region inpainted, then frozen.  Every
    output base frame is character-over-static-water, so the water surface no longer
    ping-pongs with the character loop; only the procedural bubbles/caustic shimmer move.
    Mattes/plate are cached in work_dir; a cold cache runs GrabCut for all 23 frames.
    """
    t0 = time.perf_counter()
    mask_path = work_dir / "character_masks_122_144.npz"
    plate_path = work_dir / "background_plate.png"
    frames = list(SRC_IDS)
    masks: dict[int, np.ndarray] = {}
    plate = None
    cached = mask_path.is_file() and plate_path.is_file()
    if cached:
        try:
            z = np.load(mask_path)
            masks = {int(k): (z[k] > 0).astype(np.uint8) for k in z.files}
            plate_bgr = cv2.imread(str(plate_path), cv2.IMREAD_COLOR)
            if plate_bgr is not None:
                plate = cv2.cvtColor(plate_bgr, cv2.COLOR_BGR2RGB)
            if plate is None or any(k not in masks for k in frames) or any(masks[k].shape != (H, W) for k in frames):
                cached = False
        except Exception:
            cached = False
    if not cached:
        log("character layers: cold cache -> GrabCut 23 frames (may take ~2.5 min)")
        xs = np.arange(W)[None, :]
        xb = np.interp(np.arange(H), [p[1] for p in SEG_BOUNDARY_PTS], [p[0] for p in SEG_BOUNDARY_PTS])[:, None]
        for k, fid in enumerate(frames):
            masks[fid] = _segment_character_frame(src[fid], xb, xs)
            if k % 5 == 0 or fid == frames[-1]:
                log(f"  matte {k + 1}/{len(frames)} f{fid} area={int(masks[fid].sum())}")
        m144 = masks[144]
        dil = cv2.dilate(m144, np.ones((7, 7), np.uint8), iterations=1)
        plate_bgr = cv2.inpaint(cv2.cvtColor(src[144], cv2.COLOR_RGB2BGR), dil * 255, 7, cv2.INPAINT_TELEA)
        plate = cv2.cvtColor(plate_bgr, cv2.COLOR_BGR2RGB)
        np.savez_compressed(mask_path, **{str(k): masks[k] for k in frames})
        cv2.imwrite(str(plate_path), cv2.cvtColor(plate, cv2.COLOR_RGB2BGR))
        log(f"character layers: built and cached in {work_dir} ({time.perf_counter() - t0:.1f}s)")
    else:
        log(f"character layers: loaded cached mattes/plate from {work_dir}")
    comp: dict[int, np.ndarray] = {}
    areas = []
    for fid in frames:
        a = cv2.GaussianBlur(masks[fid].astype(np.float32), (0, 0), 0.8)[..., None]
        comp[fid] = np.clip(src[fid].astype(np.float32) * a + plate.astype(np.float32) * (1.0 - a), 0, 255).round().astype(np.uint8)
        areas.append(int(masks[fid].sum()))
    f144_diff = np.abs(comp[144].astype(np.int16) - src[144].astype(np.int16)).astype(np.float32)
    info = {
        "method": "GrabCut character matte + static inpainted f144 water plate; overlays remain periodic procedural",
        "frames_matted": len(frames), "mask_cache": str(mask_path), "plate_cache": str(plate_path), "cache_hit": bool(cached),
        "plate_inpaint": "cv2.INPAINT_TELEA radius=7 on dilate(mask_f144,7x7)", "mask_feather_sigma": 0.8,
        "mask_area_px": {"min": min(areas), "max": max(areas), "mean": round(float(np.mean(areas)), 1)},
        "f144_reconstruction_mad": {"all": round(float(f144_diff.mean()), 3),
                                    "outside_matte": round(float(f144_diff[masks[144] == 0].mean()), 3),
                                    "inside_matte": round(float(f144_diff[masks[144] == 1].mean()), 3)},
        "seconds": round(time.perf_counter() - t0, 2),
    }
    log(f"character layers: {info['frames_matted']} mattes, static water plate; f144 reconstruction MAD all={info['f144_reconstruction_mad']['all']} outside={info['f144_reconstruction_mad']['outside_matte']} inside={info['f144_reconstruction_mad']['inside_matte']}")
    return comp, info


# --------------------------------------------------------------------------- caustic overlay
class CausticOverlay:
    """Very subtle periodic caustic shimmer, only in x >= 0.43W, y <= 0.35H.

    Spatial: three travelling sine waves (domain-warped so crests look like soft
 light filaments, not noise).  Temporal: integer cycles 1, 2, 3 per 250 frames
 -> exactly periodic at 10.4167 s.  Peak addition is peak_g levels in green
    (<= 7.5), lower in red/blue.  A C1-smooth static mask times per-frame
    waterness keeps it off the character / bright coat and away from edges.
    """

    def __init__(self, peak_g: float = 7.5, x_min_frac: float = 0.43, y_max_frac: float = 0.35):
        self.peak_g = float(peak_g)
        self.x_min_frac = float(x_min_frac)
        self.y_max_frac = float(y_max_frac)
        self.x0 = int(math.floor(x_min_frac * W))
        self.x1 = W
        self.y0 = 0
        self.y1 = int(math.floor(y_max_frac * H))
        self.roi_h = self.y1 - self.y0
        self.roi_w = self.x1 - self.x0
        ys, xs = np.mgrid[self.y0:self.y1, self.x0:self.x1].astype(np.float32)
        X = xs / np.float32(W)
        Y = ys / np.float32(H)
        self.X = X
        self.Y = Y
        mx = smoothstep((X - np.float32(x_min_frac)) / np.float32(0.09))
        my = 1.0 - smoothstep((Y - np.float32(0.20)) / np.float32(0.15))
        mf = 0.35 + 0.65 * np.exp(-(((X - 0.80) / 0.26) ** 2 + ((Y - 0.13) / 0.20) ** 2))
        mask = (mx * my * mf).astype(np.float32)
        mask[X < np.float32(x_min_frac)] = 0.0
        mask[Y > np.float32(y_max_frac)] = 0.0
        self.mask = mask
        tp = np.float32(2.0 * math.pi)
        xr = X - np.float32(x_min_frac)
        warp1 = 1.6 * np.sin(tp * (xr * 1.9 + Y * 2.3) + 0.4)
        warp2 = 1.3 * np.sin(tp * (xr * 2.6 + Y * 1.4) + 2.2)
        warp3 = 1.1 * np.sin(tp * (xr * 1.2 - Y * 2.8) + 4.3)
        self.s1 = (tp * (xr * 5.2 + Y * 3.4) + 0.7 + warp1).astype(np.float32)
        self.s2 = (tp * (xr * 8.3 - Y * 4.6) + 2.1 + warp2).astype(np.float32)
        self.s3 = (tp * (-xr * 3.1 + Y * 7.2) + 3.6 + warp3).astype(np.float32)
        self.w1, self.w2, self.w3 = 0.52, 0.31, 0.20
        self.temporal_cycles = (1, 2, 3)

    def intensity(self, f: int) -> np.ndarray:
        u = ((f + CAUSTIC_SHIFT_FRAMES) % N_OUT) / N_OUT
        tp = 2.0 * math.pi
        S = (self.w1 * np.sin(self.s1 + tp * self.temporal_cycles[0] * u)
             + self.w2 * np.sin(self.s2 + tp * self.temporal_cycles[1] * u)
             + self.w3 * np.sin(self.s3 + tp * self.temporal_cycles[2] * u))
        I = smoothstep((S - 0.02) / 0.80)
        return (I ** 1.25).astype(np.float32)

    def waterness(self, base_roi: np.ndarray) -> np.ndarray:
        R = base_roi[..., 0].astype(np.float32)
        G = base_roi[..., 1].astype(np.float32)
        ratio = R / np.maximum(G, 1.0)
        w = 1.0 - smoothstep((ratio - 0.80) / 0.14)
        return cv2.GaussianBlur(w.astype(np.float32), (0, 0), 5.0)

    def modulation(self, f: int, base: np.ndarray) -> np.ndarray:
        roi = base[self.y0:self.y1, self.x0:self.x1]
        return (self.mask * self.waterness(roi) * self.intensity(f)).astype(np.float32)

    def add_into(self, frame_f: np.ndarray, base: np.ndarray, f: int) -> np.ndarray:
        mod = self.modulation(f, base)
        for c, g in enumerate(CAUSTIC_RGB_GAIN):
            frame_f[self.y0:self.y1, self.x0:self.x1, c] += mod * (self.peak_g * g)
        return mod


# --------------------------------------------------------------------------- bubbles
def make_bubble_sprites(n: int = 5, base_r: int = 40, canvas: int = 112, ss: int = 4,
                        seed: int = 101) -> list[tuple[np.ndarray, np.ndarray]]:
    """Pre-render RGBA (premultiplied) bubble sprites at 4x supersampling.

    Palette mirrors native bubbles sampled from source f72/f96
    (median ~ (198,252,252), highlights up to (250,255,255))."""
    rng = np.random.default_rng(seed)
    N = canvas * ss
    R = base_r * ss
    ctr = (N - 1) / 2.0
    yy, xx = np.mgrid[0:N, 0:N].astype(np.float32)
    X = (xx - ctr) / R
    Y = (yy - ctr) / R
    th = np.arctan2(Y, X)
    white = np.array((252.0, 255.0, 255.0), np.float32)
    c_lo = np.array((183.0, 242.0, 244.0), np.float32)
    c_hi = np.array((207.0, 250.0, 249.0), np.float32)
    c_rim = np.array((229.0, 253.0, 251.0), np.float32)
    c_deep = np.array((171.0, 236.0, 246.0), np.float32)
    sprites = []
    for _ in range(n):
        a1, a2, a3, a4, a5 = rng.uniform(0.035, 0.065), rng.uniform(0.025, 0.05), rng.uniform(0.018, 0.04), rng.uniform(0.010, 0.026), rng.uniform(0.005, 0.014)
        p1, p2, p3, p4, p5 = rng.uniform(0.0, 2 * np.pi, 5)
        Rb = (1.0 + a1 * np.cos(2 * th + p1) + a2 * np.cos(3 * th + p2) + a3 * np.cos(4 * th + p3)
              + a4 * np.cos(5 * th + p4) + a5 * np.cos(7 * th + p5))
        la = rng.uniform(0.0, 2 * np.pi)
        lw = rng.uniform(0.28, 0.46)
        lamp = rng.uniform(0.0, 0.055)
        dd = np.arctan2(np.sin(th - la), np.cos(th - la))
        Rb = Rb + lamp * np.exp(-0.5 * (dd / lw) ** 2)
        sqx = rng.uniform(0.955, 1.0)
        sqy = rng.uniform(0.93, 0.985)
        rr = np.sqrt((X / sqx) ** 2 + (Y / sqy) ** 2)
        d = Rb - rr
        soft = rng.uniform(0.075, 0.11)
        body = smoothstep(d / soft).astype(np.float32)
        A_body = rng.uniform(0.86, 0.94)
        t = np.clip(0.55 - 0.45 * (0.65 * X + 0.65 * Y) / 0.9, 0.0, 1.0).astype(np.float32)
        col = c_lo[None, None, :] * (1.0 - t[..., None]) + c_hi[None, None, :] * t[..., None]
        rim = (np.exp(-((d - 0.12) / 0.075) ** 2) * rng.uniform(0.14, 0.32)).astype(np.float32)
        col = col * (1.0 - rim[..., None]) + c_rim[None, None, :] * rim[..., None]
        sh = (smoothstep(((X + Y) * 0.5 + 0.10) / 0.80) * rng.uniform(0.08, 0.18)).astype(np.float32)
        col = col * (1.0 - sh[..., None]) + c_deep[None, None, :] * sh[..., None]
        hx = rng.uniform(-0.42, -0.24)
        hy = rng.uniform(-0.44, -0.24)
        hr = rng.uniform(0.24, 0.34)
        hr2 = hr * rng.uniform(0.60, 0.82)
        hrot = rng.uniform(-0.70, -0.15)
        xr = (X - hx) * np.cos(hrot) + (Y - hy) * np.sin(hrot)
        yr = -(X - hx) * np.sin(hrot) + (Y - hy) * np.cos(hrot)
        hd = 1.0 - ((xr / hr) ** 2 + (yr / hr2) ** 2)
        hl = smoothstep(hd / 0.60) * rng.uniform(0.78, 0.95)
        if rng.random() < 0.65:
            gx = rng.uniform(0.16, 0.36)
            gy = rng.uniform(0.18, 0.38)
            gr = rng.uniform(0.065, 0.11)
            gd = 1.0 - (((X - gx) ** 2 + (Y - gy) ** 2) / (gr * gr))
            hl = np.maximum(hl, rng.uniform(0.32, 0.50) * smoothstep(gd / 0.70))
        hl = np.clip(hl, 0.0, 1.0).astype(np.float32)
        col = col * (1.0 - hl[..., None]) + white[None, None, :] * hl[..., None]
        alpha = np.clip(A_body * body * (1.0 + 0.06 * hl), 0.0, 0.97).astype(np.float32)
        P_big = (col * alpha[..., None]).astype(np.float32)
        P = cv2.resize(P_big, (canvas, canvas), interpolation=cv2.INTER_AREA)
        A = cv2.resize(alpha, (canvas, canvas), interpolation=cv2.INTER_AREA)
        sprites.append((P, A))
    return sprites


class BubbleField:
    """Sparse, fully periodic bubble field (10.4167 s loop == 250 frames).

    Each bubble rises from y_start to y_end over 1 or 2 whole lives per loop
    (s = frac(phase + n_cycles * t/10s)), sways horizontally with an integer
    number of cycles, and its opacity smoothly reaches exactly 0 at s -> 0/1,
    so the wrap is invisible and state(250) == state(0)."""

    def __init__(self, count: int = 28, seed: int = 20261219, x_frac=(0.434, 0.566),
                 base_r: int = 40, canvas: int = 112, sprite_count: int = 5):
        self.count = int(count)
        self.seed = int(seed)
        self.base_r = base_r
        self.canvas = canvas
        rng = np.random.default_rng(seed)
        self.sprites = make_bubble_sprites(sprite_count, base_r=base_r, canvas=canvas, seed=seed + 17)
        self.sprites_public = [
            {"index": i, "premul_rgb_peak": float(P.max()), "alpha_max": float(A.max()),
             "alpha_coverage_gt_0.5": float((A > 0.5).mean())} for i, (P, A) in enumerate(self.sprites)]
        self.x_frac = x_frac
        self.rng = rng
        self.bubbles = self._make_bubbles(rng, x_frac)
        for b in self.bubbles:
            self._prepare_sprite(b)

    def _make_bubbles(self, rng: np.random.Generator, x_frac) -> list[dict]:
        n = self.count
        n_small = int(round(n * 10 / 28.0))
        n_med = int(round(n * 11 / 28.0))
        n_large = max(0, n - n_small - n_med)
        sizes: list[tuple[str, float]] = []
        for _ in range(n_small):
            sizes.append(("small", float(rng.uniform(2.4, 5.0))))
        for _ in range(n_med):
            sizes.append(("medium", float(rng.uniform(6.5, 10.0))))
        for _ in range(n_large):
            sizes.append(("large", float(rng.uniform(11.5, 14.0))))
        order = rng.permutation(len(sizes))
        bubbles = []
        for i in range(len(sizes)):
            cls, r = sizes[int(order[i])]
            n_cyc = 1 if rng.random() < 0.5 else 2
            if n_cyc == 1:
                y_start = float(rng.uniform(0.78 * H, 1.00 * H))
                y_end = float(max(0.035 * H, y_start - rng.uniform(0.50 * H, 0.93 * H)))
            else:
                y_start = float(rng.uniform(0.72 * H, 0.97 * H))
                y_end = float(max(0.035 * H, y_start - rng.uniform(0.30 * H, 0.72 * H)))
            travel = y_start - y_end
            sway_amp = float(rng.uniform(3.0, 10.5) if cls != "large" else rng.uniform(3.0, 8.0))
            sway_cycles = int(rng.integers(2, 5))  # 2..4 integer cycles per loop
            sway_phase = float(rng.uniform(0.0, 2.0 * np.pi))
            x0 = float(rng.uniform(x_frac[0] * W, x_frac[1] * W))
            phase = float(rng.uniform(0.0, 0.012) if rng.random() < 0.5 else rng.uniform(0.988, 1.0))
            if cls == "small":
                amax = float(rng.uniform(0.64, 0.88))
            elif cls == "medium":
                amax = float(rng.uniform(0.68, 0.90))
            else:
                amax = float(rng.uniform(0.72, 0.92))
            fade = float(rng.uniform(0.085, 0.13))
            sprite = int(rng.integers(0, len(self.sprites)))
            rot = float(rng.uniform(0.0, 360.0))
            bubbles.append({
                "id": i, "class": cls, "r": float(r), "x0": x0, "y_start": y_start, "y_end": y_end,
                "travel": float(travel), "n_cycles": int(n_cyc), "phase": phase,
                "sway_amp": sway_amp, "sway_cycles": sway_cycles, "sway_phase": sway_phase,
                "alpha_max": amax, "fade": fade, "sprite": sprite, "rot": round(rot, 3),
            })
        return bubbles

    def _prepare_sprite(self, b: dict) -> None:
        scale = b["r"] / self.base_r
        S = max(3, int(round(self.canvas * scale)))
        P, A = self.sprites[b["sprite"]]
        interp = cv2.INTER_AREA if S < self.canvas else cv2.INTER_LINEAR
        P2 = cv2.resize(P, (S, S), interpolation=interp).astype(np.float32)
        A2 = cv2.resize(A, (S, S), interpolation=interp).astype(np.float32)
        if S >= 8:
            M = cv2.getRotationMatrix2D(((S - 1) / 2.0, (S - 1) / 2.0), b["rot"], 1.0)
            P2 = cv2.warpAffine(P2, M, (S, S), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            A2 = cv2.warpAffine(A2, M, (S, S), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            A2 = np.clip(A2, 0.0, 0.97)
            P2 = np.minimum(P2, 255.0 * A2[..., None])
        b["sprite_P"] = np.ascontiguousarray(P2, dtype=np.float32)
        b["sprite_A"] = np.ascontiguousarray(A2, dtype=np.float32)
        b["sprite_size"] = int(S)
        b["sprite_amax"] = float(A2.max())

    def state(self, b: dict, f: int) -> tuple[float, float, float, float]:
        u = ((f + BUBBLE_SHIFT_FRAMES) % N_OUT) / N_OUT
        s = (b["phase"] + b["n_cycles"] * u) % 1.0
        e = b["fade"]
        life = ss(s / e) * ss((1.0 - s) / e)
        k = b["alpha_max"] * life
        y = b["y_start"] - b["travel"] * s
        x = b["x0"] + b["sway_amp"] * math.sin(2.0 * math.pi * b["sway_cycles"] * u + b["sway_phase"])
        return float(x), float(y), float(k), float(s)

    def apply(self, frame_f: np.ndarray, f: int) -> dict:
        stats = {"visible": 0, "disk_area_px": 0.0, "eff_area_px": 0.0, "max_alpha": 0.0,
                 "min_x": float("inf"), "max_x": float("-inf")}
        Hh, Ww = frame_f.shape[:2]
        for b in self.bubbles:
            x, y, k, s = self.state(b, f)
            amax = b["sprite_amax"]
            if k * amax < 0.02 or k < 0.004:
                continue
            S = b["sprite_size"]
            stats["visible"] += 1
            area = math.pi * b["r"] * b["r"]
            stats["disk_area_px"] += area
            stats["eff_area_px"] += area * k * amax
            stats["max_alpha"] = max(stats["max_alpha"], k * amax)
            stats["min_x"] = min(stats["min_x"], x - b["r"])
            stats["max_x"] = max(stats["max_x"], x + b["r"])
            ix = int(math.floor(x - S / 2.0))
            iy = int(math.floor(y - S / 2.0))
            fx = (x - S / 2.0) - ix
            fy = (y - S / 2.0) - iy
            rw, rh = S + 2, S + 2
            M = np.float32([[1.0, 0.0, fx + 1.0], [0.0, 1.0, fy + 1.0]])
            Pw = cv2.warpAffine(b["sprite_P"], M, (rw, rh), flags=cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            Aw = cv2.warpAffine(b["sprite_A"], M, (rw, rh), flags=cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            rx0, ry0 = ix - 1, iy - 1
            sx0, sy0 = max(0, -rx0), max(0, -ry0)
            sx1, sy1 = min(rw, Ww - rx0), min(rh, Hh - ry0)
            if sx1 <= sx0 or sy1 <= sy0:
                continue
            fx0, fy0, fx1, fy1 = rx0 + sx0, ry0 + sy0, rx0 + sx1, ry0 + sy1
            Awc = (Aw[sy0:sy1, sx0:sx1] * k).astype(np.float32)
            Pwc = (Pw[sy0:sy1, sx0:sx1] * k).astype(np.float32)
            roi = frame_f[fy0:fy1, fx0:fx1]
            roi[...] = roi * (1.0 - Awc[..., None]) + Pwc
        if stats["visible"] == 0:
            stats["min_x"] = 0.0
            stats["max_x"] = 0.0
        return stats

    def stats(self, f: int) -> dict:
        vis = 0
        disk = 0.0
        eff = 0.0
        max_alpha = 0.0
        for b in self.bubbles:
            x, y, k, s = self.state(b, f)
            if k * b["sprite_amax"] < 0.02 or k < 0.004:
                continue
            vis += 1
            area = math.pi * b["r"] * b["r"]
            disk += area
            eff += area * k * b["sprite_amax"]
            max_alpha = max(max_alpha, k * b["sprite_amax"])
        return {"visible": vis, "disk_area_px": disk, "eff_area_px": eff, "max_alpha": max_alpha}

    def coverage(self, f: int, shape=(H, W)) -> np.ndarray:
        """Boolean footprint (slightly padded) of bubbles with visible opacity at frame f."""
        Hh, Ww = shape
        cov = np.zeros((Hh, Ww), dtype=bool)
        for b in self.bubbles:
            x, y, k, s = self.state(b, f)
            if k < 0.004:
                continue
            S = b["sprite_size"]
            ix = int(math.floor(x)) - S // 2 - 2
            iy = int(math.floor(y)) - S // 2 - 2
            x0, y0, x1, y1 = max(0, ix), max(0, iy), min(Ww, ix + S + 4), min(Hh, iy + S + 4)
            if x1 > x0 and y1 > y0:
                cov[y0:y1, x0:x1] = True
        return cov


# --------------------------------------------------------------------------- encode / render
def build_encode_cmd(ffmpeg: str, out_mp4: Path, crf: int, preset: str, keyint: int) -> list[str]:
    return [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "warning", "-nostats",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-framerate", str(FPS), "-i", "pipe:0",
        "-an",
        "-vf", VF_CAUSTIC_ENCODE,
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-g", str(keyint), "-keyint_min", str(max(1, keyint // 2)),
        "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-movflags", "+faststart",
        "-r", str(FPS),
        str(out_mp4),
    ]


def render_video(ffmpeg: str, temp_mp4: Path, src: dict[int, np.ndarray], timeline: list[dict],
                 caustic: CausticOverlay, bubbles: BubbleField, crf: int, preset: str, keyint: int,
                 n_frames: int, work_dir: Path, log) -> dict:
    temp_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_encode_cmd(ffmpeg, temp_mp4, crf, preset, keyint)
    (work_dir / "encode_command.txt").write_text(shlex.join(cmd) + "\n", encoding="utf-8")
    log("encode command: " + shlex.join(cmd))
    stderr_path = work_dir / "ffmpeg_stderr.log"
    per_frame = []
    t0 = time.perf_counter()
    with open(stderr_path, "wb") as errf:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errf)
        assert proc.stdin is not None
        try:
            for f in range(n_frames):
                spec = timeline[f]
                base = make_base_frame(spec, src)
                frame = base.astype(np.float32)
                mod = caustic.add_into(frame, base, f)
                bstats = bubbles.apply(frame, f)
                out = np.clip(np.rint(frame), 0.0, 255.0).astype(np.uint8)
                proc.stdin.write(out.tobytes())
                per_frame.append({
                    "frame": f, "kind": spec["kind"], "src": spec["src"], "alpha": spec["alpha"],
                    "bubble": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in bstats.items()},
                    "caustic": {
                        "peak_g_255": round(float(mod.max() * caustic.peak_g), 4),
                        "mean_g_255_roi": round(float(mod.mean() * caustic.peak_g), 4),
                        "active_fraction_roi": round(float((mod > 0.002).mean()), 5),
                        "max_modulation": round(float(mod.max()), 4),
                    },
                })
                if f % 24 == 0 or f == n_frames - 1:
                    el = time.perf_counter() - t0
                    log(f"render {f + 1}/{n_frames} (out f{f} <- {spec['kind']} {spec['src']}"
                        + (f" alpha={spec['alpha']:.4f}" if spec["alpha"] is not None else "") +
                        f") elapsed={el:.1f}s")
            proc.stdin.close()
        except BrokenPipeError:
            rc = proc.wait()
            tail = stderr_path.read_text(encoding="utf-8", errors="replace")[-3000:]
            log("ffmpeg closed its stdin early (BrokenPipe); stderr tail:\n" + tail)
            raise RuntimeError("ffmpeg encode failed (BrokenPipe)")
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            raise
        rc = proc.wait()
    elapsed = time.perf_counter() - t0
    if rc != 0:
        tail = stderr_path.read_text(encoding="utf-8", errors="replace")[-3000:]
        log("ffmpeg failed; stderr tail:\n" + tail)
        raise RuntimeError(f"ffmpeg exited with code {rc}")
    if not temp_mp4.is_file() or temp_mp4.stat().st_size == 0:
        raise RuntimeError(f"ffmpeg produced no output: {temp_mp4}")
    log(f"encoded {n_frames} frames -> {temp_mp4.name} in {elapsed:.2f}s, size={temp_mp4.stat().st_size} bytes")
    return {"seconds": round(elapsed, 3), "per_frame": per_frame}


# --------------------------------------------------------------------------- verification helpers
def mp4_boxes(path: Path) -> list[dict]:
    boxes = []
    total = os.path.getsize(path)
    with open(path, "rb") as fh:
        pos = 0
        while pos + 8 <= total:
            fh.seek(pos)
            hdr = fh.read(16)
            size = struct.unpack(">I", hdr[:4])[0]
            typ = hdr[4:8].decode("latin1", errors="replace")
            hlen = 8
            if size == 1:
                size = struct.unpack(">Q", hdr[8:16])[0]
                hlen = 16
            elif size == 0:
                size = total - pos
            boxes.append({"type": typ, "offset": int(pos), "size": int(size)})
            if size < hlen:
                break
            pos += size
    return boxes


def draw_label(img_bgr: np.ndarray, text: str, scale: float = 0.62, thickness: int = 1) -> np.ndarray:
    h = int(16 + 26 * scale)
    w = min(img_bgr.shape[1], int(10 + len(text) * 12.5 * scale))
    cv2.rectangle(img_bgr, (0, 0), (w, h), (18, 18, 18), -1)
    cv2.putText(img_bgr, text, (6, h - int(7 * scale) - 2), cv2.FONT_HERSHEY_SIMPLEX, scale * 0.9,
                (255, 255, 255), thickness, cv2.LINE_AA)
    return img_bgr


def make_sheet(tiles: list[tuple[np.ndarray, str]], cols: int, out_path: Path, tile_wh=None,
               pad: int = 6, bg: int = 26, jpg_q: int = 92, label_scale: float = 0.62) -> dict:
    proc_tiles = []
    for rgb, label in tiles:
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        if tile_wh is not None:
            bgr = cv2.resize(bgr, tile_wh, interpolation=cv2.INTER_AREA)
        bgr = np.ascontiguousarray(bgr)
        draw_label(bgr, label, scale=label_scale)
        proc_tiles.append(bgr)
    th, tw = proc_tiles[0].shape[:2]
    rows = int(math.ceil(len(proc_tiles) / cols))
    canvas = np.full((rows * th + (rows + 1) * pad, cols * tw + (cols + 1) * pad, 3), bg, dtype=np.uint8)
    for i, tile in enumerate(proc_tiles):
        r, c = divmod(i, cols)
        y = pad + r * (th + pad)
        x = pad + c * (tw + pad)
        canvas[y:y + th, x:x + tw] = tile
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() in (".jpg", ".jpeg"):
        cv2.imwrite(str(out_path), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpg_q)])
    else:
        cv2.imwrite(str(out_path), canvas)
    return {"path": str(out_path), "rows": rows, "cols": cols, "tile": [tw, th], "sheet": [canvas.shape[1], canvas.shape[0]]}


def save_rgb_png(rgb: np.ndarray, path: Path, compression: int = 4) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [int(cv2.IMWRITE_PNG_COMPRESSION), int(compression)])


def luminance(rgb: np.ndarray) -> np.ndarray:
    f = rgb.astype(np.float32)
    return 0.2126 * f[..., 0] + 0.7152 * f[..., 1] + 0.0722 * f[..., 2]


def summarize_array(vals: list[float]) -> dict:
    a = np.asarray(vals, dtype=np.float64)
    return {"min": float(a.min()), "p10": float(np.percentile(a, 10)), "median": float(np.median(a)),
            "mean": float(a.mean()), "p90": float(np.percentile(a, 90)), "max": float(a.max())}


MOTION_ROIS = {
    "hair_top": (330, 0, 480, 330),
    "collar_band": (520, 520, 700, 700),
    "right_bow": (520, 820, 720, 1090),
    "left_bun": (40, 760, 160, 1090),
    "face_eye": (290, 780, 530, 990),
}
EYE_ROI = (slice(780, 990), slice(290, 530))
CHAR_ROI_W = 800  # overlays never touch x < 800 (caustic mask is 0 before x=825, bubbles stay right of ~806)
KEEP_FRAMES = (
    set(range(0, 40))
    | {60, 100, 120, 140, 180, 220}
    | set(range(BLINK_START, BLINK_START + 10))
)


# --------------------------------------------------------------------------- verification
def verify_output(output: Path, src: dict[int, np.ndarray], timeline: list[dict], caustic: CausticOverlay,
                  bubbles: BubbleField, out_dir: Path, log, ctx: dict) -> dict:
    t_start = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)
    key_dir = out_dir / "keyframes"
    key_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"generated_at": datetime.now().isoformat(timespec="seconds"), "output": str(output)}

    # ---------------- container / stream facts
    cont = av.open(str(output))
    vs = cont.streams.video[0]
    cc = vs.codec_context
    tb_value = vs.time_base
    facts = {
        "format": cont.format.name if cont.format else None,
        "nb_streams": len(cont.streams), "nb_video_streams": len(cont.streams.video),
        "nb_audio_streams": len(cont.streams.audio),
        "codec": cc.name, "profile": str(cc.profile), "level": int(cc.level) if cc.level is not None else None,
        "width": int(cc.width), "height": int(cc.height), "pix_fmt": cc.pix_fmt,
        "color_range_raw": int(cc.color_range), "color_range": COLOR_RANGE_NAMES.get(int(cc.color_range), str(cc.color_range)),
        "colorspace_raw": int(cc.colorspace), "colorspace": COLOR_SPACE_NAMES.get(int(cc.colorspace), str(cc.colorspace)),
        "color_primaries_raw": int(cc.color_primaries), "color_primaries": COLOR_PRIMARIES_NAMES.get(int(cc.color_primaries), str(cc.color_primaries)),
        "color_trc_raw": int(cc.color_trc), "color_trc": COLOR_TRC_NAMES.get(int(cc.color_trc), str(cc.color_trc)),
        "average_rate": str(vs.average_rate), "base_rate": str(vs.base_rate) if vs.base_rate else None,
        "time_base": str(vs.time_base), "declared_frames": int(vs.frames) if vs.frames else None,
        "stream_duration_s": float(vs.duration * vs.time_base) if vs.duration is not None else None,
        "container_duration_s": float(cont.duration / 1e6) if cont.duration is not None else None,
        "bit_rate_bps": int(cc.bit_rate) if cc.bit_rate else None,
        "metadata": dict(vs.metadata) if vs.metadata else {},
    }
    boxes = mp4_boxes(output)
    box_types = [b["type"] for b in boxes]
    faststart = ("moov" in box_types and "mdat" in box_types and box_types.index("moov") < box_types.index("mdat"))
    report["container"] = facts
    report["mp4_boxes"] = boxes
    report["faststart"] = {"moov_before_mdat": bool(faststart), "box_order": box_types}
    log(f"container: {facts['format']} streams={facts['nb_streams']} audio={facts['nb_audio_streams']} "
        f"codec={facts['codec']}/{facts['profile']}/level {facts['level']} {facts['width']}x{facts['height']} {facts['pix_fmt']} "
        f"tags={facts['color_range']}/{facts['colorspace']}/{facts['color_primaries']}/{facts['color_trc']} "
        f"rate={facts['average_rate']} duration={facts['container_duration_s']} faststart={faststart}")

    # ---------------- decode every frame & collect metrics
    prev = None
    first = None
    last = None
    decoded: dict[int, np.ndarray] = {}
    pts = []
    adj_mad, adj_mad_char, adj_mad_right = [], [], []
    exp_mad, exp_psnr, exp_mad_char, exp_psnr_char = [], [], [], []
    cand_ids = list(SRC_IDS)
    cand_small = {k: src[k][:, :CHAR_ROI_W][::2, ::2].astype(np.int16) for k in cand_ids}
    map_total = 0
    map_exact = 0
    map_near = 0
    map_mismatch_details = []
    blink_rows = {BLINK_START + k: None for k in range(10)}
    frame_count = 0
    dec_iter = cont.decode(vs)
    for i, frame in enumerate(dec_iter):
        if frame.pts is not None:
            pts.append(int(frame.pts))
        rgb = frame.to_ndarray(format="rgb24")
        if rgb.shape != (H, W, 3):
            raise RuntimeError(f"decoded output frame {i} has unexpected shape {rgb.shape}")
        if i >= N_OUT:
            raise RuntimeError(f"output has more than {N_OUT} frames (found frame {i})")
        spec = timeline[i]
        if first is None:
            first = rgb.copy()
        if prev is not None:
            adj_mad.append(mad_u8(prev, rgb))
            adj_mad_char.append(mad_u8(prev[:, :CHAR_ROI_W], rgb[:, :CHAR_ROI_W]))
            adj_mad_right.append(mad_u8(prev[:, CHAR_ROI_W:], rgb[:, CHAR_ROI_W:]))
        exp = make_base_frame(spec, src)
        exp_mad.append(mad_u8(rgb, exp))
        exp_psnr.append(psnr_u8(rgb, exp))
        exp_mad_char.append(mad_u8(rgb[:, :CHAR_ROI_W], exp[:, :CHAR_ROI_W]))
        exp_psnr_char.append(psnr_u8(rgb[:, :CHAR_ROI_W], exp[:, :CHAR_ROI_W]))
        out_small = rgb[:, :CHAR_ROI_W][::2, ::2].astype(np.int16)
        best_k, best_d = None, None
        for k in cand_ids:
            d = float(np.mean(np.abs(out_small - cand_small[k])))
            if best_d is None or d < best_d:
                best_k, best_d = k, d
        if spec["kind"] == "base":
            expected_id = spec["src"][0]
            map_total += 1
            if best_k == expected_id:
                map_exact += 1
            else:
                prox = float(np.mean(np.abs(cand_small[best_k] - cand_small[expected_id])))
                map_mismatch_details.append({"out": i, "expected": expected_id, "nearest": best_k,
                                             "nearest_l1": round(best_d, 3), "ref_proximity_l1": round(prox, 3)})
                if prox < 0.35:
                    map_near += 1
        if i in blink_rows:
            expected_id = 135 + ((i - BLINK_START) % 10)
            eye_out = rgb[EYE_ROI].astype(np.float32)
            dists = {}
            for k in range(135, 145):
                dists[k] = float(np.mean(np.abs(eye_out - src[k][EYE_ROI].astype(np.float32))))
            nearest = min(dists, key=dists.get)
            gap = dists[expected_id] - dists[nearest]
            blink_rows[i] = {
                "out": i, "time_s": round(i / FPS, 4), "expected_src": expected_id, "nearest_src": nearest,
                "eye_mad_expected": round(dists[expected_id], 3), "eye_mad_nearest": round(dists[nearest], 3),
                "eye_mad_gap": round(gap, 3),
                "match": bool(nearest == expected_id or gap <= 1.5),
            }
        if i in KEEP_FRAMES:
            decoded[i] = rgb.copy()
        if i == N_OUT - 1:
            last = rgb.copy()
        prev = rgb
        frame_count += 1
    cont.close()
    if frame_count != N_OUT:
        raise RuntimeError(f"expected {N_OUT} decoded frames, got {frame_count}")
    report["decoded_frames"] = frame_count
    if first is None or last is None:
        raise RuntimeError("decoded stream empty")

    # ---------------- CFR / PTS
    pts_diff = list(np.diff(pts)) if len(pts) > 1 else []
    unique_diffs = sorted(set(int(v) for v in pts_diff))
    tb = tb_value
    frame_dur_s = (pts_diff[0] * float(tb)) if pts_diff else None
    dur_decoded_s = frame_count * frame_dur_s if frame_dur_s else None
    report["timing"] = {
        "pts_first": pts[0] if pts else None, "pts_last": pts[-1] if pts else None,
        "pts_delta_unique": unique_diffs, "time_base": str(tb),
        "frame_duration_s": frame_dur_s, "decoded_duration_s": dur_decoded_s,
        "constant_frame_rate": bool(len(unique_diffs) == 1 and abs(frame_dur_s * FPS - 1.0) < 1e-9),
    }

    # ---------------- file facts
    st = output.stat()
    file_facts = {
        "path": str(output), "size_bytes": int(st.st_size), "size_mb": round(st.st_size / (1024 * 1024), 4),
        "size_mib_2dp": round(st.st_size / 1024 / 1024, 2), "sha256": sha256_file(output),
        "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
    }
    report["file"] = file_facts

    # ---------------- color accuracy (frame 0 vs source f144 reference)
    ref144 = src[144]
    d0 = first.astype(np.float32) - ref144.astype(np.float32)
    cov0 = np.zeros((H, W), dtype=bool)
    mod0 = caustic.modulation(0, ref144)
    cov0[caustic.y0:caustic.y1, caustic.x0:caustic.x1] |= (mod0 > 1e-4)
    cov0 |= bubbles.coverage(0)
    kern = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19))
    cov0_dil = cv2.dilate(cov0.astype(np.uint8), kern).astype(bool)
    clean = ~cov0_dil
    dc = d0[clean]
    mse0 = float(np.mean(d0 * d0))
    mse_c = float(np.mean(dc * dc))
    luma_w = np.array([0.2126, 0.7152, 0.0722], np.float32)
    d0_luma = (d0 @ luma_w).mean()
    color = {
        "reference": "source f144 via PyAV rgb24 -> cv2 Lanczos4 1920x1090",
        "overall": {"mean_signed_rgb": [round(float(v), 4) for v in d0.mean((0, 1))],
                    "mad": round(float(np.abs(d0).mean()), 4),
                    "psnr_db": round(float(10 * math.log10(255 * 255 / mse0)), 3),
                    "mean_signed_luma": round(float(d0_luma), 4)},
        "overlay_excluded": {"mask": "caustic mask>1e-4 OR bubble footprint, dilated 19x19 ellipse",
                             "excluded_fraction": round(float(1.0 - clean.mean()), 5),
                             "mean_signed_rgb": [round(float(v), 4) for v in dc.mean(0)],
                             "mad": round(float(np.abs(dc).mean()), 4),
                             "psnr_db": round(float(10 * math.log10(255 * 255 / mse_c)), 3)},
        "water_patch_rgb": {"ref": [int(v) for v in ref144[700:800, 1250:1350].reshape(-1, 3).mean(0).round()],
                             "out": [int(v) for v in first[700:800, 1250:1350].reshape(-1, 3).mean(0).round()]},
    }
    report["color_frame0"] = color
    log(f"color f0 vs src f144: overall mean dRGB={color['overall']['mean_signed_rgb']} MAD={color['overall']['mad']} PSNR={color['overall']['psnr_db']}dB | "
        f"overlay-excluded mean dRGB={color['overlay_excluded']['mean_signed_rgb']} MAD={color['overlay_excluded']['mad']} PSNR={color['overlay_excluded']['psnr_db']}dB")

    # ---------------- per-frame fidelity summary
    base_idx = [i for i, t in enumerate(timeline) if t["kind"] == "base"]
    blend_idx = [i for i, t in enumerate(timeline) if t["kind"] == "blend"]
    report["fidelity"] = {
        "base_frames": {"count": len(base_idx),
                        "char_psnr_db": summarize_array([exp_psnr_char[i] for i in base_idx]),
                        "full_psnr_db": summarize_array([exp_psnr[i] for i in base_idx]),
                        "char_mad": summarize_array([exp_mad_char[i] for i in base_idx])},
        "blend_frames": {"count": len(blend_idx),
                         "char_psnr_db": summarize_array([exp_psnr_char[i] for i in blend_idx]),
                         "frames": [{"out": i, "alpha": round(float(timeline[i]["alpha"]), 6),
                                     "char_mad_vs_blend": round(exp_mad_char[i], 4),
                                     "char_psnr_vs_blend": round(exp_psnr_char[i], 3)} for i in blend_idx]},
    }

    # ---------------- source mapping on decoded frames
    mapping = {
        "method": "nearest source f122..f144 by L1 on character half (x<800, 2x stride), overlay-free",
        "base_frames_checked": map_total, "exact": map_exact, "near_identical": map_near,
        "unexplained": map_total - map_exact - map_near, "exact_or_near_fraction": round((map_exact + map_near) / max(1, map_total), 5),
        "mismatch_details": map_mismatch_details,
    }
    report["mapping"] = mapping
    log(f"mapping: {map_exact} exact + {map_near} near-identical of {map_total} base frames (unexplained {mapping['unexplained']})")

    # ---------------- blink windows
    blink_list = [blink_rows[k] for k in sorted(blink_rows)]
    blink_summary = {
        "window": {"out_frames": [BLINK_START, BLINK_START + 9], "src_frames": [135, 144],
                   "time_s": [round(BLINK_START / FPS, 4), round((BLINK_START + 9) / FPS, 4)],
                   "closed_src_frames_in_window": [137, 138, 139, 140, 141, 142]},
        "interval_between_blinks_s": round(N_OUT / FPS, 4),
        "tiles": blink_list,
        "all_eye_nearest_match": all(r["match"] for r in blink_list),
    }
    report["blink"] = blink_summary
    log("blink eye-nearest refs: " + ", ".join(f"out{r['out']}->f{r['nearest_src']}(exp f{r['expected_src']})" for r in blink_list))

    # ---------------- seam & adjacent-frame statistics
    seam_mad = mad_u8(last, first)
    seam_mad_char = mad_u8(last[:, :CHAR_ROI_W], first[:, :CHAR_ROI_W])
    seam_mad_right = mad_u8(last[:, CHAR_ROI_W:], first[:, CHAR_ROI_W:])
    seam_psnr = psnr_u8(last, first)
    adj = np.asarray(adj_mad)
    seam = {
        "seam_f249_to_f0_mad": round(seam_mad, 5), "seam_psnr_db": round(seam_psnr, 3),
        "seam_mad_char_half": round(seam_mad_char, 5), "seam_mad_right_half": round(seam_mad_right, 5),
        "adjacent_mad_all": {k: round(v, 4) for k, v in summarize_array(adj_mad).items()},
        "adjacent_mad_char_half": {k: round(v, 4) for k, v in summarize_array(adj_mad_char).items()},
        "adjacent_mad_right_half": {k: round(v, 4) for k, v in summarize_array(adj_mad_right).items()},
        "seam_percentile_among_adjacent": round(float((adj < seam_mad).mean() * 100.0), 2),
        "adjacent_less_or_equal_than_seam": int((adj <= seam_mad).sum()),
        "same_order_as_adjacent": bool(seam_mad <= float(adj.max()) and seam_mad <= float(np.percentile(adj, 90)) * 1.5),
        "head_fade_adjacent_mad_f0_f6": [round(float(v), 5) for v in adj_mad[0:LOOP_FADE_FRAMES]],
        "blink_tail_adjacent_mad_f240_f249": [round(float(v), 5) for v in adj_mad[BLINK_START - 1:N_OUT - 1]],
        "character_base_id_last": timeline[N_OUT - 1]["src"][0], "character_base_id_f0": timeline[0]["src"][0],
    }
    report["seam"] = seam
    log(f"seam f{N_OUT - 1}->f0: MAD={seam_mad:.4f} PSNR={seam_psnr:.2f}dB char-half MAD={seam_mad_char:.4f} | "
        f"adjacent MAD median={seam['adjacent_mad_all']['median']} max={seam['adjacent_mad_all']['max']} "
        f"(seam percentile {seam['seam_percentile_among_adjacent']})")

    # ---------------- motion check: sway pulses + ROI evidence
    pulse_frames = []
    for i in range(1, N_OUT):
        if adj_mad_char[i - 1] > 1.0 and timeline[i]["kind"] == "base" and timeline[i - 1]["kind"] == "base":
            pulse_frames.append({"to_frame": i, "src": timeline[i]["src"][0], "prev_src": timeline[i - 1]["src"][0],
                                 "char_mad": round(float(adj_mad_char[i - 1]), 3)})
    pair = (SWAY_START + 1, SWAY_START + 2)  # native sway j=1 -> j=2 maps to src f134 -> f133 (large source pose step)
    roi_pair = {}
    for name, (x0, y0, x1, y1) in MOTION_ROIS.items():
        roi_pair[name] = {"out_pair_mad": round(mad_u8(decoded[pair[0]][y0:y1, x0:x1], decoded[pair[1]][y0:y1, x0:x1]), 3),
                          "src_f134_f133_mad": round(mad_u8(src[134][y0:y1, x0:x1], src[133][y0:y1, x0:x1]), 3)}
    motion = {
        "sway_source_sequence": SWAY_SEQ,
        "sway_sample_index_period_j0_31": sway_sample_positions(),
        "char_half_adjacent_mad_pulses_gt_1": pulse_frames,
        "pulse_count": len(pulse_frames),
        "roi_motion_pose_step": {"out_frames": [pair[0], pair[1]], "src_frames": [127, 126], "rois_xyxy": {k: list(v) for k, v in MOTION_ROIS.items()},
                                 "mad": roi_pair},
    }
    report["motion"] = motion
    log(f"motion: {len(pulse_frames)} character-half adjacent MAD pulses >1.0; pose-step ROI MAD (out f{pair[0]}->f{pair[1]}): " +
        ", ".join(f"{k}={v['out_pair_mad']}" for k, v in roi_pair.items()))

    # ---------------- overlay analytic statistics + encoded signal checks
    W_H = float(W * H)
    ratio_list, vis_list, eff_list = [], [], []
    for f in range(N_OUT):
        s = bubbles.stats(f)
        ratio_list.append(s["disk_area_px"] / W_H)
        vis_list.append(s["visible"])
        eff_list.append(s["eff_area_px"] / W_H)
    caustic_peak_list, caustic_mean_list, caustic_active_list = [], [], []
    for f in range(N_OUT):
        base = make_base_frame(timeline[f], src)
        mod = caustic.modulation(f, base)
        caustic_peak_list.append(float(mod.max() * caustic.peak_g))
        caustic_mean_list.append(float(mod.mean() * caustic.peak_g))
        caustic_active_list.append(float((mod > 0.002).mean()))
    bubble_stats = {
        "count": len(bubbles.bubbles),
        "classes": {c: sum(1 for b in bubbles.bubbles if b["class"] == c) for c in ("small", "medium", "large")},
        "radius_range_px": {"small": [2.4, 5.0], "medium": [6.5, 10.0], "large": [11.5, 14.0]},
        "specs": [{k: v for k, v in b.items() if not k.startswith("sprite_")} for b in bubbles.bubbles],
        "sprites": bubbles.sprites_public,
        "visible_count": summarize_array(vis_list),
        "disk_area_ratio_pct": {k: round(v * 100.0, 4) for k, v in summarize_array(ratio_list).items()},
        "effective_area_ratio_pct": {k: round(v * 100.0, 4) for k, v in summarize_array(eff_list).items()},
        "x_center_range_px": [round(min(b["x0"] - b["sway_amp"] for b in bubbles.bubbles), 1),
                              round(max(b["x0"] + b["sway_amp"] for b in bubbles.bubbles), 1)],
        "x_frac_range_of_centers": [round(min(b["x0"] - b["sway_amp"] for b in bubbles.bubbles) / W, 4),
                                    round(max(b["x0"] + b["sway_amp"] for b in bubbles.bubbles) / W, 4)],
        "y_track_range_px": [round(min(b["y_end"] for b in bubbles.bubbles), 1), round(max(b["y_start"] for b in bubbles.bubbles), 1)],
        "area_target_pct": [0.2, 0.5],
        "phase_shift_frames": BUBBLE_SHIFT_FRAMES,
        "area_in_target": bool(0.2 <= float(np.mean(ratio_list) * 100.0) <= 0.5 and float(np.max(ratio_list) * 100.0) <= 0.5),
    }
    caustic_stats = {
        "peak_g_255": summarize_array(caustic_peak_list), "peak_g_255_max": round(max(caustic_peak_list), 4),
        "mean_g_255_over_roi": summarize_array(caustic_mean_list),
        "active_fraction_of_roi": summarize_array(caustic_active_list),
        "roi_px": [caustic.x0, caustic.y0, caustic.x1, caustic.y1],
        "roi_frac": [round(caustic.x_min_frac, 4), round(caustic.y0 / H, 4), 1.0, round(caustic.y_max_frac, 4)],
        "temporal_cycles_per_loop": list(caustic.temporal_cycles),
        "rgb_channel_gain": list(CAUSTIC_RGB_GAIN),
        "mask_support_x_min": caustic.x0, "mask_max": float(caustic.mask.max()),
        "mask_zero_outside_roi": True,
        "phase_shift_frames": CAUSTIC_SHIFT_FRAMES,
    }
    signal = {}
    xs_idx = np.arange(W)[None, :]
    ys_idx = np.arange(H)[:, None]
    for f in (0, 1, 3, 6, 7, 8, 60, 100, 140, 180, 220, 240, 244, 249):
        if f not in decoded:
            continue
        dec = decoded[f]
        base = make_base_frame(timeline[f], src)
        dL = luminance(dec) - luminance(base)
        mod = caustic.modulation(f, base)
        full_mod = np.zeros((H, W), dtype=np.float32)
        full_mod[caustic.y0:caustic.y1, caustic.x0:caustic.x1] = mod
        strong = full_mod > 0.45 * max(1e-6, float(full_mod.max()))
        weak = (full_mod < 0.01) & (xs_idx >= caustic.x0) & (ys_idx <= caustic.y1)
        cov = bubbles.coverage(f)
        signal[str(f)] = {
            "caustic_strong_px": int(strong.sum()),
            "caustic_dL_strong": round(float(dL[strong].mean()), 3) if strong.any() else None,
            "caustic_dL_weak_roi": round(float(dL[weak].mean()), 3) if weak.any() else None,
            "bubble_dL_core": round(float(dL[cov].mean()), 3) if cov.any() else None,
            "bubble_cov_frac_pct": round(float(cov.mean() * 100.0), 4),
        }
    overlay = {"caustic": caustic_stats, "bubbles": bubble_stats, "encoded_signal_vs_base": signal}
    report["overlay"] = overlay
    log(f"bubbles: n={bubble_stats['count']} classes={bubble_stats['classes']} visible={bubble_stats['visible_count']['min']:.0f}-{bubble_stats['visible_count']['max']:.0f} "
        f"disk area%: min={bubble_stats['disk_area_ratio_pct']['min']} avg={bubble_stats['disk_area_ratio_pct']['mean']} max={bubble_stats['disk_area_ratio_pct']['max']} (target 0.2-0.5) "
        f"centers x={bubble_stats['x_frac_range_of_centers']}")
    log(f"caustic: peak_G max={caustic_stats['peak_g_255_max']} mean over ROI={caustic_stats['mean_g_255_over_roi']['mean']:.4f} active_ROI_frac={caustic_stats['active_fraction_of_roi']['mean']:.3f} cycles={caustic_stats['temporal_cycles_per_loop']}")

    # ---------------- screenshots & sheets (all from DECODED output)
    shots = {}
    if not ctx.get("no_screens"):
        for f, name in [(0, "out_f000.png"), (3, "out_f003.png"), (6, "out_f006.png"), (7, "out_f007.png"),
                        (8, "out_f008.png"), (20, "out_f020.png"), (60, "out_f060.png"), (120, "out_f120.png"),
                        (180, "out_f180.png"), (230, "out_f230.png"), (240, "out_f240.png"),
                        (244, "out_f244_closed.png"), (249, "out_f249.png")]:
            if f in decoded:
                p = key_dir / name
                save_rgb_png(decoded[f], p)
                shots[name] = str(p)
        tl_frames = [(0, "out f0 = src f144 (loop hub; browser holds here during handoff)"),
                     (3, "out f3 = f144 -> f135 dissolve"), (6, "out f6 = src f135 (sway start)"),
                     (120, "out f120 = sway period mid"), (180, "out f180 = sway period mid"),
                     (240, "out f240 = src f135 (blink start)"), (244, "out f244 = src f139 (closed)"),
                     (249, "out f249 = src f144 (loop end -> f0)")]
        tiles = [(decoded[f], label) for f, label in tl_frames if f in decoded]
        if tiles:
            p = out_dir / "sheet_timeline.jpg"
            shots[p.name] = make_sheet(tiles, 4, p, tile_wh=(640, 363), label_scale=0.56)
        blink_tiles = []
        for f in range(BLINK_START, BLINK_START + 10):
            if f in decoded:
                crop = decoded[f][720:1000, 280:540]
                srcid = 135 + (f - BLINK_START) % 10
                blink_tiles.append((crop, f"out f{f} ({f / FPS:.2f}s) <- src f{srcid}"))
        if blink_tiles:
            p = out_dir / "sheet_blink_eyes.jpg"
            shots[p.name] = make_sheet(blink_tiles, 5, p, tile_wh=(390, 420), label_scale=0.56)
        if pair[0] in decoded and pair[1] in decoded:
            motion_tiles = [(decoded[pair[0]][:985, :900], f"out f{pair[0]} = src f{timeline[pair[0]]["src"][0]}"),
                            (decoded[pair[1]][:985, :900], f"out f{pair[1]} = src f{timeline[pair[1]]["src"][0]} (next pose)")]
            diff = np.abs(decoded[pair[1]].astype(np.float32) - decoded[pair[0]].astype(np.float32)) * 10.0
            motion_tiles.append((np.clip(diff[:985, :900], 0, 255).astype(np.uint8), f"|f{pair[1]}-f{pair[0]}| x10 (hair / band / ribbon moves)"))
            p = out_dir / "sheet_sway_motion.jpg"
            shots[p.name] = make_sheet(motion_tiles, 3, p, tile_wh=(600, 657), label_scale=0.6)
        bt = []
        for f in (0, 20, 60, 100, 140, 180, 220, 249):
            if f in decoded:
                bt.append((decoded[f][:, 780:1180], f"out f{f} t={f / FPS:.2f}s  x780..1180"))
        if bt:
            p = out_dir / "sheet_bubble_crops.jpg"
            shots[p.name] = make_sheet(bt, 8, p, tile_wh=(200, 545), label_scale=0.5)
        caustic_tiles = []
        for f in (0, 3, 6, 30, 60, 120, 180, 249):
            if f in decoded:
                dec = decoded[f]
                base = make_base_frame(timeline[f], src)
                crop = dec[0:400, 800:1920]
                dlt = np.clip(np.abs(dec[0:400, 800:1920].astype(np.float32) - base[0:400, 800:1920].astype(np.float32)) * 8.0, 0, 255).astype(np.uint8)
                caustic_tiles.append((crop, f"out f{f} encoded: top-right water (x>=800, y<400)"))
                caustic_tiles.append((dlt, f"|f{f}-base| x8 (incl. bubbles/codec noise)"))
        if caustic_tiles:
            p = out_dir / "sheet_caustic_overlay.jpg"
            shots[p.name] = make_sheet(caustic_tiles, 4, p, tile_wh=(560, 200), label_scale=0.5)
        caustic_pure = []
        for f in (0, 30, 60, 120):
            base = make_base_frame(timeline[f], src)
            fr = base.astype(np.float32)
            mod = caustic.modulation(f, base)
            for c, g in enumerate(CAUSTIC_RGB_GAIN):
                fr[caustic.y0:caustic.y1, caustic.x0:caustic.x1, c] += mod * (caustic.peak_g * g)
            dlt = np.clip(np.abs(fr - base.astype(np.float32)) * 12.0, 0, 255).astype(np.uint8)
            caustic_pure.append((dlt[0:400, 800:1920], f"predicted caustic overlay only, x12, out f{f}"))
        p = out_dir / "sheet_caustic_predicted_x12.jpg"
        shots[p.name] = make_sheet(caustic_pure, 2, p, tile_wh=(840, 300), label_scale=0.55)
        if N_OUT - 1 in decoded and 0 in decoded:
            seam_tiles = [(decoded[N_OUT - 1], f"out f{N_OUT - 1} (last, src f144)"), (decoded[0], "out f0 (first, src f144)")]
            diff = np.abs(decoded[N_OUT - 1].astype(np.float32) - decoded[0].astype(np.float32)) * 12.0
            seam_tiles.append((np.clip(diff, 0, 255).astype(np.uint8), f"|f{N_OUT - 1}-f0| x12  MAD={seam_mad:.4f}"))
        p = out_dir / "sheet_seam_f249_f0.jpg"
        shots[p.name] = make_sheet(seam_tiles, 3, p, tile_wh=(640, 363), label_scale=0.56)
    report["screenshots"] = shots

    # ---------------- loop contract (single continuous cycle, one blink, no holds)
    ref144 = src[144]
    f0_psnr = round(psnr_u8(decoded[0], ref144), 3) if 0 in decoded else None
    f0_bias = [round(float(x), 3) for x in (decoded[0].astype(np.float32) - ref144.astype(np.float32)).reshape(-1, 3).mean(0)] if 0 in decoded else None
    expected_body = [sway_src((f - SWAY_START) % SWAY_PERIOD) for f in range(SWAY_START, BLINK_START)]
    actual_body = [timeline[f]["src"][0] for f in range(SWAY_START, BLINK_START)]
    sway_duplicate_pose_count = sum(1 for a, b in zip(actual_body, actual_body[1:]) if a == b)
    loop_contract = {
        "head_frame": 0, "head_src": timeline[0]["src"], "head_kind": timeline[0]["kind"],
        "head_fade_frames": [1, LOOP_FADE_FRAMES - 1],
        "sway_frames": [SWAY_START, BLINK_START - 1], "sway_period_frames": SWAY_PERIOD, "sway_periods": SWAY_PERIODS,
        "sway_source_continuous": bool(actual_body == expected_body),
        "sway_duplicate_pose_count": int(sway_duplicate_pose_count),
        "sway_source_step_one_to_one": bool(all(abs(a - b) == 1 for a, b in zip(actual_body, actual_body[1:]))),
        "blink_frames": [BLINK_START, N_OUT - 1], "blink_src": [timeline[f]["src"][0] for f in range(BLINK_START, N_OUT)],
        "tail_src": timeline[N_OUT - 1]["src"], "tail_kind": timeline[N_OUT - 1]["kind"],
        "loop_has_holds": False, "overlay_phase_shifts": {"caustic_frames": CAUSTIC_SHIFT_FRAMES, "bubble_frames": BUBBLE_SHIFT_FRAMES},
        "decoded_f0_psnr_vs_src144": f0_psnr, "decoded_f0_rgb_bias_vs_src144": f0_bias,
    }
    report["loop_contract"] = loop_contract
    log(f"loop contract: f0=f144; fade f1-f{LOOP_FADE_FRAMES - 1}; sway f{SWAY_START}-f{BLINK_START - 1} = {SWAY_PERIODS}x{SWAY_PERIOD} native frames, duplicate poses={sway_duplicate_pose_count}; blink f{BLINK_START}-f{N_OUT - 1}; tail f{N_OUT - 1}=f144 -> f0; decoded f0 PSNR vs src f144={f0_psnr}dB")

    # ---------------- hard checks
    checks = {
        "size_1920x1090": facts["width"] == W and facts["height"] == H,
        "codec_h264_high": facts["codec"] == "h264" and facts["profile"].lower() == "high",
        "pix_fmt_yuv420p": facts["pix_fmt"] == "yuv420p",
        "color_tv_bt709": bool(facts["color_range"] == "tv" and facts["colorspace"] == "bt709" and facts["color_primaries"] == "bt709" and facts["color_trc"] == "bt709"),
        "fps_24": str(facts["average_rate"]) in ("24", "24/1") and report["timing"]["constant_frame_rate"] and abs((frame_dur_s or 0) * FPS - 1.0) < 1e-9,
        "frames_expected": frame_count == N_OUT,
        "duration_expected": bool(abs((dur_decoded_s or 0) - N_OUT / FPS) < 1e-6 and (facts["stream_duration_s"] is None or abs(facts["stream_duration_s"] - N_OUT / FPS) < 1e-3)),
        "no_audio": facts["nb_audio_streams"] == 0 and facts["nb_streams"] == 1,
        "faststart": bool(faststart),
        "color_deviation_le_2": bool(abs(color["overlay_excluded"]["mean_signed_rgb"][0]) <= 2.0 and abs(color["overlay_excluded"]["mean_signed_rgb"][1]) <= 2.0 and abs(color["overlay_excluded"]["mean_signed_rgb"][2]) <= 2.0),
        "color_psnr_gt_38_clean": color["overlay_excluded"]["psnr_db"] > 38.0,
        "seam_mad_same_order_as_adjacent": seam["same_order_as_adjacent"],
        "blink_eye_mapping_all_exact": blink_summary["all_eye_nearest_match"],
        "mapping_all_base_frames_exact_or_near": mapping["unexplained"] == 0,
        "bubble_count_16_28": 16 <= len(bubbles.bubbles) <= 28,
        "bubble_area_within_0.2_0.5pct": bubble_stats["area_in_target"],
        "caustic_peak_le_8": caustic_stats["peak_g_255_max"] <= 8.0 + 1e-6,
        "size_le_4MiB": file_facts["size_bytes"] <= 4 * 1024 * 1024,
        "loop_head_clean_f144": bool(loop_contract["head_src"] == [144] and loop_contract["head_kind"] == "base" and f0_psnr is not None and f0_psnr > 35.5),
        "continuous_single_cycle_one_blink_seamless": bool(
            loop_contract["sway_source_continuous"] and loop_contract["sway_periods"] == SWAY_PERIODS and loop_contract["sway_period_frames"] == 26
            and loop_contract["blink_src"] == BLINK_SEQ and loop_contract["tail_src"] == [144] and loop_contract["tail_kind"] == "base"
            and all(tl["kind"] == "blend" for tl in timeline[1:LOOP_FADE_FRAMES])),
        "sway_no_duplicate_pose_frames": bool(sway_duplicate_pose_count == 0 and loop_contract["sway_source_step_one_to_one"]),
        "character_water_layers_separated": bool(
            ctx.get("layers") is not None and ctx["layers"].get("frames_matted") == len(SRC_IDS)
            and ctx["layers"].get("f144_reconstruction_mad", {}).get("all", 99.0) < 1.5),
    }
    passed = all(bool(v) for v in checks.values())
    report["checks"] = {"passed": passed, "items": {k: bool(v) for k, v in checks.items()}}
    report["verification_seconds"] = round(time.perf_counter() - t_start, 3)
    report["context"] = ctx

    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "generated_at": report["generated_at"], "file": file_facts, "container": facts, "faststart": report["faststart"],
        "timing": report["timing"], "decoded_frames": report["decoded_frames"], "checks": report["checks"],
        "color_frame0": color, "seam": seam, "mapping": {k: v for k, v in mapping.items() if k != "mismatch_details"},
        "blink_all_exact": blink_summary["all_eye_nearest_match"],
        "motion_pulses": len(pulse_frames), "roi_pair_mad": roi_pair,
        "bubbles": {k: v for k, v in bubble_stats.items() if k != "specs"},
        "caustic": caustic_stats, "fidelity": report["fidelity"],
        "screenshots": {k: (v if isinstance(v, str) else v["path"]) for k, v in shots.items()},
        "verification_seconds": report["verification_seconds"],
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if passed:
        log(f"checks: all {len(checks)} passed")
    else:
        log("checks: FAILED " + " ".join(f"{k}={v}" for k, v in checks.items() if not v))
    log(f"verification finished in {report['verification_seconds']}s -> {out_dir / 'report.json'}")
    return report


# --------------------------------------------------------------------------- CLI / main
def parse_args(argv=None):
    p = argparse.ArgumentParser(description="[Legacy v6] Render procedural stand-by loop from assets/dive.mp4 (defaults to .upscale-work to avoid overwriting assets/standby.mp4)")
    p.add_argument("--input", default=str(PROJECT_ROOT / "assets" / "dive.mp4"), help="source mp4 (read-only)")
    p.add_argument("--output", default=None, help="output mp4 (default: <work-dir>/standby-legacy.mp4; preview: <work-dir>/preview_<n>f.mp4)")
    p.add_argument("--work-dir", default=str(PROJECT_ROOT / ".upscale-work" / "standby"), help="logs / temp / verification evidence directory")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg executable (default: imageio_ffmpeg bundled, then PATH)")
    p.add_argument("--crf", type=int, default=19, help="libx264 CRF (default 19)")
    p.add_argument("--preset", default="slow", help="libx264 preset (default slow)")
    p.add_argument("--keyint", type=int, default=48, help="GOP length in frames (default 48 = 2 s)")
    p.add_argument("--max-frames", type=int, default=None, help="preview only: render the first N frames, do not publish, skip full verification")
    p.add_argument("--verify-only", action="store_true", help="skip rendering; verify the existing --output")
    p.add_argument("--seed", type=int, default=20261219, help="bubble field RNG seed")
    p.add_argument("--bubbles", type=int, default=28, help="number of bubble sprites (16..28)")
    p.add_argument("--caustic-peak", type=float, default=7.5, help="peak green-channel addition of the caustic shimmer (levels, <=8)")
    p.add_argument("--no-screens", action="store_true", help="skip screenshots/sheets during verification")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    work_dir = Path(args.work_dir).expanduser().resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    log_path = work_dir / "render.log"
    log_fh = open(log_path, "a", encoding="utf-8")

    def log(msg: str) -> None:
        line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        print(line, flush=True)
        log_fh.write(line + "\n")
        log_fh.flush()

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.is_file():
        raise SystemExit(f"input not found: {input_path}")
    preview = args.max_frames is not None
    if args.output:
        output_path = Path(args.output).expanduser().resolve()
    elif preview:
        output_path = work_dir / f"preview_{int(args.max_frames)}f.mp4"
    else:
        output_path = (work_dir / "standby-legacy.mp4").resolve()
    if output_path == input_path:
        raise SystemExit("refusing to overwrite the source input; choose another --output")
    if preview and output_path.suffix.lower() != ".mp4":
        raise SystemExit("preview --output must be an .mp4")
    ffmpeg = resolve_ffmpeg(args.ffmpeg)
    t_start = time.perf_counter()
    log("=" * 78)
    log(f"run start | preset={args.preset} crf={args.crf} keyint={args.keyint} seed={args.seed} bubbles={args.bubbles} caustic_peak={args.caustic_peak}"
        + (f" | PREVIEW max_frames={args.max_frames}" if preview else "") + (" | VERIFY-ONLY" if args.verify_only else ""))
    log(f"input={input_path}")
    log(f"output={output_path}")
    log(f"ffmpeg={ffmpeg}")

    src, src_info = decode_source(input_path, log)
    native_src = src
    src, layer_info = _build_character_layers(native_src, work_dir, log)
    log(f"sway seq (26): {SWAY_SEQ}")
    log(f"sway sampled j=0..31: {sway_sample_positions()}")
    timeline = build_timeline()
    caustic = CausticOverlay(peak_g=args.caustic_peak)
    bubbles = BubbleField(count=args.bubbles, seed=args.seed)
    cls_counts = {c: sum(1 for b in bubbles.bubbles if b["class"] == c) for c in ("small", "medium", "large")}
    log(f"overlay config: caustic ROI x=[{caustic.x0},{caustic.x1}) y=[{caustic.y0},{caustic.y1}) temp_cycles={caustic.temporal_cycles} peak_G={caustic.peak_g}; "
        f"bubbles={len(bubbles.bubbles)} classes={cls_counts}")

    ctx = {
        "script": str(Path(__file__).resolve()), "source": src_info,
        "params": {"crf": args.crf, "preset": args.preset, "keyint": args.keyint, "seed": args.seed,
                   "bubbles": args.bubbles, "caustic_peak_g": args.caustic_peak, "ffmpeg": ffmpeg},
        "encode_filter": VF_CAUSTIC_ENCODE, "no_screens": bool(args.no_screens),
        "segments": timeline_segments(timeline),
        "layers": layer_info,
    }
    report = None
    if not args.verify_only:
        n_render = min(max(1, int(args.max_frames)), N_OUT) if preview else N_OUT
        if preview:
            temp_mp4 = output_path
        else:
            temp_mp4 = work_dir / "build" / f"{output_path.stem}.tmp.mp4"
        render_res = render_video(ffmpeg, temp_mp4, src, timeline, caustic, bubbles, args.crf, args.preset,
                                  args.keyint, n_render, work_dir, log)
        ctx["render"] = {"seconds": render_res["seconds"], "frames": n_render,
                         "temp": str(temp_mp4), "crf": args.crf, "preset": args.preset, "keyint": args.keyint}
        (work_dir / "render_stats.json").write_text(json.dumps({"render": ctx["render"], "frames": render_res["per_frame"]}, ensure_ascii=False, indent=1), encoding="utf-8")
        if preview:
            log(f"PREVIEW done: {temp_mp4} size={temp_mp4.stat().st_size} bytes (not published; full verification skipped)")
            log_fh.close()
            return 0
        os.replace(temp_mp4, output_path)
        log(f"published {output_path} ({output_path.stat().st_size} bytes) via atomic replace from {temp_mp4}")
        ctx["published_at"] = datetime.now().isoformat(timespec="seconds")
    else:
        ctx["render"] = None
    try:
        report = verify_output(output_path, src, timeline, caustic, bubbles, work_dir, log, ctx)
    except Exception as exc:
        log(f"VERIFICATION ERROR: {type(exc).__name__}: {exc}")
        raise
    log(f"run complete in {time.perf_counter() - t_start:.2f}s | output={output_path} | size={output_path.stat().st_size} bytes | checks_passed={report['checks']['passed']}")
    log_fh.close()
    return 0 if report["checks"]["passed"] else 2


if __name__ == "__main__":
    sys.exit(main())
