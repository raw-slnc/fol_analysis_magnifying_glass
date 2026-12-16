# -*- coding: utf-8 -*-
"""The status window: settings, results and recording.

It works with the gourd-shaped glass (glass_widget): the glass's lens centre
is the point measured, the point of the main map under it. The glass and
this window can be moved independently across monitors.
"""

import datetime
import math
import os
import sys

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
)
from qgis.gui import QgsMapLayerComboBox, QgsRubberBand
from qgis.PyQt.QtCore import (
    QEvent,
    QPointF,
    QRectF,
    QSettings,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
)
from qgis.PyQt.QtGui import (
    QColor,
    QDesktopServices,
    QIcon,
)
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import export as exporter
from .layer_combo import TreeOrderLayerComboBox
from . import record as recorder
from .core import flow_model, sources
from .glass_widget import (
    GLASS_SCALES, NUDGE_PX, GourdGlass, desktop_available_rect,
)
from .i18n import (
    ENGLISH,
    JAPANESE,
    is_japanese,
    set_language,
    set_text,
    tr,
)
from .lens import LensSource
from .overlay import LensDrawing, Overlay, catchment_geometry
from .settings_panel import (
    PREFIX,
    SettingsPanel,
    effective_rain,
    fol_analysis_of,
    load_config,
    save_config,
)
from .ui_fonts import (
    PLUGIN_SIZE_RULE,
    use_plugin_font,
    wrap_tooltips,
    wrapped_tip,
)
from .viewer import forward_wheel
from .worker import PrepareWorker

TITLE = "FOL analysis magnifying glass"
RECORD_COLOR = QColor(200, 0, 160)     # the recorded point being shown
# The window keeps its width whatever the language and the data (layer
# names, values, messages) are; each tab title too.
TABS_WIDTH = 640
TAB_WIDTH = 100         # each tab title
# The cards of the Records tab: the theme's own colours, so they suit light
# and dark themes alike. Only the frame itself (not the labels in it).
CARD_STYLE = ("QFrame#recordCard {{ background-color: palette(base); "
              "border: 1px solid {border}; border-radius: 6px; }}")
# The thin border: the text colour this much over the background. Some
# themes make palette(mid) the same white as the background.
CARD_BORDER_MIX = 0.22


def _card_style(widget):
    """CARD_STYLE with a thin border that shows in any theme."""
    palette = widget.palette()
    base = palette.color(palette.ColorRole.Base)
    text = palette.color(palette.ColorRole.Text)
    k = CARD_BORDER_MIX
    border = QColor(
        round(base.red() + (text.red() - base.red()) * k),
        round(base.green() + (text.green() - base.green()) * k),
        round(base.blue() + (text.blue() - base.blue()) * k))
    return CARD_STYLE.format(border=border.name())


# The developer credit at the bottom right. An empty string removes it.
INSCRIPTION = "Developed by Avid Tree Work"
MANUAL_FILE = "manual_fol_analysis_magnifying_glass.html"
# The window's own icon (its title bar, the task bar, Alt+Tab).
ICON_FILE = "icon.svg"
# How far a road line may be from the point in Road network mode.
ROAD_SEARCH_M = 50.0
# Magnification of the lens: 1 shows the map under the glass as it is.
MAGNIFICATIONS = (1, 2, 4)
GEOMETRY_KEY = PREFIX + "status_geometry"


class ElidedLabel(QLabel):
    """One line that never widens the window: text that does not fit ends
    in "…", and the whole text shows in the tooltip."""

    def __init__(self, text=""):
        super().__init__()
        self._full = ""
        self._note = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text):
        self._full = text or ""
        self._elide()

    def text(self):
        return self._full

    def setNote(self, note):
        """A fixed explanation, always in the tooltip."""
        self._note = note or ""
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        shown = self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideRight, max(self.width(), 10))
        QLabel.setText(self, shown)
        parts = [self._full if shown != self._full else "", self._note]
        self.setToolTip(wrapped_tip("\n\n".join(p for p in parts if p)))


class FixedTabBar(QTabBar):
    """Tabs of one width, whatever their titles' language."""

    def tabSizeHint(self, index):
        size = super().tabSizeHint(index)
        size.setWidth(TAB_WIDTH)
        return size


def _fixed_combo(combo, length=12):
    """A list whose width does not follow its items (layer names)."""
    combo.setSizeAdjustPolicy(
        QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(length)
    return combo


def _separator():
    """A thin line between the parts of the window."""
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Sunken)
    return line


def _fmt(value, digits=4):
    if value is None or not math.isfinite(value):
        return "-"
    if value == 0:
        return "0"
    if abs(value) >= 10 ** digits:
        return f"{value:,.0f}"
    return f"{value:.{digits}g}"


def _passed_text(area_ha, total_m3):
    """The water passing the hindering points, for a card."""
    parts = []
    if total_m3 is not None:
        parts.append(f"+{_fmt(total_m3)} m³")
    if area_ha is not None:
        parts.append(f"{_fmt(area_ha)} ha")
    if len(parts) == 2:
        return tr(f"{parts[0]} (from {parts[1]})",
                  f"{parts[0]}（{parts[1]} 分）")
    return parts[0] if parts else "-"


def _hindered_text(count, total, unit="m³"):
    """The comment on the points that hinder the flow (estimated)."""
    return tr(f"The flow is hindered at {count} points; about "
              f"+{_fmt(total)} {unit} passing them is taken into account.",
              f"流量を妨げるポイントは {count} か所あり、通過量 +{_fmt(total)} "
              f"{unit} 程度を考慮しています。")


FOL_NO_DEM_ADVICE = (
    "This FOL analysis has no DEM to compute on (elev_relief.tif). It was "
    "probably made with an older version of FOL.\n\n"
    "Please update FOL to the latest version, use it with a version of "
    "QGIS it supports, and run the analysis again. Analyses of the current "
    "FOL always keep their DEM.\n\n"
    "Until then, choose a DEM layer itself in the list.",
    "この FOL の解析には、計算に使う DEM（elev_relief.tif）がありません。"
    "古い版の FOL で作った解析と思われます。\n\n"
    "FOL を最新の版にし、その FOL が対応する版の QGIS で、解析し直して"
    "ください。今の版の FOL の解析には、必ず DEM が入っています。\n\n"
    "それまでは、一覧で DEM のレイヤーそのものを選んでください。")


HINDERED_NOTE = (
    "Hollows where the D8 flow ends in the weakly smoothed DEM, counted "
    "when at least the set area (Settings tab) drains through them. They "
    "are taken to drain by ways the DEM does not show: the values include "
    "the water passing them.",
    "弱くならした DEM で D8 の流れが行き止まる窪地のうち、そこを通る"
    "面積が設定タブの値以上のものです。窪地は DEM に見えない経路で抜けると"
    "考え、値にはそこを通過する水を含めています。")


def _over_hours(hours):
    """What the total covers: the rain's hours ("" when unknown)."""
    if hours is None:
        return ""
    return tr(f"  ·  for {_fmt(hours, 3)} h of rain",
              f"  ·  降雨 {_fmt(hours, 3)} h 分")


# Raster data types a DEM can have (8-bit and colour rasters are not DEMs).
DEM_TYPES = (Qgis.DataType.Int16, Qgis.DataType.UInt16, Qgis.DataType.Int32,
             Qgis.DataType.UInt32, Qgis.DataType.Float32,
             Qgis.DataType.Float64)


# The states of the button right of the Terrain list: nothing chosen, to be
# processed, under way, done, and done with coefficients changed since.
PROCESS_STATES = {
    "none": ("", ""),
    "pending": ("Pending", "未処理"),
    "busy": ("Busy", "処理中"),
    "done": ("Done", "処理済"),
    "update": ("Update", "更新"),
}
# While it has to be pressed.
PROCESS_CALL_STYLE = (
    "QToolButton { background: #ffe9b8; color: #5a3a00; "
    "border: 1px solid #c9962e; border-radius: 3px; }"
    "QToolButton:hover { background: #ffdf98; }"
    "QToolButton:pressed { background: #f5cf7c; }")


def _may_be_dem(layer):
    """A raster that can be chosen in the Terrain list: a layer of an FOL
    analysis (any of its rasters gives the analysis's DEM), or one band of
    numbers (not 8-bit). Slope or tree height cannot be told from a DEM:
    that is left to the user."""
    if fol_analysis_of(layer):
        return True
    try:
        provider = layer.dataProvider()
        return (layer.bandCount() == 1 and provider is not None
                and provider.dataType(1) in DEM_TYPES)
    except (AttributeError, RuntimeError):
        return False


def _number(values, key):
    try:
        value = float(values.get(key))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _with_unit(value, unit, digits=4):
    return "-" if value is None else f"{_fmt(value, digits)} {unit}"


def _record_texts(values):
    """The texts of one record for the Records tab, and whether the
    catchment reached the DEM's edge."""
    v = values

    def flow(key):
        q = _number(v, key)
        if q is None:
            return "-"
        # Per 10 minutes and per hour: easier to picture than per second.
        return (f"{_fmt(q * 600.0)} m³/10min  ·  "
                f"{_fmt(q * 3600.0)} m³/h")

    area = _number(v, "area_ha")
    texts = {
        "peak": flow("peak_m3s"),
        "mean": flow("mean_m3s"),
        "total": _with_unit(_number(v, "total_m3"), "m³")
        + _over_hours(_number(v, "hours")),
        "area": "-" if area is None else
        f"{_fmt(area)} ha  ({_fmt(area * 10000.0)} m²)",
        "tc": _with_unit(_number(v, "tc_min"), tr("min", "分"), 3),
    }
    a = _number(v, "a_peak_m3s")
    ratio = _number(v, "a_b_ratio")
    texts["a"] = ("-" if a is None else f"{_fmt(a)} m³/s") + \
        ("" if ratio is None else f"  ·  A÷B {_fmt(ratio, 2)}")
    breaks = int(_number(v, "breaks") or 0)
    if breaks:
        texts["breaks"] = tr(f"{breaks}", f"{breaks} か所")
        texts["passed"] = _passed_text(_number(v, "passed_ha"),
                                       _number(v, "passed_m3"))
    else:
        texts["breaks"] = tr("none", "なし")
        texts["passed"] = "-"
    edge = bool(_number(v, "dem_edge"))
    texts["edge"] = (tr("reached (values may be low)",
                        "達している（値は少なめ）") if edge
                     else tr("not reached", "達していない"))
    texts["rain"] = "  ·  ".join((
        _with_unit(_number(v, "rain_mmh"), "mm/h"),
        _with_unit(_number(v, "rain_mm"), "mm"),
        _with_unit(_number(v, "hours"), "h")))
    runoff = v.get("runoff") or "-"
    texts["runoff"] = tr("from the DSM (canopy)", "DSM（樹冠）から") \
        if runoff == "DSM" else str(runoff)
    mode = tr("Road network", "路網") if v.get("mode") == "road" \
        else tr("Terrain", "地形")
    texts["band"] = "  ·  ".join((
        mode,
        tr("width ", "幅 ") + _with_unit(_number(v, "width_m"), "m", 3),
        tr("azimuth ", "方位 ") + _with_unit(_number(v, "azimuth"), "°", 4)
        .replace(" °", "°")))
    recorded = str(v.get("recorded") or "-").replace("T", " ")
    texts["source"] = tr(f"Source: {v.get('source') or '-'}",
                         f"入力データ：{v.get('source') or '-'}")
    texts["recorded"] = tr(f"Recorded: {recorded}", f"記録：{recorded}")
    return texts, edge


# The cards of the Records tab (and of the exported PDF): two by two, in
# reading order, each with its rows.
CARD_GROUPS = (("flow", ("peak", "mean", "total"), 0, 0),
               ("catch", ("area", "tc", "a"), 0, 1),
               ("notes", ("breaks", "passed", "edge"), 1, 0),
               ("cond", ("rain", "runoff", "band"), 1, 1))
CARD_HEADS = {
    "flow": ("Flow", "流量"),
    "catch": ("Catchment", "集水"),
    "notes": ("Notes", "注意"),
    "cond": ("Conditions", "条件"),
}
CARD_NAMES = {
    "peak": ("Peak", "ピーク"),
    "mean": ("Mean", "平均"),
    "total": ("Total", "総量"),
    "area": ("Area", "集水面積"),
    "tc": ("Tc", "到達時間"),
    "a": ("A (one cell)", "A（1セル）"),
    "breaks": ("Hindered at", "妨げるポイント"),
    "passed": ("Passing", "通過量"),
    "edge": ("DEM edge", "DEM の端"),
    "rain": ("Rain", "降雨"),
    "runoff": ("Runoff", "流出係数"),
    "band": ("Band", "水量計測帯"),
}


class StatusWindow(QDialog):
    # The window is shown (True) or hidden (False): the plugin greys out
    # the view-only glasses meanwhile.
    shownChanged = pyqtSignal(bool)

    def __init__(self, iface):
        flags = Qt.WindowType.Window
        if sys.platform == "darwin":
            # macOS: without CustomizeWindowHint Qt makes the window a
            # full-screen "primary" window, which opens in its own space when
            # QGIS is full screen. Built from scratch as in the other plugins.
            flags = (
                Qt.WindowType.Window
                | Qt.WindowType.CustomizeWindowHint
                | Qt.WindowType.WindowTitleHint
                | Qt.WindowType.WindowSystemMenuHint
                | Qt.WindowType.WindowMinMaxButtonsHint
                | Qt.WindowType.WindowCloseButtonHint
            )
        # Kept with QGIS's main window (above it, as the windows of other
        # plugins); the glass is kept with this window.
        super().__init__(iface.mainWindow(), flags)
        self.setObjectName("FolMagnifyingGlassStatus")
        self.setWindowIcon(QIcon(os.path.join(os.path.dirname(__file__),
                                              ICON_FILE)))
        self.iface = iface
        self.mainCanvas = iface.mapCanvas()
        self.config = load_config()
        self.model = None
        self.source = None
        self.rain = None
        self.rainFromFol = set()
        self.result = None
        self._resultKey = None
        # The drawing of the result (crs_wkt, band, catchment, A), drawn
        # again on coming back from the Records tab.
        self._resultShapes = None
        self._worker = None
        self._preparingId = ""      # the layer the worker prepares
        # The last preparation (layer id, model, source, coefficients):
        # ready again when its DEM is chosen again.
        self._prepared = None
        self._preparingCoefs = None
        self._modelCoefs = None     # the coefficients in the model
        self._closing = False
        self._point = None          # main map point under the lens
        self.gpkgPath = ""
        self.records = []           # (point, values) of the Records tab
        self.recordAreas = {}       # number: the kept catchment, band, A
        self.recordsCrs = None
        self.recordIndex = 0
        self.recordMarker = None

        # Fixed text size, whatever QGIS's font settings are.
        use_plugin_font(self)
        # The glass and this window are always at the same level.
        self.glass = GourdGlass(self)
        self._build()
        self.lensDrawing = LensDrawing(self.mainCanvas, self._lens_changed)
        self.lensSource = LensSource(self.mainCanvas, self.glass.view,
                                     self.lensDrawing)
        self.overlays = [Overlay(self.mainCanvas), self.lensDrawing]
        self._previewTimer = QTimer(self)
        self._previewTimer.setSingleShot(True)
        self._previewTimer.setInterval(150)
        self._previewTimer.timeout.connect(self._update_preview)

        self.glass.moved.connect(self._follow)
        self.glass.wheeled.connect(self._wheel_to_map)
        self.glass.nudgeChanged.connect(self._nudge_changed)
        self.mainCanvas.extentsChanged.connect(self._follow)
        self.mainCanvas.rotationChanged.connect(self._follow)
        self.mainCanvas.layersChanged.connect(self._sync_layers)
        self.mainCanvas.destinationCrsChanged.connect(self._follow)
        # The Terrain list shows only rasters that may be DEMs.
        project = QgsProject.instance()
        project.layersAdded.connect(self._update_dem_list)
        project.layersRemoved.connect(self._update_dem_list)
        self._update_dem_list()
        self._retranslate()
        self._restore()

    # ── building ──

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)
        # The window is as large as its contents: it grows and shrinks with
        # the notes (wrapped lines would otherwise be cut off).
        outer.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        # The plugin's name is in the window's title: the tab row carries
        # the manual.
        self.tabs = QTabWidget()
        self.tabs.setTabBar(FixedTabBar())
        self.tabs.setFixedWidth(TABS_WIDTH)
        corner = QWidget()
        top = QHBoxLayout(corner)
        top.setContentsMargins(0, 0, 4, 2)
        top.setSpacing(6)
        self.manualLink = QLabel('<a href="manual">manual</a>')
        self.manualLink.setTextFormat(Qt.TextFormat.RichText)
        self.manualLink.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction)
        self.manualLink.setOpenExternalLinks(False)
        self.manualLink.linkActivated.connect(self._open_manual)
        top.addWidget(self.manualLink)
        self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)

        # Terrain: the DEM, always needed (FOL's layers are among the
        # project's rasters). Road network, when checked: the band lies on
        # the chosen road lines (the flow is still the DEM's).
        # One row: Terrain [list]  Road network [list]. The two lists are
        # always as wide as each other; each name is as wide as its text,
        # so the space between a name and its list is the same for both.
        mode = QHBoxLayout()
        mode.setSpacing(6)
        self.terrainLabel = QLabel()
        self.roadCheck = QCheckBox()
        # In the order of the layer panel, not by name.
        self.demCombo = _fixed_combo(TreeOrderLayerComboBox())
        self.demCombo.setFilters(Qgis.LayerFilter.RasterLayer)
        self.demCombo.setAllowEmptyLayer(True)
        # Choosing a DEM starts nothing: this does, so that a wrong choice
        # costs no wait.
        # It shows how far the DEM is (PROCESS_STATES).
        self.prepareButton = QToolButton()
        self.prepareButton.clicked.connect(self._prepare)
        self.roadCombo = _fixed_combo(QgsMapLayerComboBox())
        self.roadCombo.setFilters(Qgis.LayerFilter.LineLayer)
        self.roadCombo.setEnabled(False)
        self.roadCheck.toggled.connect(self._mode_changed)
        self.roadCombo.layerChanged.connect(self._inputs_changed)
        mode.addWidget(self.terrainLabel)
        mode.addWidget(self.demCombo, 1)
        mode.addWidget(self.prepareButton)
        mode.addSpacing(8)
        mode.addWidget(self.roadCheck)
        mode.addWidget(self.roadCombo, 1)
        layout.addLayout(mode)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.widthLabel = QLabel()
        self.widthSpin = QDoubleSpinBox()
        self.widthSpin.setRange(1.0, 500.0)
        self.widthSpin.setDecimals(1)
        self.widthSpin.setSingleStep(1.0)
        self.widthSpin.setSuffix(" m")
        self.widthSpin.valueChanged.connect(self._inputs_changed)
        self.glassLabel = QLabel()
        self.magCombo = _fixed_combo(QComboBox(), 13)
        for _ in MAGNIFICATIONS:
            self.magCombo.addItem("")
        self.magCombo.currentIndexChanged.connect(self._magnification_changed)
        # Shows or hides the glass (on the Records tab it hides by itself).
        self.glassButton = QToolButton()
        self.glassButton.setCheckable(True)
        self.glassButton.setChecked(True)
        self.glassButton.toggled.connect(self._glass_toggled)
        row.addWidget(self.widthLabel)
        row.addWidget(self.widthSpin)
        row.addSpacing(16)
        row.addWidget(self.glassLabel)
        row.addWidget(self.magCombo)
        row.addSpacing(6)
        row.addWidget(self.glassButton)
        row.addStretch(1)
        layout.addLayout(row)

        self.rainLabel = ElidedLabel()
        self.rainLabel.setStyleSheet("color: #555;")
        layout.addWidget(self.rainLabel)
        layout.addWidget(_separator())

        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 2)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        self.resultNames = {}
        self.resultValues = {}
        cells = (("peak", 0, 0), ("mean", 0, 2), ("total", 1, 0),
                 ("area", 1, 2), ("ab", 2, 0))
        for key, r, c in cells:
            name = QLabel()
            value = ElidedLabel("-")
            value.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            self.resultNames[key] = name
            self.resultValues[key] = value
            span = 3 if key == "ab" else 1
            grid.addWidget(name, r, c)
            grid.addWidget(value, r, c + 1, 1, span)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        grid.setColumnMinimumWidth(1, 150)
        grid.setColumnMinimumWidth(3, 150)
        # A little more room before the second pair of columns.
        grid.setColumnMinimumWidth(2, 70)
        layout.addLayout(grid)
        # Two comment lines, always kept (empty when there is nothing to
        # say), so that nothing below them moves.
        self.hinderLabel = ElidedLabel()
        self.hinderLabel.setStyleSheet("color: #8a5a00;")
        self.edgeLabel = ElidedLabel()
        self.edgeLabel.setStyleSheet("color: #b00000;")
        for label in (self.hinderLabel, self.edgeLabel):
            label.setMinimumHeight(label.fontMetrics().height())
        layout.addWidget(self.hinderLabel)
        resultBottom = QHBoxLayout()
        resultBottom.setSpacing(6)
        resultBottom.addWidget(self.edgeLabel, 1)
        self.unitButton = QToolButton()
        self.unitButton.setCheckable(True)
        self.unitButton.setText("m³")
        self.unitButton.setFixedWidth(max(
            self.unitButton.sizeHint().width(),
            self.unitButton.fontMetrics().horizontalAdvance("L") + 20))
        self.unitButton.toggled.connect(self._display_unit_changed)
        resultBottom.addWidget(self.unitButton, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(resultBottom)
        layout.addWidget(_separator())

        gpkg = QHBoxLayout()
        gpkg.setSpacing(6)
        self.gpkgButton = QPushButton()
        self.gpkgButton.clicked.connect(self._choose_gpkg)
        self.layerLabel = QLabel()
        self.layerCombo = _fixed_combo(QComboBox(), 10)
        self.newLayerButton = QPushButton()
        self.newLayerButton.clicked.connect(self._new_layer)
        gpkg.addWidget(self.gpkgButton)
        gpkg.addWidget(self.layerLabel)
        gpkg.addWidget(self.layerCombo, 1)
        gpkg.addWidget(self.newLayerButton)
        layout.addLayout(gpkg)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.gpkgPathLabel = ElidedLabel()
        self.gpkgPathLabel.setStyleSheet("color: #666;")
        self.openFolderButton = QPushButton()
        self.openFolderButton.setEnabled(False)
        self.openFolderButton.clicked.connect(self._open_gpkg_folder)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFrameShadow(QFrame.Shadow.Sunken)
        self.measureButton = QPushButton()
        self.measureButton.clicked.connect(self._measure)
        self.recordButton = QPushButton()
        self.recordButton.setEnabled(False)
        self.recordButton.clicked.connect(self._record)
        for button in (self.measureButton, self.recordButton):
            button.setMinimumWidth(90)
        buttons.addWidget(self.gpkgPathLabel, 1)
        buttons.addSpacing(10)
        buttons.addWidget(self.openFolderButton)
        buttons.addWidget(divider)
        buttons.addWidget(self.measureButton)
        buttons.addWidget(self.recordButton)
        layout.addLayout(buttons)
        # The tabs are as tall as the tallest: spare room goes below.
        layout.addStretch(1)
        self.tabs.addTab(page, "")

        page = QWidget()
        self._build_records(page)
        self.tabs.addTab(page, "")
        self.settingsPanel = SettingsPanel(self.config)
        self.settingsPanel.prepareRequested.connect(self._apply_settings)
        self.tabs.addTab(self.settingsPanel, "")
        self.tabs.currentChanged.connect(self._tab_changed)
        outer.addWidget(self.tabs)
        layout = outer

        self.statusLabel = ElidedLabel()
        self.statusLabel.setStyleSheet("color: #444;")
        layout.addWidget(self.statusLabel)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setMaximumHeight(8)
        self.progress.hide()
        layout.addWidget(self.progress)

        layout.addSpacing(2)
        bottom = QHBoxLayout()
        self.languageButton = QPushButton()
        self.languageButton.clicked.connect(self._switch_language)
        self.inscription = QLabel(INSCRIPTION)
        self.inscription.setStyleSheet("color: #888;")
        self.inscription.setAlignment(Qt.AlignmentFlag.AlignRight
                                      | Qt.AlignmentFlag.AlignVCenter)
        self.inscription.setVisible(bool(INSCRIPTION))
        bottom.addWidget(self.languageButton)
        bottom.addStretch(1)
        bottom.addWidget(self.inscription)
        layout.addLayout(bottom)
        # A dialog presses its first button on Enter (the GeoPackage's here),
        # also when Enter only ends typing a number: none is to be pressed.
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)

    def _build_records(self, page):
        """The Records tab: the points of the layer, one at a time."""
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.recordsLayerLabel = QLabel()
        self.recordsLayerCombo = _fixed_combo(QComboBox(), 10)
        self.recordsLayerCombo.currentTextChanged.connect(
            self._records_layer_chosen)
        self.layerCombo.currentTextChanged.connect(self._layer_chosen)
        self.recordsFileLabel = ElidedLabel()
        self.recordsFileLabel.setStyleSheet("color: #666;")
        # Half and half: the layer (its name and list) and the file.
        left = QHBoxLayout()
        left.setSpacing(6)
        left.addWidget(self.recordsLayerLabel)
        left.addWidget(self.recordsLayerCombo, 1)
        top.addLayout(left, 1)
        top.addSpacing(8)
        # The file and, at the right end, the export.
        right = QHBoxLayout()
        right.setSpacing(6)
        right.addWidget(self.recordsFileLabel, 1)
        self.exportButton = QPushButton()
        self.exportButton.clicked.connect(self._export)
        right.addWidget(self.exportButton)
        top.addLayout(right, 1)
        layout.addLayout(top)

        # The arrows in the middle of the left and the right half (over the
        # middle of the cards below), the title in the middle of the row.
        nav = QGridLayout()
        nav.setHorizontalSpacing(10)
        self.prevButton = QToolButton()
        self.prevButton.setArrowType(Qt.ArrowType.LeftArrow)
        self.prevButton.clicked.connect(lambda: self._step_record(-1))
        self.nextButton = QToolButton()
        self.nextButton.setArrowType(Qt.ArrowType.RightArrow)
        self.nextButton.clicked.connect(lambda: self._step_record(1))
        self.recordTitle = QLabel()
        self.recordTitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.recordTitle.setStyleSheet("font-weight: bold; " + PLUGIN_SIZE_RULE)
        center = Qt.AlignmentFlag.AlignCenter
        nav.addWidget(self.prevButton, 0, 0, center)
        nav.addWidget(self.nextButton, 0, 1, center)
        # Over both halves, only as wide as its text: it never covers the
        # arrows.
        nav.addWidget(self.recordTitle, 0, 0, 1, 2, center)
        nav.setColumnStretch(0, 1)
        nav.setColumnStretch(1, 1)
        layout.addLayout(nav)

        # Four cards, two by two: flow | catchment, notes | conditions.
        cards = QGridLayout()
        cards.setHorizontalSpacing(10)
        cards.setVerticalSpacing(10)
        self.recordHeads = {}
        self.recordNames = {}
        self.recordValues = {}
        for head, keys, r, c in CARD_GROUPS:
            card = QFrame()
            card.setObjectName("recordCard")
            card.setStyleSheet(_card_style(card))
            inner = QGridLayout(card)
            inner.setContentsMargins(10, 8, 10, 10)
            inner.setHorizontalSpacing(10)
            inner.setVerticalSpacing(5)
            label = QLabel()
            label.setStyleSheet("font-weight: bold; " + PLUGIN_SIZE_RULE)
            self.recordHeads[head] = label
            inner.addWidget(label, 0, 0, 1, 2)
            for i, key in enumerate(keys):
                name = QLabel()
                name.setStyleSheet("color: #555;")
                value = ElidedLabel("-")
                value.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse)
                self.recordNames[key] = name
                self.recordValues[key] = value
                inner.addWidget(name, i + 1, 0)
                inner.addWidget(value, i + 1, 1)
            inner.setColumnStretch(1, 1)
            cards.addWidget(card, r, c)
        cards.setColumnStretch(0, 1)
        cards.setColumnStretch(1, 1)
        layout.addLayout(cards)
        # The data used at the left (cut with "…" when long), the time of
        # recording at the right (always whole).
        footer = QHBoxLayout()
        footer.setSpacing(12)
        self.recordSource = ElidedLabel()
        self.recordSource.setStyleSheet("color: #666;")
        self.recordTime = QLabel()
        self.recordTime.setStyleSheet("color: #666;")
        self.recordTime.setAlignment(Qt.AlignmentFlag.AlignRight
                                     | Qt.AlignmentFlag.AlignVCenter)
        footer.addWidget(self.recordSource, 1)
        footer.addWidget(self.recordTime)
        layout.addLayout(footer)
        layout.addStretch(1)

    def _retranslate(self):
        self.setWindowTitle(TITLE)
        self.manualLink.setToolTip(tr("Open the manual in the browser.",
                                      "マニュアルをブラウザで開きます。"))
        # As wide as their text (see the row's note in _build).
        self.terrainLabel.setText(tr("Terrain", "地形"))
        self.roadCheck.setText(tr("Road network", "路網"))
        self.terrainLabel.setToolTip(tr(
            "The ground the water flows on (always needed). Without Road "
            "network the band follows the contour through the point, "
            "bending with it.",
            "水が流れる地形です（いつも必要）。「路網」を使わないときは、"
            "水量計測帯をその地点を通る等高線に沿わせて曲げます。"))
        self.roadCheck.setToolTip(tr(
            "The band lies on the nearest line of the chosen layer "
            f"(within {ROAD_SEARCH_M:g} m), bending with it.",
            f"選んだレイヤーの一番近い線（{ROAD_SEARCH_M:g} m 以内）の上に、"
            "線に沿わせて曲げて水量計測帯を置きます。"))
        self.demCombo.setAllowEmptyLayer(
            True, tr("Choose the DEM…", "DEM を選んでください…"))
        self.demCombo.setToolTip(tr(
            "The DEM to compute the flow on (one-band rasters of numbers "
            "only).",
            "流れを計算する DEM（1バンドの数値のラスタだけが出ます）。"))
        self._size_process_button()
        self._update_process_button()
        set_text(self.widthLabel, "Measuring width", "水量計測幅")
        self.widthSpin.setToolTip(tr(
            "Length of the band across the slope. The water crossing it is "
            "measured.",
            "斜面を横切る水量計測帯の長さ。これを越える水を測ります。"))
        set_text(self.glassLabel, "Glass", "レンズ")
        names = (tr("Actual size", "等倍"),
                 tr("Magnify ×2", "拡大 ×2"),
                 tr("Magnify ×4", "拡大 ×4"))
        for i, text in enumerate(names):
            self.magCombo.setItemText(i, text)
        self.magCombo.setToolTip(tr(
            "How the lens shows the main map under it.",
            "レンズの中に、真下のメイン地図をどう映すか。"))
        set_text(self.glassButton, "Show", "表示")
        self.glassButton.setToolTip(tr(
            "Show or hide the glass. Shown again away from the main map, it "
            "comes to the middle of the main map.",
            "レンズを表示する・隠す。メイン地図から外れた所で表示し直すと、"
            "メイン地図の中央に出ます。"))
        self._update_unit_button()
        names = {
            "peak": ("Peak", "ピーク"),
            "mean": ("Mean", "平均"),
            "total": ("Total", "総量"),
            "area": ("Catchment", "集水面積"),
            "ab": ("A (one cell)", "A（1セル）"),
        }
        for key, (en, ja) in names.items():
            set_text(self.resultNames[key], en, ja)
        self.resultNames["peak"].setToolTip(tr(
            "The highest flow crossing the band during the design storm.",
            "設計の降雨で水量計測帯を越える流量の最大。"))
        self.resultNames["total"].setToolTip(tr(
            "The volume that runs off from the whole rain (its hours as "
            "shown).",
            "降雨の時間（書き添えた時間）に降る雨の全体から流れ出る量。"))
        self.resultNames["ab"].setToolTip(tr(
            "The cell of the band with the most water, and its share of the "
            "whole band (A/B). Near 1: one stream. Small: spread water.",
            "水量計測帯の中で最も水が集まるセルと、その全体に対する割合"
            "（A÷B）。"
            "1 に近いと1本の沢筋、小さいと広く散らばった水。"))
        self.hinderLabel.setNote(tr(*HINDERED_NOTE))
        set_text(self.gpkgButton, "GeoPackage…", "GeoPackage…")
        self.gpkgButton.setToolTip(tr(
            "Choose or create the GeoPackage of the project plan.",
            "事業計画の GeoPackage を選ぶか作ります。"))
        set_text(self.layerLabel, "Layer", "レイヤー")
        set_text(self.newLayerButton, "New…", "新規…")
        self.newLayerButton.setToolTip(tr(
            "A new layer, e.g. for another road line or for cross drains.",
            "新しいレイヤー（別の路線や横断排水など）。"))
        set_text(self.openFolderButton, "Open folder", "フォルダで開く")
        self.openFolderButton.setToolTip(tr(
            "Open the folder of the GeoPackage the points are recorded in.",
            "記録先の GeoPackage があるフォルダを開きます。"))
        set_text(self.measureButton, "Measure", "計測")
        set_text(self.recordButton, "Record", "記録")
        self.recordButton.setToolTip(tr(
            "Add the measured point to the GeoPackage layer.",
            "計測した点を GeoPackage のレイヤーに追加します。"))
        self.tabs.setTabText(0, tr("Measure", "計測"))
        self.tabs.setTabText(1, tr("Records", "記録"))
        self.tabs.setTabText(2, tr("Settings", "設定"))
        self.settingsPanel.retranslate()
        self.tabs.setTabToolTip(0, tr(
            "Measure at the point under the glass, and record it.",
            "レンズの下の地点を測り、記録します。"))
        self.tabs.setTabToolTip(1, tr(
            "The recorded points of the layer, one at a time.",
            "レイヤーに記録した点を、1点ずつ見ます。"))
        set_text(self.recordsLayerLabel, "Layer", "レイヤー")
        self.prevButton.setToolTip(tr("Previous point", "前の点"))
        self.nextButton.setToolTip(tr("Next point", "次の点"))
        for key, (en, ja) in CARD_HEADS.items():
            self.recordHeads[key].setText(tr(en, ja))
        for key, (en, ja) in CARD_NAMES.items():
            set_text(self.recordNames[key], en, ja)
        set_text(self.exportButton, "Export…", "エクスポート…")
        self.exportButton.setToolTip(tr(
            "The cards of all the points of the layer as a PDF (three points "
            "a sheet), and a print layout with a map of all the points.",
            "レイヤーの全点のカードを PDF に書き出し（1枚に3点）、全点が"
            "収まる地図の印刷レイアウトを開きます。"))
        for key in ("breaks", "passed"):
            self.recordNames[key].setToolTip(tr(*HINDERED_NOTE))
        self._show_record()
        set_text(self.languageButton, "English", "日本語")
        self.languageButton.setToolTip(tr("Switch to Japanese.",
                                          "英語に切り替えます。"))
        self._show_gpkg()
        self._show_rain()
        if self.result is not None:
            self._show_result()
        self._show_ready()
        # Long tooltips wrap, not run off as one line.
        wrap_tooltips(self)

    def _switch_language(self):
        set_language(ENGLISH if is_japanese() else JAPANESE)
        self._retranslate()

    # ── window state ──

    def _restore(self):
        s = QSettings()
        geometry = s.value(GEOMETRY_KEY, None)
        if geometry:
            self.restoreGeometry(geometry)
        self.widthSpin.blockSignals(True)
        self.widthSpin.setValue(float(s.value(PREFIX + "width_m", 20.0)))
        self.widthSpin.blockSignals(False)
        try:
            mag = int(s.value(PREFIX + "magnification", 1))
        except (TypeError, ValueError):
            mag = 1
        self.magCombo.blockSignals(True)
        self.magCombo.setCurrentIndex(
            MAGNIFICATIONS.index(mag) if mag in MAGNIFICATIONS else 0)
        self.magCombo.blockSignals(False)
        self.unitButton.blockSignals(True)
        self.unitButton.setChecked(
            s.value(PREFIX + "display_volume_unit", "m³") == "L")
        self.unitButton.blockSignals(False)
        self._update_unit_button()
        self.glass.blockSignals(True)
        self.glass.set_scale(GLASS_SCALES.get(self._magnification(), 1.0))
        self.glass.blockSignals(False)
        try:
            angle = int(s.value(PREFIX + "handle_angle", 135))
        except (TypeError, ValueError):
            angle = 135
        self.glass.angle = float(angle if angle in (45, 135, 225, 315)
                                 else 135)
        road = s.value(PREFIX + "mode", "terrain") == "road"
        self.roadCheck.setChecked(road)
        layer = QgsProject.instance().mapLayer(
            s.value(PREFIX + "road_layer_id", "") or "")
        if layer is not None:
            self.roadCombo.setLayer(layer)
        self.roadCombo.setEnabled(road)
        self._choose_dem_at_start()
        self.gpkgPath = s.value(PREFIX + "gpkg_path", "") or ""
        self._fill_layers(s.value(PREFIX + "gpkg_layer", "") or "")

    def _save(self):
        s = QSettings()
        s.setValue(GEOMETRY_KEY, self.saveGeometry())
        s.setValue(PREFIX + "width_m", self.widthSpin.value())
        s.setValue(PREFIX + "magnification", self._magnification())
        s.setValue(PREFIX + "display_volume_unit",
                   "L" if self.unitButton.isChecked() else "m³")
        s.setValue(PREFIX + "handle_angle", int(round(self.glass.angle)))
        s.setValue(PREFIX + "mode",
                   "road" if self.roadCheck.isChecked() else "terrain")
        layer = self.roadCombo.currentLayer()
        s.setValue(PREFIX + "road_layer_id", layer.id() if layer else "")
        s.setValue(PREFIX + "gpkg_path", self.gpkgPath)
        s.setValue(PREFIX + "gpkg_layer", self.layerCombo.currentText())

    def open_glass(self):
        """Show the window and the glass (from the toolbar button)."""
        self.tabs.setCurrentIndex(0)
        self.glassButton.blockSignals(True)
        self.glassButton.setChecked(True)
        self.glassButton.blockSignals(False)
        first = not self.isVisible()
        self.show()
        self.raise_()
        self.activateWindow()
        if not first:
            self.glass.show()
            self.glass.raise_()
            return
        self._closing = False
        self.glass.set_bounds(desktop_available_rect(), self._map_middle())
        self.glass.show()
        self._follow()
        self._show_ready()

    def _map_middle(self):
        """The main map's global centre, independent of this window's monitor."""
        return QPointF(self.mainCanvas.mapToGlobal(
            self.mainCanvas.rect().center()))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            # The glass goes away with the window when it is minimised.
            self._show_glass_if_wanted()

    def _glass_away(self):
        """The glass is not in use: hidden with its button, or the records
        are being looked at."""
        return not self.glassButton.isChecked() or \
            self.tabs.currentIndex() == 1

    def _glass_wanted(self):
        # Hidden on the Records tab (the records are looked at) and when
        # its button hides it.
        return (self.isVisible() and not self.isMinimized()
                and not self._glass_away()
                and not self._closing)

    def _show_glass_if_wanted(self):
        wanted = self._glass_wanted()
        if wanted and not self.glass.isVisible():
            self.glass.show()
            self.glass.raise_()
        elif not wanted and self.glass.isVisible():
            self.glass.hide()

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():
            self.shownChanged.emit(True)

    def hideEvent(self, event):
        super().hideEvent(event)
        if not event.spontaneous():
            self.shownChanged.emit(False)

    def closeEvent(self, event):
        self._closed()
        super().closeEvent(event)

    def reject(self):
        # Esc closes a dialog by hiding it, without a close event: the glass
        # and the marks go with it all the same.
        if not self._closing:
            self._closed()
        super().reject()

    def _closed(self):
        self._closing = True
        self._save()
        self.glass.hide()
        self._clear_marker()
        for overlay in self.overlays:
            overlay.clear()

    def shutdown(self):
        """Before the plugin is unloaded."""
        self._closing = True
        if self._worker is not None:
            self._worker.stop()
            self._worker.wait(10000)
            self._worker = None
        if self.isVisible():
            self.close()
        self._clear_marker()
        for overlay in self.overlays:
            overlay.clear()
        for signal, slot in (
                (self.mainCanvas.extentsChanged, self._follow),
                (self.mainCanvas.rotationChanged, self._follow),
                (self.mainCanvas.layersChanged, self._sync_layers),
                (self.mainCanvas.destinationCrsChanged, self._follow),
                (QgsProject.instance().layersAdded, self._update_dem_list),
                (QgsProject.instance().layersRemoved,
                 self._update_dem_list)):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self.lensSource.shutdown()
        self.glass.hide()
        self.glass.deleteLater()
        self.model = None

    # ── the glass and the main map ──

    def _magnification_changed(self, *_args):
        self.glass.set_scale(GLASS_SCALES.get(self._magnification(), 1.0))
        self._follow()

    def _magnification(self):
        index = self.magCombo.currentIndex()
        return MAGNIFICATIONS[index] if 0 <= index < len(MAGNIFICATIONS) \
            else 1

    def _update_dem_list(self, *_args):
        """Leave out of the Terrain list the rasters that are not DEMs
        (colour images, 8-bit rasters such as hillshades), except the
        layers of an FOL analysis."""
        others = [layer for layer in QgsProject.instance().mapLayers().values()
                  if layer.type() == Qgis.LayerType.Raster
                  and not _may_be_dem(layer)]
        self.demCombo.setExceptedLayerList(others)

    def _sync_layers(self, *_args):
        self.lensSource.content_changed()

    def _lens_changed(self):
        # The drawings in the lens changed.
        if self.lensSource.center is not None:
            self.lensSource.refresh()

    def _wheel_to_map(self, event):
        forward_wheel(self.mainCanvas, event)

    def _glass_toggled(self, on):
        if on:
            if self._map_point() is None:
                # Away from the main map: to its middle.
                self.glass.place(self._map_middle())
            if self.statusLabel.text() == self._problem_text("no_glass"):
                self._status("")
            self._show_glass_if_wanted()
            self._follow()
            return
        self._show_glass_if_wanted()
        self._previewTimer.stop()
        for overlay in self.overlays:
            overlay.clear_preview()

    def _map_point(self):
        """The main map point under the lens centre, or None off the map."""
        if not self.mainCanvas.isVisible():
            return None
        local = self.mainCanvas.mapFromGlobal(self.glass.center.toPoint())
        if not self.mainCanvas.rect().contains(local):
            return None
        return self.mainCanvas.getCoordinateTransform().toMapCoordinates(
            local.x(), local.y())

    def _nudge_changed(self, on):
        if on:
            self._status(tr(
                "Fine adjustment: the arrow keys move the glass by "
                f"{NUDGE_PX} px. Right-click or Esc ends it.",
                f"微調整：十字キーでレンズを {NUDGE_PX} px ずつ動かします。"
                "右クリックか Esc で終わります。"))

    def _follow(self, *_args):
        """Show in the lens the main map under it, and move the point."""
        if self._closing or self._glass_away():
            # The glass is away: nothing follows it.
            return
        self.lensSource.update(self.glass.center, self._magnification())
        self._point = self._map_point()
        self._mark_stale()
        self._previewTimer.start()

    def _mode_changed(self):
        self.roadCombo.setEnabled(self.roadCheck.isChecked())
        self._inputs_changed()

    def _inputs_changed(self, *_args):
        self._mark_stale()
        self._previewTimer.start()

    # ── the point and the band ──

    def _grid_point(self):
        """The lens centre's point in the model's CRS (None off the map)."""
        if self._point is None:
            return None
        crs = self.mainCanvas.mapSettings().destinationCrs()
        grid = QgsCoordinateReferenceSystem.fromWkt(self.model.crs_wkt)
        point = QgsPointXY(self._point)
        if crs != grid:
            point = QgsCoordinateTransform(
                crs, grid, QgsProject.instance()).transform(point)
        return point.x(), point.y()

    def _road_line(self, x, y, width_m):
        """(point, line) of the band on the road: the point of the chosen
        layer's lines nearest to (x, y) and the piece of that line around
        it, width_m long (shorter where the line ends). None when no line is
        within ROAD_SEARCH_M."""
        layer = self.roadCombo.currentLayer()
        if layer is None:
            return None
        grid = QgsCoordinateReferenceSystem.fromWkt(self.model.crs_wkt)
        project = QgsProject.instance()
        rect = QgsRectangle(x - ROAD_SEARCH_M, y - ROAD_SEARCH_M,
                            x + ROAD_SEARCH_M, y + ROAD_SEARCH_M)
        to_layer = QgsCoordinateTransform(grid, layer.crs(), project)
        to_grid = QgsCoordinateTransform(layer.crs(), grid, project)
        request = QgsFeatureRequest().setFilterRect(
            to_layer.transformBoundingBox(rect)).setNoAttributes()
        best = None
        for feature in layer.getFeatures(request):
            geom = QgsGeometry(feature.geometry())
            if geom.isEmpty():
                continue
            geom.transform(to_grid)
            parts = (geom.asMultiPolyline() if geom.isMultipart()
                     else [geom.asPolyline()])
            for part in parts:
                line = [(p.x(), p.y()) for p in part]
                if len(line) < 2:
                    continue
                dist, along, near = flow_model.locate_on_line(line, x, y)
                if best is None or dist < best[0]:
                    best = (dist, along, near, line)
        if best is None or best[0] > ROAD_SEARCH_M:
            return None
        _dist, along, near, line = best
        piece = flow_model.line_substring(line, along - width_m / 2.0,
                                          along + width_m / 2.0)
        return near, piece

    def _band(self):
        """(x, y, line, problem) of the band at the lens centre: the measured
        point and the band's centre line (along the contour, or along the
        road through the point of the road nearest to the lens centre)."""
        if self.model is None:
            return None, None, None, "not_ready"
        if self._glass_away():
            return None, None, None, "no_glass"
        point = self._grid_point()
        if point is None:
            return None, None, None, "off_map"
        x, y = point
        if not self.model.inside(x, y):
            return x, y, None, "outside"
        width = self.widthSpin.value()
        if self.roadCheck.isChecked():
            found = self._road_line(x, y, width)
            if found is None:
                return x, y, None, "no_road"
            (x, y), line = found
            if not self.model.inside(x, y):
                return x, y, None, "outside"
            return x, y, line, None
        line = self.model.contour_line(x, y, width)
        return x, y, line, (None if line is not None else "flat")

    def _problem_text(self, problem):
        if problem == "not_ready":
            problem = {"busy": "busy", "pending": "pending"}.get(
                self._process_state(), problem)
        return {
            "busy": tr("Processing the DEM…", "DEM を処理しています…"),
            "pending": tr("The DEM is not processed yet: press Pending at "
                          "its right.",
                          "DEM は未処理です。右の「未処理」を押すと、処理を"
                          "始めます。"),
            "update": tr("The coefficients have changed: press Update at "
                         "the right of the DEM.",
                         "係数が変わりました。DEM の右の「更新」を押して"
                         "ください。"),
            "not_ready": tr("Choose the DEM in the Terrain list (FOL's "
                            "layers are there too).",
                            "「地形」の一覧で DEM を選んでください（FOL の"
                            "レイヤーもそこに出ます）。"),
            "off_map": tr("The glass is not over the main map: drag it "
                          "there.",
                          "レンズがメイン地図の上にありません。メイン地図の"
                          "上へ動かしてください。"),
            "no_glass": tr("The glass is hidden: press Show.",
                           "レンズが隠れています。「表示」を押してください。"),
            "outside": tr("The lens centre is outside the processed DEM.",
                          "レンズの中心が、処理した DEM の外にあります。"),
            "no_road": tr(f"No line of the road layer within "
                          f"{ROAD_SEARCH_M:g} m of the point.",
                          f"地点から {ROAD_SEARCH_M:g} m 以内に路網の線が"
                          "ありません。"),
            "flat": tr("The ground is too flat here to find the contour.",
                       "ここは平らすぎて等高線の向きが決まりません。"),
        }.get(problem, problem)

    def _update_preview(self):
        if self.model is None or self._closing or self._glass_away():
            return
        _x, _y, line, problem = self._band()
        if problem:
            for overlay in self.overlays:
                overlay.clear_preview()
            if self.result is None:
                self._status(self._problem_text(problem))
            return
        corners = self.model.line_band_polygon(line)
        for overlay in self.overlays:
            overlay.show_preview(self.model.crs_wkt, corners)
        if self.result is None:
            self._show_ready()

    # ── measuring ──

    def _update_unit_button(self):
        self.unitButton.setText("L" if self.unitButton.isChecked() else "m³")
        self.unitButton.setToolTip(wrapped_tip(tr(
            "Switch the Measure tab between m³ and L (flow: m³/s or L/s). "
            "Only the display changes; GeoPackage records remain in m³ and m³/s.",
            "計測タブの表示を m³／L（流量は m³/s／L/s）で切り替えます。"
            "表示だけを変え、GeoPackage への記録は m³・m³/s のままです。")))

    def _display_unit_changed(self, _checked):
        self._update_unit_button()
        if self.result is not None:
            self._show_result()

    def _key(self, x, y, line):
        return (round(x, 3), round(y, 3),
                tuple((round(px, 3), round(py, 3)) for px, py in line),
                self.widthSpin.value())

    def _measure(self):
        if self._process_state() == "update":
            self._status(self._problem_text("update"))
            return
        x, y, line, problem = self._band()
        if problem:
            self._status(self._problem_text(problem))
            return
        result = self.model.measure_line(
            line, self.rain, min_break_m2=self.config["break_min_m2"],
            center=(x, y))
        if result is None:
            self._status(self._problem_text("outside"))
            return
        result["mode"] = "road" if self.roadCheck.isChecked() else "terrain"
        result["duration_h"] = self.rain["duration_h"]
        self.result = result
        self._resultKey = self._key(x, y, line)
        geom = catchment_geometry(self.model, result["catchment"])
        corners = self.model.line_band_polygon(line)
        self._resultShapes = (self.model.crs_wkt, corners, geom,
                              result["a_xy"])
        for overlay in self.overlays:
            overlay.show_result(*self._resultShapes)
        for label in list(self.resultValues.values()) + [
                self.hinderLabel, self.edgeLabel]:
            label.setEnabled(True)
        self._show_result()
        self.recordButton.setEnabled(True)
        self._status(tr("Measured. Record adds the point to the layer.",
                        "計測しました。「記録」でレイヤーに追加します。"))

    def _mark_stale(self):
        if self.result is None:
            return
        fresh = False
        if self.model is not None and self._resultKey is not None:
            x, y, line, problem = self._band()
            fresh = problem is None and self._key(x, y, line) == \
                self._resultKey and self.result["mode"] == (
                    "road" if self.roadCheck.isChecked() else "terrain")
        for label in list(self.resultValues.values()) + [
                self.hinderLabel, self.edgeLabel]:
            label.setEnabled(fresh)
        self.recordButton.setEnabled(fresh)
        if not fresh:
            self._status(tr("The point or the band has changed: press "
                            "Measure again.",
                            "地点か水量計測帯が変わりました。もう一度「計測」を"
                            "押してください。"))

    def _show_result(self):
        r = self.result
        values = self.resultValues
        factor, unit = ((1000.0, "L") if self.unitButton.isChecked()
                        else (1.0, "m³"))
        values["peak"].setText(f"{_fmt(r['peak'] * factor)} {unit}/s")
        values["mean"].setText(f"{_fmt(r['mean'] * factor)} {unit}/s")
        values["total"].setText(f"{r['total'] * factor:,.1f} {unit}"
                                + _over_hours(r.get("duration_h")))
        values["area"].setText(
            f"{r['area_m2'] / 10000.0:.4f} ha · Tc "
            f"{r['tc_h'] * 60.0:.1f} min")
        values["ab"].setText(
            f"{_fmt(r['a_peak'] * factor)} {unit}/s · A÷B {r['a_ratio']:.2f}")
        self.hinderLabel.setText(_hindered_text(
            r["breaks"], r["passed_total_m3"] * factor, unit)
            if r["breaks"] else "")
        if r["reaches_edge"]:
            self.edgeLabel.setText(tr(
                "The catchment reaches the DEM's edge or NoData: the values "
                "may be low.",
                "集水域が DEM の端か NoData に達しています（値は少なめに"
                "出ます）。"))
        else:
            self.edgeLabel.setText("")

    # ── data ──

    def _show_rain(self):
        if self.rain is None:
            self.rainLabel.setText("")
            return
        r = self.rain
        origin = tr("FOL", "FOL") if {"rainfall_mmh", "total_mm",
                                      "duration_h"} <= self.rainFromFol \
            else tr("settings", "設定")
        if self.model is not None and self.model.coef_mode != "manual":
            coef = tr("runoff from DSM", "流出係数は DSM から")
        else:
            coef = tr(f"runoff {r['runoff']:.2f}",
                      f"流出係数 {r['runoff']:.2f}")
        self.rainLabel.setText(tr(
            f"Rain {r['rainfall_mmh']:g} mm/h · {r['total_mm']:g} mm · "
            f"{r['duration_h']:g} h ({origin}) · {coef}",
            f"降雨 {r['rainfall_mmh']:g} mm/h・{r['total_mm']:g} mm・"
            f"{r['duration_h']:g} h（{origin}）・{coef}"))

    def _show_ready(self):
        if self._worker is not None:
            return
        if self.model is None:
            self._status(self._problem_text("not_ready"))
            return
        if self._process_state() == "update":
            self._status(self._problem_text("update"))
            return
        if self.result is not None:
            return
        source = self.source or {}
        # The data's name is in the Terrain list: not repeated here.
        text = tr(f"Ready ({self.model.cell:g} m cells). Put the glass on "
                  "the point and press Measure.",
                  f"処理済（セル {self.model.cell:g} m）。レンズを地点に"
                  "合わせて「計測」を押してください。")
        if source.get("dsm_note") == "missing":
            text += tr(" No DSM: one runoff coefficient.",
                       " DSM なし：流出係数は1つ。")
        self._status(text)

    def _status(self, text):
        self.statusLabel.setText(text)

    def _warn(self, text):
        box = QMessageBox(QMessageBox.Icon.Warning, TITLE, text,
                          QMessageBox.StandardButton.Ok, self)
        use_plugin_font(box)
        box.exec()

    def _apply_settings(self):
        """Take the Settings tab's values. The rain and the area of the
        hindering points count from the next measuring; the coefficients
        are in the model, so a change of them asks for Update."""
        before = (self.rain, self.config["break_min_m2"])
        self.config = self.settingsPanel.accepted_config()
        save_config(self.config)
        self.settingsPanel.set_config(
            self.config, fol_analysis_of(self.demCombo.currentLayer()))
        self.tabs.setCurrentIndex(0)
        self._rain_of(self.demCombo.currentLayer())
        if (self.rain, self.config["break_min_m2"]) != before:
            self._clear_result()
        self._update_process_button()
        self._show_ready()
        self._update_preview()

    # ── the DEM (the Terrain list) ──

    def _choose_dem_at_start(self):
        """The DEM chosen last time; else a layer of an FOL analysis in the
        project that keeps its DEM (that DEM first); else none."""
        project = QgsProject.instance()
        layer = project.mapLayer(self.config["dem_layer_id"])
        if layer is None:
            found = [lyr for lyr in project.mapLayers().values()
                     if fol_analysis_of(lyr) and sources.has_analysis_dem(
                         fol_analysis_of(lyr))]
            found.sort(key=lambda lyr: os.path.basename(
                lyr.source().split("|")[0]) != sources.DEM_FILE)
            layer = found[0] if found else None
        self.demCombo.blockSignals(True)
        self.demCombo.setLayer(layer)
        self.demCombo.blockSignals(False)
        self.demCombo.layerChanged.connect(self._dem_chosen)
        self._remember_dem(layer)
        self._rain_of(layer)
        self._update_process_button()

    def _rain_of(self, layer):
        """Take and show the rain that goes with layer."""
        self.rain, self.rainFromFol = effective_rain(
            self.config, fol_analysis_of(layer))
        self._show_rain()

    def _remember_dem(self, layer):
        self.config["dem_layer_id"] = layer.id() if layer else ""
        save_config(self.config)
        self.settingsPanel.set_config(self.config, fol_analysis_of(layer))

    def _dem_chosen(self, layer):
        """A DEM was chosen in the Terrain list. Nothing starts until the
        button at its right is pressed; the DEM processed last is ready at
        once."""
        self._remember_dem(layer)
        self._stop_worker()
        self._clear_model()
        self._rain_of(layer)
        if self._prepared is not None:
            layer_id = self._prepared[0]
            if QgsProject.instance().mapLayer(layer_id) is None:
                self._prepared = None       # its layer is gone
            elif layer is not None and layer.id() == layer_id:
                (_id, self.model, self.source,
                 self._modelCoefs) = self._prepared
                self._show_rain()
        self._update_process_button()
        self._show_ready()
        self._update_preview()

    # ── the button of the DEM ──

    def _coefs(self):
        """The coefficients in use, which the model is made with."""
        return (self.rain["runoff"], self.rain["velocity_coef"])

    def _process_state(self):
        """The key of PROCESS_STATES."""
        if self._worker is not None:
            return "busy"
        if self.demCombo.currentLayer() is None:
            return "none"
        if self.model is None:
            return "pending"
        return "done" if self._modelCoefs == self._coefs() else "update"

    def _size_process_button(self):
        """As wide as its widest text in either language: the lists beside
        it never move."""
        button = self.prepareButton
        button.ensurePolished()
        metrics = button.fontMetrics()
        button.setFixedWidth(14 + max(
            metrics.horizontalAdvance(text)
            for texts in PROCESS_STATES.values() for text in texts))
        button.setFixedHeight(self.demCombo.sizeHint().height())

    def _update_process_button(self):
        state = self._process_state()
        button = self.prepareButton
        button.setText(tr(*PROCESS_STATES[state]))
        button.setEnabled(state not in ("none", "busy"))
        style = PROCESS_CALL_STYLE if state in ("pending", "update") else ""
        if button.styleSheet() != style:
            button.setStyleSheet(style)
        button.setToolTip(wrapped_tip({
            "none": tr("Choose the DEM first.", "先に DEM を選んでください。"),
            "pending": tr(
                "The DEM is not processed yet: press to process it (weak "
                "smoothing, flow directions, …). Needed before measuring.",
                "DEM はまだ処理していません。押すと処理（弱いならし・流れの"
                "向きなど）を始めます。計測の前に必要です。"),
            "busy": tr("The DEM is being processed.",
                       "DEM を処理しています。"),
            "done": tr(
                "The DEM is processed. Press to process it again (a large "
                "DEM: the part now shown in the main map).",
                "DEM は処理済みです。押すと処理し直します（大きい DEM では、"
                "いまメイン地図に表示している範囲）。"),
            "update": tr(
                "The runoff or velocity coefficient has changed: press to "
                "process the DEM again with it.",
                "流出係数か流速係数が変わりました。押すと、その値で DEM を"
                "処理し直します。"),
        }[state]))

    def _stop_worker(self):
        """Stop the preparation under way; what it still sends is ignored
        (see _prepare_done)."""
        if self._worker is None:
            return
        worker, self._worker = self._worker, None
        worker.stop()
        worker.wait(10000)
        self.progress.hide()
        self.measureButton.setEnabled(True)
        self._update_process_button()

    def _clear_model(self):
        """No DEM ready, and no result of the one before."""
        self.model = None
        self._clear_result()

    def _clear_result(self):
        self.result = None
        self._resultShapes = None
        for overlay in self.overlays:
            overlay.clear()
        for label in self.resultValues.values():
            label.setText("-")
        self.hinderLabel.setText("")
        self.edgeLabel.setText("")
        self.recordButton.setEnabled(False)

    def _prepare(self, *_args):
        self._stop_worker()
        # Free the old model first: the new one may be large.
        self._prepared = None
        self._clear_model()
        config = self.config
        self._update_process_button()
        layer = self.demCombo.currentLayer()
        if layer is None:
            self._status(self._problem_text("not_ready"))
            return
        folder = fol_analysis_of(layer)
        self.rain, self.rainFromFol = effective_rain(config, folder)
        if folder and not sources.has_analysis_dem(folder):
            # An analysis of an older FOL: its own raster is not a DEM, and
            # nothing is computed on it.
            self._status(self._source_error("fol_no_dem"))
            self._warn(tr(*FOL_NO_DEM_ADVICE))
            return
        if folder:
            # A layer of an FOL analysis: the analysis as FOL keeps it (its
            # DEM, its settings and its DSM).
            def load():
                return sources.read_analysis(folder)
        else:
            if not layer.crs().isValid() or layer.crs().isGeographic() or \
                    layer.crs().mapUnits() != Qgis.DistanceUnit.Meters:
                self._status(self._source_error("not_metres"))
                return
            view = QgsCoordinateTransform(
                self.mainCanvas.mapSettings().destinationCrs(), layer.crs(),
                QgsProject.instance()).transformBoundingBox(
                    self.mainCanvas.extent())
            whole = layer.extent()
            path = layer.dataProvider().dataSourceUri().split("|")[0]
            boxes = [(r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum())
                     for r in (whole, view)]
            label = layer.name()

            def load():
                # The whole DEM when it is not too large, else the part
                # shown in the main map.
                try:
                    data = sources.read_dem_extent(path, boxes[0])
                except sources.SourceError as exc:
                    if not exc.args or exc.args[0] != "too_large":
                        raise
                    data = sources.read_dem_extent(path, boxes[1])
                data["label"] = label
                data["dsm_note"] = ""
                return data
        options = {
            "runoff_coef": self.rain["runoff"],
            "velocity_coef": self.rain["velocity_coef"],
        }
        self._show_rain()
        self._preparingId = layer.id()
        self._preparingCoefs = self._coefs()
        self._worker = PrepareWorker(load, options, self)
        self._worker.progressed.connect(self._prepare_progress)
        self._worker.finishedWork.connect(self._prepare_done)
        self.progress.setValue(0)
        self.progress.show()
        self.measureButton.setEnabled(False)
        self._update_process_button()
        self._status(self._problem_text("busy"))
        self._worker.start()

    def _prepare_progress(self, fraction, stage):
        if self._worker is None or self.sender() is not self._worker:
            return      # of a stopped preparation
        self.progress.setValue(int(fraction * 1000))
        stages = {
            "read": tr("Reading the DEM…", "DEM を読んでいます…"),
            "smooth": tr("Smoothing the DEM weakly…",
                         "DEM を弱くならしています…"),
            "directions": tr("Finding the flow directions…",
                             "流れる向きを求めています…"),
            "routing": tr("Following the flow…", "流れをたどっています…"),
            "fill": tr("Letting the water pass the hollows and fine "
                       "unevenness in the data…",
                       "データ上の窪地や微細な凹凸を水が通過するようにして"
                       "います…"),
            "shares": tr("Sharing the flow among the slopes…",
                         "流れを斜面に分けています…"),
        }
        if stage in stages:
            self._status(stages[stage])

    def _source_error(self, kind):
        return {
            "unreadable": tr("The DEM could not be read.",
                             "DEM を読めませんでした。"),
            "not_projected": tr("The DEM must be in a projected CRS.",
                                "DEM は投影座標系である必要があります。"),
            "not_metres": tr("The DEM must be in a projected CRS in metres.",
                             "DEM はメートル単位の投影座標系である必要が"
                             "あります。"),
            "rotated": tr("Rotated DEM grids are not supported.",
                          "回転した DEM のグリッドには対応していません。"),
            "outside": tr("The main map shows no part of the DEM.",
                          "メイン地図に DEM が表示されていません。"),
            "too_large": tr("The DEM in the main map is too large: zoom in "
                            "and process it again.",
                            "メイン地図の範囲の DEM が大きすぎます。拡大して"
                            "もう一度処理してください。"),
            "memory": tr("Not enough memory for this DEM: use a smaller "
                         "area.",
                         "この DEM にはメモリが足りません。範囲を小さく"
                         "してください。"),
            "fol_no_dem": tr("This FOL analysis has no DEM "
                             "(elev_relief.tif).",
                             "この FOL の解析には DEM（elev_relief.tif）が"
                             "ありません。"),
        }.get(kind, kind)

    def _prepare_done(self, model, source, error, details):
        worker = self._worker
        if worker is None or self.sender() is not worker:
            return      # of a stopped preparation
        self._worker = None
        worker.wait()
        worker.deleteLater()
        self.progress.hide()
        self.measureButton.setEnabled(True)
        self._update_process_button()
        if self._closing and model is None:
            return
        if error == "cancelled":
            self._status(tr("Processing stopped.", "処理を止めました。"))
            return
        if error == "error":
            self._status(tr("The processing failed.",
                            "処理に失敗しました。"))
            self._warn(details[-3000:])
            return
        if error:
            self._status(self._source_error(error))
            return
        self.model = model
        self.source = source
        self._modelCoefs = self._preparingCoefs
        self._prepared = (self._preparingId, model, source,
                          self._modelCoefs)
        self._update_process_button()
        self._show_rain()
        self._show_ready()
        self._update_preview()

    # ── recording ──

    def _open_gpkg_folder(self):
        folder = os.path.dirname(self.gpkgPath) if self.gpkgPath else ""
        if folder and os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _show_gpkg(self):
        self.openFolderButton.setEnabled(bool(self.gpkgPath) and os.path.isdir(
            os.path.dirname(self.gpkgPath)))
        if self.gpkgPath:
            self.gpkgPathLabel.setText(os.path.basename(self.gpkgPath))
        else:
            self.gpkgPathLabel.setText(tr("No GeoPackage chosen.",
                                          "GeoPackage が未選択です。"))

    def _fill_layers(self, select=""):
        names = recorder.point_layers(self.gpkgPath)
        if select and select not in names:
            names.append(select)
        self.layerCombo.clear()
        self.layerCombo.addItems(names)
        if select:
            self.layerCombo.setCurrentText(select)
        self._show_gpkg()
        self._layer_chosen()

    def _choose_gpkg(self):
        start = self.gpkgPath or QgsProject.instance().homePath()
        path, _filter = QFileDialog.getSaveFileName(
            self, tr("GeoPackage of the project plan",
                     "事業計画の GeoPackage"), start,
            "GeoPackage (*.gpkg)",
            options=QFileDialog.Option.DontConfirmOverwrite)
        if not path:
            return
        if not path.lower().endswith(".gpkg"):
            path += ".gpkg"
        self.gpkgPath = path
        self._fill_layers()
        if not self.layerCombo.count():
            self._new_layer()

    def _new_layer(self):
        if not self.gpkgPath:
            self._choose_gpkg()
            return
        dialog = QInputDialog(self)
        use_plugin_font(dialog)
        dialog.setInputMode(QInputDialog.InputMode.TextInput)
        dialog.setWindowTitle(tr("New layer", "新しいレイヤー"))
        dialog.setLabelText(tr(
            "Layer name (e.g. a road line, culverts, cross drains):",
            "レイヤー名（路線名・暗渠・横断排水など）："))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name = dialog.textValue().strip()
        if not name:
            return
        if self.layerCombo.findText(name) < 0:
            self.layerCombo.addItem(name)
        self.layerCombo.setCurrentText(name)

    def _record(self):
        if self.result is None or self.model is None:
            return
        if not self.gpkgPath or not self.layerCombo.currentText().strip():
            self._status(tr("Choose the GeoPackage and the layer first.",
                            "先に GeoPackage とレイヤーを選んでください。"))
            return
        r = self.result
        rain = self.rain
        degrees = math.degrees(r["angle"])
        azimuth = (90.0 - degrees) % 180.0
        coef = ("DSM" if self.model.coef_mode != "manual"
                else f"{rain['runoff']:.2f}")
        values = {
            "mode": r["mode"],
            "width_m": round(r["width_m"], 2),
            "azimuth": round(azimuth, 1),
            "peak_m3s": r["peak"],
            "mean_m3s": r["mean"],
            "total_m3": round(r["total"], 2),
            "area_ha": r["area_m2"] / 10000.0,
            "a_peak_m3s": r["a_peak"],
            "a_b_ratio": round(r["a_ratio"], 3),
            "tc_min": round(r["tc_h"] * 60.0, 2),
            "breaks": r["breaks"],
            "passed_ha": r["passed_area_m2"] / 10000.0,
            "passed_m3": round(r["passed_total_m3"], 1),
            "dem_edge": 1 if r["reaches_edge"] else 0,
            "rain_mmh": rain["rainfall_mmh"],
            "rain_mm": rain["total_mm"],
            "hours": rain["duration_h"],
            "runoff": coef,
            "source": (self.source or {}).get("label", ""),
            "recorded": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        name = self.layerCombo.currentText().strip()
        area = None
        if self._resultShapes is not None:
            _crs, corners, geom, a_xy = self._resultShapes
            area = {"catchment": geom, "band": corners, "a": a_xy}
        try:
            number = recorder.record(self.gpkgPath, name, self.model.crs_wkt,
                                     r["x"], r["y"], values, area=area)
        except Exception as exc:  # noqa: BLE001  shown to the user
            self._status(tr(f"The point could not be recorded: {exc}",
                            f"記録できませんでした：{exc}"))
            return
        self._fill_layers(name)
        self.recordButton.setEnabled(False)
        self._status(tr(f"Recorded as No. {number} in {name}.",
                        f"{name} に No.{number} として記録しました。"))

    # ── the Records tab ──

    def _tab_changed(self, index):
        self._show_glass_if_wanted()
        if index == 1:
            self._previewTimer.stop()
            for overlay in self.overlays:
                overlay.clear_preview()
            self._load_records()
            return
        self._clear_marker()
        # Back to the Measure tab: its own result again, or nothing.
        for overlay in self.overlays:
            if self.result is not None and self._resultShapes is not None:
                overlay.show_result(*self._resultShapes)
            else:
                overlay.clear()
        self._follow()

    def _layer_chosen(self, *_args):
        """The layer of the Measure tab is also the Records tab's."""
        combo = self.recordsLayerCombo
        combo.blockSignals(True)
        combo.clear()
        combo.addItems([self.layerCombo.itemText(i)
                        for i in range(self.layerCombo.count())])
        combo.setCurrentText(self.layerCombo.currentText())
        combo.blockSignals(False)
        self.recordsFileLabel.setText(os.path.basename(self.gpkgPath))
        if self.tabs.currentIndex() == 1:
            self._load_records()

    def _records_layer_chosen(self, text):
        if text != self.layerCombo.currentText():
            self.layerCombo.setCurrentText(text)

    def _load_records(self):
        """Read the layer's points again, staying on the same number."""
        current = None
        if 0 <= self.recordIndex < len(self.records):
            current = self.records[self.recordIndex][1].get("no")
        name = self.layerCombo.currentText().strip()
        self.records, self.recordsCrs, self.recordAreas = [], None, {}
        if self.gpkgPath and name in recorder.point_layers(self.gpkgPath):
            self.recordsCrs, self.records = recorder.read_points(
                self.gpkgPath, name)
            self.recordAreas = recorder.read_areas(self.gpkgPath, name)
        numbers = [values.get("no") for _point, values in self.records]
        if current is not None and current in numbers:
            self.recordIndex = numbers.index(current)
        else:
            self.recordIndex = max(0, len(self.records) - 1)
        self._show_record(focus=True)

    def _step_record(self, step):
        # Round the points: after the last comes the first again.
        count = len(self.records)
        if count > 1:
            self.recordIndex = (self.recordIndex + step) % count
            self._show_record(focus=True)

    def _show_record(self, focus=False):
        count = len(self.records)
        self.prevButton.setEnabled(count > 1)
        self.nextButton.setEnabled(count > 1)
        self.exportButton.setEnabled(count > 0)
        if not count:
            if not self.gpkgPath or not self.layerCombo.currentText():
                text = tr("Choose the GeoPackage and the layer on the "
                          "Measure tab.",
                          "計測タブで GeoPackage とレイヤーを選んでください。")
            else:
                text = tr("No points recorded in this layer yet.",
                          "このレイヤーには、まだ記録がありません。")
            self.recordTitle.setText(text)
            for label in self.recordValues.values():
                label.setText("-")
                label.setStyleSheet("")
            self.recordSource.setText("")
            self.recordTime.setText("")
            self._clear_marker()
            self._show_record_area(None)
            return
        point, values = self.records[self.recordIndex]
        self.recordTitle.setText(
            f"No. {values.get('no', '-')}    "
            f"({self.recordIndex + 1} / {count})")
        texts, edge = _record_texts(values)
        for key, label in self.recordValues.items():
            label.setText(texts.get(key, "-"))
        self.recordValues["edge"].setStyleSheet(
            "color: #b00000;" if edge else "")
        self.recordSource.setText(texts["source"])
        self.recordTime.setText(texts["recorded"])
        self._show_record_area(values.get("no"))
        if focus:
            self._focus_record(point)

    def _show_record_area(self, number):
        """The catchment, band and A kept with record number, drawn as the
        Measure tab draws them (nothing when none was kept)."""
        area = self.recordAreas.get(number) if number is not None else None
        for overlay in self.overlays:
            if area is None:
                overlay.clear()
            else:
                crs_wkt, catchment, band, a_xy = area
                overlay.show_result(crs_wkt, band or [], catchment, a_xy)

    def _export(self):
        """The cards of all the points of the layer as a PDF (three points a
        sheet), then a print layout with a map of all the points and their
        catchments (the layers are added to the project when they are not
        there)."""
        name = self.layerCombo.currentText().strip()
        if not self.records or not self.gpkgPath or not name:
            self._status(tr("No points to export.", "書き出す点がありません。"))
            return
        default = os.path.join(os.path.dirname(self.gpkgPath),
                               f"{name}_cards.pdf")
        path, _filter = QFileDialog.getSaveFileName(
            self, tr("Export the cards", "カードを書き出す"), default,
            "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        family = self.font().family()
        heading = [TITLE, tr(f"Layer: {name}", f"レイヤー：{name}")
                   + "  ·  " + os.path.basename(self.gpkgPath)]
        count = len(self.records)
        pages = []
        for i, (_point, values) in enumerate(self.records):
            texts, edge = _record_texts(values)
            cards = []
            for head, keys, _row, _col in CARD_GROUPS:
                rows = [(tr(*CARD_NAMES[key]), texts.get(key, "-"),
                         key == "edge" and edge) for key in keys]
                cards.append([tr(*CARD_HEADS[head]), rows])
            pages.append({
                "title": f"No. {values.get('no', '-')}    "
                         f"({i + 1} / {count})",
                "cards": cards,
                "footer": (texts["source"], texts["recorded"]),
            })
        try:
            exporter.write_cards_pdf(path, family, heading, pages)
        except (OSError, RuntimeError) as exc:
            self._warn(tr(f"The PDF could not be written: {exc}",
                          f"PDF を書き出せませんでした：{exc}"))
            return
        try:
            # The layer of the project (added when missing), its points
            # labelled with their numbers, as the pages of the PDF.
            layer = recorder.project_layer(self.gpkgPath, name)
            exporter.label_numbers(layer, family)
            layout = exporter.map_layout(
                layer, exporter.unique_layout_name(f"{TITLE} - {name}"),
                f"{TITLE}  ·  {name}", family,
                recorder.project_areas_layer(self.gpkgPath, name))
        except RuntimeError as exc:
            self._warn(tr(f"The print layout could not be made: {exc}",
                          f"印刷レイアウトを作れませんでした：{exc}"))
            return
        self.iface.openLayoutDesigner(layout)
        self._status(tr(
            f"Exported {count} points to {os.path.basename(path)}; the map "
            "opens in a print layout.",
            f"{count} 点を {os.path.basename(path)} に書き出し、地図の印刷"
            "レイアウトを開きました。"))

    def _focus_record(self, point):
        """Bring the point onto the main map if it is off it, and mark it."""
        canvas = self.mainCanvas
        dest = canvas.mapSettings().destinationCrs()
        p = QgsPointXY(point)
        crs = self.recordsCrs
        if crs is not None and crs.isValid() and crs != dest:
            try:
                p = QgsCoordinateTransform(
                    crs, dest, QgsProject.instance()).transform(p)
            except QgsCsException:
                return
        pixel = canvas.getCoordinateTransform().transform(p)
        inner = QRectF(canvas.rect()).adjusted(30, 30, -30, -30)
        if not inner.contains(QPointF(pixel.x(), pixel.y())):
            canvas.setCenter(p)
            canvas.refresh()
        self._clear_marker()
        marker = QgsRubberBand(canvas, Qgis.GeometryType.Point)
        marker.setIcon(QgsRubberBand.IconType.ICON_CIRCLE)
        marker.setIconSize(22)
        marker.setWidth(3)
        marker.setStrokeColor(RECORD_COLOR)
        marker.setColor(RECORD_COLOR)
        marker.setToGeometry(QgsGeometry.fromPointXY(p), None)
        self.recordMarker = marker
        canvas.flashGeometries([QgsGeometry.fromPointXY(p)], dest)

    def _clear_marker(self):
        if self.recordMarker is None:
            return
        try:
            self.mainCanvas.scene().removeItem(self.recordMarker)
        except RuntimeError:
            pass
        self.recordMarker = None

    # ── manual ──

    def _open_manual(self, _link=None):
        path = os.path.join(os.path.dirname(__file__), MANUAL_FILE)
        if not os.path.exists(path):
            self._warn(tr("The manual could not be found.",
                          "マニュアルが見つかりませんでした。"))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
