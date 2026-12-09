# -*- coding: utf-8 -*-
"""Recording measured points in a GeoPackage.

One GeoPackage per project plan; one point layer per road line or per kind
(culverts, cross drains). Each record is one point with the measured values.
"""

import os

from osgeo import ogr, osr
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)

from qgis.PyQt.QtWidgets import QApplication

from .core.gdal_scope import exceptions
from .export import label_numbers

# The marker of the points of a layer placed in the project.
POINT_SIZE_MM = 1.5
POINT_FILL = "#db1e2a"
POINT_STROKE = "#ffffff"
POINT_STROKE_MM = 0.2

# (name, OGR type). The order is the order of the columns.
FIELDS = [
    ("no", ogr.OFTInteger),
    ("mode", ogr.OFTString),
    ("width_m", ogr.OFTReal),
    ("azimuth", ogr.OFTReal),
    ("peak_m3s", ogr.OFTReal),
    ("mean_m3s", ogr.OFTReal),
    ("total_m3", ogr.OFTReal),
    ("area_ha", ogr.OFTReal),
    ("a_peak_m3s", ogr.OFTReal),
    ("a_b_ratio", ogr.OFTReal),
    ("tc_min", ogr.OFTReal),
    ("breaks", ogr.OFTInteger),
    ("passed_ha", ogr.OFTReal),
    ("passed_m3", ogr.OFTReal),
    ("dem_edge", ogr.OFTInteger),
    ("rain_mmh", ogr.OFTReal),
    ("rain_mm", ogr.OFTReal),
    ("hours", ogr.OFTReal),
    ("runoff", ogr.OFTString),
    ("source", ogr.OFTString),
    ("recorded", ogr.OFTString),
]

_POINT_TYPES = {
    ogr.wkbPoint, ogr.wkbPoint25D, ogr.wkbPointM, ogr.wkbPointZM,
}


def point_layers(path):
    """Names of the point layers of a GeoPackage ([] if it does not exist)."""
    if not path or not os.path.isfile(path):
        return []
    try:
        with exceptions():
            ds = ogr.Open(path, 0)
    except RuntimeError:
        return []
    names = []
    for i in range(ds.GetLayerCount()):
        layer = ds.GetLayerByIndex(i)
        if layer.GetGeomType() in _POINT_TYPES:
            names.append(layer.GetName())
    ds = None
    return names


def _ensure_layer(path, name, crs_wkt):
    """Create the GeoPackage and the layer when missing; add missing fields."""
    if os.path.isfile(path):
        ds = ogr.Open(path, 1)
    else:
        ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    layer = ds.GetLayerByName(name)
    if layer is None:
        srs = osr.SpatialReference(wkt=crs_wkt)
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        layer = ds.CreateLayer(name, srs, ogr.wkbPoint,
                               options=["GEOMETRY_NAME=geom", "FID=fid"])
    existing = {layer.GetLayerDefn().GetFieldDefn(i).GetName()
                for i in range(layer.GetLayerDefn().GetFieldCount())}
    for field, kind in FIELDS:
        if field not in existing:
            layer.CreateField(ogr.FieldDefn(field, kind))
    ds = None


def find_project_layer(path, name):
    """The project's layer for path|name, or None."""
    want = os.path.normcase(os.path.abspath(path))
    for layer in QgsProject.instance().mapLayers().values():
        if not isinstance(layer, QgsVectorLayer):
            continue
        source = layer.source().split("|")
        if os.path.normcase(os.path.abspath(source[0])) != want:
            continue
        parts = dict(p.split("=", 1) for p in source[1:] if "=" in p)
        if parts.get("layername") == name:
            return layer
    return None


def style_points(layer):
    """The marker of the points: a red circle, 1.5 mm, with a white rim."""
    symbol = QgsMarkerSymbol.createSimple({
        "name": "circle",
        "size": str(POINT_SIZE_MM),
        "size_unit": "MM",
        "color": POINT_FILL,
        "outline_color": POINT_STROKE,
        "outline_width": str(POINT_STROKE_MM),
        "outline_width_unit": "MM",
    })
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))


def project_layer(path, name):
    """The project's layer for path|name, added to the project if missing
    at the top of the layer tree (its points drawn as red circles,
    labelled with their numbers, "No. 3"; a layer already in the project
    keeps its own style and place)."""
    layer = find_project_layer(path, name)
    if layer is not None:
        return layer
    layer = QgsVectorLayer(f"{path}|layername={name}", name, "ogr")
    if not layer.isValid():
        raise RuntimeError("The GeoPackage layer could not be opened.")
    style_points(layer)
    label_numbers(layer, QApplication.font().family())
    # At the top of the layer tree, not where QGIS would insert it (above
    # the layer chosen in the panel).
    project = QgsProject.instance()
    project.addMapLayer(layer, False)
    project.layerTreeRoot().insertLayer(0, layer)
    return layer


def record(path, name, crs_wkt, x, y, values):
    """Add one point (x, y in crs_wkt) with values {field: value}.

    Returns the record number given to the point.
    """
    with exceptions():
        _ensure_layer(path, name, crs_wkt)
    layer = project_layer(path, name)
    provider = layer.dataProvider()
    fields = provider.fields()
    no_index = fields.indexOf("no")
    last = provider.maximumValue(no_index) if no_index >= 0 else None
    try:
        number = int(last) + 1
    except (TypeError, ValueError):
        number = 1
    values = dict(values, no=number)
    source_crs = QgsCoordinateReferenceSystem.fromWkt(crs_wkt)
    point = QgsGeometry.fromPointXY(QgsPointXY(x, y))
    if source_crs != layer.crs():
        point.transform(QgsCoordinateTransform(
            source_crs, layer.crs(), QgsProject.instance()))
    feature = QgsFeature(fields)
    feature.setGeometry(point)
    for key, value in values.items():
        index = fields.indexOf(key)
        if index >= 0:
            feature.setAttribute(index, value)
    ok, _added = provider.addFeatures([feature])
    if not ok:
        raise RuntimeError("The point could not be written.")
    layer.updateExtents()
    layer.triggerRepaint()
    return number


def _plain(value):
    """An attribute as a Python value (None for NULL, in QGIS 3 and 4)."""
    if value is None:
        return None
    if hasattr(value, "isNull") and value.isNull():
        return None
    return value


def read_points(path, name):
    """The points of a layer, in the order of their numbers.

    Returns (crs, [(QgsPointXY, {field: value})]); (None, []) when the layer
    cannot be opened.
    """
    layer = QgsVectorLayer(f"{path}|layername={name}", name, "ogr")
    if not layer.isValid():
        return None, []
    names = layer.fields().names()
    points = []
    for feature in layer.getFeatures():
        geom = feature.geometry()
        if geom is None or geom.isEmpty():
            continue
        values = {key: _plain(feature[key]) for key in names}
        points.append((geom.asPoint(), values))

    def number(item):
        try:
            return int(item[1].get("no"))
        except (TypeError, ValueError):
            return 0
    points.sort(key=number)
    return layer.crs(), points
