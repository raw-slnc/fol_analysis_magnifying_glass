# -*- coding: utf-8 -*-
"""GDAL exceptions only inside this plugin's own calls.

GDAL's exception setting is shared by everything in QGIS's Python. The
plugin turns exceptions on for its own block and puts the previous setting
back afterwards (as Quick Landscape Analysis Explorer's local conversion
does), so other plugins keep the behaviour they expect.
"""

import contextlib

from osgeo import gdal, ogr, osr

_MODULES = (gdal, ogr, osr)


@contextlib.contextmanager
def exceptions():
    previous = [module.GetUseExceptions() for module in _MODULES]
    for module in _MODULES:
        module.UseExceptions()
    try:
        yield
    finally:
        for module, was_on in zip(_MODULES, previous):
            if not was_on:
                module.DontUseExceptions()


def memory_vector_driver():
    """The in-memory vector driver ("MEM" from GDAL 3.11, "Memory" before)."""
    if int(gdal.VersionInfo()) >= 3110000:
        return ogr.GetDriverByName("MEM")
    return ogr.GetDriverByName("Memory")
