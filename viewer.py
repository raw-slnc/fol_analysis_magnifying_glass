# -*- coding: utf-8 -*-
"""The glass only for looking (FOL magnifying glass, ×4 or ×2).

No window, no band, no DEM: the glass shows the main map magnified under
it. It is kept with QGIS's main window. The right click gives a menu (the
magnification and the fine adjustment); Esc, or its menu item again,
closes it.
"""

from qgis.PyQt.QtCore import (
    QCoreApplication,
    QEvent,
    QObject,
    QPointF,
    QRectF,
    QSettings,
    Qt,
    pyqtSignal,
)
from qgis.PyQt.QtGui import QGuiApplication, QWheelEvent
from qgis.PyQt.QtWidgets import QActionGroup, QApplication, QMenu

from .glass_widget import GLASS_SCALES, GourdGlass, _key
from .i18n import tr
from .lens import LensSource
from .settings_panel import PREFIX
from .ui_fonts import use_plugin_font

VIEW_MAGNIFICATIONS = (4, 2)


class _NoDrawing:
    """Nothing is drawn over the lens."""

    def shapes(self):
        return []


def forward_wheel(canvas, event):
    """Pass a mouse wheel turned over the glass to the main map, at the
    same place on the screen (the map zooms there as usual)."""
    view = canvas.viewport()
    if hasattr(event, "globalPosition"):
        screen_pos = event.globalPosition()
    else:
        screen_pos = QPointF(event.globalPos())
    local = view.mapFromGlobal(screen_pos.toPoint())
    if not view.rect().contains(local):
        return
    forwarded = QWheelEvent(
        QPointF(local), screen_pos, event.pixelDelta(),
        event.angleDelta(), event.buttons(), event.modifiers(),
        event.phase(), event.inverted())
    QCoreApplication.sendEvent(view, forwarded)


class ViewGlass(QObject):
    """The view-only glass. `magnificationChanged` when its menu changes
    the magnification; `closed` when it has gone (Esc or close())."""

    magnificationChanged = pyqtSignal(int)
    closed = pyqtSignal()

    def __init__(self, iface, magnification):
        super().__init__(iface.mainWindow())
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.magnification = magnification
        self.glass = GourdGlass(iface.mainWindow())
        use_plugin_font(self.glass)
        try:
            angle = int(QSettings().value(PREFIX + "handle_angle", 135))
        except (TypeError, ValueError):
            angle = 135
        self.glass.angle = float(angle if angle in (45, 135, 225, 315)
                                 else 135)
        self.glass.menu = self._menu
        self.lensSource = LensSource(self.canvas, self.glass.view,
                                     _NoDrawing())
        self._links = (
            (self.glass.moved, self._follow),
            (self.glass.wheeled, self._wheel),
            (self.canvas.extentsChanged, self._follow),
            (self.canvas.rotationChanged, self._follow),
            (self.canvas.destinationCrsChanged, self._follow),
            (self.canvas.layersChanged, self.lensSource.content_changed),
        )
        for signal, slot in self._links:
            signal.connect(slot)
        self._closed = False

    # ── showing and closing ──

    def show(self):
        main = self.iface.mainWindow()
        screen = main.screen() if hasattr(main, "screen") else None
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        rect = QRectF(screen.availableGeometry())
        middle = QPointF(self.canvas.mapToGlobal(self.canvas.rect().center()))
        self.glass.set_scale(GLASS_SCALES.get(self.magnification, 1.0))
        self.glass.set_bounds(rect, middle if rect.contains(middle)
                              else rect.center())
        self.glass.show()
        self.glass.raise_()
        QApplication.instance().installEventFilter(self)
        self._follow()

    def close(self):
        if self._closed:
            return
        self._closed = True
        QApplication.instance().removeEventFilter(self)
        for signal, slot in self._links:
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self.lensSource.shutdown()
        self.glass.hide()
        self.glass.deleteLater()
        self.closed.emit()

    def eventFilter(self, _obj, event):
        """Esc closes the glass while QGIS's main window is in use (not in
        a dialog or a menu). During the fine adjustment Esc ends that
        first (its own filter takes the key before this one)."""
        if event.type() not in (QEvent.Type.ShortcutOverride,
                                QEvent.Type.KeyPress):
            return False
        if _key(event.key()) != _key(Qt.Key.Key_Escape):
            return False
        app = QApplication.instance()
        if (app.activeWindow() is not self.iface.mainWindow()
                or app.activePopupWidget() is not None
                or app.activeModalWidget() is not None):
            return False
        if event.type() == QEvent.Type.ShortcutOverride:
            event.accept()
            return True
        self.close()
        return True

    # ── the magnification ──

    def set_magnification(self, magnification):
        if magnification == self.magnification:
            return
        self.magnification = magnification
        self.glass.set_scale(GLASS_SCALES.get(magnification, 1.0))
        self._follow()
        self.magnificationChanged.emit(magnification)

    def _menu(self):
        menu = QMenu(self.glass)
        use_plugin_font(menu)
        group = QActionGroup(menu)
        for mag in VIEW_MAGNIFICATIONS:
            action = menu.addAction(tr(f"Magnify ×{mag}", f"拡大 ×{mag}"))
            action.setCheckable(True)
            action.setChecked(mag == self.magnification)
            action.setActionGroup(group)
            action.triggered.connect(
                lambda _checked, m=mag: self.set_magnification(m))
        menu.addSeparator()
        nudge = menu.addAction(tr("Fine adjustment (arrow keys)",
                                  "微調整（十字キー）"))
        nudge.setCheckable(True)
        nudge.setChecked(self.glass.nudging())
        nudge.triggered.connect(self.glass.set_nudging)
        return menu

    # ── following the main map ──

    def _follow(self, *_args):
        if not self._closed:
            self.lensSource.update(self.glass.center, self.magnification)

    def _wheel(self, event):
        forward_wheel(self.canvas, event)
