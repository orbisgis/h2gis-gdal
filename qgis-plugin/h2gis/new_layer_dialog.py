"""
"New H2GIS Layer" dialog, like the "New GeoPackage Layer" dialog of QGIS: it
creates a table, and the database when it does not exist, then adds the
layer to the project.

This code is part of the H2GIS project, LGPL 3.0.
"""

import os

from osgeo import ogr
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProject,
    QgsSettings,
    QgsVectorLayer,
)
from qgis.gui import QgsFileWidget, QgsPasswordLineEdit, QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from . import core
from .i18n import N_, tr

ICON = os.path.join(os.path.dirname(__file__), "icon.png")
LAST_DIRECTORY = "h2gis/lastDirectory"

GEOMETRY_TYPES = [
    (N_("No geometry"), ogr.wkbNone),
    (N_("Point"), ogr.wkbPoint),
    (N_("Line"), ogr.wkbLineString),
    (N_("Polygon"), ogr.wkbPolygon),
    (N_("MultiPoint"), ogr.wkbMultiPoint),
    (N_("MultiLine"), ogr.wkbMultiLineString),
    (N_("MultiPolygon"), ogr.wkbMultiPolygon),
    (N_("Geometry (any type)"), ogr.wkbUnknown),
]
RESERVED = {"FID", "THE_GEOM"}


class NewLayerDialog(QDialog):
    def __init__(self, parent=None, path=None, on_created=None):
        super().__init__(parent)
        self.on_created = on_created
        self.created_layer = None
        self.setWindowTitle(tr("New H2GIS Layer"))
        self.setWindowIcon(QIcon(ICON))
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.database = QgsFileWidget()
        self.database.setStorageMode(QgsFileWidget.SaveFile)
        self.database.setFilter(tr("H2GIS database (*.mv.db)"))
        self.database.setConfirmOverwrite(False)  # an existing database gets the new table
        self.database.setDefaultRoot(QgsSettings().value(LAST_DIRECTORY, os.path.expanduser("~")))
        self.database.setToolTip(tr("A new file, or an existing database to add the table to"))
        self.database.fileChanged.connect(self._database_changed)
        form.addRow(tr("Database"), self.database)

        self.table = QLineEdit()
        form.addRow(tr("Table name"), self.table)

        geometry_row = QHBoxLayout()
        self.geometry = QComboBox()
        for label, code in GEOMETRY_TYPES:
            self.geometry.addItem(tr(label), code)
        self.geometry.setCurrentIndex(1)
        self.has_z = QCheckBox(tr("Z dimension"))
        self.has_m = QCheckBox(tr("M values"))
        geometry_row.addWidget(self.geometry, 1)
        geometry_row.addWidget(self.has_z)
        geometry_row.addWidget(self.has_m)
        form.addRow(tr("Geometry type"), geometry_row)

        self.crs = QgsProjectionSelectionWidget()
        project_crs = QgsProject.instance().crs()
        self.crs.setCrs(project_crs if project_crs.isValid() else QgsCoordinateReferenceSystem("EPSG:4326"))
        form.addRow(tr("CRS"), self.crs)
        self.geometry.currentIndexChanged.connect(self._geometry_changed)
        layout.addLayout(form)

        # New field, as in the GeoPackage dialog
        fields_box = QGroupBox(tr("New Field"))
        fields_form = QFormLayout(fields_box)
        self.field_name = QLineEdit()
        self.field_type = QComboBox()
        for label, *_ in core.FIELD_TYPES:
            self.field_type.addItem(tr(label))
        add = QPushButton(tr("Add to Fields List"))
        add.clicked.connect(self._add_field)
        self.field_name.returnPressed.connect(self._add_field)
        fields_form.addRow(tr("Name"), self.field_name)
        fields_form.addRow(tr("Type"), self.field_type)
        fields_form.addRow("", add)
        layout.addWidget(fields_box)

        self.fields = QTreeWidget()
        self.fields.setHeaderLabels([tr("Name"), tr("Type")])
        self.fields.setRootIsDecorated(False)
        self.fields.setSelectionMode(QAbstractItemView.SingleSelection)
        self.fields.setMinimumHeight(110)
        layout.addWidget(QLabel(tr("Fields List (an FID column is added as the key)")))
        layout.addWidget(self.fields)
        remove = QPushButton(tr("Remove Field"))
        remove.clicked.connect(self._remove_field)
        remove_row = QHBoxLayout()
        remove_row.addStretch()
        remove_row.addWidget(remove)
        layout.addLayout(remove_row)

        # Credentials of the database
        account = QGroupBox(tr("Database account"))
        account_form = QFormLayout(account)
        self.user = QLineEdit(core.DEFAULT_USER)
        self.password = QgsPasswordLineEdit()
        self.password.setPlaceholderText(tr("empty"))
        account_form.addRow(tr("User"), self.user)
        account_form.addRow(tr("Password"), self.password)
        self.account_help = QLabel()
        self.account_help.setWordWrap(True)
        account_form.addRow(self.account_help)
        self.add_connection = QCheckBox(tr("Add the database to the H2GIS connections of the Browser"))
        self.add_connection.setChecked(True)
        account_form.addRow(self.add_connection)
        layout.addWidget(account)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.ok_button = buttons.button(QDialogButtonBox.Ok)
        layout.addWidget(buttons)

        self._database_changed("")
        if path:
            self.database.setFilePath(path)

    # Reactions of the widgets

    def _database_changed(self, path):
        self.ok_button.setEnabled(bool(path))
        exists = bool(path) and os.path.exists(core.database_path(path))
        known = core.connection_for_path(core.database_path(path)) if path else None
        if known:
            user, password = known.credentials()
            self.user.setText(user)
            self.password.setText(password)
            self.add_connection.setChecked(False)
            self.add_connection.setEnabled(False)
        else:
            self.add_connection.setEnabled(True)
            self.add_connection.setChecked(True)
        if exists:
            self.account_help.setText(tr("Existing database: its user and password "
                                         "(sa and an empty password by default)."))
        else:
            self.account_help.setText(tr("New database: this user and this password become its "
                                         "administrator. Keep them: they are needed to open it."))
        if path and not self.table.text():
            name = os.path.basename(core.database_path(path))[:-len(core.EXTENSION)]
            self.table.setText(name)

    def _geometry_changed(self):
        has_geometry = self.geometry.currentData() != ogr.wkbNone
        for widget in (self.crs, self.has_z, self.has_m):
            widget.setEnabled(has_geometry)

    def _add_field(self):
        name = self.field_name.text().strip()
        if not name:
            return
        if name.upper() in RESERVED or name.upper() in (n.upper() for n, *_ in self.field_list()):
            QMessageBox.warning(self, tr("New H2GIS Layer"),
                                tr("The field {name} already exists or is reserved.").format(name=name))
            return
        index = self.field_type.currentIndex()
        # No width: the H2GIS driver creates the text columns without a length
        item = QTreeWidgetItem([name, tr(core.FIELD_TYPES[index][0])])
        item.setData(0, Qt.UserRole, (index, 0))
        self.fields.addTopLevelItem(item)
        self.field_name.clear()
        self.field_name.setFocus()

    def _remove_field(self):
        for item in self.fields.selectedItems():
            self.fields.takeTopLevelItem(self.fields.indexOfTopLevelItem(item))

    def field_list(self):
        result = []
        for i in range(self.fields.topLevelItemCount()):
            item = self.fields.topLevelItem(i)
            index, width = item.data(0, Qt.UserRole)
            result.append((item.text(0), index, width))
        return result

    def geometry_type(self):
        code = self.geometry.currentData()
        if code == ogr.wkbNone:
            return code
        if self.has_z.isChecked():
            code = ogr.GT_SetZ(code)
        if self.has_m.isChecked():
            code = ogr.GT_SetM(code)
        return code

    # Creation

    def accept(self):
        title = tr("New H2GIS Layer")
        if not core.driver_available():
            QMessageBox.critical(self, title, tr("The H2GIS driver for GDAL is not loaded "
                                                 "(Database > H2GIS > Install or Update the H2GIS Driver)."))
            return
        if self.field_name.text().strip():
            self._add_field()  # a field typed but not added yet, as in the GeoPackage dialog
        path = core.database_path(self.database.filePath())
        table = self.table.text().strip()
        user = self.user.text().strip() or core.DEFAULT_USER
        password = self.password.text()
        if not table:
            QMessageBox.warning(self, title, tr("Give a name to the table."))
            return
        exists = os.path.exists(path)
        overwrite = False
        # The options of the connection of this database, or of a new one
        known = core.connection_for_path(path)
        extra = (known or core.Connection("", path)).extra()
        try:
            if exists:
                error = core.check_connection(path, user, password, extra=extra)
                if error:
                    QMessageBox.critical(self, title, tr("Cannot open {path}:\n{error}").format(path=path, error=error))
                    return
                if core.table_exists(path, table, user, password, extra=extra):
                    answer = QMessageBox.question(
                        self, title, tr("The table {table} already exists in {database}.\n"
                                        "Replace it? Its data will be lost.").format(
                                            table=table, database=os.path.basename(path)),
                        QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
                    if answer != QMessageBox.Yes:
                        return
                    overwrite = True
            crs = self.crs.crs()
            crs_wkt = crs.toWkt(QgsCoordinateReferenceSystem.WKT_PREFERRED_GDAL) if crs.isValid() else ""
            created = core.create_table(path, table, self.geometry_type(), crs_wkt, self.field_list(),
                                        user, password, overwrite, extra=extra)
        except core.H2GISError as error:
            QMessageBox.critical(self, title, tr("Cannot create the table {table}:\n{error}").format(
                table=table, error=error))
            return

        QgsSettings().setValue(LAST_DIRECTORY, os.path.dirname(path))
        QgsSettings().setValue(core.LAST_DATABASE, path)
        if self.add_connection.isEnabled() and self.add_connection.isChecked():
            try:
                core.save_connection(core.unique_connection_name(path), path, user, password)
            except core.H2GISError as error:
                QMessageBox.warning(self, title, str(error))
        layer = QgsVectorLayer(core.layer_uri(path, created, user, password, extra=extra), created, "ogr")
        if layer.isValid():
            QgsProject.instance().addMapLayer(layer)
            self.created_layer = layer
        else:
            QMessageBox.warning(self, title, tr("The table {table} was created but cannot be opened.").format(
                table=created))
        if self.on_created is not None:
            self.on_created(path)
        super().accept()
