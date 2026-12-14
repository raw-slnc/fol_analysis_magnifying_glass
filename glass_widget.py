# -*- coding: utf-8 -*-
"""The gourd-shaped magnifying glass.

A large circle (the lens: the map under it, with a fixed cross) joined to a small
circle (the handle). The lens's centre is the point measured: the point of
the main map under it. The glass is dragged from anywhere on it. When the
handle touches an edge of the screen, the handle swings round the lens, like
a spring, to the inner side. If the glass was held by the handle the drag
lets go there; held anywhere else, the drag goes on. The handle points to one
of four diagonals (0 = up, clockwise): 45, 135, 225, 315.

The glass can cross monitor boundaries. The lens may reach beyond the
desktop's outer edges; the handle and the cross stay inside its bounds.

The button in the middle of the handle (or a right click on the glass)
starts the fine adjustment (the button turns yellow): the arrow keys move
it a few pixels at a time (held down, at an even pace). A right click again,
Esc, or hiding the glass ends it.
"""

import math

from qgis.PyQt.QtCore import (
    QEasingCurve,
    QEvent,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from qgis.PyQt.QtGui import (
    QBitmap,
    QBrush,
    QColor,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPolygonF,
    QRadialGradient,
    QRegion,
    QTransform,
)
from qgis.PyQt.QtWidgets import QApplication, QWidget

from .lens import LensView

# ── the shape: change these to adjust the proportions ──
GLASS_RADIUS = 130      # radius of the large circle [px], rim included
HANDLE_RATIO = 0.40     # small circle : large circle (radii)
GAP_RATIO = 0.18        # gap between the circles : small radius
NECK_RATIO = 0.70       # roundness of the neck : small radius
RIM = 7                 # width of the rim round the lens [px]
SPRING_MS = 900         # duration of the swing [ms]
# The glass grows with the magnification (its size : the usual size).
GLASS_SCALES = {1: 1.0, 2: 1.2, 4: 1.4}

# ── the fine adjustment (arrow keys): change these to adjust its feel ──
NUDGE_PX = 2            # one step [px]
NUDGE_DELAY_MS = 200    # held down: wait before the steps go on
NUDGE_INTERVAL_MS = 25  # held down: one step every ... (2 px / 25 ms = 80 px/s)
NUDGE_COLOR = QColor(255, 176, 32)
BUTTON_COLOR = QColor(40, 56, 46)    # the fine adjustment's button
BUTTON_ON_COLOR = QColor(250, 210, 40)  # ... while it is on
BUTTON_RATIO = 0.14     # its radius : the grip's radius (as drawn)
BUTTON_HIT_PX = 9       # it takes clicks this far from its centre [px]

# Where the handle swings when it touches an edge (angle -> new angle).
SWING_RULES = (
    ("bottom", {135: 45, 225: 315}),
    ("top", {45: 135, 315: 225}),
    ("right", {45: 315, 135: 225}),
    ("left", {315: 45, 225: 135}),
)

BODY_LIGHT = QColor(84, 112, 92)
BODY_DARK = QColor(43, 61, 50)
BODY_LINE = QColor(28, 40, 33)


def _key(value):
    """A key as a plain number (Qt 5 and Qt 6 give keys differently)."""
    return value.value if hasattr(value, "value") else int(value)


def desktop_available_rect():
    """The available desktop bounds across all monitors, in Qt coordinates."""
    rect = QRectF()
    for screen in QGuiApplication.screens():
        rect = rect.united(QRectF(screen.availableGeometry()))
    return rect


# Arrow key -> direction on the screen.
NUDGE_KEYS = {
    _key(Qt.Key.Key_Left): (-1, 0),
    _key(Qt.Key.Key_Right): (1, 0),
    _key(Qt.Key.Key_Up): (0, -1),
    _key(Qt.Key.Key_Down): (0, 1),
}
KEY_EVENTS = (QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
              QEvent.Type.ShortcutOverride)


def _global_pos(event):
    """The mouse position on the screen (Qt 5 and Qt 6)."""
    if hasattr(event, "globalPosition"):
        return event.globalPosition()
    return QPointF(event.globalPos())


def _direction(angle):
    """Unit vector of an angle (0 = up, clockwise) in screen coordinates."""
    rad = math.radians(angle)
    return QPointF(math.sin(rad), -math.cos(rad))


def gourd_path(big, small, distance, neck):
    """The outline with the large circle at (0, 0) and the small circle on +x.

    The neck is the area between the two circles, hollowed by two circles
    of radius `neck` that touch both (a smooth waist, like a gourd).
    """
    path = QPainterPath()
    path.addEllipse(QPointF(0, 0), big, big)
    handle = QPainterPath()
    handle.addEllipse(QPointF(distance, 0), small, small)
    path = path.united(handle)
    a, b = big + neck, small + neck
    px = (a * a - b * b + distance * distance) / (2.0 * distance)
    py = math.sqrt(max(a * a - px * px, 0.0))
    t1 = QPointF(px * big / a, py * big / a)
    k = small / b
    t2 = QPointF(distance + (px - distance) * k, py * k)
    waist = QPainterPath()
    waist.moveTo(t1)
    waist.lineTo(t2)
    waist.lineTo(QPointF(t2.x(), -t2.y()))
    waist.lineTo(QPointF(t1.x(), -t1.y()))
    waist.closeSubpath()
    for sign in (1, -1):
        hollow = QPainterPath()
        hollow.addEllipse(QPointF(px, sign * py), neck, neck)
        waist = waist.subtracted(hollow)
    return path.united(waist)


class LensOverlay(QWidget):
    """The reticle and the glass's shading over the lens map."""

    def __init__(self, view):
        super().__init__(view)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.resize(view.size())
        self.nudging = False    # the fine adjustment's arrows

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        c = QPointF(w / 2.0, h / 2.0)
        radius = min(w, h) / 2.0
        # Thin reticle lines across the lens.
        p.setPen(QPen(QColor(0, 0, 0, 70), 1))
        p.drawLine(QPointF(c.x() - radius, c.y()), QPointF(c.x() + radius, c.y()))
        p.drawLine(QPointF(c.x(), c.y() - radius), QPointF(c.x(), c.y() + radius))
        # Darker towards the edge, as through a lens.
        shade = QRadialGradient(c, radius)
        shade.setColorAt(0.0, QColor(0, 0, 0, 0))
        shade.setColorAt(0.86, QColor(0, 0, 0, 0))
        shade.setColorAt(1.0, QColor(0, 0, 0, 75))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(shade))
        p.drawEllipse(c, radius, radius)
        # A soft glare at the upper left.
        glare = QPen(QColor(255, 255, 255, 70), 3)
        p.setPen(glare)
        p.setBrush(Qt.BrushStyle.NoBrush)
        arc = QRectF(c.x() - radius * 0.82, c.y() - radius * 0.82,
                     radius * 1.64, radius * 1.64)
        p.drawArc(arc, 110 * 16, 45 * 16)
        # A dark edge hides the steps of the round clipping.
        p.setPen(QPen(QColor(20, 30, 24), 2.5))
        p.drawEllipse(c, radius - 1.0, radius - 1.0)
        if self.nudging:
            # Four arrows just inside the edge: the arrow keys move it.
            p.setPen(QPen(QColor(25, 25, 25, 200), 1.0))
            p.setBrush(NUDGE_COLOR)
            tip, base, half = radius - 4.0, radius - 15.0, 6.0
            for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
                p.drawPolygon(QPolygonF([
                    c + QPointF(dx * tip, dy * tip),
                    c + QPointF(dx * base - dy * half, dy * base + dx * half),
                    c + QPointF(dx * base + dy * half,
                                dy * base - dx * half)]))
        p.end()


class GourdGlass(QWidget):
    """The glass window. `moved` is emitted when the lens centre moves;
    `wheeled` with a mouse wheel event over the glass (it is meant for the
    main map, which the glass covers)."""

    moved = pyqtSignal()
    wheeled = pyqtSignal(object)
    nudgeChanged = pyqtSignal(bool)     # the fine adjustment on / off

    def __init__(self, parent=None):
        # A window of its own, kept with its parent (the status window): the
        # two are always at the same level among the windows, above QGIS's
        # main window and below what opens over them later (such as the
        # plugin manager). Never activated by operating it.
        super().__init__(parent, Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.scale = 1.0                  # size : GLASS_RADIUS (set_scale)
        self._size()
        self.angle = 135.0
        self.center = QPointF(0.0, 0.0)   # lens centre on the screen
        self.bounds = QRectF()            # available desktop bounds
        self._origin = QPointF()          # lens centre in the window
        self._grab = None                 # lens centre - mouse, dragging
        self._by_handle = False           # the drag holds the handle
        self._swing = None                # (from, to) while swinging
        self._nudging = False             # the fine adjustment is on
        self._held = []                   # arrow keys held down
        self._nudgeTimer = QTimer(self)
        self._nudgeTimer.timeout.connect(self._nudge_repeat)
        # The cursor shows the button when the mouse is over it.
        self.setMouseTracking(True)
        # A function giving a QMenu for the right click; None: the right
        # click turns the fine adjustment on and off.
        self.menu = None

        # The lens shows pictures of the map (see lens.py).
        self.view = LensView(self, int(round(2 * self.lens)))
        self.lensOverlay = LensOverlay(self.view)

        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(SPRING_MS)
        curve = QEasingCurve(QEasingCurve.Type.OutElastic)
        curve.setAmplitude(1.0)
        curve.setPeriod(0.55)
        self._anim.setEasingCurve(curve)
        self._anim.valueChanged.connect(self._swing_step)
        self._anim.finished.connect(self._swing_done)
        self._relayout()

    # ── geometry ──

    def _size(self):
        """The sizes of the parts at the current scale (the rim keeps its
        width)."""
        self.big = float(GLASS_RADIUS) * self.scale
        self.small = self.big * HANDLE_RATIO
        self.distance = self.big + self.small * (1.0 + GAP_RATIO)
        self.neck = self.small * NECK_RATIO
        self.lens = self.big - RIM

    def set_scale(self, scale):
        """Make the glass `scale` times its usual size, the lens centre
        staying where it is (the handle swings away from an edge it would
        reach beyond, as when the glass is moved there)."""
        if abs(scale - self.scale) < 1e-9:
            return
        self.scale = float(scale)
        self._size()
        self.view.set_diameter(int(round(2 * self.lens)))
        self.lensOverlay.resize(self.view.size())
        edges = (self._touched(self.handle_center())
                 if self._swing is None else set())
        self.place(self.center)
        if self._swing_target(edges) is not None:
            self._swing_next()

    def _shape(self):
        """The outline at the current angle, lens centre at (0, 0)."""
        path = gourd_path(self.big, self.small, self.distance, self.neck)
        return QTransform().rotate(self.angle - 90.0).map(path)

    def handle_center(self, center=None, angle=None):
        center = self.center if center is None else center
        angle = self.angle if angle is None else angle
        return center + _direction(angle) * self.distance

    def _relayout(self):
        shape = self._shape()
        box = shape.boundingRect().adjusted(-3, -3, 3, 3)
        left = int(math.floor(self.center.x() + box.left()))
        top = int(math.floor(self.center.y() + box.top()))
        rect = QRect(left, top, int(math.ceil(box.width())) + 1,
                     int(math.ceil(box.height())) + 1)
        self.setGeometry(rect)
        self._origin = self.center - QPointF(left, top)
        size = self.view.width()
        self.view.move(int(round(self._origin.x() - size / 2.0)),
                       int(round(self._origin.y() - size / 2.0)))
        # The window's shape (also where it takes the mouse).
        bitmap = QBitmap(rect.size())
        bitmap.fill(Qt.GlobalColor.color0)
        painter = QPainter(bitmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(Qt.GlobalColor.color1)
        stroker = QPainterPathStroker()
        stroker.setWidth(3)
        moved = QTransform().translate(self._origin.x(),
                                       self._origin.y()).map(shape)
        painter.drawPath(moved.united(stroker.createStroke(moved)))
        painter.end()
        self.setMask(QRegion(bitmap))
        self.update()

    def set_bounds(self, rect, center=None):
        """Keep the glass inside rect (the available desktop bounds), with the
        lens centre at center (or where it is)."""
        self.bounds = QRectF(rect)
        self.place(self.center if center is None else center)
        self._swing_next()

    def place(self, center):
        """Put the lens centre at center, keeping the cross and the handle
        on the screen (the lens itself may reach beyond it). While the
        handle swings only the cross is kept on the screen."""
        self.center = self._keep_on_screen(QPointF(center),
                                           handle=self._swing is None)
        self._relayout()
        self.moved.emit()

    def _keep_on_screen(self, c, handle=True):
        b = self.bounds
        if b.isEmpty():
            return c
        # The cross stays on the screen ...
        c = QPointF(min(max(c.x(), b.left()), b.right()),
                    min(max(c.y(), b.top()), b.bottom()))
        if not handle:
            return c
        # ... and so does the handle.
        h, r = self.handle_center(c), self.small
        dx = min(max(h.x(), b.left() + r), b.right() - r) - h.x()
        dy = min(max(h.y(), b.top() + r), b.bottom() - r) - h.y()
        return c + QPointF(dx, dy)

    def _touched(self, handle):
        """The screen edges the handle at `handle` touches."""
        b, r = self.bounds, self.small
        if b.isEmpty():
            return set()
        edges = set()
        if handle.y() + r >= b.bottom() - 0.5:
            edges.add("bottom")
        if handle.y() - r <= b.top() + 0.5:
            edges.add("top")
        if handle.x() + r >= b.right() - 0.5:
            edges.add("right")
        if handle.x() - r <= b.left() + 0.5:
            edges.add("left")
        return edges

    # ── swinging ──

    def _swing_target(self, edges):
        """The angle the handle swings to from the touched edges, or None."""
        current = int(round(self.angle)) % 360
        for edge, rule in SWING_RULES:
            if edge in edges and current in rule:
                return rule[current]
        return None

    def _swing_next(self):
        """Swing the handle away from an edge it touches (one rule at a
        time: in a corner the next rule follows when this swing ends)."""
        if self._swing is not None:
            return
        target = self._swing_target(self._touched(self.handle_center()))
        if target is None:
            return
        self._swing = (float(int(round(self.angle)) % 360), float(target))
        self._anim.stop()
        self._anim.start()

    def _swing_step(self, value):
        if self._swing is None:
            return
        start, end = self._swing
        delta = (end - start + 180.0) % 360.0 - 180.0
        self.angle = start + delta * float(value)
        self._relayout()

    def _swing_done(self):
        if self._swing is None:
            return
        self.angle = self._swing[1]
        self._swing = None
        self.place(self.center)
        self._swing_next()

    # ── the mouse ──

    def _on_button(self, pos):
        """pos (on the screen) is on the fine adjustment's button."""
        h = self.handle_center()
        return math.hypot(pos.x() - h.x(), pos.y() - h.y()) <= BUTTON_HIT_PX

    def _on_handle(self, pos):
        h = self.handle_center()
        return math.hypot(pos.x() - h.x(), pos.y() - h.y()) <= self.small

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            if self.menu is not None:
                # A menu of the owner's (it has the fine adjustment too).
                self.menu().exec(_global_pos(event).toPoint())
            else:
                self.set_nudging(not self._nudging)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and \
                self._on_button(_global_pos(event)):
            # The button: the fine adjustment on / off (no drag).
            self.set_nudging(not self._nudging)
            event.accept()
            return
        # The glass is taken from anywhere on it (the window's shape).
        if event.button() == Qt.MouseButton.LeftButton:
            pos = _global_pos(event)
            self._grab = self.center - pos
            self._by_handle = self._on_handle(pos)
            self._set_cursor()
            event.accept()
            return
        event.ignore()

    def mouseMoveEvent(self, event):
        if self._grab is None:
            self._set_cursor(_global_pos(event))
            return
        center = _global_pos(event) + self._grab
        edges = (self._touched(self.handle_center(center))
                 if self._swing is None else set())
        # The handle stops at the edge; where a rule applies it swings to
        # the inner side. A drag holding the handle lets go then (the
        # handle moves away from the mouse); any other drag goes on.
        self.place(center)
        if self._swing_target(edges) is None:
            return
        if self._by_handle:
            self._release()
        self._swing_next()

    def mouseReleaseEvent(self, _event):
        self._release()

    def wheelEvent(self, event):
        # Zooming the main map works over the glass too.
        self.wheeled.emit(event)
        event.accept()

    def contextMenuEvent(self, event):
        # The right click is handled on the press (see mousePressEvent).
        event.accept()

    def _release(self):
        self._grab = None
        self._by_handle = False
        self._set_cursor()

    def _set_cursor(self, pos=None):
        if self._grab is None and pos is not None and self._on_button(pos):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif self._grab is not None:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif self._nudging:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    # ── the fine adjustment ──

    def nudging(self):
        return self._nudging

    def set_nudging(self, on):
        """Start or end the fine adjustment. While it is on, the arrow keys
        (and Esc) are taken from the whole of QGIS: the glass never has the
        keyboard focus, and the main map would scroll with them."""
        on = bool(on)
        if on == self._nudging:
            return
        self._nudging = on
        app = QApplication.instance()
        if on:
            app.installEventFilter(self)
        else:
            app.removeEventFilter(self)
            self._held = []
            self._nudgeTimer.stop()
        self._set_cursor()
        self.lensOverlay.nudging = on
        self.lensOverlay.update()
        self.update()
        self.nudgeChanged.emit(on)

    def eventFilter(self, _obj, event):
        if not self._nudging or event.type() not in KEY_EVENTS:
            return False
        key = _key(event.key())
        if key not in NUDGE_KEYS and key != _key(Qt.Key.Key_Escape):
            return False
        if event.type() == QEvent.Type.ShortcutOverride:
            # Taken here, not as a shortcut of QGIS.
            event.accept()
            return True
        if event.isAutoRepeat():
            # The pace of a held key is the glass's own (the timer).
            return True
        if event.type() == QEvent.Type.KeyPress:
            if key == _key(Qt.Key.Key_Escape):
                self.set_nudging(False)
            elif key not in self._held:
                first = not self._held
                self._held.append(key)
                if first:
                    # One step at once; held down, the steps go on after
                    # a short wait.
                    self._nudge_step()
                    self._nudgeTimer.start(NUDGE_DELAY_MS)
        elif key in self._held:
            self._held.remove(key)
            if not self._held:
                self._nudgeTimer.stop()
        return True

    def _nudge_repeat(self):
        self._nudgeTimer.setInterval(NUDGE_INTERVAL_MS)
        self._nudge_step()

    def _nudge_step(self):
        dx = sum(NUDGE_KEYS[k][0] for k in self._held)
        dy = sum(NUDGE_KEYS[k][1] for k in self._held)
        if not dx and not dy:
            return
        center = self.center + QPointF(dx * NUDGE_PX, dy * NUDGE_PX)
        # As when dragged: the handle swings away from an edge it meets.
        edges = (self._touched(self.handle_center(center))
                 if self._swing is None else set())
        self.place(center)
        if self._swing_target(edges) is not None:
            self._swing_next()

    def hideEvent(self, event):
        self.set_nudging(False)
        super().hideEvent(event)

    # ── drawing ──

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(self._origin)
        shape = self._shape()
        box = shape.boundingRect()
        body = QLinearGradient(box.topLeft(), box.bottomRight())
        body.setColorAt(0.0, BODY_LIGHT)
        body.setColorAt(1.0, BODY_DARK)
        p.setPen(QPen(BODY_LINE, 1.2))
        p.setBrush(QBrush(body))
        p.drawPath(shape)
        # A light line round the rim.
        p.setPen(QPen(QColor(255, 255, 255, 55), 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(0, 0), self.big - 2.0, self.big - 2.0)
        if self._nudging:
            self._paint_nudge(p)
        # The handle: a raised grip.
        h = _direction(self.angle) * self.distance
        inner = self.small * 0.68
        grip = QRadialGradient(h + QPointF(-inner * 0.3, -inner * 0.3),
                               inner * 1.4)
        grip.setColorAt(0.0, QColor(170, 190, 174))
        grip.setColorAt(1.0, QColor(78, 104, 86))
        p.setPen(QPen(BODY_LINE, 1.0))
        p.setBrush(QBrush(grip))
        p.drawEllipse(h, inner, inner)
        p.setPen(QPen(QColor(40, 56, 46, 180), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(h, inner * 0.55, inner * 0.55)
        # The fine adjustment's button: yellow while it is on.
        dot = inner * BUTTON_RATIO
        if self._nudging:
            p.setPen(QPen(QColor(40, 56, 46), 1.0))
            p.setBrush(BUTTON_ON_COLOR)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(BUTTON_COLOR)
        p.drawEllipse(h, dot, dot)
        p.end()

    def _paint_nudge(self, p):
        """The fine adjustment's sign on the rim: a ring (the arrows are
        drawn in the lens, see LensOverlay)."""
        mid = self.big - RIM / 2.0
        p.setPen(QPen(NUDGE_COLOR, 2.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(0, 0), mid, mid)
