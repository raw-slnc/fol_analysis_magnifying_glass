# -*- coding: utf-8 -*-
"""Checks of the flow model against FOL 2.0 (run with python3, no QGIS).

    python3 test/test_flow_model.py [path/to/forestry_operations_lite]

FOL's terrain/analysis.py is loaded from the given folder (default: the
plugins_dev copy beside this plugin) to compare the shared steps.
"""

import importlib.util
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PLUGIN, "core"))

import flow_model as fm  # noqa: E402


def load_fol(folder):
    path = os.path.join(folder, "terrain", "analysis.py")
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location("fol_analysis", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def valley_dem(rows=240, cols=140, cell=0.5, dam=True, seed=1, noise=0.005):
    """A valley running south (down the rows), heights in 0.1 m steps, with
    a low dam (a forest road fill) across it."""
    rng = np.random.default_rng(seed)
    r, c = np.mgrid[0:rows, 0:cols]
    y = r * cell
    x = (c - cols / 2) * cell
    z = 200.0 - 0.25 * y + 0.35 * np.abs(x) + 0.02 * x
    z += rng.normal(0.0, noise, z.shape)
    if dam:
        band = (r >= 150) & (r <= 156)
        z[band] = np.maximum(z[band], 200.0 - 0.25 * 156 * cell + 1.2)
    z = np.round(z, 1)
    gt = (500000.0, cell, 0.0, 3900000.0, 0.0, -cell)
    return z, gt


def main():
    fol_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(PLUGIN), "forestry_operations_lite")
    fol = load_fol(fol_dir)
    rain = {"rainfall_mmh": 50.0, "total_mm": 100.0, "duration_h": 6.0}
    failures = 0

    def check(name, ok, detail=""):
        nonlocal failures
        print(("OK  " if ok else "NG  ") + name + (f"  {detail}" if detail else ""))
        if not ok:
            failures += 1

    z, gt = valley_dem(dam=False)
    model = fm.FlowModel(z, gt, "", runoff_coef=0.8, velocity_coef=0.3)

    if fol is None:
        print("FOL not found; the comparisons are skipped:", fol_dir)
    else:
        try:
            z_fol = fol.smooth_quantization(z, **fol.FLOW_DEM_SMOOTHING)
        except Exception as exc:  # scipy missing
            z_fol = None
            print("FOL smoothing could not run:", exc)
        if z_fol is not None:
            diff = float(np.nanmax(np.abs(z_fol - model.z)))
            check("smoothing equals FOL", diff < 1e-9, f"max diff {diff:.2e}")
            fdir_fol = fol.d8_flow_direction(z_fol)
            same = float(np.mean(fdir_fol == model.flow_dir))
            check("D8 equals FOL", same == 1.0, f"{same:.6f} of cells")
            tt_fol = fol.compute_travel_time(z_fol, fdir_fol, 0.5,
                                             velocity_coef=0.3)
            cum_fol = fol.cum_travel_time_to_outlet(z_fol, fdir_fol, tt_fol)
            cum = model.cum_tt.reshape(z.shape)
            m = np.isfinite(cum_fol)
            diff = float(np.max(np.abs(cum_fol[m] - cum[m])))
            check("travel time to the end equals FOL", diff < 1e-6,
                  f"max diff {diff:.2e} h")
            tc = fol.compute_tc(z_fol, fdir_fol, tt_fol)
            q_peak, q_mean, _ = fol.time_area_flow_metrics(
                z_fol, fdir_fol, tt_fol, tc, 0.5, c_grid=0.8,
                duration_h=rain["duration_h"],
                i_peak_mmh=rain["rainfall_mmh"], total_mm=rain["total_mm"],
                clark_k=0.75, n_time=24)
            # The single cell with the most water near the valley floor.
            row = 200
            col = int(np.nanargmax(q_peak[row]))
            x = gt[0] + (col + 0.5) * gt[1]
            y = gt[3] + (row + 0.5) * gt[5]
            # A band of one cell: width below one cell.
            res = model.measure(x, y, 0.0, 0.1, rain)
            cells = res["band_cells"]
            band = model.band_cells(x, y, 0.0, 0.1)
            br, bc = np.divmod(band, z.shape[1])
            k = int(np.nanargmax(q_peak[br, bc]))
            fol_peak = float(q_peak[br[k], bc[k]])
            fol_mean = float(q_mean[br[k], bc[k]])
            a_r, a_c = divmod(res["a_cell"], z.shape[1])
            print(f"    band cells {cells}; FOL best cell ({br[k]},{bc[k]}) "
                  f"peak {fol_peak:.5f} mean {fol_mean:.5f} m3/s")
            a_mean = res["a_mean"]
            print(f"    glass A cell ({a_r},{a_c}) peak {res['a_peak']:.5f}, "
                  f"B peak {res['peak']:.5f}, mean {res['mean']:.5f} m3/s")
            rel_mean = abs(a_mean - fol_mean) / fol_mean
            check("A mean equals FOL mean (same area and Tc)",
                  rel_mean < 0.01, f"{rel_mean * 100:.2f} %")
            rel = abs(res["a_peak"] - fol_peak) / fol_peak
            check("A peak near FOL peak (within 10 %)", rel < 0.10,
                  f"{rel * 100:.1f} %")

    # Width: a wider band takes in at least the water of a narrower one.
    x = gt[0] + 70.5 * gt[1]
    y = gt[3] + 200.5 * gt[5]
    angle = model.contour_angle(x, y, 10.0)
    deg = math.degrees(angle) % 180.0
    check("contour runs across the valley (east-west)",
          deg < 20 or deg > 160, f"{deg:.1f} deg")
    narrow = model.measure(x, y, angle, 5.0, rain)
    wide = model.measure(x, y, angle, 30.0, rain)
    check("wider band takes more area",
          wide["area_m2"] >= narrow["area_m2"],
          f"{narrow['area_m2']:.0f} -> {wide['area_m2']:.0f} m2")
    check("A <= B", wide["a_peak"] <= wide["peak"] + 1e-12,
          f"A/B {wide['a_ratio']:.2f}")

    # A dam across the valley: the water above it stops (a point that
    # hinders the flow); counted, with the area and water it holds back.
    zd, gt = valley_dem(dam=True)
    dammed = fm.FlowModel(zd, gt, "", runoff_coef=0.8, velocity_coef=0.3)
    every = dammed.measure(x, y, angle, 30.0, rain, min_break_m2=0.0)
    res = dammed.measure(x, y, angle, 30.0, rain)
    check("hindering point found above the dam", res["breaks"] >= 1,
          f"{res['breaks']} points, lost {res['lost_area_m2']:.0f} m2")
    check("the setting leaves out small hollows (count and area)",
          res["breaks"] <= every["breaks"]
          and res["lost_area_m2"] <= every["lost_area_m2"],
          f"all {every['breaks']} points / {every['lost_area_m2']:.0f} m2, "
          f">= 50 m2: {res['breaks']} / {res['lost_area_m2']:.0f} m2")
    huge = dammed.measure(x, y, angle, 30.0, rain, min_break_m2=1e9)
    check("none counted above the largest hollow",
          huge["breaks"] == 0 and huge["lost_area_m2"] == 0.0
          and huge["lost_total_m3"] == 0.0, "")
    check("dam cuts the catchment", res["area_m2"] < wide["area_m2"] * 0.8,
          f"{res['area_m2']:.0f} vs {wide['area_m2']:.0f} m2")
    expect = 0.8 * res["lost_area_m2"] * rain["total_mm"] / 1000.0
    check("held-back water = area x runoff x total rain",
          abs(res["lost_total_m3"] - expect) <= 1e-6 * max(expect, 1.0),
          f"{res['lost_total_m3']:.1f} m3")

    # ── the bending band ──
    # Lines: an L (40 m east, then 30 m north).
    ell = [(0.0, 0.0), (40.0, 0.0), (40.0, 30.0)]
    dist, along, near = fm.locate_on_line(ell, 45.0, 10.0)
    check("nearest point on a line", abs(dist - 5.0) < 1e-9
          and abs(along - 50.0) < 1e-9 and near == (40.0, 10.0),
          f"{dist:.2f} m away, {along:.2f} m along")
    part = fm.line_substring(ell, 30.0, 50.0)
    check("part of a line keeps its bend",
          abs(fm.line_length(part) - 20.0) < 1e-9 and (40.0, 0.0) in part,
          f"{len(part)} points, {fm.line_length(part):.2f} m")
    check("mean direction of a line (by length)",
          abs(fm.line_angle(ell) - math.atan2(30.0, 40.0)) < 1e-12,
          f"{math.degrees(fm.line_angle(ell)):.1f} deg")

    # A cone: its contours are circles round the top.
    n, cell = 320, 0.5
    r_, c_ = np.mgrid[0:n, 0:n]
    top = (n / 2 * cell, n / 2 * cell)
    xs, ys = (c_ + 0.5) * cell, (r_ + 0.5) * cell
    zc = 300.0 - 0.4 * np.hypot(xs - top[0], ys - top[1])
    gtc = (0.0, cell, 0.0, n * cell, 0.0, -cell)
    cone = fm.FlowModel(np.round(zc, 2), gtc, "", runoff_coef=0.8,
                        velocity_coef=0.3)
    cx, cy = top[0] + 40.0, n * cell - top[1]
    bent = cone.contour_line(cx, cy, 60.0)
    radii = [math.hypot(px - top[0], py - (n * cell - top[1]))
             for px, py in bent]
    check("the band follows a round contour",
          max(abs(rv - 40.0) for rv in radii) < 0.5,
          f"radius {min(radii):.2f}-{max(radii):.2f} m (40 m)")
    check("the bent band is as long as the width",
          abs(fm.line_length(bent) - 60.0) < 0.6,
          f"{fm.line_length(bent):.2f} m")
    swing = abs(math.degrees(
        math.atan2(bent[-1][1] - bent[-2][1], bent[-1][0] - bent[-2][0])
        - math.atan2(bent[1][1] - bent[0][1], bent[1][0] - bent[0][0])))
    check("it bends (60 m on a 40 m circle: about 86 deg)",
          70.0 < swing < 100.0, f"{swing:.1f} deg")
    cells = cone.line_band_cells(bent)
    depth = max(fm.MIN_BAND_DEPTH_M, 2.0 * cell)
    expect = 60.0 * (depth + cell) / cell ** 2
    check("its cells cover the line, no more",
          0.85 * expect < cells.size < 1.15 * expect,
          f"{cells.size} cells (about {expect:.0f})")
    bent_res = cone.measure_line(bent, rain, center=(cx, cy))
    sector = 0.5 * 40.0 ** 2 * (60.0 / 40.0)
    check("the band round the cone takes the sector above it",
          abs(bent_res["area_m2"] - sector) < 0.1 * sector,
          f"{bent_res['area_m2']:.0f} m2 (sector {sector:.0f} m2)")

    # Across the V of the valley the bent band keeps to one height.
    zv, gtv = valley_dem(dam=False)
    valley = fm.FlowModel(zv, gtv, "", runoff_coef=0.8, velocity_coef=0.3)
    vx = gtv[0] + 70 * gtv[1]
    vy = gtv[3] + 120 * gtv[5]
    vline = valley.contour_line(vx, vy, 30.0)
    heights = [valley._fit_plane(px, py, fm.contour_radius(30.0, 0.5))[0]
               for px, py in vline]
    sline = fm.straight_line(vx, vy, fm.line_angle(vline), 30.0)
    s_heights = [valley._fit_plane(px, py, 5.0)[0] for px, py in sline]
    check("across the valley it keeps to the contour",
          max(heights) - min(heights) < 0.05,
          f"{max(heights) - min(heights):.3f} m (straight: ends "
          f"{max(s_heights) - min(heights):.2f} m higher)")

    print("failures:", failures)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
