"""
The H2GIS plugin: installs and loads the H2GIS driver for GDAL, and adds
- Layer > Create Layer > New H2GIS Layer...;
- an H2GIS entry in the Browser (databases, tables, drag and drop);
- Export to H2GIS... in the context menu of the vector layers;
- the H2GIS algorithms of Processing;
- Database > H2GIS (the same actions, and the installation of the driver).

This code is part of the H2GIS project, LGPL 3.0.
"""

import os

from qgis.core import Qgis, QgsApplication, QgsMapLayer, QgsSettings
from qgis.gui import QgsGui
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox

from . import core, i18n
from .i18n import tr
from .browser import BrowserViewFilter, GuiProvider, ItemProvider, refresh_browser
from .driver import DriverManager
from .new_layer_dialog import NewLayerDialog
from .processing_provider import H2GISProvider

HERE = os.path.dirname(__file__)
ICON = os.path.join(HERE, "icon.png")
MENU = "H2GIS"


def plugin_release():
    """Release of h2gis-gdal the plugin belongs to (written when it is built)."""
    try:
        with open(os.path.join(HERE, "RELEASE")) as f:
            return f.read().strip() or "latest"
    except OSError:
        return "latest"


def _vector_layer_type():
    if hasattr(Qgis, "LayerType"):
        return Qgis.LayerType.Vector
    from qgis.core import QgsMapLayerType

    return QgsMapLayerType.VectorLayer


class H2GISPlugin:
    def __init__(self, iface):
        self.iface = iface
        i18n.install()  # before the texts of the actions
        self.actions = []
        self.driver = DriverManager(iface, plugin_release())
        self.item_provider = None
        self.gui_provider = None
        self.file_drop = None
        self.processing_provider = None
        self.dialog = None

    def initGui(self):
        main = self.iface.mainWindow()
        self.new_action = QAction(QIcon(ICON), tr("New H2GIS Layer…"), main)
        self.new_action.setToolTip(tr("Create a table in a new or existing H2GIS database"))
        self.new_action.triggered.connect(lambda: self.new_layer())
        self.iface.newLayerMenu().addAction(self.new_action)  # Layer > Create Layer

        self.export_action = QAction(QIcon(ICON), tr("Export to H2GIS…"), main)
        self.export_action.triggered.connect(self.export_layers)
        self.iface.addCustomActionForLayerType(self.export_action, "", _vector_layer_type(), True)

        self.install_action = QAction(tr("Install or Update the H2GIS Driver"), main)
        self.install_action.triggered.connect(self.install_driver)

        for action in (self.new_action, self.export_action, self.install_action):
            self.iface.addPluginToDatabaseMenu(MENU, action)
            self.actions.append(action)

        self.processing_provider = H2GISProvider()
        QgsApplication.processingRegistry().addProvider(self.processing_provider)

        self.item_provider = ItemProvider()
        QgsApplication.dataItemProviderRegistry().addProvider(self.item_provider)
        self.gui_provider = GuiProvider(self)
        QgsGui.dataItemGuiProviderRegistry().addProvider(self.gui_provider)
        # Files of the file manager dropped on a database of the Browser, Delete key on tables
        self.file_drop = BrowserViewFilter(self.gui_provider, self.iface)

        self.driver.on_loaded.append(lambda: refresh_browser(self.iface))
        # After the start of QGIS: the message bar shows the offers
        QTimer.singleShot(0, self.driver.check)

    def unload(self):
        self.iface.newLayerMenu().removeAction(self.new_action)
        self.iface.removeCustomActionForLayerType(self.export_action)
        for action in self.actions:
            self.iface.removePluginDatabaseMenu(MENU, action)
        self.actions = []
        if self.processing_provider is not None:
            QgsApplication.processingRegistry().removeProvider(self.processing_provider)
        if self.file_drop is not None:
            self.file_drop.remove()
            self.file_drop = None
        if self.gui_provider is not None:
            self.gui_provider.close_docks()
            QgsGui.dataItemGuiProviderRegistry().removeProvider(self.gui_provider)
        if self.item_provider is not None:
            QgsApplication.dataItemProviderRegistry().removeProvider(self.item_provider)
        self.processing_provider = self.gui_provider = self.item_provider = None
        i18n.uninstall()

    # Actions

    def _driver_ready(self):
        if core.driver_available():
            return True
        answer = QMessageBox.question(
            self.iface.mainWindow(), "H2GIS",
            tr("The H2GIS driver for GDAL {version} is not installed.\n"
               "Download and install it now?").format(version=self.driver.gdal_version()))
        if answer == QMessageBox.Yes:
            self.driver.install()
        return False

    def new_layer(self, path=None):
        if not self._driver_ready():
            return
        self.dialog = NewLayerDialog(self.iface.mainWindow(), path,
                                     on_created=lambda _: self.gui_provider.refresh())
        self.dialog.show()

    def export_layers(self):
        if not self._driver_ready():
            return
        layers = [l for l in self.iface.layerTreeView().selectedLayers()
                  if l.type() == QgsMapLayer.VectorLayer]
        if not layers and self.iface.activeLayer() is not None:
            layers = [self.iface.activeLayer()]
        import processing

        parameters = {"LAYERS": [l.id() for l in layers]}
        # The last database used, or the first one of the Browser: never a
        # temporary file
        database = QgsSettings().value(core.LAST_DATABASE, "")
        if not database:
            connections = core.connections()
            database = connections[0].path if connections else ""
        if database:
            parameters["OUTPUT"] = database
        processing.execAlgorithmDialog("h2gis:exportlayers", parameters)
        refresh_browser(self.iface)

    def install_driver(self):
        self.driver.install()
