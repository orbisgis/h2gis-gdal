"""
H2GIS databases through the H2GIS driver for GDAL: connections, tables,
creation and export. No user interface here: used by the dialogs, the Browser
items and the Processing algorithms.

This code is part of the H2GIS project, LGPL 3.0.
"""

import os
import re
import unicodedata

from osgeo import gdal, ogr, osr
from qgis.core import (
    QgsApplication,
    QgsAuthMethodConfig,
    QgsSettings,
    QgsWkbTypes,
)

from .i18n import N_, tr

DRIVER = "H2GIS"
EXTENSION = ".mv.db"
DEFAULT_USER = "sa"
SETTINGS = "h2gis/connections"
LAST_DATABASE = "h2gis/lastDatabase"


class H2GISError(Exception):
    """An error of the H2GIS driver or of the database."""


def driver_available():
    return gdal.GetDriverByName(DRIVER) is not None


def database_path(path):
    """The path of a database file: mydb, mydb.db or mydb.mv.db give mydb.mv.db."""
    path = os.path.abspath(os.path.expanduser(path.strip()))
    if path.lower().endswith(EXTENSION):
        return path
    # a file dialog may keep only the last extension (.db)
    if path.lower().endswith(".db"):
        path = path[:-3]
    return path + EXTENSION


def open_options(user=DEFAULT_USER, password=""):
    return [f"USER={user or DEFAULT_USER}", f"PASSWORD={password or ''}"]


def layer_uri(path, table, user=DEFAULT_USER, password="", *, extra=()):
    """URI of a table for the ogr provider of QGIS."""
    uri = f"{path}|layername={table}"
    options = list(extra)
    if (user or DEFAULT_USER) != DEFAULT_USER or password:
        options = open_options(user, password) + options
    # QGIS gives the open options to GDAL; they are saved in the project
    uri += "".join(f"|option:{o}" for o in options)
    return uri


def query_uri(path, sql, user=DEFAULT_USER, password="", *, extra=()):
    """
    URI of an SQL query for the ogr provider of QGIS: a read-only layer of its
    rows, the query run again when the layer is drawn.
    """
    uri = path
    options = list(extra)
    if (user or DEFAULT_USER) != DEFAULT_USER or password:
        options = open_options(user, password) + options
    uri += "".join(f"|option:{o}" for o in options)
    return uri + "|subset=" + sql.strip().rstrip(";").strip()  # last: the query may hold |


def table_name(name):
    """
    A table name from a layer name: letters, digits and _ ("grid_indicators —
    unknown" gives grid_indicators_unknown), not starting with a digit.
    """
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    name = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_")
    if not name:
        name = "layer"
    if name[0].isdigit():
        name = "t_" + name
    return name


class _Errors:
    """Collect the errors of GDAL: the last one is often only a summary."""

    def __enter__(self):
        self.messages = []
        gdal.ErrorReset()
        gdal.PushErrorHandler(self._handler)
        return self

    def _handler(self, level, number, message):
        if level >= gdal.CE_Failure and message and message not in self.messages:
            self.messages.append(message.strip())

    def __exit__(self, *exc):
        gdal.PopErrorHandler()
        return False

    def text(self):
        return "\n".join(self.messages) or gdal.GetLastErrorMsg() or "unknown error of GDAL"


def _gdal(function, *args, **kwargs):
    """Call GDAL with or without its exceptions (gdal.UseExceptions())."""
    with _Errors() as errors:
        try:
            result = function(*args, **kwargs)
        except RuntimeError as error:
            raise H2GISError(errors.text() if errors.messages else str(error)) from error
        failed = errors.messages if function is gdal.VectorTranslate else []
    if result is None or failed:
        raise H2GISError(errors.text())
    return result


def open_database(path, user=DEFAULT_USER, password="", update=False, create=False, *, extra=()):
    """Open an H2GIS database; create=True creates it when it does not exist."""
    if not driver_available():
        raise H2GISError(tr("The H2GIS driver for GDAL is not loaded"))
    options = open_options(user, password) + list(extra)
    if create and not os.path.exists(path):
        # The user and the password become the administrator of the database
        directory = os.path.dirname(path)
        if directory and not os.path.isdir(directory):
            raise H2GISError(tr("The directory {directory} does not exist").format(directory=directory))
        options.append("CREATE_IF_MISSING=YES")
        update = True
    flags = gdal.OF_VECTOR | (gdal.OF_UPDATE if update else 0)
    return _gdal(gdal.OpenEx, path, flags, allowed_drivers=[DRIVER], open_options=options)


def check_connection(path, user=DEFAULT_USER, password="", *, extra=()):
    """None if the database opens, else the error message."""
    try:
        open_database(path, user, password, extra=extra)
    except H2GISError as error:
        return str(error)
    return None


def list_tables(path, user=DEFAULT_USER, password="", *, extra=()):
    """[(table, OGR geometry type)] of a database."""
    ds = open_database(path, user, password, extra=extra)
    tables = []
    for i in range(ds.GetLayerCount()):
        layer = ds.GetLayer(i)
        tables.append((layer.GetName(), layer.GetGeomType()))
    return tables


def _find_layer(ds, table):
    for i in range(ds.GetLayerCount()):
        if ds.GetLayer(i).GetName() in (table, table.upper()):
            return i
    return -1


def table_exists(path, table, user=DEFAULT_USER, password="", *, extra=()):
    if not os.path.exists(path):
        return False
    return _find_layer(open_database(path, user, password, extra=extra), table) >= 0


def _open_table(ds, table):
    index = _find_layer(ds, table)
    if index < 0:
        raise H2GISError(tr("No table {table}").format(table=table))
    return ds.GetLayer(index)


def table_columns(path, table, user=DEFAULT_USER, password="", *, extra=()):
    """
    Columns of a table: {"fid": name of the key column or "", "geometries":
    [(name, OGR type, "EPSG:code" or "")], "fields": [(name, type label,
    width)]}.
    """
    ds = open_database(path, user, password, extra=extra)
    layer = _open_table(ds, table)
    definition = layer.GetLayerDefn()
    geometries = []
    for i in range(definition.GetGeomFieldCount()):
        geometry = definition.GetGeomFieldDefn(i)
        srs = geometry.GetSpatialRef()
        crs = ""
        if srs is not None and srs.GetAuthorityName(None) and srs.GetAuthorityCode(None):
            crs = f"{srs.GetAuthorityName(None)}:{srs.GetAuthorityCode(None)}"
        geometries.append((geometry.GetName() or "GEOMETRY", geometry.GetType(), crs))
    fields = []
    for i in range(definition.GetFieldCount()):
        field = definition.GetFieldDefn(i)
        fields.append((field.GetName(), field_type_label(field), field.GetWidth()))
    result = {"fid": layer.GetFIDColumn(), "geometries": geometries, "fields": fields}
    ds = None
    return result


def field_type_label(field):
    """Label of FIELD_TYPES for an ogr.FieldDefn (or its OGR type name)."""
    for label, ogr_type, subtype, _ in FIELD_TYPES:
        if field.GetType() == ogr_type and field.GetSubType() == subtype:
            return label
    return field.GetFieldTypeName(field.GetType())


def add_column(path, table, name, type_index, width=0, user=DEFAULT_USER, password="", *, extra=()):
    """Add a column (type: index in FIELD_TYPES) and return its name in the table."""
    ds = open_database(path, user, password, update=True, extra=extra)
    layer = _open_table(ds, table)
    definition = layer.GetLayerDefn()
    if definition.GetFieldIndex(name) >= 0 or definition.GetFieldIndex(name.upper()) >= 0:
        raise H2GISError(tr("The column {column} already exists in {table}").format(column=name, table=table))
    _, ogr_type, subtype, _ = FIELD_TYPES[type_index]
    field = ogr.FieldDefn(name, ogr_type)
    field.SetSubType(subtype)
    if width:
        field.SetWidth(int(width))
    with _Errors() as errors:
        if layer.CreateField(field) != 0:
            raise H2GISError(errors.text())
    definition = layer.GetLayerDefn()
    created = definition.GetFieldDefn(definition.GetFieldCount() - 1).GetName()
    ds = None
    return created


def delete_column(path, table, name, user=DEFAULT_USER, password="", *, extra=()):
    ds = open_database(path, user, password, update=True, extra=extra)
    layer = _open_table(ds, table)
    index = layer.GetLayerDefn().GetFieldIndex(name)
    if index < 0:
        raise H2GISError(tr("No column {column} in {table}").format(column=name, table=table))
    with _Errors() as errors:
        if layer.DeleteField(index) != 0:
            raise H2GISError(errors.text())
    ds = None


def delete_table(path, table, user=DEFAULT_USER, password="", *, extra=()):
    ds = open_database(path, user, password, update=True, extra=extra)
    index = _find_layer(ds, table)
    if index < 0:
        raise H2GISError(tr("No table {table} in {path}").format(table=table, path=path))
    gdal.ErrorReset()
    if ds.DeleteLayer(index) != 0:
        raise H2GISError(gdal.GetLastErrorMsg() or tr("Cannot delete the table {table}").format(table=table))


# Field types of the dialogs: (label, OGR type, OGR subtype, default width).
# The H2GIS driver creates the text columns without a length.
FIELD_TYPES = [
    (N_("Text (string)"), ogr.OFTString, ogr.OFSTNone, 0),
    (N_("Whole number (integer)"), ogr.OFTInteger, ogr.OFSTNone, 0),
    (N_("Whole number (integer 64 bit)"), ogr.OFTInteger64, ogr.OFSTNone, 0),
    (N_("Decimal number (real)"), ogr.OFTReal, ogr.OFSTNone, 0),
    (N_("Date"), ogr.OFTDate, ogr.OFSTNone, 0),
    (N_("Date and time"), ogr.OFTDateTime, ogr.OFSTNone, 0),
    (N_("Boolean"), ogr.OFTInteger, ogr.OFSTBoolean, 0),
]


def create_table(path, table, geometry_type, crs_wkt, fields, user=DEFAULT_USER, password="",
                 overwrite=False, geometry_name="THE_GEOM", *, extra=()):
    """
    Create a table (the database too if it does not exist) and return its
    name in the database. fields: [(name, index in FIELD_TYPES, width)].
    geometry_type: an OGR type, ogr.wkbNone for a table without geometry.
    """
    ds = open_database(path, user, password, update=True, create=True, extra=extra)
    srs = None
    if geometry_type != ogr.wkbNone and crs_wkt:
        srs = osr.SpatialReference()
        srs.ImportFromWkt(crs_wkt)
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    options = [f"GEOMETRY_NAME={geometry_name}"]
    if overwrite:
        options.append("OVERWRITE=YES")
    layer = _gdal(ds.CreateLayer, table, srs, geometry_type, options)
    for name, type_index, width in fields:
        _, ogr_type, subtype, _ = FIELD_TYPES[type_index]
        definition = ogr.FieldDefn(name, ogr_type)
        definition.SetSubType(subtype)
        if width:
            definition.SetWidth(int(width))
        gdal.ErrorReset()
        if layer.CreateField(definition) != 0:
            raise H2GISError(gdal.GetLastErrorMsg() or tr("Cannot create the field {field}").format(field=name))
    created = layer.GetName()
    ds = None
    return created

# objects written by transaction, when a layer is exported
# 50 000 is hudge but a good balance to avoid multiple writes on disk
BATCH = 50000
# The OGR type of the fields of QGIS, by the name of their type (QVariant)
_FIELD_TYPES = {"int": ogr.OFTInteger, "uint": ogr.OFTInteger64, "qlonglong": ogr.OFTInteger64,
                "qulonglong": ogr.OFTInteger64, "double": ogr.OFTReal, "bool": ogr.OFTInteger,
                "QDate": ogr.OFTDate, "QTime": ogr.OFTTime, "QDateTime": ogr.OFTDateTime,
                "QByteArray": ogr.OFTBinary}


def _srs(crs):
    """The GDAL SRS of a CRS of QGIS, or None."""
    if not crs.isValid():
        return None
    srs = osr.SpatialReference()
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    authid = crs.authid()
    if authid.upper().startswith("EPSG:") and srs.ImportFromEPSG(int(authid.split(":")[1])) == 0:
        return srs
    return srs if srs.ImportFromWkt(crs.toWkt()) == 0 else None


# Conversions of the values of QGIS for OGR, by the name of their type; other values are given as they are
_CONVERTERS = {
    "bool": int,
    "QDate": lambda v: v.toString("yyyy-MM-dd"),
    "QTime": lambda v: v.toString("HH:mm:ss.zzz"),
    "QDateTime": lambda v: v.toString("yyyy-MM-ddTHH:mm:ss.zzz"),
    "QByteArray": bytes,
    "QVariantList": str,
    "QStringList": str,
    "QVariantMap": str,
}


def _h2_geometry_type(wkb_type, multi):
    """The type of H2GIS of a geometry column (POLYGON Z, MULTIPOLYGON...) for a type of QGIS, or None."""
    flat = QgsWkbTypes.flatType(QgsWkbTypes.linearType(wkb_type))
    names = {QgsWkbTypes.Point: "POINT", QgsWkbTypes.LineString: "LINESTRING", QgsWkbTypes.Polygon: "POLYGON",
             QgsWkbTypes.MultiPoint: "MULTIPOINT", QgsWkbTypes.MultiLineString: "MULTILINESTRING",
             QgsWkbTypes.MultiPolygon: "MULTIPOLYGON"}
    name = names.get(flat)
    if name is None:  # a layer of several types: the column stays GEOMETRY
        return None
    if multi and not name.startswith("MULTI"):
        name = "MULTI" + name
    if QgsWkbTypes.hasZ(wkb_type) and QgsWkbTypes.hasM(wkb_type):
        name += " ZM"
    elif QgsWkbTypes.hasZ(wkb_type):
        name += " Z"
    elif QgsWkbTypes.hasM(wkb_type):
        name += " M"
    return name


def export_layer(layer, path, table, user=DEFAULT_USER, password="", overwrite=True,
                 transform_context=None, feedback=None, geometry_name="THE_GEOM", *, extra=()):
    """
    Copy a QGIS vector layer into a table of a database and return the name
    of the table. The table is created, or replaced if overwrite is true; if
    overwrite is false and the table exists, it is an error.

    The objects of the layer, of any provider (PostGIS, WFS, file, memory,
    edits not saved), are read by QGIS one by one and written by GDAL into the
    database, BATCH objects by transaction: no copy on the disk, a memory that
    does not depend on the size of the layer. The geometry column is named
    geometry_name (THE_GEOM by default, the usual name in H2GIS), in the CRS of
    the layer. It is created without a type, then gets the type of the layer
    at the end; a Polygon (Line, Point) layer that holds Multi geometries
    gives a MULTIPOLYGON (MULTILINESTRING, MULTIPOINT) table, its single
    geometries converted with ST_Multi, without reading the layer again. A
    layer of several types keeps a GEOMETRY column. Curved geometries are
    segmentized (H2GIS has none). feedback: to cancel (the table is removed).
    """
    ds = open_database(path, user, password, update=True, create=True, extra=extra)
    index = _find_layer(ds, table)
    if index >= 0:
        if not overwrite:
            raise H2GISError(tr("The table {table} already exists in {path}").format(table=table, path=path))
        with _Errors() as errors:
            if ds.DeleteLayer(index) != 0:
                raise H2GISError(errors.text() or tr("Cannot replace the table {table}").format(table=table))
    spatial = layer.isSpatial()
    source = _gdal_source(layer)
    if source is not None:  # a file: copied by GDAL itself, in a stream
        return _translate(ds, source, layer, table, geometry_name, spatial, feedback)
    srs = _srs(layer.crs()) if spatial else None
    options = [f"GEOMETRY_NAME={geometry_name}"]
    with _Errors() as errors:
        out = ds.CreateLayer(table, srs, ogr.wkbUnknown if spatial else ogr.wkbNone, options)
        if out is None:
            raise H2GISError(errors.text() or tr("Cannot create the table {table}").format(table=table))
    created = out.GetName()
    # The fields; a field FID of the layer gives the FID of the objects (the column FID of the table)
    fid_field = -1
    columns = []  # (index in the layer, index in the table)
    for i, field in enumerate(layer.fields()):
        type_name = _qvariant_name(field.type())
        if field.name().upper() == "FID" and type_name in ("int", "uint", "qlonglong", "qulonglong"):
            fid_field = i
            continue
        definition = ogr.FieldDefn(field.name(), _FIELD_TYPES.get(type_name, ogr.OFTString))
        if type_name == "bool":
            definition.SetSubType(ogr.OFSTBoolean)
        with _Errors() as errors:
            if out.CreateField(definition) != 0:
                raise H2GISError(errors.text() or tr("Cannot add the field {field}").format(field=field.name()))
        columns.append((i, out.GetLayerDefn().GetFieldCount() - 1))
    definition = out.GetLayerDefn()
    # The conversions of the values, chosen once by field: the loop is run for each object
    setters = []
    for source, target in columns:
        type_name = _qvariant_name(layer.fields()[source].type())
        convert = _CONVERTERS.get(type_name)
        setters.append((source, target, convert, type_name == "QByteArray"))
    multi_types = {QgsWkbTypes.MultiPoint, QgsWkbTypes.MultiLineString, QgsWkbTypes.MultiPolygon,
                   QgsWkbTypes.MultiCurve, QgsWkbTypes.MultiSurface}
    # The objects without FID (e.g. added and not saved yet) get the next ones
    # after the largest FID of the layer: else the table would give them FIDs
    # that the next objects of the layer have
    next_fid = 1
    if fid_field >= 0:
        largest = layer.maximumValue(fid_field)
        if largest is not None and not (hasattr(largest, "isNull") and largest.isNull()):
            next_fid = int(largest) + 1
    count, multi, done = 0, 0, False
    try:
        with _Errors() as errors:  # one handler for all the objects
            ds.StartTransaction()
            for feature in layer.getFeatures():
                if feedback is not None and count % 1000 == 0 and feedback.isCanceled():
                    raise H2GISError(tr("Canceled"))
                row = ogr.Feature(definition)
                attributes = feature.attributes()
                if fid_field >= 0:
                    fid = attributes[fid_field]
                    if fid is None or (hasattr(fid, "isNull") and fid.isNull()):
                        fid = next_fid
                    fid = int(fid)
                    next_fid = max(next_fid, fid + 1)
                    row.SetFID(fid)
                for source, target, convert, binary in setters:
                    value = attributes[source]
                    if value is None or (hasattr(value, "isNull") and value.isNull()):
                        row.SetFieldNull(target)
                        continue
                    if convert is not None:
                        value = convert(value)
                    if binary:
                        row.SetFieldBinaryFromHexString(target, value.hex())
                    else:
                        row.SetField(target, value)
                if spatial:
                    geometry = feature.geometry()
                    if not geometry.isNull():
                        wkb_type = geometry.wkbType()
                        if QgsWkbTypes.isCurvedType(wkb_type):
                            geometry = geometry.__class__(geometry.constGet().segmentize())
                            wkb_type = geometry.wkbType()
                        if QgsWkbTypes.flatType(wkb_type) in multi_types:
                            multi += 1
                        row.SetGeometryDirectly(ogr.CreateGeometryFromWkb(bytes(geometry.asWkb())))
                if out.CreateFeature(row) != 0:
                    raise H2GISError(errors.text() or tr("Cannot write the object {fid}").format(fid=feature.id()))
                count += 1
                if count % BATCH == 0:
                    ds.CommitTransaction()
                    ds.StartTransaction()
            ds.CommitTransaction()
        if spatial:
            _set_geometry_type(ds, created, geometry_name, layer, multi, feedback)
        done = True
    finally:
        if not done:  # an error, or canceled: no table half written
            try:
                ds.RollbackTransaction()
            except Exception:
                pass
            index = _find_layer(ds, created)
            if index >= 0:
                ds.DeleteLayer(index)
        ds = None  # closed: the spatial index is made
    return created


def _translate(ds, source, layer, table, geometry_name, spatial, feedback):
    """export_layer for a layer of a file: GDAL reads it and writes the table, without QGIS."""
    path, name, subset = source
    options = {"layers": [name], "layerName": table, "accessMode": "overwrite",
               "layerCreationOptions": [f"GEOMETRY_NAME={geometry_name}"],
               "geometryType": "GEOMETRY" if spatial else None}  # its type at the end, as for the others
    if subset:
        options["where"] = subset
    if layer.crs().isValid():
        srs = _srs(layer.crs())  # the CRS of the layer in QGIS, maybe set by the user
        if srs is not None:
            options["dstSRS"] = options["srcSRS"] = srs.ExportToWkt()
    if feedback is not None:
        options["callback"] = lambda progress, message, data: 0 if feedback.isCanceled() else 1
    created, done = table, False
    try:
        source_ds = gdal.OpenEx(path, gdal.OF_VECTOR)
        if source_ds is None:
            raise H2GISError(tr("Cannot read {layer}").format(layer=layer.name()))
        if feedback is not None and feedback.isCanceled():
            raise H2GISError(tr("Canceled"))
        _gdal(gdal.VectorTranslate, ds, source_ds, options=gdal.VectorTranslateOptions(
            **{k: v for k, v in options.items() if v is not None}))
        if feedback is not None and feedback.isCanceled():
            raise H2GISError(tr("Canceled"))
        index = _find_layer(ds, table)
        created = ds.GetLayer(index).GetName() if index >= 0 else table
        if spatial:
            _set_geometry_type(ds, created, geometry_name, layer, None, feedback)
        done = True
    finally:
        if not done:
            index = _find_layer(ds, created)
            if index >= 0:
                ds.DeleteLayer(index)
        ds = None
    return created


def _qvariant_name(type_id):
    """The name of a type of QVariant (int, double, QDate...)."""
    from qgis.PyQt.QtCore import QVariant

    try:
        return QVariant.typeToName(type_id) or ""
    except TypeError:
        return QVariant.typeToName(int(type_id)) or ""


def _set_geometry_type(ds, table, column, layer, multi, feedback=None):
    """
    The type of the geometry column of a table filled by export_layer, from
    the geometries written in it, not from the type that the layer gives (a
    polygon layer may hold lines): the type of its geometries when they are
    of one kind (POLYGON, or MULTIPOLYGON when some are Multi or the layer is
    Multi), else the column stays GEOMETRY. A table without geometry gets the
    type of the layer. multi: the number of Multi geometries, or None to count
    them in the table.
    """
    quoted_table, quoted_column = _quote(table), _quote(column)
    kinds = _rows(ds, f"SELECT DISTINCT ST_GeometryType({quoted_column}), ST_CoordDim({quoted_column}) "
                      f"FROM {quoted_table} WHERE {quoted_column} IS NOT NULL")
    # ST_GeometryType gives POLYGON, POLYGONZ, MULTIPOLYGONZM...: the dimension comes from ST_CoordDim
    types = {re.sub(r"(ZM|Z|M)$", "", str(kind).upper().replace(" ", ""))
             if re.match(r"^(MULTI)?(POINT|LINESTRING|POLYGON)(ZM|Z|M)$", str(kind).upper().replace(" ", ""))
             else str(kind).upper() for kind, _ in kinds}
    dimensions = {int(dimension or 2) for _, dimension in kinds}
    single_layer = not QgsWkbTypes.isMultiType(layer.wkbType())
    flat_types = {"POINT": QgsWkbTypes.Point, "LINESTRING": QgsWkbTypes.LineString, "POLYGON": QgsWkbTypes.Polygon}
    if not types:
        wkb_type, has_multi = layer.wkbType(), not single_layer
    else:
        bases = {t[len("MULTI"):] if t.startswith("MULTI") else t for t in types}
        base = next(iter(bases))
        if len(bases) > 1 or base not in flat_types or len(dimensions) > 1:
            if feedback is not None and hasattr(feedback, "pushInfo"):
                feedback.pushInfo(tr("{layer}: geometries of several types ({types}): the column {column} of "
                                     "the table {table} stays GEOMETRY").format(
                    layer=layer.name(), types=", ".join(sorted(types)), column=column, table=table))
            return
        wkb_type = flat_types[base]
        dimension = next(iter(dimensions))
        if dimension == 4 or (dimension == 3 and not (QgsWkbTypes.hasM(layer.wkbType())
                                                      and not QgsWkbTypes.hasZ(layer.wkbType()))):
            wkb_type = QgsWkbTypes.addZ(wkb_type)
        if dimension == 4 or (dimension == 3 and QgsWkbTypes.hasM(layer.wkbType())
                              and not QgsWkbTypes.hasZ(layer.wkbType())):
            wkb_type = QgsWkbTypes.addM(wkb_type)
        has_multi = not single_layer or any(t.startswith("MULTI") for t in types)
    name = _h2_geometry_type(wkb_type, has_multi)
    if name is None:
        return
    if name.startswith("MULTI"):
        # single geometries in a Multi column: made Multi
        _execute(ds, f"UPDATE {quoted_table} SET {quoted_column} = ST_Multi({quoted_column}) "
                     f"WHERE {quoted_column} IS NOT NULL AND ST_GeometryType({quoted_column}) NOT LIKE 'MULTI%'")
        if single_layer and types and feedback is not None and hasattr(feedback, "pushInfo"):
            if multi is None:
                multi = _count(ds, f"SELECT COUNT(*) FROM {quoted_table} WHERE ST_GeometryType({quoted_column}) "
                                   f"LIKE 'MULTI%'")
            if multi:
                feedback.pushInfo(tr("{layer}: {count} Multi geometries in a {type} layer: the table {table} "
                                     "is Multi, to hold them").format(
                    layer=layer.name(), count=multi, type=QgsWkbTypes.displayString(layer.wkbType()), table=table))
    srs = ds.GetLayerByName(table).GetSpatialRef()
    code = 0
    if srs is not None:
        srs.AutoIdentifyEPSG()
        code = int(srs.GetAuthorityCode(None) or 0)
    type_sql = f"GEOMETRY({name}, {code})" if code else f"GEOMETRY({name})"
    _execute(ds, f"ALTER TABLE {quoted_table} ALTER COLUMN {quoted_column} SET DATA TYPE {type_sql}")


def _rows(ds, sql):
    """The rows of a query, as tuples."""
    with _Errors() as errors:
        result = ds.ExecuteSQL(sql)
        if result is None:
            raise H2GISError(errors.text())
    try:
        count = result.GetLayerDefn().GetFieldCount()
        return [tuple(feature.GetField(i) for i in range(count)) for feature in result]
    finally:
        ds.ReleaseResultSet(result)


def _count(ds, sql):
    with _Errors() as errors:
        result = ds.ExecuteSQL(sql)
        if result is None:
            raise H2GISError(errors.text())
    try:
        feature = result.GetNextFeature()
        return int(feature.GetField(0) or 0) if feature is not None else 0
    finally:
        ds.ReleaseResultSet(result)


def _gdal_source(layer):
    """
    (file, layer name, filter) of a layer that GDAL can read itself: a layer
    of a file (ogr provider) without edits not saved; else None.
    """
    if layer.providerType() != "ogr" or layer.isModified():
        return None
    parts = layer.source().split("|")
    path = parts[0]
    if not os.path.isfile(path):
        return None
    name, subset = None, layer.subsetString().strip()
    for part in parts[1:]:
        if part.startswith("layername="):
            name = part[len("layername="):]
        elif part.startswith("layerid="):
            source = gdal.OpenEx(path, gdal.OF_VECTOR)
            if source is None:
                return None
            name = source.GetLayer(int(part[len("layerid="):])).GetName()
            source = None
        elif part.startswith("subset="):
            subset = part[len("subset="):].strip()
        else:
            return None  # an option (geometrytype=, option:...) that a plain copy would not keep
    if subset.upper().startswith("SELECT"):
        return None  # an SQL layer: read by QGIS
    if name is None:
        source = gdal.OpenEx(path, gdal.OF_VECTOR)
        if source is None or source.GetLayerCount() != 1:
            return None
        name = source.GetLayer(0).GetName()
        source = None
    return path, name, subset


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _execute(ds, sql):
    with _Errors() as errors:
        try:
            result = ds.ExecuteSQL(sql)
        except RuntimeError as error:
            raise H2GISError(errors.text() if errors.messages else str(error)) from error
        if errors.messages:
            raise H2GISError(errors.text())
    if result is not None:
        ds.ReleaseResultSet(result)


def _value(feature, i):
    if not feature.IsFieldSetAndNotNull(i):
        return None
    return feature.GetField(i)


class Session:
    """
    One connection to a database for the statements of a script, in their
    order (a SET is kept for the next ones). id is the H2 session of the
    connection, to stop its statement from another one with cancel_session().
    """

    def __init__(self, path, user=DEFAULT_USER, password="", *, extra=()):
        self.ds = open_database(path, user, password, update=True, extra=extra)
        self.id = None
        try:
            result = self.ds.ExecuteSQL("SELECT SESSION_ID() AS ID")
            if result is not None:
                try:
                    self.id = int(result.GetNextFeature().GetField(0))
                finally:
                    self.ds.ReleaseResultSet(result)
        except (RuntimeError, AttributeError, TypeError, ValueError):
            pass

    def execute(self, sql, limit=1000):
        """
        Run one SQL statement. A query gives {"columns": [...], "rows": [[...]],
        "more": True if it has more rows than the limit, "geometry": True if it
        has a geometry column}; another statement (CREATE, UPDATE...) gives None.
        Geometries are given as WKT.
        """
        sql = sql.strip().rstrip(";").strip()
        if not sql:
            raise H2GISError(tr("No SQL statement"))
        ds = self.ds
        with _Errors() as errors:
            try:
                result = ds.ExecuteSQL(sql)
            except RuntimeError as error:
                raise H2GISError(errors.text() if errors.messages else str(error)) from error
            if errors.messages:
                if result is not None:
                    ds.ReleaseResultSet(result)
                raise H2GISError(errors.text())
        if result is None:
            return None
        try:
            definition = result.GetLayerDefn()
            fields = definition.GetFieldCount()
            geometries = definition.GetGeomFieldCount()
            columns = [definition.GetFieldDefn(i).GetName() for i in range(fields)]
            columns += [definition.GetGeomFieldDefn(i).GetName() or "GEOMETRY" for i in range(geometries)]
            fid = result.GetFIDColumn()
            if fid and fid not in columns:
                columns.insert(0, fid)
            rows, more = [], False
            for feature in result:
                if len(rows) >= limit:
                    more = True
                    break
                row = [_value(feature, i) for i in range(fields)]
                for i in range(geometries):
                    geometry = feature.GetGeomFieldRef(i)
                    row.append(geometry.ExportToWkt() if geometry is not None else None)
                if fid and columns[0] == fid:
                    row.insert(0, feature.GetFID())
                rows.append(row)
            return {"columns": columns, "rows": rows, "more": more, "geometry": geometries > 0}
        finally:
            ds.ReleaseResultSet(result)

    def check_query(self, sql):
        """Raise an H2GISError if the query cannot be run (no row is read)."""
        sql = sql.strip().rstrip(";").strip()
        self.execute(f"SELECT * FROM ({sql}) AS QGIS_LAYER LIMIT 0", limit=0)

    def table(self, name):
        """The name of a table of the database as GDAL gives it (name or NAME), or None."""
        name = name.strip()
        if len(name) > 1 and name[0] == name[-1] == '"':
            name = name[1:-1].replace('""', '"')
        for candidate in (name, name.upper()):
            with _Errors():
                layer = self.ds.GetLayerByName(candidate)
            if layer is not None:
                return layer.GetName()
        return None

    def close(self):
        self.ds = None


def execute_sql(path, sql, user=DEFAULT_USER, password="", limit=1000, *, extra=()):
    """Run one SQL statement on its own connection (see Session.execute)."""
    session = Session(path, user, password, extra=extra)
    try:
        return session.execute(sql, limit)
    finally:
        session.close()


def cancel_session(path, session_id, user=DEFAULT_USER, password="", *, extra=()):
    """
    Stop the statement running in a session of the database (H2 CANCEL_SESSION,
    which needs the rights of an administrator). True if it was stopped.
    """
    ds = open_database(path, user, password, update=True, extra=extra)
    with _Errors() as errors:
        try:
            result = ds.ExecuteSQL(f"SELECT CANCEL_SESSION({int(session_id)}) AS C")
        except RuntimeError as error:
            raise H2GISError(errors.text() if errors.messages else str(error)) from error
        if result is None:
            raise H2GISError(errors.text())
    try:
        feature = result.GetNextFeature()
        return bool(feature.GetField(0)) if feature is not None else False
    finally:
        ds.ReleaseResultSet(result)


def is_canceled(error):
    """True for the error of a statement stopped by cancel_session()."""
    return "canceled" in str(error).lower() or "90107" in str(error) or "57014" in str(error)


def schema_names(path, user=DEFAULT_USER, password="", *, extra=()):
    """
    The names of a database for the completion of SQL, read in its
    INFORMATION_SCHEMA with one connection: {"tables": [(schema, table)],
    "columns": {(schema, table): [column]}, "column_types": {(schema, table,
    column): type of H2}, "functions": [name], "routines": {name: {"type":
    "FUNCTION" or "PROCEDURE", "remarks": description, "signatures":
    [((type of each parameter), type returned)], "source": Java class and
    method of the function}}}.
    """
    session = Session(path, user, password, extra=extra)
    try:
        def rows(sql):
            return session.execute(sql, limit=1000000)["rows"]

        tables = [tuple(r) for r in rows(
            "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA <> 'INFORMATION_SCHEMA'")]
        columns, column_types = {}, {}
        for schema, table, column, data_type in rows(
                "SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_SCHEMA <> 'INFORMATION_SCHEMA' ORDER BY ORDINAL_POSITION"):
            columns.setdefault((schema, table), []).append(column)
            column_types[(schema, table, column)] = data_type or ""
        parameters = {}
        for specific, data_type in rows("SELECT SPECIFIC_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.PARAMETERS "
                                        "ORDER BY SPECIFIC_NAME, ORDINAL_POSITION"):
            parameters.setdefault(specific, []).append(data_type or "")
        routines = {}
        for specific, name, kind, result, remarks, source in rows(
                "SELECT SPECIFIC_NAME, ROUTINE_NAME, ROUTINE_TYPE, DATA_TYPE, REMARKS, EXTERNAL_NAME "
                "FROM INFORMATION_SCHEMA.ROUTINES ORDER BY SPECIFIC_NAME"):
            routine = routines.setdefault(name, {"type": kind or "FUNCTION", "remarks": remarks or "",
                                                 "signatures": [], "source": source or ""})
            signature = (tuple(parameters.get(specific, [])), result or "")
            if signature not in routine["signatures"]:  # variants of the same types: once
                routine["signatures"].append(signature)
        return {"tables": tables, "columns": columns, "column_types": column_types,
                "functions": sorted(routines), "routines": routines}
    finally:
        session.close()


def database_info(path, user=DEFAULT_USER, password="", *, extra=()):
    """[(label, value)] about a database file, for the properties dialog."""
    import datetime

    info = [(N_("File"), path)]
    if os.path.exists(path):
        stat = os.stat(path)
        size = stat.st_size
        for unit in ("bytes", "KB", "MB", "GB", "TB"):
            if size < 1024 or unit == "TB":
                info.append((N_("Size"), f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"))
                break
            size /= 1024
        info.append((N_("Modified"), datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")))
        try:
            with open(path, "rb") as f:
                header = f.read(256).decode("ascii", "replace")
            values = dict(item.split(":", 1) for item in header.split(",") if ":" in item)
            if "created" in values:
                created = int(values["created"].strip(), 16) / 1000
                info.append((N_("Created"), datetime.datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M:%S")))
            if "format" in values:
                info.append((N_("Storage format"), f"H2 MVStore format {values['format'].strip()}"))
        except (OSError, ValueError):
            pass
        info.append((N_("Writable"), tr("yes") if os.access(path, os.W_OK) else tr("no (read-only file)")))
    else:
        info.append((N_("Status"), tr("file not found")))
        return info
    info.append((N_("User"), user or DEFAULT_USER))
    try:
        for label, sql in ((N_("H2 version"), "SELECT H2VERSION()"), (N_("H2GIS version"), "SELECT H2GISVERSION()")):
            try:
                result = execute_sql(path, sql, user, password, extra=extra)
                info.append((label, str(result["rows"][0][0]) if result and result["rows"] else "?"))
            except H2GISError:
                pass
        tables = list_tables(path, user, password, extra=extra)
        spatial = sum(1 for _, g in tables if g != ogr.wkbNone)
        info.append((N_("Tables"), tr("{count} ({spatial} with geometry)").format(count=len(tables), spatial=spatial)))
    except H2GISError as error:
        info.append((N_("Database"), tr("cannot be opened: {error}").format(error=error)))
    return info


# Connections of the Browser, saved in the QGIS settings. A password is kept
# in the authentication database of QGIS (encrypted), never in the settings.

# Open options of a connection: AUTO_SERVER (share the database with other
# programs), SCHEMA (schemas listed, a SQL LIKE pattern), LIST_ALL_TABLES
DEFAULT_OPTIONS = {"auto_server": True, "schema": "", "list_all_tables": True}


def _bool(value):
    return value if isinstance(value, bool) else str(value).lower() in ("true", "1", "yes")


class Connection:
    def __init__(self, name, path, user=DEFAULT_USER, authcfg="", options=None):
        self.name = name
        self.path = path
        self.user = user or DEFAULT_USER
        self.authcfg = authcfg or ""
        self.options = dict(DEFAULT_OPTIONS, **(options or {}))

    def extra(self):
        """The open options of the driver, besides USER and PASSWORD."""
        extra = []
        if self.options["auto_server"]:
            extra.append("AUTO_SERVER=YES")
        if self.options["schema"]:
            extra.append(f"SCHEMA={self.options['schema']}")
        if not self.options["list_all_tables"]:
            extra.append("LIST_ALL_TABLES=NO")
        return extra

    def account(self):
        """Keyword arguments of the functions of this module: user, password, extra."""
        user, password = self.credentials()
        return {"user": user, "password": password, "extra": self.extra()}

    def password(self):
        if not self.authcfg:
            return ""
        config = QgsAuthMethodConfig()
        QgsApplication.authManager().loadAuthenticationConfig(self.authcfg, config, True)
        return config.config("password", "")

    def credentials(self):
        return self.user, self.password()

    def uri(self, table):
        return layer_uri(self.path, table, **self.account())


def connections():
    settings = QgsSettings()
    settings.beginGroup(SETTINGS)
    names = settings.childGroups()
    settings.endGroup()
    result = []
    for name in sorted(names, key=str.lower):
        key = f"{SETTINGS}/{name}"
        options = {
            "auto_server": _bool(settings.value(f"{key}/autoServer", DEFAULT_OPTIONS["auto_server"])),
            "schema": settings.value(f"{key}/schema", "") or "",
            "list_all_tables": _bool(settings.value(f"{key}/listAllTables", True)),
        }
        result.append(Connection(name, settings.value(f"{key}/path", ""),
                                 settings.value(f"{key}/user", DEFAULT_USER),
                                 settings.value(f"{key}/authcfg", ""), options))
    return result


def connection(name):
    for c in connections():
        if c.name == name:
            return c
    return None


def connection_for_path(path):
    path = os.path.normcase(os.path.abspath(path))
    for c in connections():
        if os.path.normcase(os.path.abspath(c.path)) == path:
            return c
    return None


def unique_connection_name(path):
    base = os.path.basename(path)
    if base.lower().endswith(EXTENSION):
        base = base[:-len(EXTENSION)]
    names = {c.name for c in connections()}
    name, i = base, 2
    while name in names:
        name, i = f"{base} ({i})", i + 1
    return name


def save_connection(name, path, user=DEFAULT_USER, password="", options=None):
    """Save (or replace) a connection; the password goes to the auth database."""
    previous = connection(name)
    if options is None:
        options = previous.options if previous else dict(DEFAULT_OPTIONS)
    options = dict(DEFAULT_OPTIONS, **options)
    authcfg = previous.authcfg if previous else ""
    manager = QgsApplication.authManager()
    if password:
        config = QgsAuthMethodConfig("Basic")
        if authcfg:
            manager.loadAuthenticationConfig(authcfg, config, True)
        config.setMethod("Basic")
        config.setName(f"H2GIS {name}")
        config.setConfig("username", user)
        config.setConfig("password", password)
        if authcfg:
            config.setId(authcfg)
            ok = manager.updateAuthenticationConfig(config)
        else:
            ok = manager.storeAuthenticationConfig(config)
            if isinstance(ok, tuple):  # QGIS >= 3.34: (ok, config)
                ok, config = ok
            authcfg = config.id()
        if not ok:
            raise H2GISError(tr("Cannot save the password in the authentication database of QGIS"))
    elif authcfg:
        manager.removeAuthenticationConfig(authcfg)
        authcfg = ""
    settings = QgsSettings()
    key = f"{SETTINGS}/{name}"
    settings.setValue(f"{key}/path", path)
    settings.setValue(f"{key}/user", user or DEFAULT_USER)
    settings.setValue(f"{key}/authcfg", authcfg)
    settings.setValue(f"{key}/autoServer", bool(options["auto_server"]))
    settings.setValue(f"{key}/schema", options["schema"] or "")
    settings.setValue(f"{key}/listAllTables", bool(options["list_all_tables"]))
    return Connection(name, path, user, authcfg, options)


def remove_connection(name):
    """Remove a connection (not the database file)."""
    previous = connection(name)
    if previous and previous.authcfg:
        QgsApplication.authManager().removeAuthenticationConfig(previous.authcfg)
    settings = QgsSettings()
    settings.remove(f"{SETTINGS}/{name}")
