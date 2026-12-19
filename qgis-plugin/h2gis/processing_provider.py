"""
Processing algorithms of the H2GIS plugin (Processing Toolbox > H2GIS).

This code is part of the H2GIS project, LGPL 3.0.
"""

import os

from qgis.core import (
    QgsSettings,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterMultipleLayers,
    QgsProcessingParameterString,
    QgsProcessingProvider,
    QgsVectorLayer,
)
from qgis.PyQt.QtGui import QIcon

from . import core
from .i18n import tr

ICON = os.path.join(os.path.dirname(__file__), "icon.png")


class ExportLayers(QgsProcessingAlgorithm):
    """Copy layers into an H2GIS database, created if it does not exist."""

    OUTPUT = "OUTPUT"
    LAYERS = "LAYERS"
    USER = "USER"
    PASSWORD = "PASSWORD"
    OVERWRITE = "OVERWRITE"
    LOAD = "LOAD"

    def name(self):
        return "exportlayers"

    def displayName(self):
        return tr("Export layers to an H2GIS database")

    def shortHelpString(self):
        return tr("Copies layers into an H2GIS database (.mv.db file): one table per layer, "
                  "named after the layer (letters, digits and _ only). The database is created if it does not exist; "
                  "with no layer, an empty database is created.\n\n"
                  "User and password: the administrator of a new database, or those of an "
                  "existing database (sa and an empty password by default). A database of "
                  "the H2GIS connections of the Browser uses the password of its connection "
                  "when none is given.")

    def icon(self):
        return QIcon(ICON)

    def createInstance(self):
        return ExportLayers()

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterMultipleLayers(
            self.LAYERS, tr("Layers to copy (none: an empty database)"),
            QgsProcessing.TypeVector, optional=True))
        self.addParameter(QgsProcessingParameterString(self.USER, tr("User"), core.DEFAULT_USER))
        self.addParameter(QgsProcessingParameterString(self.PASSWORD, tr("Password"), "", optional=True))
        self.addParameter(QgsProcessingParameterBoolean(
            self.OVERWRITE, tr("Replace a table of the same name"), True))
        self.addParameter(QgsProcessingParameterBoolean(
            self.LOAD, tr("Add the tables to the project"), True))
        self.addParameter(QgsProcessingParameterFileDestination(
            self.OUTPUT, tr("H2GIS database"), tr("H2GIS database (*.mv.db)")))

    def processAlgorithm(self, parameters, context, feedback):
        if not core.driver_available():
            raise QgsProcessingException(tr("The H2GIS driver for GDAL is not loaded "
                                            "(Database > H2GIS > Install or Update the H2GIS Driver)."))
        path = core.database_path(self.parameterAsFileOutput(parameters, self.OUTPUT, context))
        layers = self.parameterAsLayerList(parameters, self.LAYERS, context)
        user = self.parameterAsString(parameters, self.USER, context) or core.DEFAULT_USER
        password = self.parameterAsString(parameters, self.PASSWORD, context) or ""
        known = core.connection_for_path(path)
        if known and not password and user == known.user:
            user, password = known.credentials()
        # The options of the connection of this database (AUTO_SERVER...), or of a new one
        extra = (known or core.Connection("", path)).extra()
        overwrite = self.parameterAsBoolean(parameters, self.OVERWRITE, context)
        tables = []
        try:
            if not os.path.exists(path):
                feedback.pushInfo(tr("Creating {path}").format(path=path))
            core.open_database(path, user, password, update=True, create=True, extra=extra)
            for i, layer in enumerate(layers):
                if feedback.isCanceled():
                    break
                feedback.pushInfo(tr("Copying {layer}").format(layer=layer.name()))
                table = core.export_layer(layer, path, core.table_name(layer.name()), user, password, overwrite,
                                          context.transformContext(), feedback, extra=extra)
                feedback.pushInfo(tr("  table {table}").format(table=table))
                tables.append(table)
                feedback.setProgress(100 * (i + 1) / len(layers))
        except core.H2GISError as error:
            raise QgsProcessingException(str(error)) from error

        if self.parameterAsBoolean(parameters, self.LOAD, context):
            for table in tables:
                layer = QgsVectorLayer(core.layer_uri(path, table, user, password, extra=extra), table, "ogr")
                if layer.isValid():
                    context.temporaryLayerStore().addMapLayer(layer)
                    context.addLayerToLoadOnCompletion(
                        layer.id(), context.LayerDetails(table, context.project(), table))
                else:
                    feedback.reportError(tr("Cannot open the table {table} of {path}").format(table=table, path=path))
        if not tables:
            feedback.pushInfo(tr("Empty database: no table yet"))
        QgsSettings().setValue(core.LAST_DATABASE, path)
        return {self.OUTPUT: path}


class H2GISProvider(QgsProcessingProvider):
    def id(self):
        return "h2gis"

    def name(self):
        return "H2GIS"

    def icon(self):
        return QIcon(ICON)

    def loadAlgorithms(self):
        self.addAlgorithm(ExportLayers())
