# -*- coding: utf-8 -*-
def classFactory(iface):
    from .plugin import MagnifyingGlassPlugin
    return MagnifyingGlassPlugin(iface)
