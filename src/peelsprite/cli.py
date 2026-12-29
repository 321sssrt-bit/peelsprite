#!/usr/bin/env python3
"""Extract sprite sheets, timed previews and engine atlases from video.

Requires ffmpeg, ffprobe and Pillow. NumPy is optional. The proxy pass
measures every frame. Only sampled frames leave ffmpeg at work resolution.
Timing uses source frame indices at the stream's reported average FPS.
"""

from __future__ import annotations

import argparse
import collections
from fractions import Fraction
from functools import lru_cache
import json
import math
import os
import re
import subprocess
import sys

from PIL import Image, ImageChops, ImageFilter, ImageOps

try:
    import numpy as np
except ImportError:
    np = None
HAS_NUMPY = np is not None


def probe_video(video_path: str) -> tuple[int, int, float]:
    result = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,avg_frame_rate,r_frame_rate:stream_side_data=rotation",
        "-of", "json", video_path,
    ], stdout=subprocess.PIPE, check=True)
    streams = json.loads(result.stdout)["streams"]
    if not streams:
        raise ValueError("Input has no video stream.")
    stream = streams[0]
    w, h = stream["width"], stream["height"]
    if any(side.get("rotation", 0) % 180 == 90 for side in stream.get("side_data_list", [])):
        w, h = h, w
    for field in ("avg_frame_rate", "r_frame_rate"):
        try:
            fps = float(Fraction(stream.get(field, "0")))
            if fps > 0:
                return w, h, fps
        except (ValueError, ZeroDivisionError):
            continue
    raise ValueError("Cannot determine the source frame rate.")


def scaled_size(w, h, limit):
    scale = min(1, limit / max(w, h)) if limit else 1
    return max(1, round(w * scale)), max(1, round(h * scale))


def decode_frames(path, size, indices=None):
    """Yield rgb24 frames in presentation order. Inherit stderr for decoder diagnostics."""
    w, h = size
    filters = []
    if indices is not None:
        filters.append("select='" + "+".join(f"eq(n,{i})" for i in indices) + "'")
    filters.append(f"scale={w}:{h}:flags=neighbor")
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0:v:0",
        "-vf", ",".join(filters), "-fps_mode", "passthrough",
        "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
    ]
    frame_bytes = 3 * w * h
    count = 0
    with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
        try:
            while data := proc.stdout.read(frame_bytes):
                if len(data) != frame_bytes:
                    raise RuntimeError(f"ffmpeg returned a partial frame at output {count}.")
                count += 1
                yield Image.frombytes("RGB", size, data)
            if proc.wait():
                raise RuntimeError(f"ffmpeg failed (exit {proc.returncode}) after {count} frames.")
        finally:
            if proc.poll() is None:
                proc.terminate()
    if indices is not None and count != len(indices):
        raise RuntimeError(f"Expected {len(indices)} selected frames, decoded {count}.")


def sample_border_bg(rgb: Image.Image) -> tuple[tuple[int, int, int], float]:
    """Sample 24 border points for robust per-frame background RGB and dispersion (MAD)."""
    w, h = rgb.size
    px = rgb.load()
    margin = min((min(w, h) - 1) // 6, max(2, min(w, h) // 40))
    pts: list[tuple[int, int]] = []
    for i in range(6):
        tx = int(round(margin + (w - 1 - 2 * margin) * i / 5))
        pts.append((tx, margin))
        pts.append((tx, h - 1 - margin))
    for i in range(1, 5):
        ty = int(round(margin + (h - 1 - 2 * margin) * i / 5))
        pts.append((margin, ty))
        pts.append((w - 1 - margin, ty))
    pts.extend([
        (margin * 3, margin * 3),
        (w - 1 - margin * 3, margin * 3),
        (margin * 3, h - 1 - margin * 3),
        (w - 1 - margin * 3, h - 1 - margin * 3),
    ])
    samples = [px[x, y] for x, y in pts]
    if HAS_NUMPY:
        values = np.array(samples, dtype=np.int16)
        mid = len(samples) // 2
        bg = np.partition(values, mid, axis=0)[mid]
        return tuple(map(int, bg)), float(np.abs(values - bg).sum()) / len(samples)
    bg_r = sorted(c[0] for c in samples)[len(samples) // 2]
    bg_g = sorted(c[1] for c in samples)[len(samples) // 2]
    bg_b = sorted(c[2] for c in samples)[len(samples) // 2]
    mad = sum(abs(c[0] - bg_r) + abs(c[1] - bg_g) + abs(c[2] - bg_b) for c in samples) / len(samples)
    return (bg_r, bg_g, bg_b), mad


def rgb_to_hue_sat(r: int, g: int, b: int) -> tuple[float, float]:
    mx = max(r, g, b)
    mn = min(r, g, b)
    diff = mx - mn
    sat = (diff / mx) if mx > 0 else 0.0
    if diff == 0:
        return 0.0, sat
    if mx == r:
        h = ((g - b) / diff) % 6.0
    elif mx == g:
        h = ((b - r) / diff) + 2.0
    else:
        h = ((r - g) / diff) + 4.0
    return h * 60.0, sat


def hue_dist(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 360.0
    return min(d, 360.0 - d)


def lum_of(r: int, g: int, b: int) -> float:
    return 0.299 * r + 0.587 * g + 0.114 * b


def classify_key_family(bg_rgb: tuple[int, int, int]) -> tuple[str, int]:
    """Identify chroma key family ('green' | 'blue' | 'magenta' | 'cyan' | 'other') and its background excess Ep."""
    r, g, b = bg_rgb
    e_g = g - max(r, b)
    e_b = b - max(r, g)
    e_m = min(r, b) - g
    e_c = min(g, b) - r
    best_kind, best_ep = max((("green", e_g), ("blue", e_b), ("magenta", e_m), ("cyan", e_c)), key=lambda t: t[1])
    if best_ep >= 45:
        return best_kind, best_ep
    return "other", 0


def pixel_key_excess(r: int, g: int, b: int, kind: str) -> int:
    if kind == "green":
        return g - max(r, b)
    if kind == "blue":
        return b - max(r, g)
    if kind == "magenta":
        return min(r, b) - g
    if kind == "cyan":
        return min(g, b) - r
    return 0


def despill_pixel(r: int, g: int, b: int, kind: str, margin: int = 4) -> tuple[int, int, int]:
    """True channel despill on boundary pixels (works on dark outlines too without eating outline alpha)."""
    if kind == "green":
        lim = max(r, b) + margin
        if g > lim:
            g = lim
        return r, g, b
    if kind == "blue":
        lim = max(r, g) + margin
        if b > lim:
            b = lim
        return r, g, b
    if kind == "magenta":
        excess = min(r, b) - g - margin
        if excess > 0:
            r = max(0, r - excess)
            b = max(0, b - excess)
        return r, g, b
    if kind == "cyan":
        excess = min(g, b) - r - margin
        if excess > 0:
            g = max(0, g - excess)
            b = max(0, b - excess)
        return r, g, b
    return r, g, b


def color_distance(rgb, color):
    """L1 distance clipped to 255. Larger tolerances use exact arithmetic separately."""
    if HAS_NUMPY:
        r, g, b = np.asarray(rgb, dtype=np.int16).transpose(2, 0, 1)
        d = abs(r - color[0]) + abs(g - color[1]) + abs(b - color[2])
        return Image.fromarray(np.minimum(d, 255).astype(np.uint8))
    r, g, b = ImageChops.difference(rgb, Image.new("RGB", rgb.size, color)).split()
    return ImageChops.add(ImageChops.add(r, g), b)


def within_color(rgb, color, tol, distance=None):
    if tol < 255:
        return (distance or color_distance(rgb, color)).point(lambda d: 255 if d <= tol else 0)
    r, g, b = color
    matches = bytes(255 if abs(a-r) + abs(c-g) + abs(d-b) <= tol else 0
                    for a, c, d in pixels(rgb))
    return Image.frombytes("L", rgb.size, matches)


def pixels(im):
    return im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata()


def components(mask):
    """Four-connected scanline flood fill. Runs are (y, left, right-exclusive)."""
    w, h = mask.size
    stride = w + 2
    data = bytearray(ImageOps.expand(mask, 1).tobytes())
    start = 0
    while (start := data.find(255, start)) >= 0:
        stack = [start]
        runs = []
        border = False
        while stack:
            pos = stack.pop()
            if not data[pos]:
                continue
            left = data.rfind(0, 0, pos) + 1
            right = data.find(0, pos)
            data[left:right] = bytes(right - left)
            y, x = divmod(left, stride)
            end = x + right - left
            runs.append((y - 1, x - 1, end - 1))
            border |= y in (1, h) or x == 1 or end == w + 1
            for delta in (-stride, stride):
                cursor = left + delta
                while (cursor := data.find(255, cursor, right + delta)) >= 0:
                    stack.append(cursor)
                    cursor = data.find(0, cursor)
        yield border, runs


def flat_transparency(rgb, bg, tol, pocket_tol, enclosed_holes, max_pocket_area_ratio):
    w, h = rgb.size
    distance = color_distance(rgb, bg)
    trans = Image.new("L", rgb.size)
    for border, runs in components(within_color(rgb, bg, tol, distance)):
        if border:
            for y, x, end in runs:
                trans.paste(255, (x, y, end, y + 1))

    limit = int(w * h * max_pocket_area_ratio)
    if enclosed_holes and limit and max(bg) - min(bg) > 65:
        # A saturated hue alone cannot distinguish a painted detail from a gap.
        close = within_color(rgb, bg, pocket_tol, distance)
        candidates = ImageChops.subtract(close, trans)
        distances = distance.tobytes()
        for border, runs in components(candidates):
            area = sum(end - x for y, x, end in runs)
            if border or area > limit:
                continue
            width = max(end for _, _, end in runs) - min(x for _, x, _ in runs)
            height = max(y for y, _, _ in runs) - min(y for y, _, _ in runs) + 1
            narrow = min(width, height) <= 4 and area <= 256
            total = sum(sum(distances[y*w+x:y*w+end]) for y, x, end in runs)
            if total <= area * (46 if narrow else 40):
                for y, x, end in runs:
                    trans.paste(255, (x, y, end, y + 1))
    return trans


def dilate(mask, radius):
    # A non-zero box average is equivalent to dilation for binary masks
    # while a single white pixel still rounds to a non-zero result.
    if radius <= 7:
        return mask.filter(ImageFilter.BoxBlur(radius)).point(lambda v: 255 if v else 0)
    return mask.filter(ImageFilter.MaxFilter(2 * radius + 1))


def masked_xy(mask):
    w = mask.width
    for run in re.finditer(b"\xff+", mask.tobytes()):
        for i in range(run.start(), run.end()):
            yield i % w, i // w


def array_excess(colors, kind):
    r, g, b = colors.T
    if kind == "green":
        return g - np.maximum(r, b)
    if kind == "blue":
        return b - np.maximum(r, g)
    if kind == "magenta":
        return np.minimum(r, b) - g
    if kind == "cyan":
        return np.minimum(g, b) - r
    return np.zeros_like(r)


def array_despill(colors, kind, margin):
    excess = np.maximum(array_excess(colors, kind) - margin, 0)
    for channel in {"green": (1,), "blue": (2,), "cyan": (1, 2), "magenta": (0, 2)}[kind]:
        colors[:, channel] -= excess


def apply_edge_matte(rgb, alpha, edge, kind, margin, soft=None, bg=None, ep=0):
    """Modify just the thin boundary band, keeping interior RGB untouched."""
    out = rgb.convert("RGBA")
    out.putalpha(alpha)
    if HAS_NUMPY:
        result = np.array(out)
        loc = np.nonzero(np.asarray(edge))
        colors = result[loc][:, :3].astype(np.int16)
        if soft is not None:
            ex = array_excess(colors, kind)
            mix = (np.asarray(soft)[loc] != 0) & (ex > 10)
            a = np.maximum(0, 1 - (ex[mix] - 10) / (0.82 * ep))
            opacity = np.rint(a * 255)
            opacity[opacity < 12] = 0
            result[loc[0][mix], loc[1][mix], 3] = opacity.astype(np.uint8)
            a = np.maximum(a[:, None], 1e-6)
            straight = (colors[mix] - (1 - a) * bg) / a
            colors[mix] = np.where(a < .99, np.rint(straight).clip(0, 255), colors[mix])
        if margin is not None:
            array_despill(colors, kind, margin)
        result[loc[0], loc[1], :3] = colors
        return Image.fromarray(result)
    px = out.load()
    for xy in masked_xy(edge):
        r, g, b, a = px[xy]
        if soft is not None and soft.getpixel(xy):
            ex = pixel_key_excess(r, g, b, kind)
            if ex > 10:
                fraction = max(0, 1 - (ex - 10) / (0.82 * ep))
                a = round(fraction * 255)
                if a < 12:
                    a = 0
                elif fraction < .99:
                    r, g, b = (max(0, min(255, round((v - (1 - fraction) * base) / fraction)))
                               for v, base in zip((r, g, b), bg))
        if margin is not None:
            r, g, b = despill_pixel(r, g, b, kind, margin)
        px[xy] = r, g, b, a
    return out


def connected_tint(rgb, kind, trans, edge, soft, ep):
    """Trace key-tinted fringes from transparent boundaries, never across outlines."""
    if HAS_NUMPY:
        values = np.asarray(rgb, dtype=np.int16).reshape(-1, 3)
        ex = array_excess(values, kind).reshape(rgb.height, rgb.width)
        excess = Image.fromarray(np.maximum(ex, 0).astype(np.uint8))
    else:
        r, g, b = rgb.split()
        if kind == "green":
            excess = ImageChops.subtract(g, ImageChops.lighter(r, b))
        elif kind == "blue":
            excess = ImageChops.subtract(b, ImageChops.lighter(r, g))
        elif kind == "cyan":
            excess = ImageChops.subtract(ImageChops.darker(g, b), r)
        else:
            excess = ImageChops.subtract(ImageChops.darker(r, b), g)
    threshold = 11 if soft else .65 * ep
    tint = excess.point(lambda v: 255 if v >= threshold else 0)
    tint = ImageChops.subtract(tint, trans) if soft else ImageChops.darker(tint, edge)
    touching = dilate(trans, 1).tobytes()
    band = ImageChops.subtract(edge, tint)
    for _, runs in components(tint):
        if any(touching.find(255, y * rgb.width + x, y * rgb.width + end) >= 0
               for y, x, end in runs):
            for y, x, end in runs:
                band.paste(255, (x, y, end, y + 1))
    return band


def _finalize_with_edge_despill(rgb, trans, bg, tol, bg_bins=None,
                                despill_radius=3, despill_margin=4, soft_alpha=False):
    kind, ep = classify_key_family(bg)
    bg_hue, _ = rgb_to_hue_sat(*bg)
    chromatic = max(bg) - min(bg) > 50
    px = rgb.load()
    # Two successive 1px passes cannot jump over a sealed dark outline.
    for _ in range(2):
        edge = ImageChops.subtract(dilate(trans, 1), trans)
        for xy in masked_xy(edge):
            r, g, b = px[xy]
            if lum_of(r, g, b) <= 48:
                continue
            ex = pixel_key_excess(r, g, b, kind)
            if soft_alpha and ep >= 60:
                remove = ex >= .65 * ep
            else:
                hue, sat = rgb_to_hue_sat(r, g, b)
                delta = hue_dist(hue, bg_hue)
                if bg_bins is not None:
                    remove = sat > .14 and ((r >> 4, g >> 4, b >> 4) in bg_bins
                                            or (chromatic and delta <= 34 and sat > .25))
                else:
                    d = abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2])
                    same = chromatic and sat > .22 and delta <= 36
                    remove = (d <= 165 and (same or d <= tol + 20)) or (ep >= 60 and ex >= .48 * ep)
            if remove:
                trans.putpixel(xy, 255)

    alpha = ImageOps.invert(trans)
    soft = soft_alpha and ep >= 60
    radius = max(despill_radius, 2 if soft else 0)
    if kind != "other" and radius > 0:
        edge = ImageChops.subtract(dilate(trans, radius), trans)
        edge = connected_tint(rgb, kind, trans, edge, soft, ep)
        margin = (2 if soft_alpha else despill_margin) if despill_radius else None
        out = apply_edge_matte(rgb, alpha, edge, kind, margin, edge if soft else None, bg, ep)
    else:
        out = rgb.convert("RGBA")
        out.putalpha(alpha)
    out.paste((0, 0, 0, 0), mask=out.getchannel("A").point(lambda a: 0 if a else 255))
    return out


def adaptive_chroma_key(
    im: Image.Image,
    tol: int = 80,
    pocket_tol: int = 48,
    enclosed_holes: bool = True,
    despill_radius: int = 3,
    despill_margin: int = 4,
    soft_alpha: bool = False,
    max_pocket_area_ratio: float = 0.015,
) -> tuple[Image.Image, tuple[int, int, int], float]:
    """Remove border-connected background and small, close-color enclosed components."""
    rgb = im.convert("RGB")
    bg, mad = sample_border_bg(rgb)
    trans = flat_transparency(rgb, bg, tol, pocket_tol, enclosed_holes, max_pocket_area_ratio)
    out = _finalize_with_edge_despill(rgb, trans, bg, tol, despill_radius=despill_radius,
                                      despill_margin=despill_margin, soft_alpha=soft_alpha)
    return out, bg, mad


def outline_sealed_ring_key(
    im: Image.Image,
    fg_neutral_bins: set[tuple[int, int, int]] | None = None,
    outline_lum: int = 96,
    enclosed_holes: bool = True,
    despill_radius: int = 3,
    despill_margin: int = 4,
    soft_alpha: bool = False,
    max_pocket_area_ratio: float = 0.015,
) -> tuple[Image.Image, tuple[int, int, int], float]:
    """Outline-sealed multi-ring keyer for H3 videos with concentric pulse rings or multi-color bg waves."""
    rgb = im.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    bg_rgb, mad = sample_border_bg(rgb)

    raw_wall = bytearray(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            r, g, b = px[x, y]
            val = max(r, g, b)
            if val < outline_lum or (r - g) > 22 or (r - b) > 48:
                raw_wall[row + x] = 1

    wall = bytearray(raw_wall)
    for y in range(1, h - 1):
        row = y * w
        up = (y - 1) * w
        dn = (y + 1) * w
        for x in range(1, w - 1):
            idx = row + x
            if wall[idx]:
                continue
            if (
                (raw_wall[idx - 1] and raw_wall[idx + 1])
                or (raw_wall[up + x] and raw_wall[dn + x])
                or (raw_wall[up + x - 1] and raw_wall[dn + x + 1])
                or (raw_wall[up + x + 1] and raw_wall[dn + x - 1])
            ):
                wall[idx] = 1

    for y in range(1, h - 1):
        row = y * w
        up = (y - 1) * w
        dn = (y + 1) * w
        for x in range(1, w - 1):
            idx = row + x
            if wall[idx]:
                continue
            r, g, b = px[x, y]
            mx = max(r, g, b)
            sat = (mx - min(r, g, b)) / mx if mx > 0 else 0.0
            if sat < 0.10 and lum_of(r, g, b) > 150:
                cnt = raw_wall[idx - 1] + raw_wall[idx + 1] + raw_wall[up + x] + raw_wall[dn + x]
                if cnt >= 2:
                    wall[idx] = 1

    visited = bytearray(w * h)
    q = collections.deque()
    for x in range(w):
        for y in (0, h - 1):
            idx = y * w + x
            if not visited[idx] and not wall[idx]:
                visited[idx] = 1
                q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            idx = y * w + x
            if not visited[idx] and not wall[idx]:
                visited[idx] = 1
                q.append((x, y))

    bg_bin_counts: collections.Counter[tuple[int, int, int]] = collections.Counter()
    while q:
        x, y = q.popleft()
        r, g, b = px[x, y]
        bg_bin_counts[(r >> 4, g >> 4, b >> 4)] += 1
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                nidx = ny * w + nx
                if not visited[nidx] and not wall[nidx]:
                    visited[nidx] = 1
                    q.append((nx, ny))

    learned_bg_bins = {k for k, cnt in bg_bin_counts.items() if cnt >= 25}
    expanded_bg_bins: set[tuple[int, int, int]] = set()
    for br, bg, bb in learned_bg_bins:
        for dr in (-1, 0, 1):
            for dg in (-1, 0, 1):
                for db in (-1, 0, 1):
                    expanded_bg_bins.add((br + dr, bg + dg, bb + db))

    is_trans = bytearray(visited)

    if enclosed_holes and learned_bg_bins:
        fg_protect = fg_neutral_bins or set()
        seen = bytearray(w * h)

        def is_pocket_pixel(r: int, g: int, b: int) -> bool:
            qbin = (r >> 4, g >> 4, b >> 4)
            if qbin not in expanded_bg_bins:
                return False
            mx = max(r, g, b)
            sat = (mx - min(r, g, b)) / mx if mx > 0 else 0.0
            is_pale_mint_or_cool = (g - r >= 4 and g >= b - 4) or (b - r >= 14)
            if not is_pale_mint_or_cool and sat < 0.13:
                return False
            if qbin in fg_protect and sat < 0.42 and not (g - r >= 8):
                return False
            if (r - g) > 15 or (r - b) > 35:
                return False
            return True

        for y in range(1, h - 1):
            row = y * w
            for x in range(1, w - 1):
                idx = row + x
                if is_trans[idx] or seen[idx] or raw_wall[idx]:
                    continue
                if not is_pocket_pixel(*px[x, y]):
                    continue
                comp = []
                pq = collections.deque([(x, y)])
                seen[idx] = 1
                while pq:
                    cx, cy = pq.popleft()
                    comp.append((cx, cy))
                    for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                        if 0 <= nx < w and 0 <= ny < h:
                            nidx = ny * w + nx
                            if not is_trans[nidx] and not seen[nidx] and not raw_wall[nidx]:
                                if is_pocket_pixel(*px[nx, ny]):
                                    seen[nidx] = 1
                                    pq.append((nx, ny))
                if 5 <= len(comp) <= w * h * max_pocket_area_ratio:
                    avg_r = sum(px[cx, cy][0] for cx, cy in comp) / len(comp)
                    avg_g = sum(px[cx, cy][1] for cx, cy in comp) / len(comp)
                    avg_b = sum(px[cx, cy][2] for cx, cy in comp) / len(comp)
                    is_ring_tint = (avg_b - avg_r >= 16) or (avg_g - avg_r >= 5)
                    if is_ring_tint:
                        for cx, cy in comp:
                            is_trans[cy * w + cx] = 1

    trans = Image.frombytes("L", (w, h), bytes(is_trans)).point(lambda v: 255 if v else 0)
    out = _finalize_with_edge_despill(
        rgb, trans, bg_rgb, 80, bg_bins=expanded_bg_bins, despill_radius=despill_radius,
        despill_margin=despill_margin, soft_alpha=soft_alpha,
    )
    return out, bg_rgb, mad


def learn_frame0_neutral_fg_bins(frame0_rgba: Image.Image) -> set[tuple[int, int, int]]:
    """Collect neutral/low-saturation foreground color bins from clean Frame 0."""
    w, h = frame0_rgba.size
    px = frame0_rgba.load()
    counts: collections.Counter[tuple[int, int, int]] = collections.Counter()
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a < 128:
                continue
            mx = max(r, g, b)
            sat = (mx - min(r, g, b)) / mx if mx > 0 else 0.0
            if sat < 0.40 and lum_of(r, g, b) >= 95:
                counts[(r >> 4, g >> 4, b >> 4)] += 1
    bins = set()
    for (br, bg, bb), cnt in counts.items():
        if cnt >= 6:
            for dr in (-1, 0, 1):
                for dg in (-1, 0, 1):
                    for db in (-1, 0, 1):
                        bins.add((br + dr, bg + dg, bb + db))
    return bins


def post_downsample_edge_despill(im: Image.Image, key_kind: str, margin: int = 6) -> Image.Image:
    """Conservative 1px edge despill on the final normalized sprite canvas to clear any BOX-mixed residual tint."""
    if key_kind == "other":
        return im
    alpha = im.getchannel("A")
    trans = alpha.point(lambda a: 0 if a else 255)
    edge = ImageChops.subtract(dilate(trans, 1), trans)
    return apply_edge_matte(im, alpha, edge, key_kind, margin)


def foreground_bbox(im):
    """Ignore isolated 1-2 pixel components only for measuring bounds."""
    mask = im.getchannel("A").point(lambda a: 255 if a else 0)
    padded = ImageOps.expand(mask, 1)
    # Retain pixels with two neighbours and their original adjacent tips.
    core = padded.filter(ImageFilter.BoxBlur(1)).point(lambda v: 255 if v >= 80 else 0)
    supported = ImageOps.crop(dilate(ImageChops.darker(core, padded), 1), 1)
    return ImageChops.darker(mask, supported).getbbox()


def normalize_pixel_frames(
    frames_rgba: list[Image.Image],
    target: int = 64,
    padding: int = 2,
    bbox_subset: list[Image.Image] | None = None,
    post_despill_kind: str = "other",
    soft_alpha: bool = False,
    fixed_scale: float | None = None,
) -> tuple[list[Image.Image], dict]:
    """Normalize frames using a single shared union bbox with bottom-center alignment."""
    min_x, min_y = 10**9, 10**9
    max_x, max_y = 0, 0
    for im in (bbox_subset if bbox_subset is not None else frames_rgba):
        bbox = foreground_bbox(im)
        if not bbox:
            continue
        min_x = min(min_x, bbox[0])
        min_y = min(min_y, bbox[1])
        max_x = max(max_x, bbox[2])
        max_y = max(max_y, bbox[3])

    if max_x <= min_x or max_y <= min_y:
        raise RuntimeError("No opaque foreground pixels detected after chroma keying.")

    bw = max_x - min_x
    bh = max_y - min_y
    inner = max(1, target - padding * 2)
    fit_scale = min(inner / bw, inner / bh)
    scale = min(fit_scale, fixed_scale) if fixed_scale is not None else fit_scale
    sw = max(1, int(round(bw * scale)))
    sh = max(1, int(round(bh * scale)))
    ox = (target - sw) // 2
    oy = target - padding - sh

    out_frames = []
    for im in frames_rgba:
        cropped = im.crop((min_x, min_y, max_x, max_y))
        if soft_alpha:
            resized = cropped if (sw == bw and sh == bh) else cropped.resize((sw, sh), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (target, target), (0, 0, 0, 0))
            canvas.paste(resized, (ox, oy))
        else:
            small = cropped.resize((sw, sh), Image.Resampling.BOX)
            mask = small.getchannel("A").point(lambda a: 255 if a >= 145 else 0)
            small.putalpha(mask)
            canvas = Image.new("RGBA", (target, target))
            canvas.paste(small, (ox, oy), mask)
        if post_despill_kind != "other":
            canvas = post_downsample_edge_despill(canvas, post_despill_kind, margin=2 if soft_alpha else 6)
        out_frames.append(canvas)

    anchor_info = {
        "union_bbox_work": [min_x, min_y, max_x, max_y],
        "scaled_size": [sw, sh],
        "scale": round(scale, 6),
        "offset_xy": [ox, oy],
        "anchor_mode": "bottom-center",
        "baseline_y": target - padding,
    }
    return out_frames, anchor_info


def find_cycle(
    frames: list[Image.Image],
    bg_mads: list[float],
    mode: str = "run",
    min_len: int | None = None,
    max_len: int | None = None,
    max_mad: float = 22.0,
) -> tuple[int, int, dict] | None:
    """Mode-aware cycle search restricted to clean-background contiguous spans."""
    n = len(frames)
    defaults = {
        "run": (12, 44, 0.08, 0.06),
        "walk": (16, 60, 0.04, 0.03),
        "idle": (18, 72, 0.015, 0.012),
        "attack": (12, 48, 0.05, 0.04),
    }
    d_min, d_max, q1_min_ratio, q2_min_ratio = defaults.get(mode, defaults["run"])
    lo = min_len if min_len is not None else d_min
    hi = min(max_len if max_len is not None else d_max, n - 2)

    clean_mask = [m <= max_mad for m in bg_mads]
    clean_frames = [fr for fr, ok in zip(frames, clean_mask) if ok]
    if len(clean_frames) < lo + 2:
        clean_mask = [True] * n
        clean_frames = frames

    norm_for_search, _ = normalize_pixel_frames(frames, target=32, padding=1, bbox_subset=clean_frames)

    fg_counts = [max(1, sum(im.getchannel("A").histogram()[128:])) for im in norm_for_search]
    if HAS_NUMPY:
        vecs = np.asarray(norm_for_search, dtype=np.int16)
        vecs[:, :, :, 3] *= 3

    mean_fg = sum(fg_counts[i] for i, ok in enumerate(clean_mask) if ok) / max(1, sum(clean_mask))
    norm = max(1.0, mean_fg * 255.0 * 3.0)

    @lru_cache(maxsize=8192)
    def dist_norm(a, b) -> float:
        if HAS_NUMPY:
            return int(np.abs(vecs[a] - vecs[b]).sum()) / norm
        diff = ImageChops.difference(norm_for_search[a], norm_for_search[b])
        hist = diff.histogram()
        return sum((i % 256) * v * (3 if i >= 768 else 1)
                   for i, v in enumerate(hist) if v) / norm

    candidates = []
    for start in range(0, n - lo - 1):
        max_l = min(hi, n - start - 2)
        for length in range(lo, max_l + 1):
            end = start + length
            if not all(clean_mask[start : end + 1]):
                continue
            closure = dist_norm(start, end)
            if end + 1 < n and clean_mask[end + 1]:
                closure += 0.5 * dist_norm(start + 1, end + 1)
            q1 = dist_norm(start, start + length // 4)
            q2 = dist_norm(start, start + length // 2)
            q3 = dist_norm(start, start + (3 * length) // 4)
            if q1 < q1_min_ratio or q2 < q2_min_ratio:
                continue
            motion = (q1 + q2 + q3) / 3.0
            score = closure / max(0.02, motion ** 0.35)
            candidates.append((score, start, length, closure, q1, q2, q3))

    if not candidates:
        return None
    candidates.sort(key=lambda t: t[0])
    best = candidates[0]
    score, start, length, closure, q1, q2, q3 = best
    info = {
        "score": round(score, 5),
        "closure_norm": round(closure, 5),
        "q1_norm": round(q1, 5),
        "q2_norm": round(q2, 5),
        "q3_norm": round(q3, 5),
        "clean_frames_count": sum(clean_mask),
        "top_candidates": [
            {"start": c[1], "length": c[2], "score": round(c[0], 5), "closure": round(c[3], 5)}
            for c in candidates[:5]
        ],
    }
    return start, length, info


def sampled_indices(start, length, count):
    # Do not duplicate frames or sample the next cycle when the source is short.
    count = min(count, length)
    return [start + round(i * length / count) for i in range(count)]


def frame_durations(indices, end, fps, tick_ms=1):
    """Round cumulative source boundaries, allowing at least one tick per frame."""
    first = indices[0]
    ticks = max(len(indices), round((end - first) * 1000 / fps / tick_ms))
    last = 0
    durations = []
    for i, boundary in enumerate(indices[1:] + [end], 1):
        ideal = round((boundary - first) * 1000 / fps / tick_ms)
        current = min(ticks - (len(indices) - i), max(last + 1, ideal))
        durations.append((current - last) * tick_ms)
        last = current
    return durations


def emissive_frame(raw, keyed, target, tol):
    """Match unmodified source RGB, retaining the keyed coverage before resizing."""
    mask = within_color(raw, target, tol)
    alpha = ImageChops.darker(keyed.getchannel("A"), mask)
    out = raw.convert("RGBA")
    out.putalpha(alpha)
    return out


def normalize_emissive(frames, sprites, anchor, soft_alpha):
    result = []
    resample = Image.Resampling.LANCZOS if soft_alpha else Image.Resampling.BOX
    for frame, sprite in zip(frames, sprites):
        region = frame.crop(anchor["union_bbox_work"]).resize(tuple(anchor["scaled_size"]), resample)
        canvas = Image.new("RGBA", sprite.size)
        canvas.paste(region, tuple(anchor["offset_xy"]))
        canvas.putalpha(ImageChops.darker(canvas.getchannel("A"), sprite.getchannel("A")))
        result.append(canvas)
    return result


def save_gifs_and_contacts(
    cycle_frames: list[Image.Image],
    durations_ms: list[int],
    out_dir: str,
    prefix: str,
    size: int,
    gif_durations_ms: list[int],
    preview_scale: int | None = None,
    soft_alpha: bool = False,
) -> dict[str, str]:
    paths: dict[str, str] = {}
    if preview_scale is None:
        preview_scale = 1 if size >= 384 else (2 if size >= 160 else (3 if size >= 80 else 4))
    resamp = Image.Resampling.LANCZOS if soft_alpha else Image.Resampling.NEAREST
    up_frames = [
        fr if preview_scale == 1 else fr.resize((size * preview_scale, size * preview_scale), resamp)
        for fr in cycle_frames
    ]

    if soft_alpha:
        webp_path = os.path.join(out_dir, f"{prefix}_transparent.webp")
        up_frames[0].save(
            webp_path,
            save_all=True,
            append_images=up_frames[1:],
            duration=durations_ms,
            loop=0,
            lossless=False,
            quality=92,
            method=4,
        )
        paths["transparent_webp"] = webp_path
        apng_path = os.path.join(out_dir, f"{prefix}_transparent_apng.png")
        up_frames[0].save(
            apng_path,
            save_all=True,
            append_images=up_frames[1:],
            duration=durations_ms,
            loop=0,
            disposal=1,
        )
        paths["transparent_apng"] = apng_path

    dark_bg = (14, 20, 32, 255)
    dark_list = []
    for up in up_frames:
        bg = Image.new("RGBA", up.size, dark_bg)
        bg.alpha_composite(up)
        dark_list.append(bg.convert("P", palette=Image.Palette.ADAPTIVE, colors=255))
    dark_gif = os.path.join(out_dir, f"{prefix}_dark.gif")
    dark_list[0].save(dark_gif, save_all=True, append_images=dark_list[1:], duration=gif_durations_ms, loop=0, optimize=False)
    paths["dark_gif"] = dark_gif

    light_bg = (232, 238, 242, 255)
    light_list = []
    for up in up_frames:
        bg = Image.new("RGBA", up.size, light_bg)
        bg.alpha_composite(up)
        light_list.append(bg.convert("P", palette=Image.Palette.ADAPTIVE, colors=255))
    light_gif = os.path.join(out_dir, f"{prefix}_light.gif")
    light_list[0].save(light_gif, save_all=True, append_images=light_list[1:], duration=gif_durations_ms, loop=0, optimize=False)
    paths["light_gif"] = light_gif

    trans_list = []
    for up in up_frames:
        alpha = up.getchannel("A")
        p_im = up.convert("RGB").convert("P", palette=Image.Palette.ADAPTIVE, colors=255)
        mask = Image.eval(alpha, lambda a: 255 if a < 128 else 0)
        p_im.paste(255, mask)
        trans_list.append(p_im)
    trans_gif = os.path.join(out_dir, f"{prefix}_transparent.gif")
    trans_list[0].save(
        trans_gif,
        save_all=True,
        append_images=trans_list[1:],
        duration=gif_durations_ms,
        loop=0,
        transparency=255,
        disposal=2,
        optimize=False,
    )
    paths["transparent_gif"] = trans_gif

    cols = min(6, len(cycle_frames))
    rows = math.ceil(len(cycle_frames) / cols)
    cell = size * preview_scale
    qa_w = cols * cell
    qa_h = (rows + 1) * cell
    contact = Image.new("RGBA", (qa_w, qa_h), dark_bg)
    tile = Image.new("RGBA", (24, 24), (34, 46, 66, 255))
    for corner in (0, 12):
        tile.paste((20, 28, 42, 255), (corner, 12 - corner, corner + 12, 24 - corner))
    for y in range(0, rows * cell, 24):
        for x in range(0, qa_w, 24):
            contact.paste(tile, (x, y))
    for i, fr in enumerate(cycle_frames):
        r, c = divmod(i, cols)
        contact.alpha_composite(fr.resize((cell, cell), Image.Resampling.NEAREST), (c * cell, r * cell))

    for c in range(cols):
        idx = int(round(c * (len(cycle_frames) - 1) / max(1, cols - 1)))
        solid = (238, 242, 246, 255) if (c % 2 == 0) else (10, 14, 22, 255)
        tile = Image.new("RGBA", (cell, cell), solid)
        tile.alpha_composite(cycle_frames[idx].resize((cell, cell), Image.Resampling.NEAREST))
        contact.paste(tile, (c * cell, rows * cell))

    contact_path = os.path.join(out_dir, f"{prefix}_qa_contact.png")
    contact.save(contact_path)
    paths["qa_contact"] = contact_path
    return paths


def measure_edge_spill(frames: list[Image.Image], key_kind: str) -> dict:
    """Measure residual key-channel spill within 2px of transparent edge (QA metric)."""
    if key_kind == "other":
        return {"key_family": "other", "opaque_pixels": 0, "edge_e16": 0, "strong_e64": 0}
    opaque = 0
    edge_e16 = 0
    strong_e64 = 0
    for fr in frames:
        alpha = fr.getchannel("A")
        trans = alpha.point(lambda a: 0 if a else 255)
        near = dilate(trans, 2)
        if HAS_NUMPY:
            visible = np.asarray(alpha) > 0
            ex = array_excess(np.asarray(fr)[visible, :3].astype(np.int16), key_kind)
            opaque += len(ex)
            strong_e64 += int(np.count_nonzero(ex >= 64))
            edge_e16 += int(np.count_nonzero((ex >= 16) & (np.asarray(near)[visible] > 0)))
        else:
            px = fr.load()
            edge = near.load()
            for xy in masked_xy(ImageOps.invert(trans)):
                r, g, b, _ = px[xy]
                ex = pixel_key_excess(r, g, b, key_kind)
                opaque += 1
                strong_e64 += ex >= 64
                edge_e16 += ex >= 16 and bool(edge[xy])
    return {
        "key_family": key_kind,
        "opaque_pixels": opaque,
        "edge_e16": edge_e16,
        "strong_e64": strong_e64,
    }


def save_atlases(args, sheet_path, sheet_size, durations):
    if args.atlas_format == "none":
        return {}
    size = args.size
    rect = {"x": 0, "y": 0, "w": size, "h": size}
    frames = {}
    cols = sheet_size[0] // size
    for i, duration in enumerate(durations):
        row, col = divmod(i, cols)
        frames[f"{args.prefix}_{i:04d}"] = {
            "frame": dict(rect, x=col * size, y=row * size),
            "rotated": False, "trimmed": False, "spriteSourceSize": rect,
            "sourceSize": {"w": size, "h": size}, "duration": duration,
        }
    meta = {
        "image": os.path.basename(sheet_path), "format": "RGBA8888",
        "size": {"w": sheet_size[0], "h": sheet_size[1]}, "scale": "1",
    }
    outputs = {}
    if args.atlas_format in ("aseprite", "both"):
        aseprite = dict(meta,
            frameTags=[{"name": args.mode, "from": 0, "to": len(frames) - 1, "direction": "forward"}],
            slices=[{"name": "origin", "color": "#0000ffff", "keys": [{
                "frame": 0, "bounds": rect, "pivot": {"x": size // 2, "y": size},
            }]}],
        )
        outputs["aseprite_atlas"] = f"{args.prefix}_atlas.json"
        with open(os.path.join(args.out_dir, outputs["aseprite_atlas"]), "w", encoding="utf-8") as f:
            json.dump({"frames": frames, "meta": aseprite}, f, indent=2)
    if args.atlas_format in ("phaser", "both"):
        for frame in frames.values():
            frame["pivot"] = {"x": 0.5, "y": 1.0}
        suffix = "phaser_atlas" if args.atlas_format == "both" else "atlas"
        outputs["phaser_atlas"] = f"{args.prefix}_{suffix}.json"
        with open(os.path.join(args.out_dir, outputs["phaser_atlas"]), "w", encoding="utf-8") as f:
            json.dump({"frames": frames, "meta": meta}, f, indent=2)
    return outputs


def main() -> None:
    ap = argparse.ArgumentParser(description="Extract crisp transparent pixel-art sprite sheets and GIFs from H3 videos.")
    ap.add_argument("video", help="Input MP4/WebM video path")
    ap.add_argument("out_dir", help="Output directory")
    ap.add_argument("--prefix", default="sprite", help="Output file prefix")
    ap.add_argument("--atlas-format", choices=["aseprite", "phaser", "both", "none"], default="aseprite")
    ap.add_argument("--style", choices=["pixel", "hd2d"], default="pixel", help="Output style: hard-edge pixel art or soft-alpha HD 2D")
    ap.add_argument("--mode", choices=["run", "walk", "idle", "attack", "manual"], default="run")
    ap.add_argument("--key-mode", choices=["auto", "flat", "ring"], default="auto", help="Keying strategy (auto detects pulse rings)")
    ap.add_argument("--size", type=int, default=64, help="Target square sprite size (default: 64)")
    ap.add_argument("--ref-meta", default=None, help="Reference *_meta.json to lock cross-action character scale")
    ap.add_argument("--fixed-scale", type=float, default=None, help="Optional explicit source-to-sprite scale cap for cross-action size lock")
    ap.add_argument("--frames", type=int, default=12, help="Output frame count, capped at the cycle length (default: 12)")
    ap.add_argument("--columns", type=int, default=0, help="Sprite sheet columns (0 = single strip)")
    ap.add_argument("--start", type=int, default=None, help="Manual start frame index (0-based)")
    ap.add_argument("--length", type=int, default=None, help="Manual cycle length in source frames")
    ap.add_argument("--min-len", type=int, default=None, help="Min cycle length for auto search")
    ap.add_argument("--max-len", type=int, default=None, help="Max cycle length for auto search")
    ap.add_argument("--proxy-max-dim", type=int, default=320, help="Max proxy dimension for fast cycle search")
    ap.add_argument("--work-max-dim", type=int, default=0, help="Max full-res keying dimension (0 = native source resolution)")
    ap.add_argument("--tol", type=int, default=80, help="Outer flood-fill L1 RGB tolerance (flat mode)")
    ap.add_argument("--pocket-tol", type=int, default=48, help="Enclosed gap L1 RGB tolerance (flat mode)")
    ap.add_argument("--max-pocket-area-ratio", type=float, default=.015,
                    help="Largest removable enclosed area as a fraction of the work frame (default: 0.015)")
    ap.add_argument("--despill-radius", type=int, default=3, help="Edge despill band radius in full-res source pixels")
    ap.add_argument("--despill-margin", type=int, default=4, help="Channel despill ceiling margin")
    ap.add_argument("--max-mad", type=float, default=22.0, help="Max border MAD allowed for flat-bg cycle search")
    ap.add_argument("--no-enclosed-holes", action="store_true", help="Disable enclosed background pocket removal")
    ap.add_argument("--emissive-rgb", default=None, help="Optional R,G,B color to extract emissive sheet")
    ap.add_argument("--emissive-tol", type=int, default=90, help="L1 RGB tolerance for emissive mask")
    args = ap.parse_args()

    is_manual = args.mode == "manual" or args.start is not None or args.length is not None
    if is_manual and (args.start is None or args.length is None):
        ap.error("Manual selection requires both --start and --length.")
    if is_manual and (args.start < 0 or args.length < 1):
        ap.error("--start must be nonnegative and --length must be positive.")
    if args.frames < 1 or args.size < 5 or args.proxy_max_dim < 1 or args.work_max_dim < 0:
        ap.error("Require --frames >= 1, --size >= 5, --proxy-max-dim >= 1 and --work-max-dim >= 0.")
    if any(limit is not None and limit <= 0 for limit in (args.min_len, args.max_len)):
        ap.error("--min-len and --max-len must be positive.")
    if not 0 <= args.max_pocket_area_ratio <= 1:
        ap.error("--max-pocket-area-ratio must be between 0 and 1.")
    if min(args.tol, args.pocket_tol, args.despill_radius, args.despill_margin, args.emissive_tol) < 0:
        ap.error("Tolerances and despill parameters must be nonnegative.")
    if not args.prefix or "/" in args.prefix or "\\" in args.prefix:
        ap.error("--prefix must be a filename without directory components.")
    emissive_rgb = None
    if args.emissive_rgb is not None:
        try:
            emissive_rgb = tuple(map(int, args.emissive_rgb.split(",")))
            if len(emissive_rgb) != 3 or not all(0 <= c <= 255 for c in emissive_rgb):
                raise ValueError
        except ValueError:
            ap.error("--emissive-rgb requires three comma-separated integers in [0, 255].")

    src_w, src_h, src_fps = probe_video(args.video)
    proxy_size = scaled_size(src_w, src_h, args.proxy_max_dim)
    work_w, work_h = scaled_size(src_w, src_h, args.work_max_dim)
    proxies, bg_rgbs, bg_mads = [], [], []
    max_clean_span = cur_span = 0
    for proxy in decode_frames(args.video, proxy_size):
        bg, mad = sample_border_bg(proxy)
        bg_rgbs.append(bg)
        bg_mads.append(mad)
        cur_span = cur_span + 1 if mad <= args.max_mad else 0
        max_clean_span = max(max_clean_span, cur_span)
        if not is_manual or not proxies:
            proxies.append(proxy)
    total_frames = len(bg_rgbs)
    if not total_frames:
        ap.error("No video frames decoded.")
    clean_count = sum(m <= args.max_mad for m in bg_mads)
    if is_manual:
        start, length = args.start, args.length
        if start + length > total_frames:
            ap.error(f"Cycle [{start}, {start + length}) exceeds {total_frames} frames.")
        idxs = sampled_indices(start, length, args.frames)
        unstable = any(bg_mads[i] > args.max_mad for i in idxs)
        search_info = {"strategy": "manual"}
    else:
        unstable = max_clean_span < (args.min_len or 16) + 2

    effective_key_mode = args.key_mode
    if effective_key_mode == "auto":
        effective_key_mode = "ring" if unstable and classify_key_family(bg_rgbs[0])[0] != "magenta" else "flat"

    shared = dict(enclosed_holes=not args.no_enclosed_holes, max_pocket_area_ratio=args.max_pocket_area_ratio)
    flat = dict(shared, tol=args.tol, pocket_tol=args.pocket_tol)
    if effective_key_mode == "ring":
        # Learn frame-zero colors from the proxy even if frame zero was not selected.
        reference = adaptive_chroma_key(proxies[0], **flat, despill_radius=0)[0]
        keyer = outline_sealed_ring_key
        key_options = dict(shared, fg_neutral_bins=learn_frame0_neutral_fg_bins(reference))
    else:
        keyer, key_options = adaptive_chroma_key, flat

    if not is_manual:
        for i, proxy in enumerate(proxies):
            proxies[i] = keyer(proxy, **key_options, despill_radius=0)[0]
        search_mads = [0.0] * total_frames if effective_key_mode == "ring" else bg_mads
        found = find_cycle(proxies, search_mads, args.mode, args.min_len, args.max_len, args.max_mad)
        if found is None:
            ap.error(f"Auto cycle search failed on {total_frames} frames. Retry with --mode manual --start S --length L.")
        start, length, search_info = found
        search_info.update(strategy=f"auto:{args.mode}", proxy_size=list(proxy_size))
        idxs = sampled_indices(start, length, args.frames)
    del proxies
    if len(idxs) < args.frames:
        print(f"Short cycle: using {len(idxs)} distinct source frames instead of {args.frames}.", file=sys.stderr)

    selected_keyed, selected_key_kinds, emissive = [], [], []
    soft_alpha = args.style == "hd2d"
    for raw in decode_frames(args.video, (work_w, work_h), idxs):
        rgba, frame_bg, _ = keyer(raw, **key_options, despill_radius=args.despill_radius,
                                   despill_margin=args.despill_margin, soft_alpha=soft_alpha)
        selected_keyed.append(rgba)
        selected_key_kinds.append(classify_key_family(frame_bg)[0])
        if emissive_rgb is not None:
            emissive.append(emissive_frame(raw, rgba, emissive_rgb, args.emissive_tol))

    fixed_scale = args.fixed_scale
    if args.ref_meta is not None:
        with open(args.ref_meta, encoding="utf-8") as rf:
            ref_data = json.load(rf)
        ref_anchor = ref_data.get("anchor", {})
        if "scale" in ref_anchor:
            ref_scale = float(ref_anchor["scale"])
        else:
            rb = ref_anchor["union_bbox_work"]
            rs = ref_anchor["scaled_size"]
            ref_scale = rs[1] / max(1, rb[3] - rb[1])
        fixed_scale = ref_scale if fixed_scale is None else min(fixed_scale, ref_scale)
    if fixed_scale is not None and fixed_scale <= 0:
        ap.error("--fixed-scale / --ref-meta scale must be positive.")

    dominant_key_kind = collections.Counter(selected_key_kinds).most_common(1)[0][0]
    cycle_frames, anchor_info = normalize_pixel_frames(
        selected_keyed,
        target=args.size,
        post_despill_kind=dominant_key_kind if effective_key_mode == "flat" else "other",
        soft_alpha=(args.style == "hd2d"),
        fixed_scale=fixed_scale,
    )
    spill_qa = measure_edge_spill(cycle_frames, dominant_key_kind)

    r_vals = [c[0] for c in bg_rgbs]
    g_vals = [c[1] for c in bg_rgbs]
    b_vals = [c[2] for c in bg_rgbs]
    bg_drift = {
        "key_mode_used": effective_key_mode,
        "dominant_key_family": dominant_key_kind,
        "frame_0_rgb": list(bg_rgbs[0]),
        "frame_last_rgb": list(bg_rgbs[-1]),
        "rgb_range": [
            [min(r_vals), max(r_vals)],
            [min(g_vals), max(g_vals)],
            [min(b_vals), max(b_vals)],
        ],
        "max_channel_swing": max(max(r_vals) - min(r_vals), max(g_vals) - min(g_vals), max(b_vals) - min(b_vals)),
        "max_border_mad": round(max(bg_mads), 2),
        "clean_frames_under_max_mad": clean_count,
        "cycle_max_border_mad": round(max(bg_mads[i] for i in idxs), 2),
    }

    os.makedirs(args.out_dir, exist_ok=True)
    cols = args.columns if args.columns > 0 else len(idxs)
    rows = math.ceil(len(idxs) / cols)
    sheet = Image.new("RGBA", (args.size * cols, args.size * rows), (0, 0, 0, 0))
    for i, fr in enumerate(cycle_frames):
        r, c = divmod(i, cols)
        sheet.paste(fr, (c * args.size, r * args.size))
    sheet_path = os.path.join(args.out_dir, f"{args.prefix}_{args.size}x{args.size}_rgba.png")
    sheet.save(sheet_path)

    em_path = None
    if emissive:
        em_frames = normalize_emissive(emissive, cycle_frames, anchor_info, soft_alpha)
        em_sheet = Image.new("RGBA", (args.size * cols, args.size * rows), (0, 0, 0, 0))
        for i, fr in enumerate(em_frames):
            r, c = divmod(i, cols)
            em_sheet.paste(fr, (c * args.size, r * args.size))
        em_path = os.path.join(args.out_dir, f"{args.prefix}_{args.size}x{args.size}_emissive.png")
        em_sheet.save(em_path)

    cycle_ms = length * 1000.0 / src_fps
    durations_ms = frame_durations(idxs, start + length, src_fps)
    gif_ms = frame_durations(idxs, start + length, src_fps, tick_ms=10)
    preview_paths = save_gifs_and_contacts(
        cycle_frames, durations_ms, args.out_dir, args.prefix, args.size, gif_ms, soft_alpha=soft_alpha
    )
    atlases = save_atlases(args, sheet_path, sheet.size, durations_ms)

    meta = {
        "source_video": os.path.basename(args.video),
        "source_size": [src_w, src_h],
        "keying_work_size": [work_w, work_h],
        "source_fps": round(src_fps, 4),
        "total_decoded_frames": total_frames,
        "sprite_size": [args.size, args.size],
        "grid": {"columns": cols, "rows": rows, "frames": len(idxs)},
        "cycle": {
            "start_frame": start,
            "length_frames": length,
            "source_frame_indices": idxs,
            "cycle_duration_ms": round(cycle_ms, 2),
            "frame_durations_ms": durations_ms,
            "gif_frame_durations_ms": gif_ms,
            "gif_total_ms": sum(gif_ms),
            "search": search_info,
        },
        "background_drift": bg_drift,
        "spill_qa": spill_qa,
        "anchor": anchor_info,
        "outputs": {
            "rgba_sheet": os.path.basename(sheet_path),
            "emissive_sheet": os.path.basename(em_path) if em_path else None,
            **{k: os.path.basename(v) for k, v in preview_paths.items()},
            **atlases,
        },
    }
    meta_path = os.path.join(args.out_dir, f"{args.prefix}_meta.json")
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"ERROR: {exc}")
