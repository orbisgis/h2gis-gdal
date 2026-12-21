"""
The H2GIS entry of the QGIS Browser. It proposes the features : the saved
databases (connections), their tables, a context menu (new database, new
table, delete a table, connection settings) and the import of the layers
dropped on a database.

This code is part of the H2GIS project, LGPL 3.0.
"""

import os

from osgeo import ogr
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsProject,
    QgsProviderRegistry,
    QgsDataCollectionItem,
    QgsDataItem,
    QgsDataItemProvider,
    QgsDataProvider,
    QgsErrorItem,
    QgsLayerItem,
    QgsMapLayerType,
    QgsMimeDataUtils,
    QgsTask,
    QgsVectorLayer,
)
from qgis.gui import QgsBrowserTreeView, QgsDataItemGuiContext, QgsDataItemGuiProvider, QgsPasswordLineEdit
from qgis.PyQt import sip
import sys

from qgis.PyQt.QtCore import QEvent, QObject, QProcess, QUrl
from qgis.PyQt.QtGui import QDesktopServices, QIcon
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QAction,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
)

from . import core
from .i18n import N_, tr
from .sql_dialog import SqlDock

ICON = os.path.join(os.path.dirname(__file__), "icon.png")
ROOT_PATH = "h2gis:"
PROVIDER_KEY = "h2gis"


def _fast():
    if hasattr(Qgis, "BrowserItemCapability"):
        return Qgis.BrowserItemCapability.Fast
    return QgsDataItem.Fast


def _fertile():
    if hasattr(Qgis, "BrowserItemCapability"):
        return Qgis.BrowserItemCapability.Fertile
    return QgsDataItem.Fertile


def _layer_type(geometry_type):
    flat = ogr.GT_Flatten(geometry_type)
    names = {ogr.wkbPoint: "Point", ogr.wkbMultiPoint: "Point",
             ogr.wkbLineString: "Line", ogr.wkbMultiLineString: "Line",
             ogr.wkbPolygon: "Polygon", ogr.wkbMultiPolygon: "Polygon",
             ogr.wkbNone: "TableLayer"}
    name = names.get(flat, "Vector")
    if hasattr(Qgis, "BrowserLayerType"):
        return getattr(Qgis.BrowserLayerType, name)
    return getattr(QgsLayerItem, name)


# Browser paths: h2gis:/<connection>[/<table>[/<kind>:<column>]], kind is
# fid, geometry or field

def _parts(path):
    if not path.startswith(ROOT_PATH + "/"):
        return []
    return path[len(ROOT_PATH) + 1:].split("/", 2)


def connection_name(path):
    parts = _parts(path)
    return parts[0] if parts else None


def table_name(path):
    parts = _parts(path)
    return parts[1] if len(parts) >= 2 else None


def column_of(path):
    """(kind, column) of a column path, else None."""
    parts = _parts(path)
    if len(parts) == 3 and ":" in parts[2]:
        kind, column = parts[2].split(":", 1)
        return kind, column
    return None


def _not_populated():
    if hasattr(Qgis, "BrowserItemState"):
        return Qgis.BrowserItemState.NotPopulated
    return QgsDataItem.NotPopulated


def _populated():
    if hasattr(Qgis, "BrowserItemState"):
        return Qgis.BrowserItemState.Populated
    return QgsDataItem.Populated


def _custom_type():
    if hasattr(Qgis, "BrowserItemType"):
        return Qgis.BrowserItemType.Custom
    return QgsDataItem.Custom


SHORT_TYPES = {
    "Text (string)": (N_("text"), "/mIconFieldText.svg"),
    "Whole number (integer)": (N_("integer"), "/mIconFieldInteger.svg"),
    "Whole number (integer 64 bit)": (N_("integer 64"), "/mIconFieldInteger.svg"),
    "Decimal number (real)": (N_("real"), "/mIconFieldFloat.svg"),
    "Date": (N_("date"), "/mIconFieldDate.svg"),
    "Date and time": (N_("date and time"), "/mIconFieldDateTime.svg"),
    "Boolean": (N_("boolean"), "/mIconFieldBool.svg"),
}


class RootItem(QgsDataCollectionItem):
    def __init__(self):
        super().__init__(None, "H2GIS", ROOT_PATH, PROVIDER_KEY)
        self.setIcon(QIcon(ICON))
        # Children made in the main thread: the passwords come from the
        # authentication database of QGIS, which may ask its master password
        self.setCapabilitiesV2(self.capabilities2() | _fast())

    def createChildren(self):
        return [ConnectionItem(self, c.name, c.path) for c in core.connections()]


# The items keep no Python data: QGIS may delete and make them again, so the
# connection and the table are read again from their path when needed.

class ConnectionItem(QgsDataCollectionItem):
    def __init__(self, parent, name, path):
        super().__init__(parent, name, f"{ROOT_PATH}/{name}", PROVIDER_KEY)
        self.setIcon(QgsApplication.getThemeIcon("/mIconDbSchema.svg"))
        self.setToolTip(path)
        # Tables listed in the main thread too: GDAL opens the database
        self.setCapabilitiesV2(self.capabilities2() | _fast())

    def createChildren(self):
        connection = core.connection(connection_name(self.path()))
        if connection is None:
            return []
        path = connection.path
        if not core.driver_available():
            return [QgsErrorItem(self, tr("The H2GIS driver is not loaded"), self.path() + "/error")]
        if not os.path.exists(path):
            return [QgsErrorItem(self, tr("File not found: {path}").format(path=path), self.path() + "/error")]
        try:
            tables = core.list_tables(path, **connection.account())
        except core.H2GISError as error:
            return [QgsErrorItem(self, str(error), self.path() + "/error")]
        return [TableItem(self, connection.uri(table), table, geometry_type)
                         for table, geometry_type in tables]


def _theme_icon(name):
    """An icon of the QGIS theme (the field icons: mIconFieldInteger.svg...)."""
    icon = QgsApplication.getThemeIcon(name)
    return icon if not icon.isNull() else QgsApplication.getThemeIcon("/mIconFieldText.svg")


def _geometry_icon(geometry_type):
    flat = ogr.GT_Flatten(geometry_type)
    if flat in (ogr.wkbPoint, ogr.wkbMultiPoint):
        name = "/mIconPointLayer.svg"
    elif flat in (ogr.wkbLineString, ogr.wkbMultiLineString):
        name = "/mIconLineLayer.svg"
    elif flat in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
        name = "/mIconPolygonLayer.svg"
    else:
        name = "/mIconGeometryCollectionLayer.svg"
    return QgsApplication.getThemeIcon(name)


class ColumnItem(QgsDataItem):
    """A column of a table (no children)."""

    def __init__(self, label, path):
        # No parent: QGIS sets it when it adds the children of createChildren()
        super().__init__(_custom_type(), None, label, path, PROVIDER_KEY)
        self.setState(_populated())

    # Dragged to the SQL panel, it gives the name of the column

    def hasDragEnabled(self):
        return True

    def mimeUri(self):
        uri = QgsMimeDataUtils.Uri()
        uri.layerType = "custom"
        uri.providerKey = PROVIDER_KEY
        uri.name = self.path().rsplit("/", 1)[-1].split(":", 1)[-1]
        uri.uri = self.path()
        return uri

    def mimeUris(self):
        return [self.mimeUri()]


class TableItem(QgsLayerItem):
    """A table: a layer of the project when dropped, and its columns when expanded."""

    def __init__(self, parent, uri, table, geometry_type):
        super().__init__(parent, table, f"{parent.path()}/{table}", uri,
                         _layer_type(geometry_type), "ogr")
        self.setToolTip(table)
        self.setState(_not_populated())
        # Fertile: the table makes its columns itself. Without it, a refresh of
        # the database gives the columns of the new table item (none) to the
        # table shown, whose columns are deleted while the Browser shows them
        # (crash of QGIS)
        self.setCapabilitiesV2(self.capabilities2() | _fast() | _fertile())

    def createChildren(self):
        connection = core.connection(connection_name(self.path()))
        if connection is None:
            return []
        try:
            columns = core.table_columns(connection.path, table_name(self.path()),
                                         **connection.account())
        except core.H2GISError as error:
            return [QgsErrorItem(self, str(error), self.path() + "/error")]
        children = []

        def column(kind, name, label, icon, tooltip):
            item = ColumnItem(label, f"{self.path()}/{kind}:{name}")
            item.setIcon(icon)
            item.setToolTip(tooltip)
            if hasattr(item, "setSortKey"):  # the order of the table, not the alphabetical one
                item.setSortKey(f"{len(children):05d}")
            children.append(item)

        if columns["fid"]:
            column("fid", columns["fid"], f"{columns['fid']}  [{tr('key')}]",
                   _theme_icon("/mIconFieldInteger.svg"), tr("Key of the table (FID)"))
        for name, geometry_type, crs in columns["geometries"]:
            type_name = ogr.GeometryTypeToName(geometry_type)
            column("geometry", name, f"{name}  [{type_name}{', ' + crs if crs else ''}]",
                   _geometry_icon(geometry_type),
                   tr("Geometry: {type} {crs}").format(type=type_name, crs=crs))
        for name, label, _ in columns["fields"]:
            short, icon = SHORT_TYPES.get(label, (label, "/mIconFieldText.svg"))
            column("field", name, f"{name}  [{tr(short)}]", _theme_icon(icon), tr(label))
        return children


class ItemProvider(QgsDataItemProvider):
    def name(self):
        return "H2GIS"

    def dataProviderKey(self):
        return PROVIDER_KEY

    def capabilities(self):
        if hasattr(Qgis, "DataItemProviderCapability"):
            return Qgis.DataItemProviderCapability.Databases
        return QgsDataProvider.Database

    def createDataItem(self, path, parent):
        if path:
            return None
        return RootItem()


def refresh_browser(iface, connection=None):
    """
    Refresh the H2GIS entry of the Browser (all of it, or one connection), by
    its path: the items belong to QGIS, no reference to them is kept.
    """
    # connection: "<connection>" or "<connection>/<table>"
    path = ROOT_PATH if connection is None else f"{ROOT_PATH}/{connection}"
    model = iface.browserModel()
    if model is not None:
        model.refresh(path)


class AccountDialog(QDialog):
    """User, password and open options of a database, checked before closing."""

    def __init__(self, parent, path, user=core.DEFAULT_USER, password="", options=None, message=""):
        super().__init__(parent)
        self.path = path
        options = dict(core.DEFAULT_OPTIONS, **(options or {}))
        self.setWindowTitle(tr("H2GIS Database Account"))
        self.setWindowIcon(QIcon(ICON))
        form = QFormLayout(self)
        label = QLabel(message or tr("Account and options of {database}").format(database=os.path.basename(path)))
        label.setWordWrap(True)
        form.addRow(label)
        self.user = QLineEdit(user)
        self.password = QgsPasswordLineEdit()
        self.password.setText(password)
        form.addRow(tr("User"), self.user)
        form.addRow(tr("Password"), self.password)

        self.auto_server = QCheckBox(tr("Share the database with other programs (AUTO_SERVER)"))
        self.auto_server.setChecked(options["auto_server"])
        self.auto_server.setToolTip(tr(
            "The first program that opens the database serves it to the others (DBeaver, a Java "
            "application with ;AUTO_SERVER=TRUE, another QGIS...), which must use AUTO_SERVER too. "
            "Without it, two programs must never open the database at the same time."))
        form.addRow(self.auto_server)
        self.list_all_tables = QCheckBox(tr("List the tables without geometry"))
        self.list_all_tables.setChecked(options["list_all_tables"])
        form.addRow(self.list_all_tables)
        self.schema = QLineEdit(options["schema"])
        self.schema.setPlaceholderText(tr("all"))
        self.schema.setToolTip(tr("Schemas to list, as a SQL LIKE pattern (case sensitive): PUBLIC, GEO%..."))
        form.addRow(tr("Schemas"), self.schema)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.setMinimumWidth(460)

    def credentials(self):
        return self.user.text().strip() or core.DEFAULT_USER, self.password.text()

    def options(self):
        return {"auto_server": self.auto_server.isChecked(), "schema": self.schema.text().strip(),
                "list_all_tables": self.list_all_tables.isChecked()}

    def accept(self):
        extra = core.Connection("", self.path, options=self.options()).extra()
        error = core.check_connection(self.path, *self.credentials(), extra=extra)
        if error:
            QMessageBox.critical(self, self.windowTitle(), tr("Cannot open the database:\n{error}").format(error=error))
            return
        super().accept()


def show_in_files(path):
    """Open the file manager on a file, selected when the system allows it."""
    path = os.path.abspath(path)
    if sys.platform == "win32":
        QProcess.startDetached("explorer", ["/select,", os.path.normpath(path)])
        return
    if sys.platform == "darwin":
        QProcess.startDetached("open", ["-R", path])
        return
    try:  # freedesktop file managers (Nautilus, Dolphin, Nemo, Caja...)
        try:
            from PyQt5.QtDBus import QDBusConnection, QDBusInterface
        except ImportError:
            from PyQt6.QtDBus import QDBusConnection, QDBusInterface

        manager = QDBusInterface("org.freedesktop.FileManager1", "/org/freedesktop/FileManager1",
                                 "org.freedesktop.FileManager1", QDBusConnection.sessionBus())
        if manager.isValid():
            reply = manager.call("ShowItems", [QUrl.fromLocalFile(path).toString()], "")
            if not reply.errorName():
                return
    except ImportError:
        pass
    QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))


class PropertiesDialog(QDialog):
    def __init__(self, parent, name, info):
        super().__init__(parent)
        self.setWindowTitle(tr("File Properties — {name}").format(name=name))
        self.setWindowIcon(QIcon(ICON))
        form = QFormLayout(self)
        for label, value in info:
            text = QLabel(str(value))
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            text.setWordWrap(True)
            form.addRow(f"<b>{tr(label)}</b>", text)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.setMinimumWidth(480)


class ColumnDialog(QDialog):
    """Name and type of a new column."""

    def __init__(self, parent, table):
        super().__init__(parent)
        self.setWindowTitle(tr("Add a Column to {table}").format(table=table))
        self.setWindowIcon(QIcon(ICON))
        form = QFormLayout(self)
        self.name = QLineEdit()
        self.type = QComboBox()
        for label, *_ in core.FIELD_TYPES:
            self.type.addItem(tr(label))
        form.addRow(tr("Name"), self.name)
        form.addRow(tr("Type"), self.type)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.setMinimumWidth(360)

    def column(self):
        return self.name.text().strip(), self.type.currentIndex()

    def accept(self):
        if not self.name.text().strip():
            QMessageBox.warning(self, self.windowTitle(), tr("Give a name to the column."))
            return
        super().accept()


class GuiProvider(QgsDataItemGuiProvider):
    def __init__(self, plugin):
        super().__init__()
        self.plugin = plugin
        self.tasks = []
        self.dock = None  # the SQL panel

    def refresh(self, connection=None):
        refresh_browser(self.plugin.iface, connection)
        if self.dock is not None and not sip.isdeleted(self.dock):
            if connection is None:
                self.dock.panel.reload_connections()  # a connection added, removed or renamed
            else:
                self.dock.panel.database_changed(connection)  # tables or columns of a database

    def name(self):
        return "H2GIS"

    def _parent(self, context=None):
        return self.plugin.iface.mainWindow()

    def _action(self, menu, text, callback, icon=None):
        action = QAction(QIcon(icon) if icon else QIcon(), text, menu)
        action.triggered.connect(callback)
        menu.addAction(action)
        return action

    def populateContextMenu(self, item, menu, selected_items, context):
        path = item.path()
        if path == ROOT_PATH:
            self._action(menu, tr("New H2GIS Layer…"), lambda: self.plugin.new_layer(), ICON)
            self._action(menu, tr("New Database…"), self.new_database, ICON)
            self._action(menu, tr("Add an Existing Database…"), self.add_database)
        elif item.providerKey() == PROVIDER_KEY and connection_name(path) and not table_name(path):
            name = connection_name(path)
            self._action(menu, tr("New Table…"), lambda: self.new_table(name), ICON)
            self._action(menu, tr("Execute SQL…"), lambda: self.execute_sql(name),
                         QgsApplication.iconPath("mActionRunSql.svg"))
            self._action(menu, tr("Refresh"), lambda: self.refresh(name))
            menu.addSeparator()
            self._action(menu, tr("Show in Files"), lambda: self.show_in_files(name))
            self._action(menu, tr("File Properties…"), lambda: self.file_properties(name))
            menu.addSeparator()
            self._action(menu, tr("Database Account…"), lambda: self.edit_connection(name))
            self._action(menu, tr("Remove Connection"), lambda: self.remove_connection(name))
        elif column_of(path):
            name, table = connection_name(path), table_name(path)
            kind, column = column_of(path)
            if kind == "field":
                self._action(menu, tr("Delete Column {column}…").format(column=column),
                             lambda: self.delete_column(name, table, column))
            self._action(menu, tr("Add Column…"), lambda: self.add_column(name, table))
        elif connection_name(path) and table_name(path):
            name, table = connection_name(path), table_name(path)
            self._action(menu, tr("Execute SQL…"), lambda: self.execute_sql(
                name, f'SELECT * FROM "{table}" LIMIT 100'), QgsApplication.iconPath("mActionRunSql.svg"))
            self._action(menu, tr("Add Column…"), lambda: self.add_column(name, table))
            menu.addSeparator()
            tables = self.selected_tables(selected_items)
            if len(tables) > 1 and (name, table) in tables:
                self._action(menu, tr("Delete {count} Tables…").format(count=len(tables)),
                             lambda: self.delete_tables(tables))
            else:
                self._action(menu, tr("Delete Table {table}…").format(table=table),
                             lambda: self.delete_tables([(name, table)]))

    # Actions

    def add_database(self):
        path, _ = QFileDialog.getOpenFileName(self._parent(), tr("Add an H2GIS Database"), "",
                                              tr("H2GIS database (*.mv.db)"))
        if not path:
            return
        path = core.database_path(path)
        known = core.connection_for_path(path)
        if known:
            QMessageBox.information(self._parent(), "H2GIS", tr("{path} is already the connection {name}.").format(
                path=path, name=known.name))
            return
        user, password, options = core.DEFAULT_USER, "", dict(core.DEFAULT_OPTIONS)
        extra = core.Connection("", path, options=options).extra()
        if core.check_connection(path, user, password, extra=extra):
            dialog = AccountDialog(self._parent(), path, options=options, message=tr(
                "{database} does not open with the default account "
                "(sa, empty password): give its user and password.").format(database=os.path.basename(path)))
            if not dialog.exec_():
                return
            user, password = dialog.credentials()
            options = dialog.options()
        try:
            core.save_connection(core.unique_connection_name(path), path, user, password, options)
        except core.H2GISError as error:
            QMessageBox.critical(self._parent(), "H2GIS", str(error))
        self.refresh()

    def new_table(self, name):
        connection = core.connection(name)
        if connection:
            self.plugin.new_layer(connection.path)

    def edit_connection(self, name):
        connection = core.connection(name)
        if not connection:
            return
        dialog = AccountDialog(self._parent(), connection.path, *connection.credentials(),
                               options=connection.options)
        if dialog.exec_():
            try:
                core.save_connection(name, connection.path, *dialog.credentials(), dialog.options())
            except core.H2GISError as error:
                QMessageBox.critical(self._parent(), "H2GIS", str(error))
            self.refresh()

    def remove_connection(self, name):
        answer = QMessageBox.question(
            self._parent(), "H2GIS", tr("Remove the connection {name}?\nThe database file is not deleted.").format(
                name=name))
        if answer == QMessageBox.Yes:
            core.remove_connection(name)
            self.refresh()

    @staticmethod
    def selected_tables(items):
        """(connection, table) of the H2GIS tables among the selected items."""
        tables = []
        for item in items or []:
            path = item.path()
            # the tables are layer items of the provider ogr: known by their path
            if path.startswith(ROOT_PATH + "/") and connection_name(path) and table_name(path) and not column_of(path):
                tables.append((connection_name(path), table_name(path)))
        return tables

    def delete_tables(self, tables):
        """Delete tables, of one or several databases, after one confirmation."""
        tables = [(name, table) for name, table in tables if core.connection(name)]
        if not tables:
            return
        if len(tables) == 1:
            question = tr("Delete the table {table} of {name}?\nIts data will be lost.").format(
                table=tables[0][1], name=tables[0][0])
        else:
            listed = [f"{table} ({name})" for name, table in tables[:20]]
            if len(tables) > 20:
                listed.append("…")
            question = tr("Delete these {count} tables?\n{tables}\nTheir data will be lost.").format(
                count=len(tables), tables="\n".join(listed))
        answer = QMessageBox.question(self._parent(), "H2GIS", question,
                                      QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes:
            return
        errors, changed = [], []
        for name, table in tables:
            connection = core.connection(name)
            if not self._check_not_edited(connection.path, table):
                continue
            try:
                core.delete_table(connection.path, table, **connection.account())
            except core.H2GISError as error:
                errors.append(tr("Cannot delete the table {table}:\n{error}").format(table=table, error=error))
            if name not in changed:
                changed.append(name)
        for name in changed:
            self.refresh(name)
        if errors:
            QMessageBox.critical(self._parent(), "H2GIS", "\n\n".join(errors))

    def new_database(self):
        """Create an empty database, and its connection."""
        path, _ = QFileDialog.getSaveFileName(self._parent(), tr("New H2GIS Database"), "",
                                              tr("H2GIS database (*.mv.db)"))
        if not path:
            return
        path = core.database_path(path)
        if os.path.exists(path):
            QMessageBox.warning(self._parent(), "H2GIS", tr(
                "{path} exists: add it with Add an Existing Database.").format(path=path))
            return
        try:
            # Created with the default account (user sa, empty password), its administrator
            core.open_database(path, create=True)
            core.save_connection(core.unique_connection_name(path), path)
        except core.H2GISError as error:
            QMessageBox.critical(self._parent(), "H2GIS", tr("Cannot create the database {path}:\n{error}").format(
                path=path, error=error))
            return
        self.refresh()

    def execute_sql(self, name, sql=""):
        """The SQL panel (made, or shown again) on a database, with a query added."""
        if self.dock is None or sip.isdeleted(self.dock):
            self.dock = SqlDock(name, sql, on_changed=self.refresh, parent=self.plugin.iface.mainWindow())
            self.dock.destroyed.connect(self._dock_destroyed)
            self.plugin.iface.addDockWidget(Qt.BottomDockWidgetArea, self.dock)
        else:
            self.dock.panel.select_connection(name)
            if sql:
                self.dock.panel.add_sql(sql)
        self.dock.show()
        self.dock.raise_()

    def _dock_destroyed(self, *args):
        self.dock = None

    def close_docks(self):
        if self.dock is not None and not sip.isdeleted(self.dock):
            self.dock.panel.stop()  # a running script
            self.dock.panel.task = None
            self.plugin.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
        self.dock = None

    def show_in_files(self, name):
        connection = core.connection(name)
        if connection is not None:
            show_in_files(connection.path)

    def file_properties(self, name):
        connection = core.connection(name)
        if connection is None:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            info = core.database_info(connection.path, **connection.account())
        finally:
            QApplication.restoreOverrideCursor()
        PropertiesDialog(self._parent(), name, info).exec_()

    def _table_layers(self, path, table):
        """The vector layers of the project that show a table of a database."""
        layers = []
        target = os.path.normcase(os.path.abspath(path))
        for layer in QgsProject.instance().mapLayers().values():
            if layer.type() != layer.VectorLayer or layer.providerType() != "ogr":
                continue
            parts = QgsProviderRegistry.instance().decodeUri("ogr", layer.source())
            source = parts.get("path") or ""
            if (source and os.path.normcase(os.path.abspath(source)) == target
                    and (parts.get("layerName") or "").upper() == table.upper()):
                layers.append(layer)
        return layers

    def _check_not_edited(self, path, table):
        edited = [l.name() for l in self._table_layers(path, table) if l.isEditable()]
        if edited:
            QMessageBox.warning(self._parent(), "H2GIS",
                                tr("Stop the editing of {layers} first: it shows the table {table}.").format(
                                    layers=", ".join(edited), table=table))
            return False
        return True

    def _reload_layers(self, path, table):
        """The layers of the table get its new columns."""
        for layer in self._table_layers(path, table):
            layer.dataProvider().reloadData()
            layer.updateFields()
            layer.triggerRepaint()

    def add_column(self, name, table):
        connection = core.connection(name)
        if not connection or not self._check_not_edited(connection.path, table):
            return
        dialog = ColumnDialog(self._parent(), table)
        if not dialog.exec_():
            return
        column, type_index = dialog.column()
        try:
            created = core.add_column(connection.path, table, column, type_index, 0,
                                      **connection.account())
        except core.H2GISError as error:
            QMessageBox.critical(self._parent(), "H2GIS", tr("Cannot add the column {column}:\n{error}").format(
                column=column, error=error))
            return
        self._reload_layers(connection.path, table)
        self.plugin.iface.messageBar().pushSuccess("H2GIS", tr("Column {column} added to {table}").format(
            column=created, table=table))
        refresh_browser(self.plugin.iface, f"{name}/{table}")

    def delete_column(self, name, table, column):
        connection = core.connection(name)
        if not connection or not self._check_not_edited(connection.path, table):
            return
        answer = QMessageBox.question(
            self._parent(), "H2GIS", tr("Delete the column {column} of {table}?\nIts values will be lost.").format(
                column=column, table=table),
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes:
            return
        try:
            core.delete_column(connection.path, table, column, **connection.account())
        except core.H2GISError as error:
            QMessageBox.critical(self._parent(), "H2GIS", tr("Cannot delete the column {column}:\n{error}").format(
                column=column, error=error))
            return
        self._reload_layers(connection.path, table)
        refresh_browser(self.plugin.iface, f"{name}/{table}")

    # Drag and drop of layers on a database: copied into it

    def acceptDrop(self, item, context):
        return (item.providerKey() == PROVIDER_KEY and bool(connection_name(item.path()))
                and not table_name(item.path()))  # a connection, not a table or a column

    def handleDrop(self, item, context, data, action):
        if not self.acceptDrop(item, context):
            return False
        name = connection_name(item.path())
        connection = core.connection(name)
        uris = [u for u in QgsMimeDataUtils.decodeUriList(data) if u.layerType == "vector"]
        if not connection or not uris:
            return False
        account = connection.account()
        path = connection.path
        sources = [(u.uri, u.name, u.providerKey) for u in uris]
        existing = {t.upper() for t, _ in core.list_tables(path, **account)}
        replaced = [n for _, n, _ in sources if core.table_name(n).upper() in existing]
        if replaced:
            answer = QMessageBox.question(
                self._parent(), "H2GIS", tr("These tables exist and will be replaced:\n{tables}").format(
                    tables=", ".join(replaced)),
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if answer != QMessageBox.Yes:
                return True

        def run(task):
            copied = []
            for i, (uri, layer_name, provider) in enumerate(sources):
                if task.isCanceled():
                    break
                layer = QgsVectorLayer(uri, layer_name, provider)
                if not layer.isValid():
                    raise core.H2GISError(tr("Cannot open the layer {layer}").format(layer=layer_name))
                copied.append(core.export_layer(layer, path, core.table_name(layer_name), **account))
                task.setProgress(100 * (i + 1) / len(sources))
            return copied

        def finished(exception, copied=None):
            bar = self.plugin.iface.messageBar()
            if exception is not None:
                bar.pushCritical("H2GIS", tr("Import into {name} failed: {error}").format(name=name, error=exception))
            elif copied:
                bar.pushSuccess("H2GIS", tr("{count} layer(s) imported into {name}: {tables}").format(
                    count=len(copied), name=name, tables=", ".join(copied)))
            self.refresh(name)
            self.tasks = [t for t in self.tasks if not sip.isdeleted(t)]

        task = QgsTask.fromFunction(tr("Importing {count} layer(s) into {name}").format(count=len(sources), name=name),
                                    run, on_finished=finished)
        self.tasks.append(task)
        QgsApplication.taskManager().addTask(task)
        return True


def data_item(view, index):
    """The data item of an index of a view of the Browser. The model of the view
    is a proxy model of the browser model, without its QGIS type in Python."""
    browser_model = view.browserModel()
    if browser_model is None or not index.isValid():
        return None
    model = view.model()
    while hasattr(model, "mapToSource"):
        index, model = model.mapToSource(index), model.sourceModel()
    return browser_model.dataItem(index)


class BrowserViewFilter(QObject):
    """
    On the views of the Browser panels:
    - files dragged from the file manager of the system (Shapefile,
      GeoPackage...) onto a database. The Browser of QGIS takes QGIS layers
      only and refuses them: they are taken here, and imported as the layers
      dropped on a database (GuiProvider.handleDrop);
    - the Delete key on selected H2GIS tables deletes them (after a confirmation).
    """

    _EVENTS = (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop)

    def __init__(self, provider, iface):
        super().__init__()
        self.provider = provider
        self.views = iface.mainWindow().findChildren(QgsBrowserTreeView)
        for view in self.views:
            view.installEventFilter(self)  # keys
            view.viewport().installEventFilter(self)  # drag and drop

    def remove(self):
        for view in self.views:
            if not sip.isdeleted(view):
                view.removeEventFilter(self)
                view.viewport().removeEventFilter(self)
        self.views = []

    def _view(self, widget):
        """The view of the Browser of a widget (the view or its viewport): the
        objects given to eventFilter do not have their QGIS type in Python."""
        for view in self.views:
            if not sip.isdeleted(view) and (widget is view or widget is view.viewport()
                                            or sip.unwrapinstance(widget) in (sip.unwrapinstance(view),
                                                                               sip.unwrapinstance(view.viewport()))):
                return view
        return None

    def _delete_key(self, view, event):
        """Delete key on a selection of H2GIS tables only: True if they are deleted."""
        if event.key() != Qt.Key_Delete or event.modifiers() not in (Qt.NoModifier, Qt.KeypadModifier):
            return False
        items = [data_item(view, index) for index in view.selectionModel().selectedRows()]
        tables = self.provider.selected_tables([i for i in items if i is not None])
        if not tables or len(tables) != len(items):
            return False  # other items selected: QGIS handles the key
        self.provider.delete_tables(tables)
        return True

    @staticmethod
    def _files(mime):
        """The local files of a drag that has no QGIS layer, else []."""
        if mime is None or not mime.hasUrls() or mime.hasFormat("application/x-vnd.qgis.qgis.uri"):
            return []
        return [url.toLocalFile() for url in mime.urls()
                if url.isLocalFile() and os.path.isfile(url.toLocalFile())]

    def _database(self, view, event):
        """The item of the database under the cursor, or None."""
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        item = data_item(view, view.indexAt(pos))
        return item if item is not None and self.provider.acceptDrop(item, QgsDataItemGuiContext()) else None

    @staticmethod
    def _layers(files):
        """The vector layers of the files, as the URIs of a drag of QGIS layers."""
        uris = []
        for path in files:
            sublayers = [s for s in QgsProviderRegistry.instance().querySublayers(path)
                         if s.type() == QgsMapLayerType.VectorLayer]
            for sublayer in sublayers:
                uri = QgsMimeDataUtils.Uri()
                uri.layerType, uri.providerKey, uri.uri = "vector", sublayer.providerKey(), sublayer.uri()
                # The name of the file, or of the layer in a file of several layers
                uri.name = sublayer.name() if len(sublayers) > 1 else os.path.splitext(os.path.basename(path))[0]
                uris.append(uri)
        return uris

    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress:
            view = self._view(watched)
            # the keys go to the view itself, not to its viewport
            return (view is not None and sip.unwrapinstance(watched) == sip.unwrapinstance(view)
                    and self._delete_key(view, event))
        if event.type() not in self._EVENTS:
            return False
        files = self._files(event.mimeData())
        if not files:
            return False  # QGIS layers, other data: the Browser handles them
        if event.type() == QEvent.DragEnter:
            event.acceptProposedAction()  # the moves then say where it can be dropped
            return True
        view = self._view(watched)
        item = self._database(view, event) if view is not None else None
        if item is None:
            event.ignore()
            return True
        if event.type() == QEvent.Drop:
            uris = self._layers(files)
            if not uris:
                self.provider.plugin.iface.messageBar().pushWarning(
                    "H2GIS", tr("No vector layer in {files}").format(
                        files=", ".join(os.path.basename(f) for f in files)))
            else:
                self.provider.handleDrop(item, QgsDataItemGuiContext(), QgsMimeDataUtils.encodeUriList(uris),
                                         event.dropAction())
        event.acceptProposedAction()
        return True
