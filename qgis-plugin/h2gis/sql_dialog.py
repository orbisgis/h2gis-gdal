"""
"H2GIS — SQL" panel: a dock of the QGIS window (bottom by default, it can be
moved or floated), with the database of the queries (the H2GIS connections of
the Browser), an SQL editor and the result as a table. One panel for all the
databases.

Execute Script (Ctrl+Return) runs all the script, or the selected text,
statement by statement, in a task of QGIS: the statement running is marked in
the editor, and Stop (or the task manager of QGIS) cancels it. A script can be
opened from and saved to a .sql file (Ctrl+O, Ctrl+S).

This code is part of the H2GIS project, LGPL 3.0.
"""

import os
import re
import sys
import threading
import time

from qgis.core import Qgis, QgsApplication, QgsMessageLog, QgsMimeDataUtils, QgsSettings, QgsTask
from qgis.gui import QgsCodeEditorSQL, QgsDockWidget
from qgis.PyQt import sip
from qgis.PyQt.Qsci import QsciScintilla
from qgis.PyQt.QtCore import QEvent, QObject, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QIcon, QKeySequence
from qgis.PyQt.QtWidgets import (
    QAction,
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QMessageBox,
    QToolButton,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QShortcut,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import completion, core, layers
from .i18n import tr

ICON = os.path.join(os.path.dirname(__file__), "icon.png")
LIMIT = 1000
LAST_SQL = "h2gis/lastSql"
LAST_SQL_DIRECTORY = "h2gis/lastSqlDirectory"
OUTPUT_VISIBLE = "h2gis/sqlOutputVisible"
MAX_TEXT = 200  # characters of a value shown in a cell (long geometries)


def statements(text):
    """
    [(start, end)] of the SQL statements of a script: the text between two
    semicolons, a semicolon in a string ('...', "...") or a comment (--, /* */)
    being ignored. Spans of blank text are left out.
    """
    spans, start, i, n = [], 0, 0, len(text)
    while i < n:
        c = text[i]
        if c in ("'", '"'):  # a string or a quoted name: '' or "" inside it
            i += 1
            while i < n:
                if text[i] == c:
                    if i + 1 < n and text[i + 1] == c:
                        i += 2
                        continue
                    break
                i += 1
        elif text.startswith("--", i):
            end = text.find("\n", i)
            i = n - 1 if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n - 1 if end < 0 else end + 1
        elif c == ";":
            spans.append((start, i))
            start = i + 1
        i += 1
    spans.append((start, n))
    return [(s, e) for s, e in spans if text[s:e].strip()]


def without_comments(sql):
    """The text of a statement without its comments (-- and /* */)."""
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"--[^\n]*", " ", sql).strip()


# Words of H2 that a name must be quoted to be used as
KEYWORDS = set("""ALL AND ANY ARRAY AS ASYMMETRIC AUTHORIZATION BETWEEN BOTH CASE CAST CHECK
CONSTRAINT CROSS CURRENT_CATALOG CURRENT_DATE CURRENT_PATH CURRENT_ROLE CURRENT_SCHEMA
CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER DAY DEFAULT DISTINCT ELSE END EXCEPT EXISTS FALSE
FETCH FOR FOREIGN FROM FULL GROUP GROUPS HAVING HOUR IF ILIKE IN INNER INTERSECT INTERVAL IS
JOIN KEY LEADING LEFT LIKE LIMIT LOCALTIME LOCALTIMESTAMP MINUS MINUTE MONTH NATURAL NOT NULL
OFFSET ON OR ORDER OVER PARTITION PRIMARY QUALIFY RANGE REGEXP RIGHT ROW ROWNUM ROWS SECOND
SELECT SESSION_USER SET SOME SYMMETRIC SYSTEM_USER TABLE TO TOP TRAILING TRUE UESCAPE UNION
UNIQUE UNKNOWN USER USING VALUE VALUES WHEN WHERE WINDOW WITH YEAR _ROWID_""".split())


def quote_name(name):
    """A name of H2 for SQL: as it is in capitals, else in double quotes."""
    if re.fullmatch(r"[A-Z_][A-Z0-9_]*", name) and name not in KEYWORDS:
        return name
    return '"' + name.replace('"', '""') + '"'


def dropped_names(mime_data):
    """
    The names of the H2GIS tables and columns dragged from the Browser, for
    SQL ("SCHEMA".TABLE for a table of another schema), or [].
    """
    if mime_data is None or not QgsMimeDataUtils.isUriList(mime_data):
        return []
    names = []
    for uri in QgsMimeDataUtils.decodeUriList(mime_data):
        if uri.providerKey == "h2gis" and uri.layerType == "custom":
            names.append(quote_name(uri.name))  # a column (ColumnItem of the Browser)
        elif uri.providerKey == "ogr" and uri.uri.split("|")[0].lower().endswith(".mv.db") and uri.name:
            names.append(".".join(quote_name(part) for part in uri.name.split(".", 1)))  # a table
    return names


class NameDrop(QObject):
    """
    The names of tables and columns dropped from the Browser, in the editor
    where they are dropped. While they are dragged over it, the editor shows a
    steady, wide cursor where they will go.
    """

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.saved = None  # the cursor, the selection, the caret and the focus before the drag
        editor.viewport().installEventFilter(self)

    def _position(self, event):
        point = event.pos()
        position = self.editor.SendScintilla(QsciScintilla.SCI_POSITIONFROMPOINT, point.x(), point.y())
        return self.editor.lineIndexFromPosition(position)

    def _start(self):
        editor = self.editor
        self.saved = (editor.getCursorPosition(), editor.getSelection(), editor.hasSelectedText(),
                      editor.SendScintilla(QsciScintilla.SCI_GETCARETPERIOD),
                      editor.SendScintilla(QsciScintilla.SCI_GETCARETWIDTH),
                      QApplication.focusWidget())
        editor.SendScintilla(QsciScintilla.SCI_SETCARETPERIOD, 0)  # no blink
        editor.SendScintilla(QsciScintilla.SCI_SETCARETWIDTH, 2)
        editor.setFocus(Qt.OtherFocusReason)  # the caret is drawn in the focused editor only
        editor.SendScintilla(QsciScintilla.SCI_SETFOCUS, True)  # even if QGIS is not the active window

    def _end(self, cancel):
        """The caret as before; the cursor and the focus too if nothing was dropped."""
        if self.saved is None:
            return
        editor = self.editor
        (line, index), selection, selected, period, width, focus = self.saved
        self.saved = None
        editor.SendScintilla(QsciScintilla.SCI_SETCARETPERIOD, period)
        editor.SendScintilla(QsciScintilla.SCI_SETCARETWIDTH, width)
        if cancel:
            editor.SendScintilla(QsciScintilla.SCI_SETFOCUS, editor.hasFocus())
            if selected:
                editor.setSelection(*selection)
            else:
                editor.setCursorPosition(line, index)
            if focus is not None and focus is not editor:
                focus.setFocus(Qt.OtherFocusReason)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.DragLeave:
            self._end(cancel=True)
            return False
        if kind not in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop):
            return False
        names = dropped_names(event.mimeData())
        if not names:
            return False  # text dragged: the editor does it
        if self.editor.isReadOnly():  # a script running
            event.ignore()
            return True
        if kind == QEvent.DragEnter:
            self._start()
        line, index = self._position(event)
        if kind == QEvent.Drop:
            self._end(cancel=False)
            text = ", ".join(names)
            self.editor.insertAt(text, line, index)
            self.editor.setCursorPosition(line, index + len(text))
            self.editor.setFocus()
        else:
            self.editor.setCursorPosition(line, index)  # where the names will go
        event.setDropAction(Qt.CopyAction)
        event.accept()
        return True


class Banner(QFrame):
    """A message under the editor (an error, a stop), with a button to close it."""

    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("banner")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 2, 4)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.label, 1)
        self.close_button = QToolButton()
        self.close_button.setText("✕")
        self.close_button.setToolTip(tr("Close the message"))
        self.close_button.setAutoRaise(True)
        self.close_button.clicked.connect(self._close)
        layout.addWidget(self.close_button, 0, Qt.AlignTop)
        self.hide()

    def _close(self):
        self.hide()
        self.closed.emit()

    def text(self):
        return self.label.text()

    def show_message(self, message, warning=False):
        if warning:
            back, color, border = "#fdf0d5", "#7a4a00", "#ecc779"
        else:
            back, color, border = "#fde2e1", "#8a1c1c", "#e8a3a0"
        self.setStyleSheet(f"QFrame#banner {{ background-color: {back}; border: 1px solid {border};"
                           f" border-radius: 3px; }} QLabel, QToolButton {{ color: {color}; }}")
        self.label.setText(message)
        self.show()


def format_sql(sql):
    """
    SQL formatted with sqlparse (the one of QGIS, else the one of the plugin):
    keywords in capitals, a clause by line, indented by 4 spaces, one empty
    line between statements. Names, strings and comments are kept as they are.
    """
    try:
        import sqlparse
    except ImportError:
        sys.path.append(os.path.join(os.path.dirname(__file__), "ext"))
        import sqlparse
    text = sqlparse.format(sql, reindent=True, keyword_case="upper", indent_width=4,
                           use_space_around_operators=True)
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
    return text + "\n" if sql.endswith("\n") else text


class SqlEditor(QgsCodeEditorSQL):
    """The SQL editor, with the actions of the panel in its context menu."""

    def __init__(self):
        super().__init__()
        self.menu_actions = []

    def _action_of(self, event):
        """The action of the panel whose shortcut is the keys of the event, or None."""
        try:
            keys = QKeySequence(event.keyCombination())  # Qt 6
        except AttributeError:
            keys = QKeySequence(int(event.modifiers()) | event.key())
        for action in self.menu_actions:
            if action.isEnabled() and not action.shortcut().isEmpty() and action.shortcut() == keys:
                return action
        return None

    def event(self, event):
        # The editor takes the keys with a letter as text: the shortcuts of the
        # actions are done here
        if event.type() == QEvent.ShortcutOverride and self._action_of(event) is not None:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        completer = getattr(self, "completer", None)
        if event.key() == Qt.Key_Escape and completer is not None and completer.tip_visible():
            completer._cancel_tip()  # the help of a function closed
            event.accept()
            return
        if event.key() == Qt.Key_Space and event.modifiers() & Qt.ControlModifier:
            if getattr(self, "completer", None) is not None:
                self.completer.show(force=True)  # the list of names, at once
            event.accept()
            return
        action = self._action_of(event)
        if action is not None:
            action.trigger()
            event.accept()
            return
        super().keyPressEvent(event)

    def populateContextMenu(self, menu):
        try:
            super().populateContextMenu(menu)
        except AttributeError:
            pass
        menu.addSeparator()
        for action in self.menu_actions:
            menu.addAction(action)


def elapsed_text(seconds):
    """00:12, 01:05:30 for a duration."""
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    return (f"{hours:02d}:" if hours else "") + "{:02d}:{:02d}".format(*divmod(rest, 60))


class ScriptTask(QgsTask):
    """
    The statements of a script, run in their order on one connection, out of
    the main thread. cancel() (the Stop button, or the task manager of QGIS)
    stops the statement running with CANCEL_SESSION, and the next ones.
    CALL QGIS_ADD_LAYER, QGIS_REMOVE_LAYER and QGIS_ZOOM_TO (see layers.py) are checked
    here, then done by QGIS in the main thread, the script waiting for them.
    """

    statement_started = pyqtSignal(int)
    layer_call = pyqtSignal(int)  # a QGIS_..._LAYER to do in the main thread

    def __init__(self, connection, parts, done):
        super().__init__(tr("H2GIS — SQL on {database}").format(database=connection.name), QgsTask.CanCancel)
        self.connection = connection
        self.account = connection.account()
        self.parts = parts  # [(start, end, sql)]
        self.done = done  # called with the task, in the main thread
        self.session_id = None
        self.number = 0  # the statement running, from 1
        self.result = None  # the rows of the last query
        self.changed = False  # a statement other than a query was run
        self.error = None  # (number, H2GISError): 0 for the connection
        self.stopped = False
        self.cancel_error = None  # CANCEL_SESSION failed: the script stops after the statement
        self.call = None  # (function, arguments, table) of the QGIS_..._LAYER waiting
        self.call_error = None  # its error, set in the main thread
        self.call_done = threading.Event()
        self.warnings = []  # (number, text) of the QGIS_... statements, shown at the end

    def run(self):
        try:
            session = core.Session(self.connection.path, **self.account)
        except core.H2GISError as error:
            self.error = (0, error)
            return False
        self.session_id = session.id
        try:
            for number, (start, end, sql) in enumerate(self.parts, 1):
                if self.isCanceled():
                    self.stopped = True
                    return False
                self.number = number
                self.setProgress(100.0 * (number - 1) / len(self.parts))
                self.statement_started.emit(number)
                try:
                    call = layers.parse(sql)
                    if call is not None:
                        self._layer_call(number, session, *call)
                        continue
                    answer = session.execute(sql, limit=LIMIT)
                except layers.LayerCallError as error:
                    self.error = (number, error)
                    return False
                except core.H2GISError as error:
                    if self.isCanceled() or core.is_canceled(error):
                        self.stopped = True
                    else:
                        self.error = (number, error)
                    return False
                if answer is None:
                    self.changed = True
                else:
                    self.result = answer
            self.setProgress(100.0)
            return True
        finally:
            session.close()

    def _layer_call(self, number, session, function, arguments):
        """Check a QGIS_..._LAYER, then wait for the main thread to do it."""
        table = layers.check(session, function, arguments)
        self.call, self.call_error = (function, arguments, table), None
        self.call_done.clear()
        self.layer_call.emit(number)
        while not self.call_done.wait(0.1):
            if self.isCanceled():
                return
        if self.call_error is not None:
            raise layers.LayerCallError(self.call_error)

    def cancel(self):
        if not self.isCanceled() and self.session_id is not None:
            try:
                core.cancel_session(self.connection.path, self.session_id, **self.account)
            except core.H2GISError as error:
                self.cancel_error = str(error)
        super().cancel()

    def finished(self, result):
        self.done(self)


class NamesTask(QgsTask):
    """The names of a database for the completion (core.schema_names), out of the main thread."""

    def __init__(self, connection, done):
        flags = QgsTask.Flags()
        if hasattr(QgsTask, "Hidden"):  # QGIS 3.26: not shown in the task manager
            flags |= QgsTask.Hidden
        super().__init__(tr("H2GIS — names of {database}").format(database=connection.name), flags)
        self.connection = connection
        self.account = connection.account()
        self.done = done
        self.names = None

    def run(self):
        try:
            self.names = core.schema_names(self.connection.path, **self.account)
        except core.H2GISError:
            return False
        return True

    def finished(self, result):
        self.done(self)


class SqlPanel(QWidget):
    def __init__(self, name=None, sql="", on_changed=None, parent=None):
        super().__init__(parent)
        self.on_changed = on_changed  # called with the connection name after a statement
        self.task = None  # the script running
        self.names_task = None  # the names of the database loading, for the completion
        self.names_pending = False
        self.names = None
        self.file_path = None  # the .sql file of the script, once opened or saved
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        database_row = QHBoxLayout()
        database_row.addWidget(QLabel(tr("Database")))
        self.database = QComboBox()
        self.database.setMinimumContentsLength(20)
        self.database.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.database.currentIndexChanged.connect(self._database_changed)
        database_row.addWidget(self.database)
        database_row.addSpacing(12)
        self.file_buttons = []
        for icon, text, slot in (("/mActionFileOpen.svg", tr("Open a Script… (Ctrl+O)"), self.open_script),
                                 ("/mActionFileSave.svg", tr("Save the Script (Ctrl+S)"), self.save_script),
                                 ("/mActionFileSaveAs.svg", tr("Save the Script As…"), self.save_script_as)):
            button = QToolButton()
            button.setIcon(QgsApplication.getThemeIcon(icon))
            button.setToolTip(text)
            button.setAutoRaise(True)
            button.clicked.connect(slot)
            database_row.addWidget(button)
            self.file_buttons.append(button)
        self.file_label = QLabel()
        database_row.addWidget(self.file_label)
        database_row.addStretch(1)
        layout.addLayout(database_row)

        splitter = QSplitter(Qt.Vertical)
        self.splitter = splitter
        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        self.editor = SqlEditor()
        if hasattr(self.editor, "setLineNumbersVisible"):
            self.editor.setLineNumbersVisible(True)
        self.editor.setText(sql or QgsSettings().value(LAST_SQL, ""))
        self.editor.modificationChanged.connect(self._show_file)
        self.editor.selectionChanged.connect(self._selection_changed)
        # The statement running: an arrow on its first line, its lines in color
        self.arrow_marker = self.editor.markerDefine(QsciScintilla.RightArrow)
        self.editor.setMarkerBackgroundColor(QColor("#2f7ed8"), self.arrow_marker)
        self.editor.setMarkerForegroundColor(QColor("#2f7ed8"), self.arrow_marker)
        self.line_marker = self.editor.markerDefine(QsciScintilla.Background)
        self.editor.setMarkerBackgroundColor(QColor("#dcebfa"), self.line_marker)
        self.editor.setMarginMarkerMask(0, self.editor.marginMarkerMask(0) | (1 << self.arrow_marker))
        # The statement of the last error (red) or stop (orange), until the script changes
        self.error_marker = self.editor.markerDefine(QsciScintilla.Background)
        self.editor.setMarkerBackgroundColor(QColor("#fde2e1"), self.error_marker)
        self.stop_marker = self.editor.markerDefine(QsciScintilla.Background)
        self.editor.setMarkerBackgroundColor(QColor("#fdf0d5"), self.stop_marker)
        self.editor.textChanged.connect(self._clear_highlight)
        self.name_drop = NameDrop(self.editor)  # tables and columns dragged from the Browser
        # The names of the database by the context of the word typed
        self.completer = completion.Completer(self.editor, layers.procedures_help(), quote_name)
        self.editor.completer = self.completer
        top_layout.addWidget(self.editor)

        # The error of the last run, or its stop, under the editor (hidden otherwise)
        self.error_banner = Banner()
        self.error_banner.closed.connect(self._message_closed)
        top_layout.addWidget(self.error_banner)

        buttons = QHBoxLayout()
        self.execute_button = QPushButton()
        self.execute_button.setToolTip(tr("Execute all the script, or the selected text (Ctrl+Return)"))
        self.execute_button.clicked.connect(self.execute)
        self.stop_button = QPushButton(tr("Stop"))
        self.stop_button.setIcon(QgsApplication.getThemeIcon("/mTaskCancel.svg"))
        self.stop_button.setToolTip(tr("Stop the script: the statement running is canceled"))
        self.stop_button.setStyleSheet("QPushButton { color: #c00; }")
        self.stop_button.clicked.connect(self.stop)
        self.stop_button.hide()
        self.clear_button = QPushButton(tr("Clear"))
        self.clear_button.setToolTip(tr("Clear the script"))
        self.clear_button.clicked.connect(lambda: self.set_script(""))
        self.format_action = QAction(tr("Format SQL"), self)
        self.format_action.setShortcut(QKeySequence("Ctrl+Shift+F"))
        self.format_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.format_action.setToolTip(tr("Format the selected SQL, or all the script (Ctrl+Shift+F)"))
        self.format_action.triggered.connect(self.format_sql)
        self.addAction(self.format_action)
        self.editor.menu_actions.append(self.format_action)
        self.format_button = QPushButton(tr("Format"))
        self.format_button.setToolTip(self.format_action.toolTip())
        self.format_button.clicked.connect(self.format_action.trigger)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setMaximumWidth(160)
        self.progress.setMaximumHeight(12)
        self.progress.hide()
        self.status = QLabel()
        for widget in (self.execute_button, self.stop_button, self.format_button, self.clear_button, self.progress):
            buttons.addWidget(widget)
        buttons.addWidget(self.status, 1)
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self._show_progress)
        top_layout.addLayout(buttons)
        splitter.addWidget(top)

        # Output: the rows of the last query
        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        output_row = QHBoxLayout()
        # The title of the output, an arrow to hide it (the editor takes its place) or show it
        self.output_button = QToolButton()
        self.output_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.output_button.setAutoRaise(True)
        self.output_button.setStyleSheet("QToolButton { font-weight: bold; }")
        self.output_button.clicked.connect(lambda: self.set_output_visible(not self.output_visible))
        output_row.addWidget(self.output_button)
        output_row.addStretch(1)
        self.clear_output_button = QToolButton()
        icon = QgsApplication.getThemeIcon("/console/iconClearConsole.svg")
        if icon.isNull():
            self.clear_output_button.setText(tr("Clear Output"))
        else:
            self.clear_output_button.setIcon(icon)
        self.clear_output_button.setToolTip(tr("Clear the output"))
        self.clear_output_button.setAutoRaise(True)
        self.clear_output_button.clicked.connect(self.clear_output)
        output_row.addWidget(self.clear_output_button)
        bottom_layout.addLayout(output_row)
        self.output_content = QWidget()
        content_layout = QVBoxLayout(self.output_content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        content_layout.addWidget(self.table)
        self.running_label = QLabel(tr("Running…"))
        self.running_label.setAlignment(Qt.AlignCenter)
        self.running_label.setStyleSheet("color: gray;")
        self.running_label.hide()
        content_layout.addWidget(self.running_label, 1)
        bottom_layout.addWidget(self.output_content, 1)
        self.bottom = bottom
        splitter.addWidget(bottom)
        splitter.setSizes([200, 250])
        splitter.setCollapsible(1, False)
        layout.addWidget(splitter, 1)
        self.output_sizes = None  # the sizes of the splitter before the output was hidden
        self.output_visible = True
        self.set_output_visible(QgsSettings().value(OUTPUT_VISIBLE, True, type=bool), save=False)

        for keys in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(keys), self, activated=self.execute,
                      context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self.open_script, context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self.save_script, context=Qt.WidgetWithChildrenShortcut)
        self._show_file()
        self._selection_changed()
        self.reload_connections(name)

    @property
    def connection(self):
        """The connection of the database chosen in the menu, or None."""
        name = self.database.currentData()
        return core.connection(name) if name else None

    def reload_connections(self, select=None):
        """The H2GIS connections of the Browser in the menu (after a change)."""
        current = select or self.database.currentData()
        self.database.blockSignals(True)
        self.database.clear()
        for connection in core.connections():
            self.database.addItem(connection.name, connection.name)
            self.database.setItemData(self.database.count() - 1, connection.path, Qt.ToolTipRole)
        index = self.database.findData(current) if current else -1
        self.database.setCurrentIndex(index if index >= 0 else (0 if self.database.count() else -1))
        self.database.blockSignals(False)
        self._database_changed()

    def select_connection(self, name):
        index = self.database.findData(name)
        if index < 0:
            self.reload_connections(name)
        elif index != self.database.currentIndex():
            self.database.setCurrentIndex(index)

    def _database_changed(self):
        if getattr(self, "task", None) is not None:
            return
        if hasattr(self, "error_banner"):
            self.error_banner.hide()  # the error was on another database
        has_database = self.connection is not None
        self.execute_button.setEnabled(has_database)
        if has_database:
            self._completion()
        else:
            self.status.setText(tr("No H2GIS database: add one in the Browser (H2GIS)"))

    def _selection_changed(self):
        selected = bool(self.editor.selectedText().strip())
        self.execute_button.setText(tr("Execute Selection") if selected else tr("Execute Script"))

    def database_changed(self, name):
        """Tables or columns of a database changed (in the Browser): the names of the completion again."""
        connection = self.connection
        if connection is not None and connection.name == name:
            self._completion()

    def _completion(self):
        """
        Load the names of the database for the completion of the editor, in a
        task: one at a time, the last request done after the one running.
        """
        connection = self.connection
        if connection is None:
            return
        if self.names_task is not None:
            self.names_pending = True
            return
        self.names_task = NamesTask(connection, self._names_loaded)
        QgsApplication.taskManager().addTask(self.names_task)

    def _names_loaded(self, task):
        if sip.isdeleted(self):
            return
        self.names_task = None
        connection = self.connection
        if task.names is not None and connection is not None and connection.path == task.connection.path:
            self._apply_names(task.names)
        if self.names_pending:
            self.names_pending = False
            self._completion()

    def _apply_names(self, names):
        """The tables, columns and functions of the database in the completion of the editor."""
        self.names = names
        tables = set()
        for schema, table in names["tables"]:
            name = quote_name(table)
            tables.add(name if schema == "PUBLIC" else quote_name(schema) + "." + name)
        columns = {quote_name(column) for cols in names["columns"].values() for column in cols}
        self.editor.setFieldNames(sorted(tables | columns))
        if hasattr(self.editor, "setExtraKeywords"):  # QGIS 3.22
            self.editor.setExtraKeywords(names["functions"] + [layers.ADD, layers.REMOVE, layers.ZOOM])
        self.completer.set_names(names)  # the names are highlighted above, and listed by the completer

    # Scripts in files

    def _show_file(self, *args):
        if self.file_path:
            name = os.path.basename(self.file_path)
            self.file_label.setText(name + (" *" if self.editor.isModified() else ""))
            self.file_label.setToolTip(self.file_path)
        else:
            self.file_label.setText("")

    def _directory(self):
        if self.file_path:
            return os.path.dirname(self.file_path)
        return QgsSettings().value(LAST_SQL_DIRECTORY, os.path.expanduser("~"))

    def _keep_changes(self):
        """False if the user cancels: the script has changes not saved."""
        if not (self.file_path and self.editor.isModified()):
            return True
        answer = QMessageBox.question(
            self, tr("H2GIS — SQL"), tr("Save the changes of {file}?").format(file=os.path.basename(self.file_path)),
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if answer == QMessageBox.Save:
            return self.save_script()
        return answer == QMessageBox.Discard

    def open_script(self):
        if not self._keep_changes():
            return
        path, _ = QFileDialog.getOpenFileName(self, tr("Open a SQL Script"), self._directory(),
                                              tr("SQL scripts (*.sql);;All files (*)"))
        if path:
            self.load_script(path)

    def load_script(self, path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
        except (OSError, UnicodeDecodeError) as error:
            QMessageBox.critical(self, tr("H2GIS — SQL"), tr("Cannot open {file}:\n{error}").format(
                file=path, error=error))
            return False
        self.set_script(text)
        self.editor.setModified(False)
        self.file_path = path
        QgsSettings().setValue(LAST_SQL_DIRECTORY, os.path.dirname(path))
        self._show_file()
        return True

    def save_script(self):
        """Save to the file of the script, or to a new one; False if not saved."""
        if not self.file_path:
            return self.save_script_as()
        return self.write_script(self.file_path)

    def save_script_as(self):
        path, _ = QFileDialog.getSaveFileName(self, tr("Save the SQL Script"), self._directory(),
                                              tr("SQL scripts (*.sql);;All files (*)"))
        if not path:
            return False
        if not os.path.splitext(path)[1]:
            path += ".sql"
        return self.write_script(path)

    def write_script(self, path):
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.editor.text())
        except OSError as error:
            QMessageBox.critical(self, tr("H2GIS — SQL"), tr("Cannot save {file}:\n{error}").format(
                file=path, error=error))
            return False
        self.file_path = path
        self.editor.setModified(False)
        QgsSettings().setValue(LAST_SQL_DIRECTORY, os.path.dirname(path))
        self._show_file()
        return True

    def set_script(self, text):
        """Replace the script, as one step to undo: setText() and clear() of
        QScintilla empty the undo history."""
        editor = self.editor
        editor.beginUndoAction()
        editor.selectAll()
        if text:
            editor.replaceSelectedText(text)
        else:
            editor.removeSelectedText()
        editor.endUndoAction()
        editor.setFocus()

    def add_sql(self, sql):
        """Add a statement at the end of the script, and select it."""
        text = self.editor.text().rstrip()
        if not text:
            self.set_script(sql)
            return
        spans = statements(text)
        if spans and not text[spans[-1][1]:].strip().startswith(";"):
            text += ";"  # the last statement of the script ends before the new one
        self.set_script(text + "\n\n" + sql)
        last = self.editor.lines() - 1
        self.editor.setSelection(last, 0, last, len(self.editor.text(last)))

    def _offset(self, line, index):
        """Position in the text of a line and an index (the editor counts characters)."""
        return sum(len(self.editor.text(i)) for i in range(line)) + index

    def _highlight(self, line, last, marker):
        """
        Color the lines of a statement (an error or a stop), without selecting
        it: Execute Script runs all the script again. The cursor goes to it.
        """
        self._clear_highlight()
        for i in range(line - 1, last):
            self.editor.markerAdd(i, marker)
        self.editor.setCursorPosition(line - 1, 0)  # no selection
        self.editor.ensureLineVisible(line - 1)

    def _clear_highlight(self):
        self.editor.markerDeleteAll(self.error_marker)
        self.editor.markerDeleteAll(self.stop_marker)

    def execute(self):
        """Run the selected text, or all the script, statement by statement."""
        if self.running:
            return
        selected = self.editor.selectedText()
        if selected:
            line, index, _, _ = self.editor.getSelection()
            self._run(selected, first_line=line, offset=self._offset(line, index))
        else:
            self._run(self.editor.text())

    @property
    def running(self):
        return self.task is not None

    def _run(self, script, first_line=0, offset=0):
        """
        Run the statements of a script in their order, in a task: the result
        shown is the one of the last query. An error stops the script: the
        statement is selected in the editor, and the error written in the H2GIS
        log of QGIS. offset: position of the script in the editor (a selection).
        """
        connection = self.connection
        if connection is None or self.running:
            return
        parts = [(start, end, script[start:end]) for start, end in statements(script)]
        parts = [(start, end, sql.strip()) for start, end, sql in parts if without_comments(sql)]
        if not parts:
            return
        QgsSettings().setValue(LAST_SQL, self.editor.text())
        self.error_banner.hide()
        self._clear_highlight()
        self.script, self.first_line, self.offset = script, first_line, offset
        self.started = time.time()
        self.task = ScriptTask(connection, parts, self._done)
        self.task.script_dir = os.path.dirname(self.file_path) if self.file_path else None
        self.task.statement_started.connect(self._statement_started)
        self.task.layer_call.connect(self._layer_call)
        self._set_running(True)
        self._show_progress()
        QgsApplication.taskManager().addTask(self.task)

    def _layer_call(self, number):
        """A QGIS_ADD_LAYER, QGIS_REMOVE_LAYER or QGIS_ZOOM_TO of the script running, done here."""
        task = self.task
        if task is None or task.call is None:
            return
        function, arguments, table = task.call
        try:
            warning = None
            if function == layers.ADD:
                warning = layers.add_layer(task.connection, task.account, arguments, table, task.script_dir)
            elif function == layers.ZOOM:
                warning = layers.zoom_to(task.connection, task.account, arguments)
            else:
                layers.remove_layer(arguments)
            if warning:
                task.warnings.append((number, warning))
                _, _, line, _ = self._span(number, task)
                QgsMessageLog.logMessage(tr("SQL on {database}, line {line}: {error}").format(
                    database=task.connection.name, line=line, error=warning).split("\n")[0],
                    "H2GIS", Qgis.Warning, notifyUser=False)
        except Exception as error:  # an error of the statement, as an error of SQL
            task.call_error = str(error)
        finally:
            task.call_done.set()

    def stop(self):
        """Stop the script running (the statement running is canceled)."""
        task = self.task
        if task is None or task.isCanceled():
            return
        task.cancel()
        if task.cancel_error:
            self.status.setText(tr("Stopping: the script stops after the statement running "
                                   "(canceling it needs the rights of an administrator)"))
            self.status.setStyleSheet("color: #b36b00;")

    def _set_running(self, running):
        self.execute_button.setVisible(not running)
        self.stop_button.setVisible(running)
        self.progress.setVisible(running)
        self.format_action.setEnabled(not running)
        for widget in [self.database, self.format_button, self.clear_button, self.clear_output_button] + self.file_buttons:
            widget.setEnabled(not running)
        self.editor.setReadOnly(running)
        self.table.setVisible(not running)
        self.running_label.setVisible(running)
        if running:
            self.status.setStyleSheet("")
            self.progress.setRange(0, len(self.task.parts) if len(self.task.parts) > 1 else 0)
            self.progress.setValue(0)
            self.clock.start()
        else:
            self.clock.stop()
            self.editor.markerDeleteAll(self.arrow_marker)
            self.editor.markerDeleteAll(self.line_marker)

    def _span(self, number, task=None):
        """(first character, end, first line, last line) of a statement of the script, in the editor."""
        start, end, _ = (task or self.task).parts[number - 1]
        rest = self.script[start:end]
        first_char = start + len(rest) - len(rest.lstrip())  # the statement, not its blank lines
        line = self.first_line + self.script.count("\n", 0, first_char) + 1
        last = self.first_line + self.script.count("\n", 0, start + len(rest.rstrip())) + 1
        return self.offset + first_char, self.offset + start + len(rest.rstrip()), line, last

    def _statement_started(self, number):
        if self.task is None:
            return
        _, _, line, last = self._span(number)
        self.editor.markerDeleteAll(self.arrow_marker)
        self.editor.markerDeleteAll(self.line_marker)
        self.editor.markerAdd(line - 1, self.arrow_marker)
        for i in range(line - 1, last):
            self.editor.markerAdd(i, self.line_marker)
        self.editor.ensureLineVisible(line - 1)
        if len(self.task.parts) > 1:
            self.progress.setValue(number - 1)
        self._show_progress()

    def _show_progress(self):
        task = self.task
        if task is None or (task.isCanceled() and task.cancel_error):
            return
        elapsed = elapsed_text(time.time() - self.started)
        if task.isCanceled():
            text = tr("Stopping… · {elapsed}").format(elapsed=elapsed)
        elif len(task.parts) > 1:
            text = tr("Statement {number} of {count} · {elapsed}").format(
                number=max(task.number, 1), count=len(task.parts), elapsed=elapsed)
        else:
            text = tr("Running · {elapsed}").format(elapsed=elapsed)
        self.status.setText(text)

    def _done(self, task):
        if task is not self.task:
            return
        connection = task.connection
        count = len(task.parts)
        seconds = time.time() - self.started
        self._set_running(False)
        self.task = None
        if task.changed:
            self._completion()  # a table or a column may have been created or deleted
        if task.changed and self.on_changed is not None:
            self.on_changed(connection.name)  # a table may have been created or deleted
        if task.error is not None:
            number, error = task.error
            if number == 0:  # the database did not open
                self._show_error(str(error))
                return
            _, _, line, last = self._span(number, task)
            if count > 1:
                message = tr("Statement {number} of {count} (line {line}): {error}").format(
                    number=number, count=count, line=line, error=error)
            else:
                message = str(error)
            self._show_error(message)
            self._highlight(line, last, self.error_marker)
            QgsMessageLog.logMessage(
                tr("SQL on {database}, line {line}: {error}\n{sql}").format(
                    database=connection.name, line=line, error=error, sql=task.parts[number - 1][2]),
                "H2GIS", Qgis.Critical, notifyUser=False)
            return
        if task.stopped or task.isCanceled():
            self._show_stopped(task, seconds)
            return
        if task.warnings:
            self._show_warnings(task)
        elapsed = f"{seconds:.2f}"
        prefix = tr("{count} statements executed. ").format(count=count) if count > 1 else ""
        self.status.setStyleSheet("")
        result = task.result
        if result is None:
            self._clear_rows()
            if prefix:
                self.status.setText(prefix + f"({elapsed} s)")
            else:
                self.status.setText(tr("Statement executed ({seconds} s)").format(seconds=elapsed))
            return
        self._show_rows(result)
        rows = len(result["rows"])
        if result["more"]:
            text = tr("The first {count} rows ({seconds} s)").format(count=LIMIT, seconds=elapsed)
        elif rows == 1:
            text = tr("1 row ({seconds} s)").format(seconds=elapsed)
        else:
            text = tr("{count} rows ({seconds} s)").format(count=rows, seconds=elapsed)
        self.status.setText(prefix + text)

    def _show_stopped(self, task, seconds):
        """The stop of a script: what was canceled, applied, not run."""
        count, number = len(task.parts), task.number
        self._clear_rows()
        if number == 0:
            message = tr("Script stopped before its first statement: nothing was run.")
        else:
            _, _, line, last = self._span(number, task)
            self._highlight(line, last, self.stop_marker)
            if count == 1:
                message = tr("Statement stopped (line {line}): it was canceled.").format(line=line)
            else:
                message = tr("Script stopped during statement {number} of {count} (line {line}), "
                             "which was canceled.").format(number=number, count=count, line=line)
                if number == 2:
                    message += " " + tr("Statement 1 remains applied.")
                elif number == 3:
                    message += " " + tr("Statements 1 and 2 remain applied.")
                elif number > 3:
                    message += " " + tr("Statements 1 to {last} remain applied.").format(last=number - 1)
                first, last = number + 1, count
                if first == last:
                    message += " " + tr("Statement {first} was not run.").format(first=first)
                elif first + 1 == last:
                    message += " " + tr("Statements {first} and {last} were not run.").format(first=first, last=last)
                elif first < last:
                    message += " " + tr("Statements {first} to {last} were not run.").format(first=first, last=last)
        self._show_banner(message, warning=True)
        self.status.setText(tr("Stopped after {elapsed}").format(elapsed=elapsed_text(seconds)))
        self.status.setStyleSheet("color: #b36b00;")
        QgsMessageLog.logMessage(message, "H2GIS", Qgis.Warning, notifyUser=False)

    def _show_warnings(self, task):
        """The warnings of the QGIS_... statements of a script, in the orange banner."""
        lines = []
        for number, text in task.warnings:
            if len(task.parts) > 1:
                _, _, line, _ = self._span(number, task)
                text = tr("Line {line}: {warning}").format(line=line, warning=text)
            lines.append(text)
        self._show_banner("\n".join(lines), warning=True)

    def _show_banner(self, message, warning=False):
        self.error_banner.show_message(message, warning)

    def format_sql(self):
        """Format the selected SQL, or all the script, as one step to undo."""
        editor = self.editor
        if self.running or editor.isReadOnly():
            return
        selected = editor.hasSelectedText()
        sql = editor.selectedText() if selected else editor.text()
        if not sql.strip():
            return
        try:
            text = format_sql(sql)
        except Exception as error:  # sqlparse missing or failing: the script stays as it is
            self._show_banner(tr("The SQL could not be formatted: {error}").format(error=error))
            return
        if text == sql:
            return
        line, index = editor.getSelection()[:2] if selected else editor.getCursorPosition()
        editor.beginUndoAction()
        if not selected:
            editor.selectAll()
        editor.replaceSelectedText(text)
        editor.endUndoAction()
        if selected:  # the formatted SQL stays selected
            end = editor.positionFromLineIndex(line, index) + len(text.encode("utf-8"))
            last_line, last_index = editor.lineIndexFromPosition(end)
            editor.setSelection(line, index, last_line, last_index)
        else:
            editor.setCursorPosition(min(line, editor.lines() - 1), 0)
        editor.setFocus()

    def _message_closed(self):
        """The error or the stop is dismissed: its status and its line too."""
        if self.task is None:
            self.status.setText("")
            self.status.setStyleSheet("")
        self._clear_highlight()

    def clear_output(self):
        """No rows, no message of the last run."""
        self._clear_rows()
        self.status.setText("")
        self.status.setStyleSheet("")
        self.error_banner.hide()
        self._clear_highlight()

    def _clear_rows(self):
        self.table.clear()
        self.table.setRowCount(0)
        self.table.setColumnCount(0)
        self._show_output_title()

    def _show_error(self, message):
        """The error in the banner under the editor; no result."""
        self.status.setText(tr("Error"))
        self.status.setStyleSheet("color: #c00;")
        self._clear_rows()
        self._show_banner(message)

    def set_output_visible(self, visible, save=True):
        """Show the output, or hide it: its title only, the editor taking its place."""
        if visible == self.output_visible and self.output_content.isVisible() == visible:
            self._show_output_title()
            return
        if not visible:
            self.output_sizes = self.splitter.sizes()
        self.output_visible = visible
        self.output_content.setVisible(visible)
        if visible:
            self.bottom.setMaximumHeight(16777215)
            if self.output_sizes and self.output_sizes[1] > self.output_button.sizeHint().height() * 2:
                self.splitter.setSizes(self.output_sizes)
            else:
                total = sum(self.splitter.sizes()) or 450
                self.splitter.setSizes([total * 4 // 9, total * 5 // 9])
        else:
            self.bottom.setMaximumHeight(self.output_button.sizeHint().height() + 2)
        self._show_output_title()
        if save:
            QgsSettings().setValue(OUTPUT_VISIBLE, visible)

    def _show_output_title(self):
        """Output, with the number of rows when the output is hidden."""
        self.output_button.setArrowType(Qt.DownArrow if self.output_visible else Qt.RightArrow)
        rows = self.table.rowCount()
        if self.output_visible or not rows:
            self.output_button.setText(tr("Output"))
        elif rows == 1:
            self.output_button.setText(tr("Output (1 row)"))
        else:
            self.output_button.setText(tr("Output ({count} rows)").format(count=rows))
        self.output_button.setToolTip(tr("Hide the output") if self.output_visible else tr("Show the output"))

    def _show_rows(self, result):
        self.table.clear()
        self.table.setColumnCount(len(result["columns"]))
        self.table.setHorizontalHeaderLabels(result["columns"])
        self.table.setRowCount(len(result["rows"]))
        for r, row in enumerate(result["rows"]):
            for c, value in enumerate(row):
                text = "NULL" if value is None else str(value)
                item = QTableWidgetItem(text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "…")
                if len(text) > MAX_TEXT:
                    item.setToolTip(text[:5000])
                if value is None:
                    item.setForeground(Qt.gray)
                elif isinstance(value, (int, float)):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()
        for c in range(self.table.columnCount()):
            self.table.setColumnWidth(c, min(self.table.columnWidth(c), 400))
        if result["rows"] and not self.output_visible:
            self.set_output_visible(True, save=False)  # rows not to miss; hidden again by a click
        self._show_output_title()


class SqlDock(QgsDockWidget):
    """The SQL panel, docked in the QGIS window."""

    def __init__(self, name=None, sql="", on_changed=None, parent=None):
        super().__init__(tr("H2GIS — SQL"), parent)
        self.setObjectName("H2GIS_SQL")
        self.setWindowIcon(QIcon(ICON))
        self.panel = SqlPanel(name, sql, on_changed, self)
        self.setWidget(self.panel)
        self.setAttribute(Qt.WA_DeleteOnClose)

    def closeEvent(self, event):
        if self.panel.running:
            answer = QMessageBox.question(
                self, tr("H2GIS — SQL"), tr("A script is running. Stop it?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            self.panel.stop()
        if not self.panel._keep_changes():  # changes of the script file not saved
            event.ignore()
            return
        self.panel.task = None  # its end has no panel to show it
        super().closeEvent(event)
