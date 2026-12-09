# -*- coding: utf-8 -*-
"""The picture in the lens.

The lens does not draw the map itself: that would render every layer again
at each move of the glass, and the picture would lag behind. It shows
pictures that are already there:

- x1 (see-through): the main map's own picture under the lens, copied as it
  is on the screen (FOL's drawings and the band included).
- x2, x4: a wider picture round the point, rendered once in the background
  at the larger scale; moving the glass only slides it. Near its edge, or
  when the main map has been drawn again, the next one is rendered. Until it
  is ready the main map's picture is enlarged (blurred) in its place.
"""

from qgis.core import (
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsMapToPixel,
    QgsRectangle,
)
from qgis.PyQt.QtCore import QObject, QPoint, QPointF, QRectF, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QImage, QPainter, QRegion
from qgis.PyQt.QtWidgets import QWidget

from .overlay import paint_shapes

RENDER_FACTOR = 3.0     # side of the rendered picture : lens diameter
# Render the next picture when the lens comes this close to its edge
# (: lens radius).
REFRESH_MARGIN = 0.5
GRAB_DELAY_MS = 15      # gathers the main map's changes into one copy


def _draw_part(painter, target, image, source):
    """Draw the source rectangle of image (pixels; it may reach beyond the
    image) into target, leaving out what lies beyond the image."""
    inside = source.intersected(QRectF(image.rect()))
    if inside.isEmpty():
        return
    sx = target.width() / source.width()
    sy = target.height() / source.height()
    part = QRectF(target.x() + (inside.x() - source.x()) * sx,
                  target.y() + (inside.y() - source.y()) * sy,
                  inside.width() * sx, inside.height() * sy)
    painter.drawImage(part, image, inside)


class LensView(QWidget):
    """The round lens: pictures, then the drawings (when given)."""

    def __init__(self, parent, diameter):
        super().__init__(parent)
        self.set_diameter(diameter)
        # The lens only shows: the mouse goes to the glass.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.background = Qt.GlobalColor.white
        self._pictures = []     # (QImage, source QRectF in its pixels)
        self._shapes = []
        self._to_pixel = None   # QTransform: map -> lens pixels

    def set_diameter(self, diameter):
        self.setFixedSize(diameter, diameter)
        self.setMask(QRegion(0, 0, diameter, diameter,
                             QRegion.RegionType.Ellipse))

    def show_pictures(self, pictures, shapes=(), to_pixel=None):
        self._pictures = pictures
        self._shapes = list(shapes)
        self._to_pixel = to_pixel
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        target = QRectF(self.rect())
        p.fillRect(target, self.background)
        for image, source in self._pictures:
            _draw_part(p, target, image, source)
        if self._shapes and self._to_pixel is not None:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_shapes(p, self._shapes, self._to_pixel)
        p.end()


class _Picture:
    """A rendered picture and how it lies on the map."""

    def __init__(self, image, settings):
        self.image = image
        self.to_pixel = settings.mapToPixel().transform()
        self.side = settings.outputSize().width()
        self.crs = settings.destinationCrs()
        self.rotation = settings.rotation()
        self.units_per_pixel = settings.mapUnitsPerPixel()

    def fits(self, settings, units_per_pixel):
        return (self.crs == settings.destinationCrs()
                and abs(self.rotation - settings.rotation()) < 1e-9
                and abs(self.units_per_pixel - units_per_pixel)
                <= 1e-9 * units_per_pixel)


class LensSource(QObject):
    """Feeds the lens view with the main map round the glass's centre."""

    def __init__(self, main_canvas, view, drawing):
        super().__init__(view)
        self.main = main_canvas
        self.view = view
        self.drawing = drawing
        self.magnification = 1
        self.center = None          # lens centre on the screen
        self._picture = None
        self._stale = True          # the picture's content is out of date
        self._job = None
        self._jobSettings = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(GRAB_DELAY_MS)
        self._timer.timeout.connect(self.refresh)
        # The main map's picture changes (drawn, panned, rubber bands).
        self.main.scene().changed.connect(self._schedule)
        self.main.mapCanvasRefreshed.connect(self.content_changed)

    def shutdown(self):
        for signal, slot in ((self.main.scene().changed, self._schedule),
                             (self.main.mapCanvasRefreshed,
                              self.content_changed)):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._timer.stop()
        if self._job is not None:
            self._job.finished.disconnect(self._rendered)
            self._job.cancel()
            self._job = None

    def update(self, center, magnification):
        self.center = QPointF(center)
        self.magnification = magnification
        self.refresh()

    def content_changed(self, *_args):
        """The layers or their data changed: render the picture again."""
        self._stale = True
        self._schedule()

    def _schedule(self, *_args):
        if not self._timer.isActive():
            self._timer.start()

    # ── the pictures ──

    def _local(self):
        """The lens centre on the main map's widget (fractional pixels)."""
        return self.center - QPointF(self.main.mapToGlobal(QPoint(0, 0)))

    def _copy_main(self, local, side):
        """The main map's own picture: the square of `side` pixels round
        local, scaled to the lens."""
        d = self.view.width()
        ratio = self.view.devicePixelRatioF()
        image = QImage(int(round(d * ratio)), int(round(d * ratio)),
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        image.fill(self.main.canvasColor())
        source = QRectF(local.x() - side / 2.0, local.y() - side / 2.0,
                        side, side).toRect()
        p = QPainter(image)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.main.render(p, QRectF(0, 0, d, d), source,
                         Qt.AspectRatioMode.IgnoreAspectRatio)
        p.end()
        return image, QRectF(image.rect())

    def refresh(self):
        if self.center is None:
            return
        d = float(self.view.width())
        r = d / 2.0
        mag = float(self.magnification)
        local = self._local()
        self.view.background = self.main.canvasColor()
        main_copy = self._copy_main(local, d / mag)
        if mag <= 1.0:
            self.view.show_pictures([main_copy])
            return
        settings = self.main.mapSettings()
        to_map, ok = settings.mapToPixel().transform().inverted()
        if not ok:
            self.view.show_pictures([main_copy])
            return
        point = to_map.map(local)
        units = settings.mapUnitsPerPixel() / mag
        picture = self._picture
        if picture is None or not picture.fits(settings, units):
            self.view.show_pictures([main_copy])
            self._render(point, units)
            return
        at = picture.to_pixel.map(point)
        ratio = picture.image.devicePixelRatio()
        source = QRectF((at.x() - r) * ratio, (at.y() - r) * ratio,
                        d * ratio, d * ratio)
        pictures = [(picture.image, source)]
        if not QRectF(picture.image.rect()).contains(source):
            pictures.insert(0, main_copy)
        lens = QgsMapToPixel(units, point.x(), point.y(), int(d), int(d),
                             settings.rotation()).transform()
        self.view.show_pictures(pictures, self.drawing.shapes(), lens)
        margin = r * REFRESH_MARGIN
        near_edge = (at.x() - r < margin or at.y() - r < margin
                     or at.x() + r > picture.side - margin
                     or at.y() + r > picture.side - margin)
        if near_edge or self._stale:
            self._render(point, units)

    def _render(self, point, units):
        """Render the next picture round point in the background. One at a
        time: when it is done the lens looks again at where it is."""
        if self._job is not None:
            return
        side = int(round(self.view.width() * RENDER_FACTOR))
        half = side * units / 2.0
        settings = QgsMapSettings(self.main.mapSettings())
        settings.setOutputSize(QSize(side, side))
        settings.setExtent(QgsRectangle(point.x() - half, point.y() - half,
                                        point.x() + half, point.y() + half))
        self._stale = False
        self._jobSettings = settings
        self._job = QgsMapRendererParallelJob(settings)
        self._job.finished.connect(self._rendered)
        self._job.start()

    def _rendered(self):
        job, self._job = self._job, None
        if job is None:
            return
        self._picture = _Picture(job.renderedImage(), self._jobSettings)
        self._jobSettings = None
        self.refresh()
