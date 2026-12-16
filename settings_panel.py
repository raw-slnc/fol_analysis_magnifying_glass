# -*- coding: utf-8 -*-
"""The Settings tab: rain and coefficients, points that hinder the flow.

The data itself is chosen on the Measure tab (the Terrain list). When the
chosen layer comes from an FOL analysis, the analysis's settings
(params.json) give the rain; the values they give are shown here in grey.
"""

import os

from qgis.core import Qgis
from qgis.PyQt.QtCore import QSettings, Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from .core import sources
from .i18n import set_text, tr

PREFIX = "fol_analysis_magnifying_glass/"
RAIN_KEYS = ("rainfall_mmh", "total_mm", "duration_h", "runoff",
             "velocity_coef")
# Hollows that hinder the flow are counted from this much area [m2].
BREAK_MIN_DEFAULT = 50.0
# How many folders up from a layer's file an FOL analysis is looked for.
FOL_SEARCH_LEVELS = 2


def _float(key, default):
    try:
        return float(QSettings().value(PREFIX + key, default))
    except (TypeError, ValueError):
        return float(default)


def load_config():
    s = QSettings()
    return {
        "dem_layer_id": s.value(PREFIX + "dem_layer_id", "") or "",
        "manual": {k: _float("manual_" + k, sources.DEFAULTS[k])
                   for k in RAIN_KEYS},
        "break_min_m2": _float("break_min_m2", BREAK_MIN_DEFAULT),
    }


def save_config(config):
    s = QSettings()
    s.setValue(PREFIX + "dem_layer_id", config["dem_layer_id"])
    for key, value in config["manual"].items():
        s.setValue(PREFIX + "manual_" + key, value)
    s.setValue(PREFIX + "break_min_m2", config["break_min_m2"])


def fol_analysis_of(layer):
    """The FOL analysis folder a layer's file belongs to, or "".

    FOL keeps what an analysis is (its settings, params.json, beside its
    DEM, elev_relief.tif) in the analysis's folder: a layer from that folder
    (or below it) comes from that analysis.
    """
    if layer is None or layer.type() != Qgis.LayerType.Raster:
        return ""
    path = layer.source().split("|")[0]
    if not os.path.isfile(path):
        return ""
    folder = os.path.dirname(os.path.abspath(path))
    for _level in range(FOL_SEARCH_LEVELS + 1):
        if sources.is_analysis_folder(folder):
            return os.path.normpath(folder)
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return ""


def effective_rain(config, fol_folder=""):
    """The rain and coefficients in use, and the keys taken from FOL."""
    rain = dict(config["manual"])
    from_fol = set()
    if fol_folder:
        found = sources.rain_from_params(sources.read_params(fol_folder))
        rain.update(found)
        from_fol = set(found)
    return rain, from_fol


# (key, English, Japanese, low, high, decimals, suffix)
RAIN_SPECS = (
    ("rainfall_mmh", "Peak rainfall", "最大の降雨強度", 1, 500, 1, " mm/h"),
    ("total_mm", "Total rainfall", "総雨量", 1, 2000, 0, " mm"),
    ("duration_h", "Duration", "降雨の時間", 0.5, 72, 1, " h"),
    ("runoff", "Runoff coefficient", "流出係数", 0.1, 1.0, 2, ""),
    ("velocity_coef", "Velocity coefficient", "流速係数", 0.01, 5.0, 2, ""),
)


class SettingsPanel(QWidget):
    """The settings, as a tab of the status window. Nothing changes until
    Save is pressed (prepareRequested: saved and taken into use); until
    then "not saved" shows."""

    prepareRequested = pyqtSignal()

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self._config = _copy(config)
        self._folFolder = ""
        self._ready = False
        layout = QGridLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(8)

        # ── rain and coefficients ──
        self.rainBox = QGroupBox()
        form = QFormLayout(self.rainBox)
        self.spins = {}
        self.spinLabels = {}
        for key, _en, _ja, lo, hi, decimals, suffix in RAIN_SPECS:
            spin = QDoubleSpinBox()
            spin.setRange(lo, hi)
            spin.setDecimals(decimals)
            spin.setSuffix(suffix)
            spin.setSingleStep(0.05 if decimals == 2 else 1.0)
            self.spins[key] = spin
            self.spinLabels[key] = QLabel()
            form.addRow(self.spinLabels[key], spin)
        # Empty, or "Using FOL settings": its line is always kept, so the
        # box does not change its height.
        self.rainNote = QLabel()
        self.rainNote.setStyleSheet("color: #666;")
        self.rainNote.setMinimumHeight(self.rainNote.fontMetrics().height())
        self.rainDefaultButton = QPushButton()
        self.rainDefaultButton.clicked.connect(self._rain_defaults)
        rain_reset = QHBoxLayout()
        rain_reset.addWidget(self.rainNote, 1)
        rain_reset.addWidget(self.rainDefaultButton)
        form.addRow(rain_reset)
        layout.addWidget(self.rainBox, 0, 0)

        # ── points that hinder the flow ──
        self.breakBox = QGroupBox()
        form2 = QFormLayout(self.breakBox)
        self.breakSpin = QDoubleSpinBox()
        self.breakSpin.setRange(1, 100000)
        self.breakSpin.setDecimals(0)
        self.breakSpin.setSuffix(" m²")
        self.breakLabel = QLabel()
        form2.addRow(self.breakLabel, self.breakSpin)
        self.breakDefaultButton = QPushButton()
        self.breakDefaultButton.clicked.connect(
            lambda: self.breakSpin.setValue(BREAK_MIN_DEFAULT))
        reset = QHBoxLayout()
        reset.addStretch(1)
        reset.addWidget(self.breakDefaultButton)
        form2.addRow(reset)
        self.breakNote = QLabel()
        self.breakNote.setWordWrap(True)
        self.breakNote.setStyleSheet("color: #666;")
        form2.addRow(self.breakNote)
        layout.addWidget(self.breakBox, 0, 1, Qt.AlignmentFlag.AlignTop)

        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

        buttons = QHBoxLayout()
        self.pendingLabel = QLabel()
        self.pendingLabel.setStyleSheet("color: #b00000;")
        self.pendingLabel.hide()
        self.prepareButton = QPushButton()
        self.prepareButton.setMinimumWidth(110)
        self.prepareButton.clicked.connect(self.prepareRequested)
        buttons.addStretch(1)
        buttons.addWidget(self.pendingLabel)
        buttons.addWidget(self.prepareButton)
        layout.addLayout(buttons, 1, 0, 1, 2)
        layout.setRowStretch(2, 1)

        self.retranslate()
        self._fill(config)
        self._ready = True
        for spin in list(self.spins.values()) + [self.breakSpin]:
            spin.valueChanged.connect(self._changed)

    def retranslate(self):
        self.rainBox.setTitle(tr("Rain and coefficients", "降雨と係数"))
        for key, en, ja, *_rest in RAIN_SPECS:
            set_text(self.spinLabels[key], en, ja)
        self.breakBox.setTitle(tr("Points that hinder the flow",
                                  "流量を妨げるポイント"))
        set_text(self.breakLabel, "Count from", "数える大きさ")
        self.breakSpin.setToolTip(tr(
            "A hollow where the D8 flow ends is counted when at least this "
            "much area drains through it to the band.",
            "D8 の流れが行き止まる窪地を、そこを通って水量計測帯へ流れる"
            "面積がこの値以上のときに数えます。"))
        set_text(self.rainDefaultButton, "Default", "既定に戻す")
        defaults = sources.DEFAULTS
        self.rainDefaultButton.setToolTip(tr(
            "Back to {:g} mm/h, {:g} mm, {:g} h, runoff {:g}, velocity {:g} "
            "(fields taken from FOL stay).",
            "{:g} mm/h・{:g} mm・{:g} h・流出係数 {:g}・流速係数 {:g} に"
            "戻します（FOL から読んだ欄はそのまま）。").format(
                defaults["rainfall_mmh"], defaults["total_mm"],
                defaults["duration_h"], defaults["runoff"],
                defaults["velocity_coef"]))
        set_text(self.breakDefaultButton, "Default", "既定に戻す")
        self.breakDefaultButton.setToolTip(tr(
            f"Back to {BREAK_MIN_DEFAULT:g} m².",
            f"{BREAK_MIN_DEFAULT:g} m² に戻します。"))
        self.breakNote.setText(tr(
            "The water passes every hollow and is always in the values; "
            "this only sets which hollows are told, with the water passing "
            "them.",
            "水はどの窪地も通過し、値には必ず含めています。この値は、"
            "どの窪地を件数と通過量として知らせるかだけを決めます。"))
        set_text(self.pendingLabel, "(not saved)", "（未保存）")
        set_text(self.prepareButton, "Save", "保存")
        self.prepareButton.setToolTip(tr(
            "Save these settings. The rain counts from the next measuring; "
            "after a change of the coefficients, press Update at the right "
            "of the DEM.",
            "この設定を保存します。降雨は次の計測から使います。係数を変えた"
            "ときは、DEM の右の「更新」を押してください。"))
        self._show_rain_note()

    # ── values ──

    def set_config(self, config, fol_folder=""):
        """Show config (the settings in use) as applied; fol_folder is the
        FOL analysis of the chosen layer ("" if none)."""
        self._config = _copy(config)
        self._folFolder = fol_folder
        self._ready = False
        self._fill(config)
        self._ready = True
        self.pendingLabel.hide()

    def _fill(self, config):
        widgets = list(self.spins.values()) + [self.breakSpin]
        for widget in widgets:
            widget.blockSignals(True)
        self.breakSpin.setValue(config["break_min_m2"])
        rain, from_fol = effective_rain(config, self._folFolder)
        for key, spin in self.spins.items():
            spin.setValue(rain[key])
            spin.setEnabled(key not in from_fol)
        for widget in widgets:
            widget.blockSignals(False)
        self._fromFol = from_fol
        self._show_rain_note()

    def _show_rain_note(self):
        # Shown only while the values come from an FOL analysis (grey).
        from_fol = getattr(self, "_fromFol", set())
        self.rainNote.setText(tr("Using FOL settings", "FOL設定を使用中")
                              if self._folFolder and from_fol else "")

    def _rain_defaults(self):
        """The rain and coefficients back to their defaults (not saved
        until Save; the grey fields, taken from FOL, stay)."""
        for key, spin in self.spins.items():
            if spin.isEnabled():
                spin.setValue(sources.DEFAULTS[key])

    def _changed(self, *_args):
        if self._ready:
            self.pendingLabel.show()

    def accepted_config(self):
        """The settings as chosen, with the manual values taken from the
        enabled fields (the grey ones show FOL's values and are not kept)."""
        config = _copy(self._config)
        for key, spin in self.spins.items():
            if spin.isEnabled():
                config["manual"][key] = spin.value()
        config["break_min_m2"] = self.breakSpin.value()
        return config


def _copy(config):
    return {k: (dict(v) if isinstance(v, dict) else
                list(v) if isinstance(v, list) else v)
            for k, v in config.items()}
