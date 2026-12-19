"""
Translation of the H2GIS plugin: the texts go through tr(), and the
translations are in i18n/h2gis_<language>.qm (made from the .ts files by
qgis-plugin/translations.py).

This code is part of the H2GIS project, LGPL 3.0.
"""

import os

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import QCoreApplication, QTranslator

CONTEXT = "H2GIS"
FOLDER = os.path.join(os.path.dirname(__file__), "i18n")
_translator = None


def N_(text):
    """Mark a text for the translation, translated later with tr() (module constants)."""
    return text


def tr(text):
    """The translation of a text in the language of QGIS."""
    return QCoreApplication.translate(CONTEXT, text)


def install():
    """Load the translation of the language of QGIS, if there is one."""
    global _translator
    if _translator is not None:
        return
    language = (QgsApplication.locale() or "en")[:2]
    path = os.path.join(FOLDER, f"h2gis_{language}.qm")
    if os.path.exists(path):
        translator = QTranslator()
        if translator.load(path):
            QCoreApplication.installTranslator(translator)
            _translator = translator


def uninstall():
    global _translator
    if _translator is not None:
        QCoreApplication.removeTranslator(_translator)
        _translator = None
