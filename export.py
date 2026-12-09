# -*- coding: utf-8 -*-
"""Exports of the Records tab.

The cards of every point as a PDF (one point a page), and a print layout of
QGIS whose map shows all the points (opened for the user to finish).
"""

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsLayoutItemLabel,
    QgsLayoutItemMap,
    QgsLayoutItemPage,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsPalLayerSettings,
    QgsPrintLayout,
    QgsProject,
    QgsRectangle,
    QgsTextFormat,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QMarginsF, QRectF, Qt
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

# ── the PDF of the cards ──

PDF_DPI = 300
MARGIN_MM = 15.0
CARD_GAP_MM = 5.0
CARD_PAD_MM = 4.0
TEXT_PT = 10.0
HEAD_PT = 11.0
TITLE_PT = 16.0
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
    """Write the cards of the points to path (A4, one point a page).

    heading: the lines at the top of every page (plugin, layer, file).
    pages: one per point: {"title": "No. 3  (3 / 12)",
    "cards": [[head, [(name, value, warn)]], ...] (two by two, in reading
    order), "footer": (left, right)}.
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
        for i, page in enumerate(pages):
            if i:
                writer.newPage()
            _draw_page(painter, writer, family, heading, page)
    finally:
        painter.end()


def _draw_page(p, writer, family, heading, page):
    area = QRectF(0, 0, writer.width(), writer.height())
    y = 0.0
    note = _font(family, NOTE_PT)
    p.setFont(note)
    p.setPen(NOTE_COLOR)
    line = QFontMetricsF(note, writer).height()
    for text in heading:
        p.drawText(QRectF(0, y, area.width(), line),
                   Qt.AlignmentFlag.AlignLeft, text)
        y += line
    y += _mm(writer, 4)
    title = _font(family, TITLE_PT, bold=True)
    p.setFont(title)
    p.setPen(Qt.GlobalColor.black)
    t_h = QFontMetricsF(title, writer).height()
    p.drawText(QRectF(0, y, area.width(), t_h),
               Qt.AlignmentFlag.AlignLeft, page["title"])
    y += t_h + _mm(writer, 5)

    gap = _mm(writer, CARD_GAP_MM)
    width = (area.width() - gap) / 2.0
    cards = page["cards"]
    for row in range(0, len(cards), 2):
        pair = cards[row:row + 2]
        heights = [_card_height(p, writer, family, card, width)
                   for card in pair]
        height = max(heights)
        for col, card in enumerate(pair):
            _draw_card(p, writer, family, card,
                       QRectF(col * (width + gap), y, width, height))
        y += height + gap

    left, right = page["footer"]
    p.setFont(note)
    p.setPen(NOTE_COLOR)
    p.drawText(QRectF(0, y, area.width() / 2.0, line),
               Qt.AlignmentFlag.AlignLeft, left)
    p.drawText(QRectF(area.width() / 2.0, y, area.width() / 2.0, line),
               Qt.AlignmentFlag.AlignRight, right)


def _card_columns(p, writer, family, card, width):
    """(x of the values, width of the values) inside a card."""
    pad = _mm(writer, CARD_PAD_MM)
    metrics = QFontMetricsF(_font(family, TEXT_PT), writer)
    names = max((metrics.horizontalAdvance(name) for name, _v, _w in card[1]),
                default=0.0)
    x = pad + names + _mm(writer, 4)
    return x, width - x - pad


def _wrapped_height(writer, font, text, width):
    rect = QFontMetricsF(font, writer).boundingRect(
        QRectF(0, 0, width, 1e6), int(Qt.TextFlag.TextWordWrap), text)
    return rect.height()


def _card_height(p, writer, family, card, width):
    pad = _mm(writer, CARD_PAD_MM)
    head = _font(family, HEAD_PT, bold=True)
    text = _font(family, TEXT_PT)
    x, w = _card_columns(p, writer, family, card, width)
    height = pad + QFontMetricsF(head, writer).height() + _mm(writer, 2)
    for _name, value, _warn in card[1]:
        height += _wrapped_height(writer, text, value, w) + _mm(writer, 1.5)
    return height + pad


def _draw_card(p, writer, family, card, rect):
    pad = _mm(writer, CARD_PAD_MM)
    radius = _mm(writer, 2)
    p.setPen(QPen(CARD_BORDER, _mm(writer, 0.3)))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect, radius, radius)
    head = _font(family, HEAD_PT, bold=True)
    text = _font(family, TEXT_PT)
    y = rect.top() + pad
    p.setFont(head)
    p.setPen(Qt.GlobalColor.black)
    h = QFontMetricsF(head, writer).height()
    p.drawText(QRectF(rect.left() + pad, y, rect.width() - 2 * pad, h),
               Qt.AlignmentFlag.AlignLeft, card[0])
    y += h + _mm(writer, 2)
    x, w = _card_columns(p, writer, family, card, rect.width())
    p.setFont(text)
    for name, value, warn in card[1]:
        vh = _wrapped_height(writer, text, value, w)
        p.setPen(NAME_COLOR)
        p.drawText(QRectF(rect.left() + pad, y, x - pad, vh),
                   Qt.AlignmentFlag.AlignLeft, name)
        p.setPen(WARN_COLOR if warn else Qt.GlobalColor.black)
        p.drawText(QRectF(rect.left() + x, y, w, vh),
                   int(Qt.AlignmentFlag.AlignLeft) |
                   int(Qt.TextFlag.TextWordWrap), value)
        y += vh + _mm(writer, 1.5)


# ── the print layout of the map ──

LAYOUT_MARGIN_MM = 10.0
LAYOUT_TITLE_MM = 10.0
# Room round the points on the map (a share of their spread), and the least
# size of the map's extent [m] (one point alone has no spread).
MAP_PAD = 0.15
MAP_MIN_M = 200.0


def unique_layout_name(base):
    manager = QgsProject.instance().layoutManager()
    name, n = base, 2
    while manager.layoutByName(name) is not None:
        name = f"{base} ({n})"
        n += 1
    return name


def label_numbers(layer, family):
    """Label the points with their numbers (the "no" field)."""
    settings = QgsPalLayerSettings()
    settings.fieldName = "no"
    settings.isExpression = False
    text = QgsTextFormat()
    text.setFont(_font(family, 10, bold=True))
    text.setSize(10)
    buffer = text.buffer()
    buffer.setEnabled(True)
    buffer.setSize(1.0)
    buffer.setColor(QColor(255, 255, 255))
    text.setBuffer(buffer)
    settings.setFormat(text)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)
    layer.triggerRepaint()


def map_layout(layer, name, title, family):
    """A print layout (A4 landscape) with a title and a map showing all the
    points of layer, added to the project. Returns the layout."""
    project = QgsProject.instance()
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(name)
    page = layout.pageCollection().page(0)
    page.setPageSize("A4", QgsLayoutItemPage.Orientation.Landscape)
    size = page.pageSize()
    mm = Qgis.LayoutUnit.Millimeters

    label = QgsLayoutItemLabel(layout)
    label.setText(title)
    text = QgsTextFormat()
    text.setFont(_font(family, 14, bold=True))
    text.setSize(14)
    label.setTextFormat(text)
    layout.addLayoutItem(label)
    label.attemptMove(QgsLayoutPoint(LAYOUT_MARGIN_MM, LAYOUT_MARGIN_MM, mm))
    label.attemptResize(QgsLayoutSize(
        size.width() - 2 * LAYOUT_MARGIN_MM, LAYOUT_TITLE_MM, mm))

    item = QgsLayoutItemMap(layout)
    layout.addLayoutItem(item)
    top = LAYOUT_MARGIN_MM + LAYOUT_TITLE_MM + 2.0
    item.attemptMove(QgsLayoutPoint(LAYOUT_MARGIN_MM, top, mm))
    item.attemptResize(QgsLayoutSize(
        size.width() - 2 * LAYOUT_MARGIN_MM,
        size.height() - top - LAYOUT_MARGIN_MM, mm))
    item.setFrameEnabled(True)
    item.setCrs(project.crs())
    item.zoomToExtent(_points_extent(layer, project))
    project.layoutManager().addLayout(layout)
    return layout


def _points_extent(layer, project):
    layer.updateExtents()
    extent = QgsRectangle(layer.extent())
    if layer.crs() != project.crs():
        extent = QgsCoordinateTransform(
            layer.crs(), project.crs(), project).transformBoundingBox(extent)
    least = MAP_MIN_M / 111000.0 if project.crs().isGeographic() \
        else MAP_MIN_M
    width = max(extent.width() * (1.0 + 2 * MAP_PAD), least)
    height = max(extent.height() * (1.0 + 2 * MAP_PAD), least)
    c = extent.center()
    return QgsRectangle(c.x() - width / 2.0, c.y() - height / 2.0,
                        c.x() + width / 2.0, c.y() + height / 2.0)
