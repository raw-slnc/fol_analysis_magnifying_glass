# -*- coding: utf-8 -*-
"""Exports of the Records tab.

The cards of every point as a PDF (three points a sheet), and a print layout of
QGIS whose map shows all the points, with a scale bar and the sources of
the layers drawn on it (opened for the user to finish).
"""

import re

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsCsException,
    QgsLayoutItemLabel,
    QgsLayoutItemMap,
    QgsLayoutItemPage,
    QgsLayoutItemScaleBar,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsPalLayerSettings,
    QgsPrintLayout,
    QgsProject,
    QgsRectangle,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QMarginsF, QPointF, QRectF, Qt
from qgis.PyQt.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QPen,
)

from .i18n import tr

# ── the PDF of the cards ──

PDF_DPI = 300
MARGIN_MM = 15.0
CARD_GAP_MM = 3.0
CARD_PAD_MM = 3.0
CARD_NAME_GAP_MM = 4.0
ROW_GAP_MM = 1.0
POINTS_A_SHEET = 3
POINT_GAP_MM = 6.0
TITLE_GAP_MM = 3.0
TEXT_PT = 10.0
MIN_TEXT_PT = 6.0
HEAD_PT = 11.0
TITLE_PT = 13.0
NOTE_PT = 8.5
CARD_BORDER = QColor(195, 194, 193)
NAME_COLOR = QColor(85, 85, 85)
NOTE_COLOR = QColor(102, 102, 102)
WARN_COLOR = QColor(176, 0, 0)


def _mm(writer, mm):
    return mm / 25.4 * writer.resolution()


def _font(family, pt, bold=False):
    font = QFont(family)
    font.setPointSizeF(pt)
    font.setBold(bold)
    return font


def write_cards_pdf(path, family, heading, pages):
    """Write the cards of the points to path (A4, three points a sheet).

    heading: the lines at the top of every sheet (plugin, layer, file).
    pages: one per point: {"title": "No. 3  (3 / 12)",
    "cards": [[head, [(name, value, warn)]], ...] (two by two, in reading
    order), "footer": (left, right)}.
    Every value stays on one line: the text of all the cards is made
    smaller, the same for all, when a value would not fit its card.
    """
    writer = QPdfWriter(path)
    writer.setResolution(PDF_DPI)
    writer.setPageLayout(QPageLayout(
        QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait,
        QMarginsF(MARGIN_MM, MARGIN_MM, MARGIN_MM, MARGIN_MM),
        QPageLayout.Unit.Millimeter))
    painter = QPainter(writer)
    if not painter.isActive():
        raise OSError(path)
    try:
        width = (writer.width() - _mm(writer, CARD_GAP_MM)) / 2.0
        size = _text_size(writer, family, pages, width)
        for i in range(0, len(pages), POINTS_A_SHEET):
            if i:
                writer.newPage()
            _draw_sheet(painter, writer, family, size, heading,
                        pages[i:i + POINTS_A_SHEET])
    finally:
        painter.end()


def _text_size(writer, family, pages, width):
    """The size [pt] of the text of the cards: TEXT_PT, or smaller so that
    the widest value of every card fits on its line."""
    pad = _mm(writer, CARD_PAD_MM)
    gap = _mm(writer, CARD_NAME_GAP_MM)
    metrics = QFontMetricsF(_font(family, TEXT_PT), writer)
    scale = 1.0
    for page in pages:
        for card in page["cards"]:
            names = max((metrics.horizontalAdvance(name)
                         for name, _v, _w in card[1]), default=0.0)
            values = max((metrics.horizontalAdvance(value)
                          for _n, value, _w in card[1]), default=0.0)
            need = names + values
            room = width - 2 * pad - gap
            if need > room > 0:
                scale = min(scale, room / need)
    # A little room for the rounding of the smaller font.
    return max(MIN_TEXT_PT, TEXT_PT * scale * (0.98 if scale < 1 else 1.0))


def _draw_sheet(p, writer, family, size, heading, pages):
    area = QRectF(0, 0, writer.width(), writer.height())
    note = _font(family, NOTE_PT)
    p.setFont(note)
    p.setPen(NOTE_COLOR)
    line = QFontMetricsF(note, writer).height()
    y = 0.0
    for text in heading:
        _line(p, writer, note, QRectF(0, y, area.width(), line), text)
        y += line
    y += _mm(writer, 4)
    # The points at the tops of equal parts of the rest of the sheet (or
    # one after the other when a point is taller than its part), a dashed
    # line between them (where the sheet may be cut), halfway between the
    # bottom of the one and the top of the next.
    part = (area.height() - y) / POINTS_A_SHEET
    y0 = y
    for i, page in enumerate(pages):
        if i:
            top = max(y + _mm(writer, POINT_GAP_MM), y0 + part)
            mid = (y + top) / 2.0
            p.setPen(QPen(CARD_BORDER, _mm(writer, 0.2),
                          Qt.PenStyle.DashLine))
            p.drawLine(QPointF(0, mid), QPointF(area.width(), mid))
            y = top
        y0 = y
        y = _draw_point(p, writer, family, size, page, area.width(), y)


def _draw_point(p, writer, family, size, page, width, y):
    """Draw the title, the cards and the footer of a point from y down;
    returns the y below them."""
    title = _font(family, TITLE_PT, bold=True)
    p.setFont(title)
    p.setPen(Qt.GlobalColor.black)
    t_h = QFontMetricsF(title, writer).height()
    _line(p, writer, title, QRectF(0, y, width, t_h), page["title"])
    y += t_h + _mm(writer, TITLE_GAP_MM)

    gap = _mm(writer, CARD_GAP_MM)
    card_w = (width - gap) / 2.0
    cards = page["cards"]
    for row in range(0, len(cards), 2):
        pair = cards[row:row + 2]
        height = max(_card_height(writer, family, size, card)
                     for card in pair)
        for col, card in enumerate(pair):
            _draw_card(p, writer, family, size, card,
                       QRectF(col * (card_w + gap), y, card_w, height))
        y += height + gap

    note = _font(family, NOTE_PT)
    line = QFontMetricsF(note, writer).height()
    left, right = page["footer"]
    p.setPen(NOTE_COLOR)
    right_w = min(QFontMetricsF(note, writer).horizontalAdvance(right),
                  width / 2.0)
    _line(p, writer, note, QRectF(0, y, width - right_w - gap, line), left)
    _line(p, writer, note, QRectF(width - right_w, y, right_w, line), right,
          Qt.AlignmentFlag.AlignRight)
    return y + line


def _line(p, writer, font, rect, text, align=Qt.AlignmentFlag.AlignLeft):
    """text on one line in rect, cut short with "..." when too long."""
    p.setFont(font)
    text = QFontMetricsF(font, writer).elidedText(
        text, Qt.TextElideMode.ElideMiddle, rect.width())
    p.drawText(rect, int(align) | int(Qt.AlignmentFlag.AlignVCenter), text)


def _card_height(writer, family, size, card):
    pad = _mm(writer, CARD_PAD_MM)
    head = QFontMetricsF(_font(family, HEAD_PT, bold=True), writer).height()
    line = QFontMetricsF(_font(family, size), writer).height()
    rows = len(card[1])
    return (pad + head + _mm(writer, 2) + rows * line
            + max(rows - 1, 0) * _mm(writer, ROW_GAP_MM) + pad)


def _draw_card(p, writer, family, size, card, rect):
    pad = _mm(writer, CARD_PAD_MM)
    radius = _mm(writer, 2)
    p.setPen(QPen(CARD_BORDER, _mm(writer, 0.3)))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect, radius, radius)
    head = _font(family, HEAD_PT, bold=True)
    text = _font(family, size)
    y = rect.top() + pad
    p.setPen(Qt.GlobalColor.black)
    h = QFontMetricsF(head, writer).height()
    _line(p, writer, head,
          QRectF(rect.left() + pad, y, rect.width() - 2 * pad, h), card[0])
    y += h + _mm(writer, 2)
    metrics = QFontMetricsF(text, writer)
    names = max((metrics.horizontalAdvance(name) for name, _v, _w in card[1]),
                default=0.0)
    x = pad + names + _mm(writer, CARD_NAME_GAP_MM)
    w = rect.width() - x - pad
    line = metrics.height()
    for name, value, warn in card[1]:
        p.setPen(NAME_COLOR)
        _line(p, writer, text, QRectF(rect.left() + pad, y, x - pad, line),
              name)
        p.setPen(WARN_COLOR if warn else Qt.GlobalColor.black)
        _line(p, writer, text, QRectF(rect.left() + x, y, w, line), value)
        y += line + _mm(writer, ROW_GAP_MM)


# ── the print layout of the map ──

LAYOUT_MARGIN_MM = 10.0
LAYOUT_TITLE_MM = 10.0
# The strip below the map for the sources of the layers drawn on it.
LAYOUT_CREDITS_MM = 6.0
AREAS_NOTE_PT = 8
CREDITS_PT = 7.0
# The labels of the numbers of the points on the map.
LABEL_PT = 9.0
LABEL_DIST_MM = 1.2
LABEL_BUFFER_MM = 0.6
# The scale bar inside the map, at its lower left.
SCALEBAR_INSET_MM = 4.0
# Room round the points on the map (a share of their spread), and the least
# size of the map's extent [m] (one point alone has no spread).
MAP_PAD = 0.15
MAP_MIN_M = 200.0
# Sources known from the address of a layer, for layers whose metadata has
# no rights: (part of the address, English, Japanese).
KNOWN_SOURCES = (
    ("openstreetmap.org", "© OpenStreetMap contributors",
     "© OpenStreetMap contributors"),
    ("cyberjapandata.gsi.go.jp",
     "GSI Tiles (Geospatial Information Authority of Japan)",
     "地理院タイル（国土地理院）"),
    ("maps.gsi.go.jp",
     "GSI Tiles (Geospatial Information Authority of Japan)",
     "地理院タイル（国土地理院）"),
)

SOURCE_PREFIX = re.compile(r"^(出典|sources?)\s*[:：]\s*", re.IGNORECASE)


def unique_layout_name(base):
    manager = QgsProject.instance().layoutManager()
    name, n = base, 2
    while manager.layoutByName(name) is not None:
        name = f"{base} ({n})"
        n += 1
    return name


def label_numbers(layer, family):
    """Label the points with their numbers (the "no" field) as on the
    cards of the PDF: "No. 3"."""
    settings = QgsPalLayerSettings()
    settings.fieldName = "'No. ' || \"no\""
    settings.isExpression = True
    # Cartographic placement, the distance from the edge of the marker
    # (not its centre), so that the label and its buffer stay off the
    # point whatever the size of the marker.
    settings.placement = Qgis.LabelPlacement.OrderedPositionsAroundPoint
    settings.offsetType = Qgis.LabelOffsetType.FromSymbolBounds
    # Right of the point first, so that a label next to another point is
    # not read as that point's: QGIS's own order puts top left second.
    position = Qgis.LabelPredefinedPointPosition
    point = settings.pointSettings()
    point.setPredefinedPositionOrder([
        position.MiddleRight, position.TopRight, position.BottomRight,
        position.TopSlightlyRight, position.BottomSlightlyRight,
        position.MiddleLeft, position.TopLeft, position.BottomLeft])
    settings.setPointSettings(point)
    settings.dist = LABEL_DIST_MM
    settings.distUnits = Qgis.RenderUnit.Millimeters
    text = QgsTextFormat()
    text.setFont(_font(family, LABEL_PT, bold=True))
    text.setSize(LABEL_PT)
    # A buffer of its own: the one text.buffer() gives is not taken back.
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(True)
    buffer.setSize(LABEL_BUFFER_MM)
    buffer.setSizeUnit(Qgis.RenderUnit.Millimeters)
    buffer.setColor(QColor(255, 255, 255))
    text.setBuffer(buffer)
    settings.setFormat(text)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)
    layer.triggerRepaint()


def map_layout(layer, name, title, family, areas=None):
    """A print layout (A4 landscape) with a title, a map showing all the
    points of layer and their catchments (the layer areas, or None; what
    they are is told at the right of the title; a scale bar at its lower
    left) and, below it, the sources of the layers drawn on the map; added to the project. Returns
    the layout."""
    project = QgsProject.instance()
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(name)
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", QgsLayoutItemPage.Orientation.Landscape)
    size = page.pageSize()
    mm = Qgis.LayoutUnit.Millimeters
    width = size.width() - 2 * LAYOUT_MARGIN_MM

    label = QgsLayoutItemLabel(layout)
    label.setText(title)
    text = QgsTextFormat()
    text.setFont(_font(family, 14, bold=True))
    text.setSize(14)
    label.setTextFormat(text)
    layout.addLayoutItem(label)
    label.attemptMove(QgsLayoutPoint(LAYOUT_MARGIN_MM, LAYOUT_MARGIN_MM, mm))
    label.attemptResize(QgsLayoutSize(width, LAYOUT_TITLE_MM, mm))

    node = project.layerTreeRoot().findLayer(areas.id()) \
        if areas is not None else None
    if node is None or not node.isVisible():
        areas = None        # unchecked: not on the map
    if areas is not None:
        _areas_note(layout, areas, family, size.width())

    item = QgsLayoutItemMap(layout)
    layout.addLayoutItem(item)
    top = LAYOUT_MARGIN_MM + LAYOUT_TITLE_MM + 2.0
    bottom = size.height() - LAYOUT_MARGIN_MM - LAYOUT_CREDITS_MM
    item.attemptMove(QgsLayoutPoint(LAYOUT_MARGIN_MM, top, mm))
    item.attemptResize(QgsLayoutSize(width, bottom - top, mm))
    item.setFrameEnabled(True)
    item.setCrs(project.crs())
    extent = _points_extent(layer, project, areas)
    item.zoomToExtent(extent)

    _scale_bar(layout, item, LAYOUT_MARGIN_MM, bottom)

    credits = map_credits(project, item.extent())
    if credits:
        source = QgsLayoutItemLabel(layout)
        source.setText(tr("Sources: ", "出典：") + " / ".join(credits))
        text = QgsTextFormat()
        text.setFont(_font(family, CREDITS_PT))
        text.setSize(CREDITS_PT)
        text.setColor(NOTE_COLOR)
        source.setTextFormat(text)
        source.setVAlign(Qt.AlignmentFlag.AlignVCenter)
        layout.addLayoutItem(source)
        source.attemptMove(QgsLayoutPoint(LAYOUT_MARGIN_MM, bottom, mm))
        source.attemptResize(QgsLayoutSize(width, LAYOUT_CREDITS_MM, mm))
    project.layoutManager().addLayout(layout)
    return layout


def _areas_note(layout, areas, family, page_width):
    """What the light blue is, at the right end of the title's line."""
    cut = any(feature["dem_edge"] == 1 for feature in areas.getFeatures())
    note = tr("Light blue: the catchment of each point",
              "水色：各ポイントの集水範囲")
    if cut:
        note += tr(" (dashed: cut off by the edge of the DEM)",
                   "（破線：DEM の端で切れているもの）")
    label = QgsLayoutItemLabel(layout)
    label.setText(note)
    text = QgsTextFormat()
    text.setFont(_font(family, AREAS_NOTE_PT))
    text.setSize(AREAS_NOTE_PT)
    text.setColor(NOTE_COLOR)
    label.setTextFormat(text)
    label.setHAlign(Qt.AlignmentFlag.AlignRight)
    label.setVAlign(Qt.AlignmentFlag.AlignBottom)
    layout.addLayoutItem(label)
    width = (page_width - 2 * LAYOUT_MARGIN_MM) / 2.0
    mm = Qgis.LayoutUnit.Millimeters
    label.attemptMove(QgsLayoutPoint(
        page_width - LAYOUT_MARGIN_MM - width, LAYOUT_MARGIN_MM, mm))
    label.attemptResize(QgsLayoutSize(width, LAYOUT_TITLE_MM, mm))


def _scale_bar(layout, item, left, bottom):
    """A scale bar in metres inside the map item, at its lower left: two
    segments left of 0 and four right of it, 1.5 mm high, on a white
    backing."""
    bar = QgsLayoutItemScaleBar(layout)
    bar.setStyle("Single Box")
    bar.setLinkedMap(item)
    bar.applyDefaultSize()
    bar.setUnits(Qgis.DistanceUnit.Meters)
    bar.setUnitLabel("m")
    bar.setNumberOfSegments(4)
    bar.setNumberOfSegmentsLeft(2)
    bar.setHeight(1.5)
    bar.setBackgroundEnabled(True)
    bar.setBackgroundColor(QColor(255, 255, 255, 220))
    bar.setBoxContentSpace(1.5)
    layout.addLayoutItem(bar)
    bar.refreshItemSize()
    height = bar.sizeWithUnits().height()
    bar.attemptMove(QgsLayoutPoint(
        left + SCALEBAR_INSET_MM, bottom - SCALEBAR_INSET_MM - height,
        Qgis.LayoutUnit.Millimeters))


def map_credits(project, extent):
    """The sources of the layers drawn on the map (shown in the layer tree,
    over extent in the project's CRS): the rights of their metadata, or
    the source known from their address. Each once, in the order of the
    layer tree."""
    credits = []
    for node in project.layerTreeRoot().findLayers():
        layer = node.layer()
        if layer is None or not node.isVisible():
            continue
        if not _may_draw(layer, project, extent):
            continue
        for text in _layer_credits(layer):
            if text not in credits:
                credits.append(text)
    return credits


def _may_draw(layer, project, extent):
    """False only when the layer lies away from extent (a layer that cannot
    be placed is taken as drawn)."""
    box = layer.extent()
    if layer.crs() != project.crs():
        try:
            box = QgsCoordinateTransform(
                layer.crs(), project.crs(), project).transformBoundingBox(box)
        except QgsCsException:
            return True
    return box.isEmpty() or box.intersects(extent)


def _layer_credits(layer):
    # Rights that begin with their own "Source:" (出典：), shown after the
    # strip's: without it.
    rights = [SOURCE_PREFIX.sub("", text.strip())
              for text in layer.metadata().rights() if text.strip()]
    rights = [text for text in rights if text]
    if rights:
        return rights
    source = layer.source()
    return [tr(en, ja) for part, en, ja in KNOWN_SOURCES
            if part in source][:1]


def _points_extent(layer, project, areas=None):
    """The points and their catchments (areas), with room around them."""
    extent = None
    for part in (layer, areas):
        if part is None:
            continue
        part.updateExtents()
        box = QgsRectangle(part.extent())
        if part.crs() != project.crs():
            box = QgsCoordinateTransform(
                part.crs(), project.crs(), project).transformBoundingBox(box)
        if extent is None:
            extent = box
        else:
            extent.combineExtentWith(box)
    least = MAP_MIN_M / 111000.0 if project.crs().isGeographic() \
        else MAP_MIN_M
    width = max(extent.width() * (1.0 + 2 * MAP_PAD), least)
    height = max(extent.height() * (1.0 + 2 * MAP_PAD), least)
    c = extent.center()
    return QgsRectangle(c.x() - width / 2.0, c.y() - height / 2.0,
                        c.x() + width / 2.0, c.y() + height / 2.0)
