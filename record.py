# -*- coding: utf-8 -*-
"""Recording measured points in a GeoPackage.

One GeoPackage per project plan; one point layer per road line or per kind
(culverts, cross drains). Each record is one point with the measured values.
Its catchment, band and A are kept beside it, in one polygon table of the
GeoPackage for all the layers (AREAS_TABLE), to be shown again on the map
and, as a layer of the project, on the exported map.
"""

import os

from osgeo import ogr, osr
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsSingleSymbolRenderer,
    QgsSymbolLayer,
    QgsVectorLayer,
)

from qgis.PyQt.QtWidgets import QApplication

from .core.gdal_scope import exceptions
from .export import label_numbers
from .i18n import tr

# The marker of the points of a layer placed in the project.
POINT_SIZE_MM = 1.5
POINT_FILL = "#db1e2a"
POINT_STROKE = "#ffffff"
POINT_STROKE_MM = 0.2

# The catchments of a layer placed in the project: the light blue they are
# measured in, the fill thinner, as they lie over one another.
AREA_FILL = "0,150,220,30"
AREA_STROKE = "0,150,220,255"
AREA_STROKE_MM = 0.35
# The layer property telling whose catchments a layer shows.
AREA_PROPERTY = "fol_analysis_magnifying_glass/catchments_of"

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

# The catchments of the records of all the point layers: the catchment as
# the geometry, the point layer and number it belongs to, the band (its
# outline as WKT) and A, in the table's CRS; dem_edge as in the points (1:
# cut off by the edge of the DEM).
AREAS_TABLE = "magnifier_catchments"
AREA_FIELDS = [
    ("layer", ogr.OFTString),
    ("no", ogr.OFTInteger),
    ("band_wkt", ogr.OFTString),
    ("a_x", ogr.OFTReal),
    ("a_y", ogr.OFTReal),
    ("dem_edge", ogr.OFTInteger),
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
    if layer is not None and layer.GetGeomType() not in _POINT_TYPES:
        ds = None
        raise RuntimeError(f"{name} is not a point layer.")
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


def record(path, name, crs_wkt, x, y, values, area=None):
    """Add one point (x, y in crs_wkt) with values {field: value}, and its
    area: {"catchment": QgsGeometry or None, "band": [(x, y)] (the band's
    outline), "a": (x, y) or None}, all in crs_wkt.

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
    if area is not None:
        with exceptions():
            _write_area(path, name, number, crs_wkt, area,
                        values.get("dem_edge"))
        shown = find_areas_layer(path, name)
        if shown is not None:
            _refresh_areas(shown, name, _numbers(layer))
    return number


def find_areas_layer(path, name):
    """The project's layer of the catchments of layer name, or None."""
    want = os.path.normcase(os.path.abspath(path))
    for layer in QgsProject.instance().mapLayers().values():
        if isinstance(layer, QgsVectorLayer) and \
                layer.customProperty(AREA_PROPERTY) == name and \
                os.path.normcase(os.path.abspath(
                    layer.source().split("|")[0])) == want:
            return layer
    return None


def _numbers(layer):
    """The numbers of the points of layer."""
    numbers = set()
    for feature in layer.getFeatures():
        try:
            numbers.add(int(_plain(feature["no"])))
        except (TypeError, ValueError):
            continue
    return sorted(numbers)


def _refresh_areas(layer, name, numbers):
    """Show the catchments of the points numbered numbers (those of points
    deleted since stay in the table, but are not drawn)."""
    quoted = name.replace("'", "''")
    listed = ", ".join(str(number) for number in numbers) or "NULL"
    layer.setSubsetString(f"\"layer\" = '{quoted}' AND \"no\" IN ({listed})")
    layer.dataProvider().reloadData()
    layer.updateExtents()
    layer.triggerRepaint()


def style_areas(layer):
    """Light blue, the outline dashed where the DEM's edge cuts it off; the
    larger first, so that a catchment within another lies over it."""
    symbol = QgsFillSymbol.createSimple({
        "color": AREA_FILL,
        "outline_color": AREA_STROKE,
        "outline_width": str(AREA_STROKE_MM),
        "outline_width_unit": "MM",
    })
    symbol.symbolLayer(0).setDataDefinedProperty(
        QgsSymbolLayer.Property.StrokeStyle,
        QgsProperty.fromExpression(
            "if(\"dem_edge\" = 1, 'dash', 'solid')"))
    renderer = QgsSingleSymbolRenderer(symbol)
    renderer.setOrderBy(QgsFeatureRequest.OrderBy([
        QgsFeatureRequest.OrderByClause("area(@geometry)", False)]))
    renderer.setOrderByEnabled(True)
    layer.setRenderer(renderer)


def project_areas_layer(path, name):
    """The catchments of layer name as a layer of the project, added right
    under the points when missing (one already there keeps its style and
    place). None when no catchment was kept."""
    points = project_layer(path, name)
    numbers = _numbers(points)
    areas = read_areas(path, name)
    if not any(number in areas and areas[number][1] is not None
               for number in numbers):
        return None
    layer = find_areas_layer(path, name)
    if layer is not None:
        _refresh_areas(layer, name, numbers)
        return layer
    with exceptions():
        ds = ogr.Open(path, 1)
        _add_area_fields(ds.GetLayerByName(AREAS_TABLE))
        ds = None
    layer = QgsVectorLayer(
        f"{path}|layername={AREAS_TABLE}",
        tr(f"{name} - catchments", f"{name} 集水範囲"), "ogr")
    if not layer.isValid():
        raise RuntimeError("The catchments could not be opened.")
    layer.setCustomProperty(AREA_PROPERTY, name)
    _refresh_areas(layer, name, numbers)
    style_areas(layer)
    project = QgsProject.instance()
    project.addMapLayer(layer, False)
    root = project.layerTreeRoot()
    node = root.findLayer(points.id())
    parent = node.parent() if node is not None else root
    index = parent.children().index(node) + 1 if node is not None else 0
    parent.insertLayer(index, layer)
    return layer


def _add_area_fields(table):
    """Add to the table of the catchments the fields it lacks."""
    defn = table.GetLayerDefn()
    existing = {defn.GetFieldDefn(i).GetName()
                for i in range(defn.GetFieldCount())}
    for field, kind in AREA_FIELDS:
        if field not in existing:
            table.CreateField(ogr.FieldDefn(field, kind))


def _write_area(path, name, number, crs_wkt, area, dem_edge=None):
    """Keep the area of record number of layer name (in place of one of
    the same number, left by a point deleted since)."""
    ds = ogr.Open(path, 1)
    table = ds.GetLayerByName(AREAS_TABLE)
    if table is None:
        srs = osr.SpatialReference(wkt=crs_wkt)
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        table = ds.CreateLayer(AREAS_TABLE, srs, ogr.wkbMultiPolygon,
                               options=["GEOMETRY_NAME=geom", "FID=fid"])
    _add_area_fields(table)
    table_wkt = table.GetSpatialRef().ExportToWkt()
    xform = None
    source = QgsCoordinateReferenceSystem.fromWkt(crs_wkt)
    target = QgsCoordinateReferenceSystem.fromWkt(table_wkt)
    if source != target:
        xform = QgsCoordinateTransform(source, target, QgsProject.instance())

    def placed(geom):
        geom = QgsGeometry(geom)
        if xform is not None:
            geom.transform(xform)
        return geom

    quoted = name.replace("'", "''")
    table.SetAttributeFilter(f"layer = '{quoted}' AND no = {int(number)}")
    old = [feature.GetFID() for feature in table]
    table.SetAttributeFilter(None)
    for fid in old:
        table.DeleteFeature(fid)
    feature = ogr.Feature(table.GetLayerDefn())
    feature.SetField("layer", name)
    feature.SetField("no", int(number))
    if dem_edge is not None:
        feature.SetField("dem_edge", int(dem_edge))
    band = area.get("band")
    if band:
        outline = QgsGeometry.fromPolygonXY(
            [[QgsPointXY(px, py) for px, py in band]])
        feature.SetField("band_wkt", placed(outline).asWkt())
    a_xy = area.get("a")
    if a_xy is not None:
        a = placed(QgsGeometry.fromPointXY(QgsPointXY(*a_xy))).asPoint()
        feature.SetField("a_x", a.x())
        feature.SetField("a_y", a.y())
    catchment = area.get("catchment")
    if catchment is not None and not catchment.isEmpty():
        geom = placed(catchment)
        geom.convertToMultiType()
        feature.SetGeometry(ogr.CreateGeometryFromWkb(bytes(geom.asWkb())))
    table.CreateFeature(feature)
    ds = None


def read_areas(path, name):
    """The kept areas of the records of layer name: {number: (crs_wkt,
    catchment QgsGeometry or None, band outline [(x, y)] or None, A (x, y)
    or None)}; {} when there are none."""
    if not path or not os.path.isfile(path):
        return {}
    layer = QgsVectorLayer(f"{path}|layername={AREAS_TABLE}", AREAS_TABLE,
                           "ogr")
    if not layer.isValid():
        return {}
    crs_wkt = layer.crs().toWkt()
    quoted = name.replace("'", "''")
    layer.setSubsetString(f"\"layer\" = '{quoted}'")
    areas = {}
    for feature in layer.getFeatures():
        try:
            number = int(_plain(feature["no"]))
        except (TypeError, ValueError):
            continue
        geom = feature.geometry()
        catchment = None if geom is None or geom.isEmpty() \
            else QgsGeometry(geom)
        band = None
        wkt = _plain(feature["band_wkt"])
        if wkt:
            outline = QgsGeometry.fromWkt(wkt)
            if not outline.isEmpty():
                band = [(p.x(), p.y()) for p in outline.asPolygon()[0]]
        a_x, a_y = _plain(feature["a_x"]), _plain(feature["a_y"])
        a_xy = (a_x, a_y) if a_x is not None and a_y is not None else None
        areas[number] = (crs_wkt, catchment, band, a_xy)
    return areas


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
