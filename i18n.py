# -*- coding: utf-8 -*-
"""Small runtime language switcher (as in Quick Landscape Analysis Explorer).

English is the source UI. Japanese is kept beside each English string.
"""

from qgis.PyQt.QtCore import QSettings

SETTING = "fol_analysis_magnifying_glass/language"
ENGLISH = "en"
JAPANESE = "ja"

_language = None


def language():
    global _language
    if _language is None:
        stored = QSettings().value(SETTING, ENGLISH)
        _language = JAPANESE if stored == JAPANESE else ENGLISH
    return _language


def set_language(value):
    global _language
    _language = JAPANESE if value == JAPANESE else ENGLISH
    QSettings().setValue(SETTING, _language)


def is_japanese():
    return language() == JAPANESE


def tr(english, japanese):
    return japanese if is_japanese() else english


def set_text(widget, english, japanese):
    """Set a label's or button's text in the language in use, with a fixed
    width that fits it in either language: switching the language moves
    nothing on the window."""
    widget.ensurePolished()
    width = widget.minimumWidth()
    for text in (english, japanese):
        widget.setText(text)
        width = max(width, widget.sizeHint().width())
    widget.setFixedWidth(width)
    widget.setText(tr(english, japanese))
