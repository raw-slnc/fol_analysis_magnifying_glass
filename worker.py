# -*- coding: utf-8 -*-
"""Preparation of the flow model in the background (the map stays usable)."""

import traceback

from qgis.PyQt.QtCore import QThread, pyqtSignal

from .core.flow_model import Cancelled, FlowModel
from .core.sources import SourceError


class PrepareWorker(QThread):
    """Reads the DEM (load()) and builds the FlowModel.

    load: callable returning a dict with dem, gt, wkt and optionally dsm.
    options: runoff_coef, velocity_coef.
    """

    progressed = pyqtSignal(float, str)
    # model (or None), the loaded source dict (or None), error kind, details
    finishedWork = pyqtSignal(object, object, str, str)

    def __init__(self, load, options, parent=None):
        super().__init__(parent)
        self._load = load
        self._options = options
        self._stop = False

    def stop(self):
        self._stop = True

    def _check(self):
        if self._stop:
            raise Cancelled()

    def run(self):
        source = None
        try:
            self.progressed.emit(0.0, "read")
            source = self._load()
            self._check()
            model = FlowModel(
                source["dem"], source["gt"], source["wkt"],
                runoff_coef=self._options["runoff_coef"],
                velocity_coef=self._options["velocity_coef"],
                dsm=source.get("dsm"),
                progress=lambda frac, stage: self.progressed.emit(
                    0.05 + 0.95 * frac, stage),
                check=self._check)
            source = {k: v for k, v in source.items()
                      if k not in ("dem", "dsm")}
            self.finishedWork.emit(model, source, "", "")
        except Cancelled:
            self.finishedWork.emit(None, None, "cancelled", "")
        except SourceError as exc:
            self.finishedWork.emit(None, None, str(exc), "")
        except MemoryError:
            self.finishedWork.emit(None, None, "memory", "")
        except Exception:  # noqa: BLE001  reported to the user
            self.finishedWork.emit(None, None, "error",
                                   traceback.format_exc())
