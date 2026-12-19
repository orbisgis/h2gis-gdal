"""
Procedures of the SQL panel done by QGIS, not by the database: they are not
functions of H2 (nothing is added to the database), the SQL panel does them
when it meets them, in the order of the script. CALL as for the procedures of
H2GIS (CALL GEOJSONREAD...): elsewhere, H2 gives an unknown function.

    CALL QGIS_ADD_LAYER(source [, name [, style [, group]]]);
    CALL QGIS_REMOVE_LAYER(name [, group]);
    CALL QGIS_ZOOM_TO(target [, group]);

source is a query (SELECT ..., WITH ..., VALUES ...) or the name of a table.
A query gives a read-only layer, run again when the layer is drawn; a table
gives a layer of the table. name is the name of the layer (the name of the
table, or Query, by default), style a .qml file (the style of QGIS by default),
group the group of the layer, "Analysis/Indicators" for a group in a group,
made if missing (the top of the layer tree by default). style can be relative
(from the folder of the .sql file, else of the QGIS project), use ~, $VAR or
%VAR%, and / or \\ on all systems. An argument is a
string in quotes, '' for a quote in it, or NULL for its default.

A layer of the same name in the same group, from the same database, is
replaced: its source changes, its place and its style stay (a script can be
run again). QGIS_REMOVE_LAYER removes the layers of the name in the group,
or in all the project without group; with NULL as name, the group and all its
layers. Removing what is not there is not an error.

QGIS_ZOOM_TO zooms the map to the extent of the layers of the name (in the
group, or in all the project without group), of all the layers of a group
with NULL as name, or of the geometries of a query; the extent is reprojected
to the CRS of the map, with a margin of 5 %, a single point centers the map.

A layer without CRS (geometries of SRID 0) is added with a warning: it would
be drawn as if it were in the CRS of the map; ST_SetSRID in the query fixes it.
"""

import os
import re

from qgis.core import (
    QgsCoordinateTransform,
    QgsDataProvider,
    QgsLayerTree,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)

from . import core
from .i18n import tr

ADD, REMOVE, ZOOM = "QGIS_ADD_LAYER", "QGIS_REMOVE_LAYER", "QGIS_ZOOM_TO"
ARGUMENTS = {ADD: (1, 4), REMOVE: (1, 2), ZOOM: (1, 2)}  # the least and the most
STATEMENT = re.compile(r"CALL\s+(QGIS_ADD_LAYER|QGIS_REMOVE_LAYER|QGIS_ZOOM_TO)\s*\((.*)\)\s*;?\s*$",
                       re.I | re.S)
MARGIN = 1.05  # of a zoom
QUERY = re.compile(r"\s*(\(|SELECT\b|WITH\b|VALUES\b|TABLE\b)", re.I)


class LayerCallError(Exception):
    pass


def strip_comments(sql):
    """The text of a statement without its comments, the strings kept as they are."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        if c in ("'", '"'):
            j = i + 1
            while j < n:
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            out.append(sql[i:j + 1])
            i = j + 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end < 0 else end
            out.append(" ")
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out).strip()


def _arguments(text, function):
    """The arguments of a call: strings, or None for NULL."""
    values, i, n = [], 0, len(text)
    while True:
        while i < n and text[i].isspace():
            i += 1
        if i < n and text[i] == "'":
            j, value = i + 1, []
            while True:
                if j >= n:
                    raise LayerCallError(tr("{function}: a string is not closed").format(function=function))
                if text[j] == "'":
                    if j + 1 < n and text[j + 1] == "'":
                        value.append("'")
                        j += 2
                        continue
                    break
                value.append(text[j])
                j += 1
            values.append("".join(value))
            i = j + 1
        elif text[i:i + 4].upper() == "NULL" and (i + 4 == n or not (text[i + 4].isalnum() or text[i + 4] == "_")):
            values.append(None)
            i += 4
        else:
            raise LayerCallError(tr("{function}: argument {number} must be a string in quotes or NULL").format(
                function=function, number=len(values) + 1))
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            return values
        if text[i] != ",":
            raise LayerCallError(tr("{function}: a comma is missing after argument {number}").format(
                function=function, number=len(values)))
        i += 1


def parse(sql):
    """
    (function, [arguments]) of a CALL QGIS_ADD_LAYER, QGIS_REMOVE_LAYER or QGIS_ZOOM_TO, or
    None for another statement. Raise LayerCallError for bad arguments.
    """
    match = STATEMENT.match(strip_comments(sql))
    if match is None:
        return None
    function = match.group(1).upper()
    arguments = _arguments(match.group(2), function) if match.group(2).strip() else []
    least, most = ARGUMENTS[function]
    if not least <= len(arguments) <= most:
        raise LayerCallError(tr("{function} takes {least} to {most} arguments, not {count}").format(
            function=function, least=least, most=most, count=len(arguments)))
    arguments += [None] * (most - len(arguments))
    if function == ADD and not (arguments[0] or "").strip():
        raise LayerCallError(tr("QGIS_ADD_LAYER: a query or a table name is needed"))
    if function == REMOVE and arguments[0] is None and not arguments[1]:
        raise LayerCallError(tr("QGIS_REMOVE_LAYER: a layer name or a group is needed"))
    if function == ZOOM and not (arguments[0] or "").strip() and not arguments[1]:
        raise LayerCallError(tr("QGIS_ZOOM_TO: a layer name, a group or a query is needed"))
    return function, arguments


def is_query(source):
    return QUERY.match(source) is not None


def check(session, function, arguments):
    """
    In the task of the script, with its connection: check the source of
    QGIS_ADD_LAYER. Gives the name of the table of a source that is a table.
    """
    source = arguments[0]
    if function == ZOOM:
        if source and is_query(source):
            session.check_query(source)
        return None
    if function != ADD:
        return None
    if is_query(source):
        session.check_query(source)
        return None
    table = session.table(source)
    if table is None:
        raise core.H2GISError(tr('Table "{table}" not found').format(table=source.strip()))
    return table


def _group_path(path):
    return [part.strip() for part in (path or "").split("/") if part.strip()]


def _child_group(group, name):
    for node in group.children():
        if QgsLayerTree.isGroup(node) and node.name() == name:
            return node
    return None


def find_group(path, create=False):
    """The group of a path of the layer tree ("A/B"), the root for none, or None."""
    group = QgsProject.instance().layerTreeRoot()
    for name in _group_path(path):
        child = _child_group(group, name)
        if child is None:
            if not create:
                return None
            child = group.insertGroup(0, name)
        group = child
    return group


def _same_database(layer, path):
    source = layer.source().split("|", 1)[0]
    try:
        return layer.providerType() == "ogr" and os.path.samefile(source, path)
    except OSError:
        return False


def resolve_path(path, script_dir=None):
    """
    The absolute path of a file named in a script, on Linux, Windows or macOS:
    ~, $VAR, ${VAR} and %VAR% replaced, / or \\ as separator, a relative path
    from the folder of the .sql file of the script, else of the QGIS project.
    """
    path = path.strip()
    path = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%", lambda m: os.environ.get(m.group(1), m.group(0)), path)
    path = os.path.expandvars(path)
    if os.sep == "/":
        path = path.replace("\\", "/")  # a path written on Windows
    path = os.path.expanduser(path)
    if os.path.isabs(path):
        return os.path.normpath(path)
    folders = [folder for folder in (script_dir, QgsProject.instance().homePath()) if folder]
    if not folders:
        raise LayerCallError(tr("Relative path {path}: save the script or the QGIS project, "
                                "the path is from its folder").format(path=path))
    candidates = [os.path.normpath(os.path.join(folder, path)) for folder in folders]
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


def _style_path(style, script_dir):
    """The .qml file of a style argument, or None."""
    if not style or not style.strip():
        return None
    path = resolve_path(style, script_dir)
    if not os.path.isfile(path):
        raise LayerCallError(tr("Style file not found: {path}").format(path=path))
    return path


def _apply_style(layer, path):
    if not path:
        return
    message, ok = layer.loadNamedStyle(path)
    if not ok:
        raise LayerCallError(tr("The style cannot be loaded: {error}").format(error=message))
    layer.triggerRepaint()


def add_layer(connection, account, arguments, table, script_dir=None):
    """
    QGIS_ADD_LAYER, in the main thread. Gives a warning, or None. script_dir:
    the folder of the .sql file of the script, for a relative path of style.
    """
    source, name, style, group_path = arguments
    style = _style_path(style, script_dir)
    if table is not None:
        uri = core.layer_uri(connection.path, table, **account)
        name = name or table
    else:
        uri = core.query_uri(connection.path, source, **account)
        name = name or tr("Query")
    layer = QgsVectorLayer(uri, name, "ogr", _no_crs_dialog())  # a warning instead, in a script
    if not layer.isValid():
        error = layer.dataProvider().error().summary() if layer.dataProvider() else ""
        raise LayerCallError(tr("The layer is not valid: {error}").format(error=error or name))
    group = find_group(group_path, create=True)
    for node in group.children():
        old = node.layer() if QgsLayerTree.isLayer(node) else None
        if old is not None and node.name() == name and _same_database(old, connection.path):
            geometry = old.geometryType() if isinstance(old, QgsVectorLayer) else None
            old.setDataSource(uri, name, "ogr", QgsDataProvider.ProviderOptions())
            if isinstance(old, QgsVectorLayer) and old.geometryType() != geometry and not style:
                _default_renderer(old)  # a style for points does not draw polygons
            _apply_style(old, style)
            old.triggerRepaint()
            return _crs_warning(old)
    _apply_style(layer, style)  # before the layer is added: no layer for a bad style
    QgsProject.instance().addMapLayer(layer, False)
    group.insertLayer(0, layer)
    return _crs_warning(layer)


def _crs_warning(layer):
    """The warning of a layer without CRS, or None."""
    if layer.isSpatial() and not layer.crs().isValid():
        return tr("The layer {name} has no CRS: its geometries have no SRID, it is drawn as if it "
                  "were in the CRS of the map. Use ST_SetSRID(geometry, srid) in the query.").format(
            name=layer.name())
    return None


def _default_renderer(layer):
    from qgis.core import QgsFeatureRenderer

    try:
        renderer = QgsFeatureRenderer.defaultRenderer(layer.geometryType())
    except TypeError:
        return
    if renderer is not None:
        layer.setRenderer(renderer)


def remove_layer(arguments):
    """QGIS_REMOVE_LAYER, in the main thread. Gives the number of layers removed."""
    name, group_path = arguments
    project = QgsProject.instance()
    if group_path:
        group = find_group(group_path)
        if group is None:
            return 0
        if name is None:  # the group and its layers
            ids = [node.layerId() for node in group.findLayers()]
            project.removeMapLayers(ids)
            group.parent().removeChildNode(group)
            return len(ids)
        ids = [node.layerId() for node in group.children() if QgsLayerTree.isLayer(node) and node.name() == name]
    else:
        ids = [node.layerId() for node in project.layerTreeRoot().findLayers() if node.name() == name]
    project.removeMapLayers(ids)
    return len(ids)


def _no_crs_dialog():
    """Options of a layer: no dialog asking its CRS if it has none."""
    options = QgsVectorLayer.LayerOptions()
    options.skipCrsValidation = True
    return options


def _canvas():
    from qgis.utils import iface

    return iface.mapCanvas() if iface is not None else None


def _extent(layers_, crs):
    """The extent of spatial layers in a CRS (an empty rectangle if none)."""
    extent = QgsRectangle()
    extent.setMinimal()
    project = QgsProject.instance()
    for layer in layers_:
        if not layer.isSpatial():
            continue
        layer.updateExtents()
        rectangle = layer.extent()
        if rectangle.isNull() or rectangle.xMinimum() > rectangle.xMaximum():
            continue
        if layer.crs().isValid() and crs.isValid() and layer.crs() != crs:
            try:
                rectangle = QgsCoordinateTransform(layer.crs(), crs, project).transformBoundingBox(rectangle)
            except Exception:  # out of the domain of the CRS of the map
                continue
        extent.combineExtentWith(rectangle)
    return extent


def zoom_to(connection, account, arguments):
    """QGIS_ZOOM_TO, in the main thread. Gives a warning, or None."""
    target, group_path = arguments
    canvas = _canvas()
    if canvas is None:
        return None
    if target and is_query(target):
        layer = QgsVectorLayer(core.query_uri(connection.path, target, **account), "zoom", "ogr",
                               _no_crs_dialog())
        if not layer.isValid() or not layer.isSpatial():
            return tr("QGIS_ZOOM_TO: the query gives no geometry, the map does not move")
        targets, what = [layer], tr("the query")
    else:
        if group_path:
            group = find_group(group_path)
            if group is None:
                raise LayerCallError(tr('Group "{group}" not found').format(group=group_path))
        else:
            group = QgsProject.instance().layerTreeRoot()
        if target:
            nodes = group.children() if group_path else group.findLayers()
            targets = [node.layer() for node in nodes
                       if QgsLayerTree.isLayer(node) and node.name() == target and node.layer() is not None]
            if not targets:
                raise LayerCallError(tr('Layer "{name}" not found').format(name=target))
            what = target
        else:
            targets = [node.layer() for node in group.findLayers() if node.layer() is not None]
            what = group_path
    extent = _extent(targets, canvas.mapSettings().destinationCrs())
    if extent.isNull() or extent.xMinimum() > extent.xMaximum():
        return tr("QGIS_ZOOM_TO: {what} has no geometry, the map does not move").format(what=what)
    if extent.width() == 0 and extent.height() == 0:  # a point: the map is centered on it
        canvas.setCenter(QgsPointXY(extent.xMinimum(), extent.yMinimum()))
    else:
        extent.scale(MARGIN)
        canvas.setExtent(extent)
    canvas.refresh()
    return None
