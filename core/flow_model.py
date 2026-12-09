# -*- coding: utf-8 -*-
"""The flow model behind the magnifying glass (numpy only, no QGIS).

The glass looks at the flow itself, so the water is not stopped in the
hollows of the DEM: as in the stream formation of Quick Landscape Analysis
Explorer (QLAE, terrain/valley_flow.py), hollows are taken to drain by ways
the DEM does not show.

* The DEM is weakly smoothed as in Forestry Operations Lite (FOL) 2.0
  (within +-0.0001 m of each height), so flats made by the height steps of
  the data drain, while closed hollows stay.
* Its hollows are then filled (priority flood with a tiny rise across flats,
  Barnes et al. 2014), as in QLAE.
* How much of each cell's water reaches the band: multiple flow direction
  (MFD, Holmgren 1994, as QLAE) on the filled DEM.
* When it gets there: D8 on the filled DEM, with FOL's travel time per cell
  from slope and a velocity coefficient.
* A triangular design storm, time-area routing and a Clark linear reservoir,
  as FOL.

On top of that the glass tells the points that hinder the flow: hollows of
the smoothed DEM (D8 ends there) whose water reaches the band only by
passing them. They are counted, with the water passing them that the
values include.

The grid is a numpy array with a north-up geotransform (no rotation).
"""

import heapq
import math

import numpy as np

# The same weak smoothing as FOL 2.0 (FLOW_DEM_SMOOTHING).
SMOOTHING = {"half_band_m": 0.0001, "sigma": 1.0, "iterations": 40}
# Rise across flats and filled hollows [m], so they drain (as QLAE).
FLAT_RISE = 1e-4
# MFD: shares of (drop / distance) ^ convergence (as QLAE).
MFD_CONVERGENCE = 5.0
# A cell is drawn in the catchment when at least this share of its water
# reaches the band.
CATCHMENT_SHARE = 0.5
# The same Clark storage factor as FOL 2.0 (FLOW_ROUTING_OPTIONS).
CLARK_K = 0.75
# The same canopy coefficients as FOL 2.0 (FLOW_CANOPY_COEFFICIENTS).
CANOPY = {
    "c_forest": 0.15, "c_bare": 0.55,
    "v_forest": 0.30, "v_bare": 0.60,
    "cs_forest": 10.0, "cs_bare": 3.0,
}
# The band is never thinner than this across the slope: a D8 step on the
# diagonal must not jump over it.
MIN_BAND_DEPTH_M = 1.0
# How far the DEM is smoothed when the band follows the contour [m]: a sixth
# of the band's width, within these bounds (see contour_radius).
CONTOUR_RADIUS_MIN_M = 5.0
CONTOUR_RADIUS_MAX_M = 25.0

# D8 codes as in FOL: E=1, SE=2, S=4, SW=8, W=16, NW=32, N=64, NE=128.
_D8 = [
    (-1, -1, 32, 1.4142), (-1, 0, 64, 1.0), (-1, 1, 128, 1.4142),
    (0, -1, 16, 1.0), (0, 1, 1, 1.0),
    (1, -1, 8, 1.4142), (1, 0, 4, 1.0), (1, 1, 2, 1.4142),
]
_DIAGONAL_CODES = (2, 8, 32, 128)
_OFFSET = {code: (dr, dc) for dr, dc, code, _ in _D8}


class Cancelled(Exception):
    """Raised when the preparation is stopped."""


# ── smoothing, directions and travel time (as FOL) ─────────────────────────

def _gaussian(a, sigma=1.0, truncate=4.0):
    """Gaussian filter with edge replication (scipy.ndimage.gaussian_filter
    with mode="nearest", written with numpy so scipy is not needed)."""
    radius = int(truncate * sigma + 0.5)
    x = np.arange(-radius, radius + 1, dtype=np.float64)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= kernel.sum()
    out = np.asarray(a, dtype=np.float64)
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (radius, radius)
        padded = np.pad(out, pad, mode="edge")
        acc = np.zeros(out.shape, dtype=np.float64)
        length = out.shape[axis]
        for i, weight in enumerate(kernel):
            index = [slice(None), slice(None)]
            index[axis] = slice(i, i + length)
            acc += weight * padded[tuple(index)]
        out = acc
    return out


def smooth_quantization(dem, half_band_m=0.0001, sigma=1.0, iterations=40,
                        check=None):
    """Smooth the DEM only within +-half_band_m of each height (FOL 2.0).

    Flats of equal height get tiny differences so D8 flows through them;
    closed hollows stay. NaN (NoData) stays NaN.
    """
    valid = np.isfinite(dem)
    lo = dem - half_band_m
    hi = dem + half_band_m
    weight = _gaussian(valid.astype(np.float64), sigma)
    z = np.asarray(dem, dtype=np.float64).copy()
    with np.errstate(invalid="ignore", divide="ignore"):
        for _ in range(iterations):
            if check is not None:
                check()
            num = _gaussian(np.where(valid, z, 0.0), sigma)
            z = np.clip(num / weight, lo, hi)
    z[~valid] = np.nan
    return z


def d8_flow_direction(dem):
    """Steepest-descent D8 code per cell; 0 for flats, hollows and NoData."""
    rows, cols = dem.shape
    flow_dir = np.zeros((rows, cols), dtype=np.int16)
    max_slope = np.full((rows, cols), -np.inf)
    pad = np.pad(dem, 1, constant_values=np.nan)
    center = pad[1:-1, 1:-1]
    valid = ~np.isnan(center)
    with np.errstate(invalid="ignore"):
        for dr, dc, code, dist in _D8:
            nb = pad[1 + dr: rows + 1 + dr, 1 + dc: cols + 1 + dc]
            slope = (center - nb) / dist
            mask = valid & ~np.isnan(nb) & (slope > max_slope)
            flow_dir[mask] = code
            max_slope[mask] = slope[mask]
    flow_dir[valid & (max_slope <= 0)] = 0
    return flow_dir


def travel_time(dem, flow_dir, cell_size, velocity_coef):
    """Local travel time [h] per cell (FOL compute_travel_time)."""
    pad = np.pad(dem, 1, mode="edge")
    dzdx = (pad[1:-1, 2:] - pad[1:-1, :-2]) / (2.0 * cell_size)
    dzdy = (pad[2:, 1:-1] - pad[:-2, 1:-1]) / (2.0 * cell_size)
    with np.errstate(invalid="ignore"):
        tan_slope = np.maximum(np.sqrt(dzdx ** 2 + dzdy ** 2), 0.001)
        velocity = velocity_coef * tan_slope ** 0.5
        dist = np.where(np.isin(flow_dir, _DIAGONAL_CODES),
                        cell_size * 1.4142, cell_size)
        local_tt = dist / velocity / 3600.0
    local_tt[np.isnan(dem)] = np.nan
    return local_tt


def canopy_coefficients(dem, dsm, runoff_coef, velocity_coef):
    """Runoff and velocity coefficients from canopy height (FOL 2.0).

    Returns (c, v, mode): c and v are grids, or the given scalars when no DSM
    cell is usable; mode is "manual", "dsm" or "mixed" as in FOL.
    """
    dem_valid = np.isfinite(dem)
    if dsm is None:
        return float(runoff_coef), float(velocity_coef), "manual"
    with np.errstate(invalid="ignore"):
        cs = dsm - dem
    dsm_valid = dem_valid & np.isfinite(dsm) & np.isfinite(cs)
    n_dsm = int(np.count_nonzero(dsm_valid))
    if not n_dsm:
        return float(runoff_coef), float(velocity_coef), "manual"
    k = CANOPY
    cs = np.where(dsm_valid, cs, k["cs_bare"])
    cs = np.clip(cs, k["cs_bare"], k["cs_forest"])
    t = (cs - k["cs_bare"]) / max(k["cs_forest"] - k["cs_bare"], 1e-6)
    c = k["c_bare"] + t * (k["c_forest"] - k["c_bare"])
    v = k["v_bare"] + t * (k["v_forest"] - k["v_bare"])
    c = np.where(dsm_valid, c, runoff_coef).astype(np.float32)
    v = np.where(dsm_valid, v, velocity_coef).astype(np.float32)
    mode = "dsm" if n_dsm == int(np.count_nonzero(dem_valid)) else "mixed"
    return c, v, mode


def triangular_hyetograph(total_mm, duration_h, i_peak_mmh, peak_frac=0.4,
                          n_sub=60, tail_mmh=1.0):
    """The design storm of FOL 2.0: a triangle of height i_peak and area
    total_mm (with a 1 mm/h tail when the triangle ends early).

    Returns (edges, intensity): intensity[k] [mm/h] holds in
    [edges[k], edges[k + 1]).
    """
    dur = max(float(duration_h), 1e-3)
    tot = max(float(total_mm), 0.0)
    i_mean = tot / dur
    ipk = max(float(i_peak_mmh), 1e-6)
    base = min(dur, 2.0 * tot / ipk) if ipk > 0 else dur
    base = max(base, 1e-3)
    ipk_eff = 2.0 * tot / base
    if ipk_eff < i_mean:
        ipk_eff = 2.0 * i_mean
        base = min(dur, 2.0 * tot / max(ipk_eff, 1e-9))
    i_tail = 0.0
    tail_req = max(float(tail_mmh), 0.0)
    if base < dur - 1e-9 and 0.0 < tail_req < i_mean:
        denom = 0.5 * ipk_eff - tail_req
        if denom > 1e-9:
            base_t = (tot - tail_req * dur) / denom
            if 1e-3 < base_t < dur:
                base = base_t
                i_tail = tail_req
    tp = peak_frac * base
    edges = np.linspace(0.0, dur, n_sub + 1)
    ctr = 0.5 * (edges[:-1] + edges[1:])
    up = ipk_eff * (ctr / max(tp, 1e-9))
    down = ipk_eff * (1.0 - (ctr - tp) / max(base - tp, 1e-9))
    inten = np.where(ctr <= tp, up, down)
    inten = np.where(ctr <= base, inten, i_tail)
    return edges, np.clip(inten, 0.0, None).astype(np.float64)


# ── filled DEM and MFD (as QLAE's valley flow) ─────────────────────────────

def fill_depressions(dem, check=None):
    """The DEM with its hollows filled (NaN stays NaN): cells are taken from
    the edge of the data inwards, the lowest first, and a cell no higher
    than the one it is reached from is raised just above it (FLAT_RISE), so
    every cell has a lower neighbour on its way to the edge."""
    rows, cols = dem.shape
    filled = np.asarray(dem, dtype=np.float64).ravel().copy()
    valid = np.isfinite(filled)
    done = ~valid
    start = np.flatnonzero(_edge_cells(valid.reshape(rows, cols)).ravel())
    heap = list(zip(filled[start].tolist(), start.tolist()))
    heapq.heapify(heap)
    done[start] = True
    offsets = [dr * cols + dc for dr, dc, _code, _dist in _D8]
    col_steps = [dc for _dr, dc, _code, _dist in _D8]
    pop, push = heapq.heappop, heapq.heappush
    values = filled.tolist()
    done_list = done.tolist()
    total = len(values)
    count = 0
    while heap:
        level, cell = pop(heap)
        count += 1
        if check is not None and not count % 200000:
            check()
        column = cell % cols
        for offset, step in zip(offsets, col_steps):
            other = cell + offset
            if other < 0 or other >= total or not 0 <= column + step < cols:
                continue
            if done_list[other]:
                continue
            done_list[other] = True
            height = values[other]
            if height <= level:
                height = level + FLAT_RISE
                values[other] = height
            push(heap, (height, other))
    out = np.array(values, dtype=np.float64).reshape(rows, cols)
    out[~valid.reshape(rows, cols)] = np.nan
    return out


def mfd_weights(dem, cell_size, convergence=MFD_CONVERGENCE):
    """The share of each cell's water given to each of its eight neighbours
    (in the order of _D8): to every lower one, in shares of
    (drop / distance) ^ convergence (Holmgren 1994). Shape (8, cells)."""
    rows, cols = dem.shape
    pad = np.pad(dem, 1, constant_values=np.nan)
    weights = np.zeros((8, dem.size), dtype=np.float32)
    with np.errstate(invalid="ignore"):
        for k, (dr, dc, _code, dist) in enumerate(_D8):
            other = pad[1 + dr: rows + 1 + dr, 1 + dc: cols + 1 + dc]
            drop = np.nan_to_num((dem - other) / (cell_size * dist), nan=0.0)
            weights[k] = (np.where(drop > 0, drop, 0.0)
                          ** convergence).ravel()
    total = weights.sum(axis=0)
    gives = total > 0
    weights[:, gives] /= total[gives]
    return weights


# ── graph helpers ───────────────────────────────────────────────────────────

def _receivers(flow_dir, valid):
    """Flat index of the D8 receiver of each cell, -1 where there is none."""
    rows, cols = flow_dir.shape
    index = np.arange(rows * cols, dtype=np.int64).reshape(rows, cols)
    down = np.full(rows * cols, -1, dtype=np.int64)
    for code, (dr, dc) in _OFFSET.items():
        mask = (flow_dir == code) & valid
        down[index[mask]] = index[mask] + dr * cols + dc
    return down


def _accumulate_to_end(values, down, check=None, max_rounds=64):
    """Sum of values along each downstream path, the cell itself included
    (pointer jumping: log2 of the longest path rounds)."""
    total = values.astype(np.float64).copy()
    nxt = down.copy()
    for _ in range(max_rounds):
        if check is not None:
            check()
        idx = np.nonzero(nxt >= 0)[0]
        if not idx.size:
            return total
        target = nxt[idx]
        new_total = total[idx] + total[target]
        new_next = nxt[target]
        total[idx] = new_total
        nxt[idx] = new_next
    raise RuntimeError("The flow paths did not end (a loop in the flow).")


def _terminal_of(down, check=None, max_rounds=64):
    """The last cell of each cell's downstream path."""
    n = down.size
    ptr = np.where(down >= 0, down, np.arange(n, dtype=np.int64))
    for _ in range(max_rounds):
        if check is not None:
            check()
        nxt = ptr[ptr]
        if np.array_equal(nxt, ptr):
            return ptr
        ptr = nxt
    raise RuntimeError("The flow paths did not end (a loop in the flow).")


def _donor_index(down):
    """Upstream neighbours of each cell as (offsets, donors)."""
    n = down.size
    src = np.nonzero(down >= 0)[0]
    dst = down[src]
    order = np.argsort(dst, kind="stable")
    donors = src[order]
    counts = np.bincount(dst, minlength=n)
    offsets = np.zeros(n + 1, dtype=np.int64)
    np.cumsum(counts, out=offsets[1:])
    return offsets, donors


def _upstream_levels(offsets, donors, seeds, n):
    """Cells upstream of the seeds, level by level.

    Returns (levels, receivers): levels[0] are the seeds; each cell of
    levels[k] (k >= 1) flows into receivers[k] (a cell of levels[k - 1]).
    """
    visited = np.zeros(n, dtype=bool)
    seeds = np.unique(np.asarray(seeds, dtype=np.int64))
    visited[seeds] = True
    levels = [seeds]
    receivers = [np.full(seeds.size, -1, dtype=np.int64)]
    frontier = seeds
    while frontier.size:
        starts = offsets[frontier]
        counts = offsets[frontier + 1] - starts
        total = int(counts.sum())
        if not total:
            break
        owner = np.repeat(np.arange(frontier.size), counts)
        first = np.cumsum(counts) - counts
        pos = np.arange(total) + np.repeat(starts - first, counts)
        cand = donors[pos]
        recv = frontier[owner]
        keep = ~visited[cand]
        cand = cand[keep]
        recv = recv[keep]
        if not cand.size:
            break
        visited[cand] = True
        levels.append(cand)
        receivers.append(recv)
        frontier = cand
    return levels, receivers


def _neighbour_pairs(rows, cols):
    """Index blocks (a, b) of every pair of 8-neighbours, each pair once."""
    index = np.arange(rows * cols, dtype=np.int64).reshape(rows, cols)
    for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
        h = rows - dr
        if dc >= 0:
            a = index[0:h, 0:cols - dc]
            b = index[dr:dr + h, dc:cols]
        else:
            a = index[0:h, -dc:cols]
            b = index[dr:dr + h, 0:cols + dc]
        yield a.ravel(), b.ravel()


def _edge_cells(valid):
    """Valid cells on the grid border or next to NoData."""
    rows, cols = valid.shape
    pad = np.pad(valid, 1, constant_values=False)
    touch = np.zeros_like(valid)
    for dr, dc, _code, _dist in _D8:
        touch |= ~pad[1 + dr: rows + 1 + dr, 1 + dc: cols + 1 + dc]
    return valid & touch


# ── the band's centre line ─────────────────────────────────────────────────

def contour_radius(width_m, cell):
    """How far the DEM is smoothed when the band follows the contour: the
    wider the band, the gentler its bends (small hollows and bumps of the
    ground do not bend it)."""
    return max(CONTOUR_RADIUS_MIN_M, 3.0 * cell,
               min(width_m / 6.0, CONTOUR_RADIUS_MAX_M))


def straight_line(x, y, angle, width_m):
    """The centre line of a straight band: width_m long, (x, y) in its
    middle, at angle [rad, from east, counter-clockwise]."""
    hx, hy = math.cos(angle) * width_m / 2.0, math.sin(angle) * width_m / 2.0
    return [(x - hx, y - hy), (x + hx, y + hy)]


def line_length(line):
    return float(sum(math.hypot(b[0] - a[0], b[1] - a[1])
                     for a, b in zip(line[:-1], line[1:])))


def locate_on_line(line, x, y):
    """(distance, along, point): the point of line nearest to (x, y), its
    distance from (x, y) and how far along the line it is."""
    best = None
    walked = 0.0
    for a, b in zip(line[:-1], line[1:]):
        vx, vy = b[0] - a[0], b[1] - a[1]
        length2 = vx * vx + vy * vy
        f = 0.0
        if length2 > 0.0:
            f = min(1.0, max(0.0, ((x - a[0]) * vx + (y - a[1]) * vy)
                             / length2))
        px, py = a[0] + vx * f, a[1] + vy * f
        dist = math.hypot(x - px, y - py)
        if best is None or dist < best[0]:
            best = (dist, walked + f * math.sqrt(length2), (px, py))
        walked += math.sqrt(length2)
    return best


def line_substring(line, start, end):
    """The part of line from `start` to `end` along it (clamped to the
    line), as a list of (x, y)."""
    out = []
    walked = 0.0
    for a, b in zip(line[:-1], line[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        lo, hi = walked, walked + length
        walked = hi
        if length <= 0.0 or hi < start or lo > end:
            continue
        f0 = max(0.0, (start - lo) / length)
        f1 = min(1.0, (end - lo) / length)
        p0 = (a[0] + (b[0] - a[0]) * f0, a[1] + (b[1] - a[1]) * f0)
        p1 = (a[0] + (b[0] - a[0]) * f1, a[1] + (b[1] - a[1]) * f1)
        if not out:
            out.append(p0)
        out.append(p1)
    return out


def line_angle(line):
    """The mean direction of line [rad, from east, counter-clockwise]: the
    segments' directions averaged by their lengths."""
    dx = sum(b[0] - a[0] for a, b in zip(line[:-1], line[1:]))
    dy = sum(b[1] - a[1] for a, b in zip(line[:-1], line[1:]))
    return math.atan2(dy, dx)


def line_outline(line, half):
    """A polygon `half` to each side of line, for drawing."""
    pts = [p for i, p in enumerate(line)
           if i == 0 or math.hypot(p[0] - line[i - 1][0],
                                   p[1] - line[i - 1][1]) > 0.0]
    if len(pts) < 2:
        return []
    normals = []
    for a, b in zip(pts[:-1], pts[1:]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        normals.append((-(b[1] - a[1]) / length, (b[0] - a[0]) / length))
    left, right = [], []
    for i, p in enumerate(pts):
        n0 = normals[max(i - 1, 0)]
        n1 = normals[min(i, len(normals) - 1)]
        nx, ny = n0[0] + n1[0], n0[1] + n1[1]
        norm = math.hypot(nx, ny)
        if norm < 1e-9:
            nx, ny = n1
        else:
            nx, ny = nx / norm, ny / norm
        # Mitred, but never more than twice as far at a sharp bend.
        cos_half = max(nx * n1[0] + ny * n1[1], 0.5)
        k = half / cos_half
        left.append((p[0] + nx * k, p[1] + ny * k))
        right.append((p[0] - nx * k, p[1] - ny * k))
    return left + right[::-1]


# ── the model ──────────────────────────────────────────────────────────────

class FlowModel:
    """Everything needed to answer point questions quickly.

    Build it once (it can take a while on a large grid), then call measure()
    for each band.
    """

    def __init__(self, dem, gt, crs_wkt, runoff_coef=0.8, velocity_coef=0.3,
                 dsm=None, progress=None, check=None):
        self.gt = tuple(float(v) for v in gt)
        if abs(self.gt[2]) > 1e-12 or abs(self.gt[4]) > 1e-12:
            raise ValueError("Rotated grids are not supported.")
        self.crs_wkt = crs_wkt
        self.cell = abs(self.gt[1])
        self.cell_area = abs(self.gt[1] * self.gt[5])
        self.shape = dem.shape
        self.n = dem.size
        self._check = check or (lambda: None)
        self._progress = progress or (lambda frac, stage: None)

        self._progress(0.0, "smooth")
        dem = np.asarray(dem, dtype=np.float64)
        self.valid = np.isfinite(dem)
        if not self.valid.any():
            raise ValueError("The DEM has no valid cells.")
        self.z = smooth_quantization(dem, check=self._check, **SMOOTHING)
        self._progress(0.2, "directions")
        # D8 on the smoothed DEM, hollows kept: only to tell the points that
        # hinder the flow.
        self.flow_dir = d8_flow_direction(self.z)
        valid_flat = self.valid.ravel()
        self.down = _receivers(self.flow_dir, self.valid)
        self.edge = _edge_cells(self.valid).ravel()
        self.offsets, self.donors = _donor_index(self.down)
        self.term = _terminal_of(self.down, self._check)
        c, v, self.coef_mode = canopy_coefficients(
            dem, dsm, runoff_coef, velocity_coef)
        self.c = (np.full(self.shape, c, dtype=np.float32)
                  if np.isscalar(c) else c)
        self.v = (np.full(self.shape, v, dtype=np.float32)
                  if np.isscalar(v) else v)
        self._c_flat = self.c.ravel().astype(np.float64)

        self._progress(0.35, "fill")
        self.zf = fill_depressions(self.z, self._check)
        self._check()
        self._progress(0.7, "routing")
        flow_dir_f = d8_flow_direction(self.zf)
        self.down_f = _receivers(flow_dir_f, self.valid)
        self.local_tt = travel_time(self.zf, flow_dir_f, self.cell, self.v)
        self._tt_flat = np.where(valid_flat, self.local_tt.ravel(),
                                 np.nan).astype(np.float64)
        # Speed [m/h] of the water in each cell, for a step to any of the
        # eight neighbours (the travel time above is for the D8 step).
        with np.errstate(invalid="ignore", divide="ignore"):
            self._speed = (np.where(np.isin(flow_dir_f, _DIAGONAL_CODES),
                                    self.cell * 1.4142, self.cell)
                           / self.local_tt).ravel()
        self._k_dist = np.array([self.cell * dist for *_r, dist in _D8])
        self._check()
        self._progress(0.85, "shares")
        self.mfd = mfd_weights(self.zf, self.cell)
        cols = self.shape[1]
        self._k_off = np.array([dr * cols + dc for dr, dc, *_r in _D8],
                               dtype=np.int64)
        self._levels()
        self._progress(0.92, "throughput")
        self._throughput()
        self._progress(1.0, "done")

    # ── order of the flow (MFD) ──

    def _donors_of(self, cells):
        """(donor, k) pairs: donor gives to one of cells in direction k."""
        donors, ks = [], []
        for k in range(8):
            j = cells - self._k_off[k]
            j = j[(j >= 0) & (j < self.n)]
            j = j[self.mfd[k, j] > 0]
            donors.append(j)
            ks.append(np.full(j.size, k, dtype=np.int8))
        return np.concatenate(donors), np.concatenate(ks)

    def _levels(self):
        """self.level: the number of steps of the longest MFD path from
        each cell down to where the water leaves (0 there). Every receiver
        of a cell has a lower level, so cells can be taken level by level:
        upwards when a cell needs its receivers, downwards when it needs
        what it is given."""
        n = self.n
        pending = np.count_nonzero(self.mfd > 0, axis=0).astype(np.int32)
        level = np.full(n, -1, dtype=np.int32)
        frontier = np.flatnonzero(self.valid.ravel() & (pending == 0))
        step = 0
        while frontier.size:
            self._check()
            level[frontier] = step
            donors, _k = self._donors_of(frontier)
            np.subtract.at(pending, donors, 1)
            donors = np.unique(donors)
            frontier = donors[pending[donors] == 0]
            step += 1
        self.level = level

    def _throughput(self):
        """self.through: the water [runoff coefficient x m2] going through
        each cell (MFD on the filled DEM), its own included."""
        through = np.where(self.valid.ravel(),
                           self._c_flat * self.cell_area, 0.0)
        order = np.argsort(self.level, kind="stable")
        order = order[self.level[order] >= 1]
        if order.size:
            levels = self.level[order]
            cuts = np.flatnonzero(np.diff(levels)) + 1
            for cells in reversed(np.split(order, cuts)):
                self._check()
                for k in range(8):
                    w = self.mfd[k, cells]
                    gives = w > 0
                    if gives.any():
                        g = cells[gives]
                        np.add.at(through, g + self._k_off[k],
                                  through[g] * w[gives])
        self.through = through

    # ── coordinates ──

    def cell_of(self, x, y):
        col = int(math.floor((x - self.gt[0]) / self.gt[1]))
        row = int(math.floor((y - self.gt[3]) / self.gt[5]))
        return row, col

    def center_of(self, flat):
        rows, cols = np.divmod(np.asarray(flat), self.shape[1])
        x = self.gt[0] + (cols + 0.5) * self.gt[1]
        y = self.gt[3] + (rows + 0.5) * self.gt[5]
        return x, y

    def inside(self, x, y):
        if not (math.isfinite(x) and math.isfinite(y)):
            return False
        row, col = self.cell_of(x, y)
        return (0 <= row < self.shape[0] and 0 <= col < self.shape[1]
                and bool(self.valid[row, col]))

    # ── direction of the band ──

    def contour_angle(self, x, y, radius_m):
        """Angle [rad, from east, counter-clockwise] along the contour at
        (x, y), from a plane fitted to the smoothed DEM within radius_m.
        None when the ground is flat or outside the DEM."""
        rows, cols = self.shape
        row, col = self.cell_of(x, y)
        r_cells = max(2, int(math.ceil(radius_m / self.cell)))
        r0, r1 = max(0, row - r_cells), min(rows, row + r_cells + 1)
        c0, c1 = max(0, col - r_cells), min(cols, col + r_cells + 1)
        if r0 >= r1 or c0 >= c1:
            return None
        rr, cc = np.mgrid[r0:r1, c0:c1]
        zz = self.z[r0:r1, c0:c1]
        dx = (cc - col) * self.gt[1]
        dy = (rr - row) * self.gt[5]
        m = np.isfinite(zz) & ((dx ** 2 + dy ** 2) <= radius_m ** 2)
        if np.count_nonzero(m) < 6:
            return None
        dx, dy, dz = dx[m], dy[m], zz[m] - zz[m].mean()
        dx = dx - dx.mean()
        dy = dy - dy.mean()
        a = np.array([[np.dot(dx, dx), np.dot(dx, dy)],
                      [np.dot(dx, dy), np.dot(dy, dy)]])
        rhs = np.array([np.dot(dx, dz), np.dot(dy, dz)])
        try:
            gx, gy = np.linalg.solve(a, rhs)
        except np.linalg.LinAlgError:
            return None
        if math.hypot(gx, gy) < 1e-6:
            return None
        # The contour is perpendicular to the gradient.
        return math.atan2(gx, -gy)

    def _fit_plane(self, x, y, radius_m):
        """(z, gx, gy): height at (x, y) and slope of a plane fitted to the
        smoothed DEM within radius_m. None outside the DEM or too few
        cells."""
        rows, cols = self.shape
        row, col = self.cell_of(x, y)
        if not (0 <= row < rows and 0 <= col < cols):
            return None
        r_cells = max(2, int(math.ceil(radius_m / self.cell)) + 1)
        r0, r1 = max(0, row - r_cells), min(rows, row + r_cells + 1)
        c0, c1 = max(0, col - r_cells), min(cols, col + r_cells + 1)
        rr, cc = np.mgrid[r0:r1, c0:c1]
        zz = self.z[r0:r1, c0:c1]
        dx = self.gt[0] + (cc + 0.5) * self.gt[1] - x
        dy = self.gt[3] + (rr + 0.5) * self.gt[5] - y
        m = np.isfinite(zz) & ((dx ** 2 + dy ** 2) <= radius_m ** 2)
        if np.count_nonzero(m) < 6:
            return None
        dx, dy, zz = dx[m], dy[m], zz[m]
        mx, my, mz = dx.mean(), dy.mean(), zz.mean()
        dx, dy, dz = dx - mx, dy - my, zz - mz
        a = np.array([[np.dot(dx, dx), np.dot(dx, dy)],
                      [np.dot(dx, dy), np.dot(dy, dy)]])
        rhs = np.array([np.dot(dx, dz), np.dot(dy, dz)])
        try:
            gx, gy = np.linalg.solve(a, rhs)
        except np.linalg.LinAlgError:
            return None
        return float(mz - gx * mx - gy * my), float(gx), float(gy)

    def contour_line(self, x, y, width_m, radius_m=None):
        """The band's centre line along the contour through (x, y): width_m
        long, (x, y) in its middle, bending with the contour of the DEM
        smoothed over radius_m. A list of (x, y), or None when the ground
        is flat there. It stops short where the ground turns flat or the
        DEM ends."""
        if radius_m is None:
            radius_m = contour_radius(width_m, self.cell)
        first = self._fit_plane(x, y, radius_m)
        if first is None:
            return None
        z0, gx, gy = first
        g = math.hypot(gx, gy)
        if g < 1e-6:
            return None
        start = (-gy / g, gx / g)       # along the contour
        half = width_m / 2.0
        step = min(max(self.cell, width_m / 40.0), half)
        sides = []
        for sign in (1.0, -1.0):
            d = (start[0] * sign, start[1] * sign)
            px, py = x, y
            walked = 0.0
            points = []
            while walked < half - 1e-9:
                ds = min(step, half - walked)
                qx, qy = px + d[0] * ds, py + d[1] * ds
                fit = self._fit_plane(qx, qy, radius_m)
                if fit is None:
                    break
                z, gx, gy = fit
                g2 = gx * gx + gy * gy
                if g2 < 1e-12:
                    break
                # Back onto the contour of the start (at most half a step).
                k = (z - z0) / g2
                cx, cy = -k * gx, -k * gy
                c = math.hypot(cx, cy)
                if c > ds * 0.5:
                    cx, cy = cx * ds * 0.5 / c, cy * ds * 0.5 / c
                qx, qy = qx + cx, qy + cy
                seg = math.hypot(qx - px, qy - py)
                if seg <= 0.0:
                    break
                if walked + seg > half:
                    f = (half - walked) / seg
                    qx, qy = px + (qx - px) * f, py + (qy - py) * f
                    seg = half - walked
                points.append((qx, qy))
                walked += seg
                g = math.sqrt(g2)
                t = (-gy / g, gx / g)
                if t[0] * d[0] + t[1] * d[1] < 0.0:
                    t = (-t[0], -t[1])
                d = t
                px, py = qx, qy
            sides.append(points)
        line = sides[1][::-1] + [(x, y)] + sides[0]
        return line if len(line) >= 2 else None

    # ── the band ──

    def band_cells(self, x, y, angle, width_m):
        """Flat indexes of the valid cells of the straight band at (x, y)."""
        return self.line_band_cells(straight_line(x, y, angle, width_m))

    def band_polygon(self, x, y, angle, width_m):
        """Outline of the straight band (map units) for drawing."""
        return self.line_band_polygon(straight_line(x, y, angle, width_m))

    def _band_half_depth(self):
        return max(MIN_BAND_DEPTH_M, 2.0 * self.cell) / 2.0

    def line_band_cells(self, line):
        """Flat indexes of the valid cells of the band along line (its centre
        line, a list of (x, y)): square at its two ends, round at its
        bends."""
        half_d = self._band_half_depth() + 0.5 * self.cell
        pts = np.asarray(line, dtype=np.float64)
        rows, cols = self.shape
        reach = half_d + self.cell
        (r_a, c_a) = self.cell_of(pts[:, 0].min() - reach,
                                  pts[:, 1].max() + reach)
        (r_b, c_b) = self.cell_of(pts[:, 0].max() + reach,
                                  pts[:, 1].min() - reach)
        r0, r1 = max(0, min(r_a, r_b) - 1), min(rows, max(r_a, r_b) + 2)
        c0, c1 = max(0, min(c_a, c_b) - 1), min(cols, max(c_a, c_b) + 2)
        if r0 >= r1 or c0 >= c1:
            return np.zeros(0, dtype=np.int64)
        rr, cc = np.mgrid[r0:r1, c0:c1]
        cx = self.gt[0] + (cc + 0.5) * self.gt[1]
        cy = self.gt[3] + (rr + 0.5) * self.gt[5]
        m = np.zeros(rr.shape, dtype=bool)
        for (ax, ay), (bx, by) in zip(pts[:-1], pts[1:]):
            length = math.hypot(bx - ax, by - ay)
            if length <= 0.0:
                continue
            ux, uy = (bx - ax) / length, (by - ay) / length
            px, py = cx - (ax + bx) / 2.0, cy - (ay + by) / 2.0
            s = px * ux + py * uy
            t = px * -uy + py * ux
            m |= (np.abs(s) <= length / 2.0) & (np.abs(t) <= half_d)
        for bx, by in pts[1:-1]:
            m |= (cx - bx) ** 2 + (cy - by) ** 2 <= half_d ** 2
        flat = (rr * cols + cc)[m]
        return flat[self.valid.ravel()[flat]]

    def line_band_polygon(self, line):
        """Outline of the band along line (map units) for drawing."""
        return line_outline(line, self._band_half_depth())

    # ── measuring ──

    def _upstream(self, seeds):
        """The cells that give some of their water (MFD) to the seeds,
        directly or on the way: a flat index array, without the seeds."""
        n = self.n
        seen = np.zeros(n, dtype=bool)
        seen[seeds] = True
        found = []
        frontier = seeds
        while frontier.size:
            self._check()
            cand = []
            for k in range(8):
                # j gives to frontier in direction k: j + off[k] = frontier.
                j = frontier - self._k_off[k]
                j = j[(j >= 0) & (j < n)]
                cand.append(j[self.mfd[k, j] > 0])
            cand = np.unique(np.concatenate(cand))
            cand = cand[~seen[cand]]
            seen[cand] = True
            found.append(cand)
            frontier = cand
        if not found:
            return np.zeros(0, dtype=np.int64)
        return np.concatenate(found)

    def _shares(self, seeds):
        """For the seeds and every cell upstream of them (MFD):

        * share: how much of the cell's water reaches the seeds (MFD on the
          filled DEM; 1 for the seeds);
        * time: when it gets there [h], along one path: the D8 step of the
          filled DEM when that step leads to the seeds, otherwise the step
          that brings the most of the water there.

        Returns (cells, share, time), cells first the seeds.
        """
        seeds = np.unique(np.asarray(seeds, dtype=np.int64))
        up = self._upstream(seeds)
        cells = np.concatenate([seeds, up])
        share = np.zeros(self.n, dtype=np.float64)
        time = np.zeros(self.n, dtype=np.float64)
        share[seeds] = 1.0
        if up.size:
            # Level by level upwards: the receivers are done before.
            up = up[np.argsort(self.level[up], kind="stable")]
            cuts = np.flatnonzero(np.diff(self.level[up])) + 1
            off = self._k_off[:, None]
            for group in np.split(up, cuts):
                self._check()
                w = self.mfd[:, group].astype(np.float64)
                recv = np.where(w > 0, group[None, :] + off, group[None, :])
                parts = w * share[recv]
                cols = np.arange(group.size)
                # (min: the float32 weights may add up a hair over 1)
                share[group] = np.minimum(parts.sum(axis=0), 1.0)
                # The D8 step is the steepest: the largest MFD share.
                k = np.argmax(w, axis=0)
                d8 = share[recv[k, cols]] > 0
                k = np.where(d8, k, np.argmax(parts, axis=0))
                time[group] = (self._k_dist[k] / self._speed[group]
                               + time[recv[k, cols]])
        return cells, share[cells], time[cells]

    def _hydrograph(self, tt, wc, rain):
        """Peak, mean [m3/s], total [m3] and Tc [h] of water reaching the
        band: wc [m2] (runoff coefficient x area x share) after tt [h]."""
        ok = np.isfinite(tt) & (wc > 0)
        tt = np.maximum(tt[ok], 0.0)
        wc = wc[ok]
        if not tt.size:
            return 0.0, 0.0, 0.0, 0.0
        tc = float(tt.max())
        volume = float(wc.sum()) * rain["total_mm"] / 1000.0
        edges, inten = triangular_hyetograph(
            rain["total_mm"], rain["duration_h"], rain["rainfall_mmh"])
        storm_end = float(edges[-1])
        n_steps = 600
        span = tc + storm_end
        dt = max(span / n_steps, 1e-5)
        t = np.arange(n_steps + 1) * dt
        idx = np.searchsorted(edges, t, side="right") - 1
        i_lag = np.where((idx >= 0) & (idx < inten.size),
                         inten[np.clip(idx, 0, inten.size - 1)], 0.0)
        bins = np.minimum((tt / dt).astype(np.int64), n_steps)
        area_time = np.bincount(bins, weights=wc, minlength=n_steps + 1)
        inflow = np.convolve(area_time, i_lag)[:n_steps + 1] / 3.6e6
        alpha = dt / (CLARK_K * tc + dt)
        storage, peak = 0.0, 0.0
        for q in inflow:
            storage += alpha * (q - storage)
            if storage > peak:
                peak = storage
        mean = volume / ((rain["duration_h"] + tc) * 3600.0)
        return max(peak, mean), mean, volume, tc

    def measure(self, x, y, angle, width_m, rain, min_break_m2=50.0):
        """Measure the water that crosses the straight band at (x, y)."""
        return self.measure_line(straight_line(x, y, angle, width_m), rain,
                                 min_break_m2, center=(x, y))

    def measure_line(self, line, rain, min_break_m2=50.0, center=None):
        """Measure the water that crosses the band along line (its centre
        line, a list of (x, y)); center is the measured point (by default
        the line's middle).

        rain: {"rainfall_mmh", "total_mm", "duration_h"}.
        min_break_m2: a hollow that hinders the flow is counted (with the
        water passing it) when at least this much area drains through it.
        Returns a dict, or None when the band has no valid cell.
        """
        length = line_length(line)
        if center is None:
            center = line_substring(line, length / 2.0, length / 2.0)[0]
        x, y = center
        band = self.line_band_cells(line)
        if not band.size:
            return None
        cells, share, time = self._shares(band)
        wc = self._c_flat[cells] * share * self.cell_area
        peak, mean, total, tc = self._hydrograph(time, wc, rain)

        # A: the band cell with the most water through it.
        a_cell = int(band[np.argmax(self.through[band])])
        a_cells, a_share, a_time = self._shares([a_cell])
        a_wc = self._c_flat[a_cells] * a_share * self.cell_area
        a_peak, a_mean, _a_total, _a_tc = self._hydrograph(a_time, a_wc, rain)

        # Points that hinder the flow: hollows of the smoothed DEM where
        # the D8 path of some of this water ends; the values include the
        # water passing them.
        d8_levels, _ = _upstream_levels(self.offsets, self.donors, band,
                                        self.n)
        in_d8 = np.zeros(self.n, dtype=bool)
        in_d8[np.concatenate(d8_levels)] = True
        held = ~in_d8[cells] & ~self.edge[self.term[cells]]
        breaks = 0
        passed = np.zeros(cells.size, dtype=bool)
        if held.any():
            pits, inv = np.unique(self.term[cells[held]],
                                  return_inverse=True)
            through = np.bincount(inv, weights=share[held]) * self.cell_area
            counted = through >= min_break_m2
            breaks = int(np.count_nonzero(counted))
            passed[np.flatnonzero(held)[counted[inv]]] = True
        passed_area = float(share[passed].sum()) * self.cell_area
        passed_total = float(wc[passed].sum()) * rain["total_mm"] / 1000.0

        drawn = cells[share >= CATCHMENT_SHARE]
        return {
            "x": x, "y": y, "angle": line_angle(line), "width_m": length,
            "line": [tuple(map(float, p)) for p in line],
            "band_cells": int(band.size),
            "catchment": drawn,
            "area_m2": float(share.sum()) * self.cell_area,
            "peak": peak, "mean": mean, "total": total, "tc_h": tc,
            "a_cell": a_cell, "a_xy": tuple(float(v) for v in
                                            self.center_of(a_cell)),
            "a_peak": a_peak, "a_mean": a_mean,
            "a_area_m2": float(a_share.sum()) * self.cell_area,
            "a_ratio": (a_peak / peak) if peak > 0 else 0.0,
            "breaks": breaks,
            "passed_area_m2": passed_area,
            "passed_total_m3": passed_total,
            "reaches_edge": bool(self.edge[cells].any()),
        }

    def catchment_mask(self, cells):
        """(mask, row0, col0) of the cells, cropped to their bounding box."""
        rows, cols = np.divmod(cells, self.shape[1])
        r0, r1 = int(rows.min()), int(rows.max()) + 1
        c0, c1 = int(cols.min()), int(cols.max()) + 1
        mask = np.zeros((r1 - r0, c1 - c0), dtype=np.uint8)
        mask[rows - r0, cols - c0] = 1
        return mask, r0, c0
