# -*- coding: utf-8 -*-
"""Drawings of the band, the catchment and A.

On the main map they are temporary rubber bands (nothing is written to the
project); in the lens they are painted over its picture (LensDrawing).
"""

from osgeo import gdal, ogr
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
)
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import QPointF, Qt
from qgis.PyQt.QtGui import QBrush, QColor, QPen

from .core.gdal_scope import exceptions, memory_vector_driver

BAND_COLOR = QColor(20, 90, 200)
CATCH_COLOR = QColor(0, 150, 220)
A_COLOR = QColor(210, 30, 30)
# A light line under the band, so that it shows on any map.
HALO_COLOR = QColor(255, 255, 255, 230)
HALO_EXTRA = 3.0        # px wider than the line it lies under


def catchment_geometry(model, cells):
    """The catchment cells as one polygon geometry in the grid's CRS."""
    if cells is None or not len(cells):
        return None
    with exceptions():
        parts = _polygonize(model, cells)
    if not parts:
        return None
    return QgsGeometry.unaryUnion(parts)


def _polygonize(model, cells):
    mask, r0, c0 = model.catchment_mask(cells)
    rows, cols = mask.shape
    gt = model.gt
    ds = gdal.GetDriverByName("MEM").Create("", cols, rows, 1, gdal.GDT_Byte)
    ds.SetGeoTransform((gt[0] + c0 * gt[1], gt[1], 0.0,
                        gt[3] + r0 * gt[5], 0.0, gt[5]))
    band = ds.GetRasterBand(1)
    band.WriteArray(mask)
    mem = memory_vector_driver().CreateDataSource("catchment")
    layer = mem.CreateLayer("catchment", None, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, [], callback=None)
    parts = []
    for feature in layer:
        geom = feature.GetGeometryRef()
        if geom is not None:
            parts.append(QgsGeometry.fromWkt(geom.ExportToWkt()))
    ds = None
    mem = None
    return parts


def _shape(geom, kind, color, width=2, fill=None, dash=False, icon=None,
           size=10, halo=False):
    return {"geom": geom, "kind": kind, "color": color, "width": width,
            "fill": fill, "dash": dash, "icon": icon, "size": size,
            "halo": halo}


def _transform(crs_wkt, canvas):
    source = QgsCoordinateReferenceSystem.fromWkt(crs_wkt)
    return QgsCoordinateTransform(
        source, canvas.mapSettings().destinationCrs(), QgsProject.instance())


def _band_geometry(corners, xform):
    geom = QgsGeometry.fromPolygonXY([[QgsPointXY(x, y)
                                       for x, y in corners]])
    geom.transform(xform)
    return geom


def _point(x, y, xform):
    geom = QgsGeometry.fromPointXY(QgsPointXY(x, y))
    geom.transform(xform)
    return geom


def preview_shapes(canvas, crs_wkt, corners):
    """The band before measuring (dashed), in the canvas's CRS."""
    xform = _transform(crs_wkt, canvas)
    return [_shape(_band_geometry(corners, xform), "polygon", BAND_COLOR,
                   dash=True, halo=True)]


def result_shapes(canvas, crs_wkt, corners, catchment, a_xy):
    """The measured band, its catchment and A, in the canvas's CRS, in
    drawing order."""
    xform = _transform(crs_wkt, canvas)
    shapes = []
    if catchment is not None:
        geom = QgsGeometry(catchment)
        geom.transform(xform)
        shapes.append(_shape(geom, "polygon", CATCH_COLOR, width=1,
                             fill=QColor(0, 150, 220, 45)))
    if corners:
        shapes.append(_shape(_band_geometry(corners, xform), "polygon",
                             BAND_COLOR, halo=True))
    if a_xy is not None:
        shapes.append(_shape(_point(a_xy[0], a_xy[1], xform), "point",
                             A_COLOR, icon="circle", size=9))
    return shapes


GEOMETRY_TYPES = {
    "polygon": Qgis.GeometryType.Polygon,
    "line": Qgis.GeometryType.Line,
    "point": Qgis.GeometryType.Point,
}
ICONS = {
    "circle": QgsRubberBand.IconType.ICON_CIRCLE,
}


class Overlay:
    """The drawings of the main map, as rubber bands."""

    def __init__(self, canvas):
        self.canvas = canvas
        self._bands = []
        self._preview = []

    def _rubbers(self, shape):
        """The rubber bands of a shape: its halo first (under it)."""
        bands = []
        if shape["halo"]:
            halo = QgsRubberBand(self.canvas, GEOMETRY_TYPES[shape["kind"]])
            halo.setStrokeColor(HALO_COLOR)
            halo.setWidth(int(round(shape["width"] + HALO_EXTRA)))
            halo.setFillColor(QColor(0, 0, 0, 0))
            halo.setToGeometry(shape["geom"], None)
            bands.append(halo)
        bands.append(self._rubber(shape))
        return bands

    def _rubber(self, shape):
        band = QgsRubberBand(self.canvas, GEOMETRY_TYPES[shape["kind"]])
        band.setStrokeColor(shape["color"])
        band.setWidth(shape["width"])
        band.setFillColor(shape["fill"] if shape["fill"] is not None
                          else QColor(0, 0, 0, 0))
        if shape["dash"]:
            band.setLineStyle(Qt.PenStyle.DashLine)
        if shape["icon"] is not None:
            band.setIcon(ICONS[shape["icon"]])
            band.setIconSize(shape["size"])
        band.setToGeometry(shape["geom"], None)
        return band

    def _remove(self, bands):
        for band in bands:
            try:
                self.canvas.scene().removeItem(band)
            except RuntimeError:
                pass

    def clear_preview(self):
        self._remove(self._preview)
        self._preview = []

    def clear(self):
        self.clear_preview()
        self._remove(self._bands)
        self._bands = []

    def show_preview(self, crs_wkt, corners):
        self.clear_preview()
        self._preview = [band for shape in
                         preview_shapes(self.canvas, crs_wkt, corners)
                         for band in self._rubbers(shape)]

    def show_result(self, crs_wkt, corners, catchment, a_xy):
        self.clear()
        self._bands = [band for shape in result_shapes(
            self.canvas, crs_wkt, corners, catchment, a_xy)
            for band in self._rubbers(shape)]


class LensDrawing:
    """The same drawings for the lens: kept as shapes (in the main map's
    CRS) and painted by the lens over its picture. `changed` is called
    when they change."""

    def __init__(self, canvas, changed):
        self.canvas = canvas
        self._changed = changed
        self.preview = []
        self.result = []

    def clear_preview(self):
        self.preview = []
        self._changed()

    def clear(self):
        self.preview = []
        self.result = []
        self._changed()

    def show_preview(self, crs_wkt, corners):
        self.preview = preview_shapes(self.canvas, crs_wkt, corners)
        self._changed()

    def show_result(self, crs_wkt, corners, catchment, a_xy):
        self.preview = []
        self.result = result_shapes(self.canvas, crs_wkt, corners,
                                    catchment, a_xy)
        self._changed()

    def shapes(self):
        return self.result + self.preview


def paint_shapes(painter, shapes, to_pixel):
    """Paint shapes with to_pixel (a QTransform from map to pixels), as the
    rubber bands look on the main map."""
    for shape in shapes:
        if shape["halo"]:
            geom = QgsGeometry(shape["geom"])
            geom.transform(to_pixel)
            painter.setPen(QPen(HALO_COLOR, shape["width"] + HALO_EXTRA))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            geom.constGet().draw(painter)
        pen = QPen(shape["color"], shape["width"])
        if shape["dash"]:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        geom = QgsGeometry(shape["geom"])
        geom.transform(to_pixel)
        if shape["kind"] == "point":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            c = geom.asPoint()
            _icon(painter, QPointF(c.x(), c.y()), shape["icon"],
                  shape["size"] / 2.0)
            continue
        painter.setBrush(QBrush(shape["fill"]) if shape["fill"] is not None
                         else Qt.BrushStyle.NoBrush)
        geom.constGet().draw(painter)


def _icon(painter, c, _icon_name, r):
    # Only A is drawn as a point: a circle.
    painter.drawEllipse(c, r, r)
