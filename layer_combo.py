# -*- coding: utf-8 -*-
"""A layer list in the order of the layer panel.

QGIS's QgsMapLayerComboBox lists the layers by name and cannot be told
another order; users know their layers by where they are in the layer
panel. This list takes them from the panel, top down (into groups), and
is used as the QgsMapLayerComboBox it replaces: setFilters,
setAllowEmptyLayer, setExceptedLayerList, currentLayer, setLayer and
layerChanged. The items are made again each time the list opens and
whenever setFilters or setExceptedLayerList is called.
"""

from qgis.core import Qgis, QgsIconUtils, QgsProject
from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import QComboBox


class TreeOrderLayerComboBox(QComboBox):
    # The chosen layer, or None.
    layerChanged = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._filter = None
        self._allowEmpty = False
        self._emptyText = ""
        self._excepted = set()
        self._currentId = None
        self.currentIndexChanged.connect(self._index_changed)

    # ── as QgsMapLayerComboBox ──

    def setFilters(self, layer_filter):
        self._filter = layer_filter
        self.refresh()

    def setAllowEmptyLayer(self, allow, text=""):
        self._allowEmpty = bool(allow)
        self._emptyText = text
        self.refresh()

    def setExceptedLayerList(self, layers):
        self._excepted = {layer.id() for layer in layers if layer is not None}
        self.refresh()

    def currentLayer(self):
        layer_id = self.currentData()
        return QgsProject.instance().mapLayer(layer_id) if layer_id else None

    def setLayer(self, layer):
        if layer is None:
            index = 0 if self._allowEmpty else -1
        else:
            if self.findData(layer.id()) < 0:
                self.refresh()
            index = self.findData(layer.id())
            if index < 0:
                return
        self.setCurrentIndex(index)
        # Also while the signals are blocked: refresh() goes by it.
        self._index_changed()

    def showPopup(self):
        # The panel may have changed (order, names) since the last time.
        self.refresh()
        super().showPopup()

    # ── the items ──

    def refresh(self):
        """Make the items again in the order of the layer panel. The chosen
        layer stays chosen; when it is gone, none (or the first) is, and
        layerChanged tells it."""
        self.blockSignals(True)
        try:
            self.clear()
            if self._allowEmpty:
                self.addItem(self._emptyText, None)
            for layer in self._layers():
                self.addItem(QgsIconUtils.iconForLayer(layer), layer.name(),
                             layer.id())
            index = self.findData(self._currentId) if self._currentId else -1
            if index < 0:
                index = 0 if self.count() else -1
            self.setCurrentIndex(index)
        finally:
            self.blockSignals(False)
        self._index_changed()

    def _layers(self):
        root = QgsProject.instance().layerTreeRoot()
        layers = []
        for node in root.findLayers():
            layer = node.layer()
            if (layer is not None and layer.id() not in self._excepted
                    and self._accepts(layer)):
                layers.append(layer)
        return layers

    def _accepts(self, layer):
        if self._filter is None:
            return True
        if self._filter == Qgis.LayerFilter.RasterLayer:
            return layer.type() == Qgis.LayerType.Raster
        if self._filter == Qgis.LayerFilter.LineLayer:
            return (layer.type() == Qgis.LayerType.Vector
                    and layer.geometryType() == Qgis.GeometryType.Line)
        return True

    def _index_changed(self, *_args):
        layer = self.currentLayer()
        layer_id = layer.id() if layer is not None else None
        if layer_id != self._currentId:
            self._currentId = layer_id
            self.layerChanged.emit(layer)
