# -*- coding: utf-8 -*-
"""Checks of the flow model (run with python3, no QGIS).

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
            check("D8 (for the hindering points) equals FOL", same == 1.0,
                  f"{same:.6f} of cells")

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

    # Shares: every cell of the band's own MFD catchment gives 0..1 of its
    # water (up to the rounding of the float32 MFD weights); the band's
    # cells give all.
    cells, share, time = model._shares(model.band_cells(x, y, angle, 30.0))
    check("shares between 0 and 1, the band's cells 1",
          share.min() > 0.0 and share.max() <= 1.0 + 1e-5
          and np.all(share[:wide["band_cells"]] == 1.0),
          f"{share.min():.3g}..{share.max():.3g}")
    check("times are not negative", float(time.min()) >= 0.0,
          f"max {time.max() * 60:.1f} min")
    a_cells, a_share, _a_time = model._shares([wide["a_cell"]])
    through = float((0.8 * a_share * model.cell_area).sum())
    check("the water through A = the water reaching A",
          abs(model.through[wide["a_cell"]] - through) < 1e-4 * through,
          f"{model.through[wide['a_cell']]:.1f} vs {through:.1f}")
    check("A's catchment within the band's",
          wide["a_area_m2"] <= wide["area_m2"] + 1e-6,
          f"{wide['a_area_m2']:.0f} <= {wide['area_m2']:.0f} m2")

    # A dam across the valley: the water passes it (as by ways the DEM does
    # not show), and it is told as a point that hinders the flow, with the
    # water passing it.
    zd, gt = valley_dem(dam=True)
    dammed = fm.FlowModel(zd, gt, "", runoff_coef=0.8, velocity_coef=0.3)
    every = dammed.measure(x, y, angle, 30.0, rain, min_break_m2=0.0)
    res = dammed.measure(x, y, angle, 30.0, rain)
    check("hindering point found above the dam", res["breaks"] >= 1,
          f"{res['breaks']} points, passing {res['passed_area_m2']:.0f} m2")
    check("the setting leaves out small hollows (count and area)",
          res["breaks"] <= every["breaks"]
          and res["passed_area_m2"] <= every["passed_area_m2"],
          f"all {every['breaks']} points / {every['passed_area_m2']:.0f} m2, "
          f">= 50 m2: {res['breaks']} / {res['passed_area_m2']:.0f} m2")
    huge = dammed.measure(x, y, angle, 30.0, rain, min_break_m2=1e9)
    check("none counted above the largest hollow",
          huge["breaks"] == 0 and huge["passed_area_m2"] == 0.0
          and huge["passed_total_m3"] == 0.0, "")
    check("the setting does not change the values",
          huge["area_m2"] == res["area_m2"] and huge["peak"] == res["peak"],
          "")
    check("the dam does not cut the catchment",
          abs(res["area_m2"] - wide["area_m2"]) < 0.05 * wide["area_m2"],
          f"{res['area_m2']:.0f} vs {wide['area_m2']:.0f} m2")
    check("most of the catchment passes the dam",
          res["passed_area_m2"] > 0.5 * res["area_m2"],
          f"{res['passed_area_m2']:.0f} of {res['area_m2']:.0f} m2")
    expect = 0.8 * res["passed_area_m2"] * rain["total_mm"] / 1000.0
    check("passing water = area x runoff x total rain",
          abs(res["passed_total_m3"] - expect) <= 1e-6 * max(expect, 1.0),
          f"{res['passed_total_m3']:.1f} m3")
    check("the total includes the passing water",
          res["total"] >= res["passed_total_m3"],
          f"{res['total']:.1f} >= {res['passed_total_m3']:.1f} m3")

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
