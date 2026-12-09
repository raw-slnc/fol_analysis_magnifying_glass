# -*- coding: utf-8 -*-
"""Where the DEM and the rain come from (GDAL and json only, no QGIS).

* An FOL analysis folder: the folder FOL writes for one analysis, holding
  params.json (with the DEM it used, dem_path) and elev_relief.tif (the
  analysis DEM on the analysis grid). Analyses of older versions of FOL may
  lack elev_relief.tif: they are known as FOL's, and not computed on.
  Only these files are read; nothing of FOL is called, so the glass keeps
  working if FOL changes or is not installed. A value that cannot be read
  is taken from the manual settings instead, and the note says so.
* A DEM raster: the part inside a given extent is read.
"""

import json
import math
import os

import numpy as np

from .gdal_scope import exceptions

PARAMS_FILE = "params.json"
DEM_FILE = "elev_relief.tif"
# FOL resamples DEMs finer than this to RESAMPLE_TARGET before its analysis.
RESAMPLE_THRESHOLD = 0.2
RESAMPLE_TARGET = 0.5
# The rain and coefficient values and their FOL names in params.json.
PARAM_KEYS = {
    "rainfall_mmh": "rainfall_mmh",
    "total_mm": "total_mm",
    "duration_h": "duration_h",
    "runoff": "runoff",
    "velocity_coef": "velocity_coef",
}
DEFAULTS = {
    "rainfall_mmh": 50.0, "total_mm": 100.0, "duration_h": 6.0,
    "runoff": 0.8, "velocity_coef": 0.3,
}


class SourceError(Exception):
    """A DEM that cannot be used, with a message for the user."""


def is_analysis_folder(folder):
    """A folder of an FOL analysis: its params.json as FOL writes it (FOL
    always keeps there the DEM it used, dem_path). Its DEM may be missing:
    see has_analysis_dem."""
    if not folder or not os.path.isfile(os.path.join(folder, PARAMS_FILE)):
        return False
    return "dem_path" in read_params(folder)


def has_analysis_dem(folder):
    """The analysis keeps its DEM (elev_relief.tif). Present in every
    analysis of the current FOL; analyses of older versions may lack it."""
    return os.path.isfile(os.path.join(folder, DEM_FILE))


def list_analyses(folder):
    """The FOL analysis folders at folder: itself, or the folders in it
    (two levels down at most: the FOL output folder holds the analyses)."""
    if not folder or not os.path.isdir(folder):
        return []
    if is_analysis_folder(folder):
        return [os.path.normpath(folder)]
    found = []
    for name in sorted(os.listdir(folder)):
        sub = os.path.join(folder, name)
        if not os.path.isdir(sub) or name.startswith("."):
            continue
        if is_analysis_folder(sub):
            found.append(os.path.normpath(sub))
            continue
        for name2 in sorted(os.listdir(sub)):
            sub2 = os.path.join(sub, name2)
            if os.path.isdir(sub2) and is_analysis_folder(sub2):
                found.append(os.path.normpath(sub2))
    return found


def analysis_label(folder):
    folder = os.path.normpath(folder)
    parent = os.path.basename(os.path.dirname(folder))
    return f"{os.path.basename(folder)}  ({parent})" if parent else folder


def read_params(folder):
    """params.json as a dict ({} when it cannot be read)."""
    try:
        with open(os.path.join(folder, PARAMS_FILE), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def rain_from_params(params):
    """The rain and coefficient values found in params.json: {key: float}."""
    found = {}
    for key, name in PARAM_KEYS.items():
        value = params.get(name)
        if isinstance(value, (int, float)) and math.isfinite(value) \
                and value > 0:
            found[key] = float(value)
    return found


def _gdal():
    from osgeo import gdal
    return gdal


def _read_band(ds):
    band = ds.GetRasterBand(1)
    data = band.ReadAsArray().astype(np.float64)
    nodata = band.GetNoDataValue()
    if nodata is not None:
        data[data == nodata] = np.nan
    data[~np.isfinite(data)] = np.nan
    # Heights far outside the earth's are fill values of the file.
    data[(data < -1000.0) | (data > 9000.0)] = np.nan
    return data


def _check_grid(gt, wkt):
    from osgeo import osr
    if abs(gt[2]) > 1e-12 or abs(gt[4]) > 1e-12:
        raise SourceError("rotated")
    srs = osr.SpatialReference(wkt=wkt or "")
    if not wkt or not srs.IsProjected():
        raise SourceError("not_projected")
    if abs(srs.GetLinearUnits() - 1.0) > 1e-6:
        raise SourceError("not_metres")


def read_analysis(folder):
    with exceptions():
        return _read_analysis(folder)


def _read_analysis(folder):
    """The DEM, grid, rain and DSM of an FOL analysis folder.

    Returns a dict: dem, gt, wkt, params (rain values found), dsm (array or
    None), dsm_note ("" / "missing" / "failed"), label.
    """
    gdal = _gdal()
    if not has_analysis_dem(folder):
        raise SourceError("fol_no_dem")
    path = os.path.join(folder, DEM_FILE)
    try:
        ds = gdal.Open(path)
    except RuntimeError as exc:
        raise SourceError("unreadable") from exc
    gt = ds.GetGeoTransform()
    wkt = ds.GetProjection()
    _check_grid(gt, wkt)
    dem = _read_band(ds)
    ds = None
    params = read_params(folder)
    dsm, dsm_note = None, ""
    record = params.get("flow_coefficients", {})
    record = record.get("dsm", {}) if isinstance(record, dict) else {}
    dsm_path = record.get("path") if isinstance(record, dict) else None
    if dsm_path and record.get("status") == "aligned":
        if os.path.exists(dsm_path):
            try:
                dsm = _warp_to_grid(dsm_path, gt, wkt, dem.shape)
                dsm[~np.isfinite(dem)] = np.nan
            except Exception:  # noqa: BLE001  the DSM is optional
                dsm, dsm_note = None, "failed"
        else:
            dsm_note = "missing"
    return {
        "dem": dem, "gt": gt, "wkt": wkt,
        "params": rain_from_params(params), "dsm": dsm, "dsm_note": dsm_note,
        "label": analysis_label(folder),
    }


def _warp_to_grid(path, gt, wkt, shape, resample="bilinear"):
    """Read a raster onto the grid (as FOL aligns its DSM: bilinear)."""
    gdal = _gdal()
    rows, cols = shape
    target = gdal.GetDriverByName("MEM").Create("", cols, rows, 1,
                                                gdal.GDT_Float64)
    target.SetGeoTransform(gt)
    target.SetProjection(wkt)
    band = target.GetRasterBand(1)
    band.SetNoDataValue(float("nan"))
    band.Fill(float("nan"))
    src = gdal.Open(path)
    nodata = src.GetRasterBand(1).GetNoDataValue()
    gdal.Warp(target, src, resampleAlg=resample, errorThreshold=0,
              srcNodata=nodata if nodata is not None else float("nan"),
              dstNodata=float("nan"), warpOptions=["INIT_DEST=NO_DATA"])
    data = band.ReadAsArray().astype(np.float64)
    data[~np.isfinite(data)] = np.nan
    data[(data < -1000.0) | (data > 9000.0)] = np.nan
    return data


def read_dem_extent(path, extent, max_cells=16_000_000):
    with exceptions():
        return _read_dem_extent(path, extent, max_cells)


def _read_dem_extent(path, extent, max_cells):
    """The part of a DEM file inside extent (xmin, ymin, xmax, ymax, in the
    DEM's CRS). DEMs finer than 0.2 m are resampled to 0.5 m as in FOL.

    Returns a dict like read_analysis (without params and DSM).
    """
    gdal = _gdal()
    try:
        ds = gdal.Open(path)
    except RuntimeError as exc:
        raise SourceError("unreadable") from exc
    gt = ds.GetGeoTransform()
    wkt = ds.GetProjection()
    _check_grid(gt, wkt)
    xmin, ymin, xmax, ymax = extent
    # The window in the file's cells, snapped to its grid.
    c0 = max(0, int(math.floor((xmin - gt[0]) / gt[1])))
    c1 = min(ds.RasterXSize, int(math.ceil((xmax - gt[0]) / gt[1])))
    r0 = max(0, int(math.floor((ymax - gt[3]) / gt[5])))
    r1 = min(ds.RasterYSize, int(math.ceil((ymin - gt[3]) / gt[5])))
    if c1 - c0 < 3 or r1 - r0 < 3:
        raise SourceError("outside")
    cell = abs(gt[1])
    win_gt = (gt[0] + c0 * gt[1], gt[1], 0.0, gt[3] + r0 * gt[5], 0.0, gt[5])
    if cell < RESAMPLE_THRESHOLD:
        factor = RESAMPLE_TARGET / cell
        cols = max(3, int(round((c1 - c0) / factor)))
        rows = max(3, int(round((r1 - r0) / factor)))
        if rows * cols > max_cells:
            raise SourceError("too_large")
        new_gt = (win_gt[0], RESAMPLE_TARGET * math.copysign(1, gt[1]), 0.0,
                  win_gt[3], 0.0, RESAMPLE_TARGET * math.copysign(1, gt[5]))
        data = _warp_to_grid(path, new_gt, wkt, (rows, cols),
                             resample="average")
        ds = None
        return {"dem": data, "gt": new_gt, "wkt": wkt}
    if (r1 - r0) * (c1 - c0) > max_cells:
        raise SourceError("too_large")
    band = ds.GetRasterBand(1)
    data = band.ReadAsArray(c0, r0, c1 - c0, r1 - r0).astype(np.float64)
    nodata = band.GetNoDataValue()
    if nodata is not None:
        data[data == nodata] = np.nan
    data[~np.isfinite(data)] = np.nan
    data[(data < -1000.0) | (data > 9000.0)] = np.nan
    ds = None
    return {"dem": data, "gt": win_gt, "wkt": wkt}
