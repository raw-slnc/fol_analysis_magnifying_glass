# -*- coding: utf-8 -*-
"""FOL analysis magnifying glass: the plugin's entry in QGIS (Raster)."""

import os

from qgis.PyQt.QtCore import QSettings
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

TITLE = "FOL analysis magnifying glass"
# The glass only for looking, from the menu. It opens at the magnification
# it had last (its right-click menu switches it).
VIEW_TEXT = "FOL magnifying glass"
VIEW_KEY = "fol_analysis_magnifying_glass/view_magnification"
VIEW_DEFAULT = 4


class MagnifyingGlassPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.viewAction = None
        self.window = None
        self.viewer = None

    def initGui(self):
        icon = QIcon(os.path.join(os.path.dirname(__file__), "icon.svg"))
        main = self.iface.mainWindow()
        self.action = QAction(icon, TITLE, main)
        self.action.triggered.connect(self.run)
        # Raster tools: no toolbar of its own.
        self.iface.addRasterToolBarIcon(self.action)
        self.iface.addPluginToRasterMenu(TITLE, self.action)
        # The view-only glass: in the menu only. Checked while shown; not
        # with the measuring window (greyed out).
        self.viewAction = QAction(icon, VIEW_TEXT, main)
        self.viewAction.setCheckable(True)
        self.viewAction.toggled.connect(self._view_toggled)
        self.iface.addPluginToRasterMenu(TITLE, self.viewAction)

    def unload(self):
        self._close_viewer()
        if self.window is not None:
            self.window.shutdown()
            self.window.deleteLater()
            self.window = None
        for action in (self.viewAction, self.action):
            if action is None:
                continue
            self.iface.removePluginRasterMenu(TITLE, action)
            action.deleteLater()
        if self.action is not None:
            self.iface.removeRasterToolBarIcon(self.action)
        self.action = None
        self.viewAction = None

    def run(self):
        if self.viewer is not None:
            return
        if self.window is None:
            from .status_window import StatusWindow
            self.window = StatusWindow(self.iface)
            self.window.shownChanged.connect(self._window_shown)
        self.window.open_glass()

    # ── the view-only glass ──

    def _window_shown(self, shown):
        if self.viewAction is not None:
            self.viewAction.setEnabled(not shown)

    def _view_toggled(self, on):
        if not on:
            self._close_viewer()
            return
        if self.viewer is not None:
            return
        from .viewer import VIEW_MAGNIFICATIONS, ViewGlass
        try:
            mag = int(QSettings().value(VIEW_KEY, VIEW_DEFAULT))
        except (TypeError, ValueError):
            mag = VIEW_DEFAULT
        if mag not in VIEW_MAGNIFICATIONS:
            mag = VIEW_DEFAULT
        self.viewer = ViewGlass(self.iface, mag)
        self.viewer.magnificationChanged.connect(self._view_switched)
        self.viewer.closed.connect(self._viewer_closed)
        self.viewer.show()
        self._update_actions()

    def _view_switched(self, mag):
        """The glass's menu changed the magnification: kept for next time."""
        QSettings().setValue(VIEW_KEY, mag)

    def _close_viewer(self):
        if self.viewer is not None:
            self.viewer.close()

    def _viewer_closed(self):
        self.viewer = None
        if self.viewAction is not None:
            self.viewAction.blockSignals(True)
            self.viewAction.setChecked(False)
            self.viewAction.blockSignals(False)
        self._update_actions()

    def _update_actions(self):
        """While the view-only glass is out, measuring cannot be chosen;
        while the measuring window is open, the view-only glass cannot."""
        viewing = self.viewer is not None
        if self.action is not None:
            self.action.setEnabled(not viewing)
        window_open = self.window is not None and self.window.isVisible()
        if self.viewAction is not None:
            self.viewAction.setEnabled(viewing or not window_open)
