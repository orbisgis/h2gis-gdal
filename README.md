# H2GIS driver for GDAL/OGR

A GDAL/OGR vector driver for [H2GIS](https://www.h2gis.org) databases
(`.mv.db` files), built as a plugin outside of the GDAL distribution.
It uses the H2GIS native library (GraalVM native image / Mandrel).

## Requirements

- GDAL with its development files (headers and CMake config). The plugin must
  be built for the GDAL version it is loaded by: the GDAL C++ ABI changes
  between minor versions.
- The H2GIS native library, C API version 3 or later: `h2gis.so`,
  `h2gis.dylib` or `h2gis.dll`. It is loaded at run time and is not needed to
  build the driver. An older library is refused with a message.

## Binaries

The GitHub Actions workflow (`.github/workflows/build.yml`) builds the plugin
for two GDAL versions on all platforms, the latest stable one and the one of
the QGIS LTR, and on Linux also for the GDAL of the LTS distributions (the
versions are set at the top of the workflow). It attaches the binaries to a
GitHub release on a `v*` tag:

| Binary | For |
|---|---|
| `ogr_H2GIS-linux-x86_64-gdal3.4.so`, `3.8`, `3.10`, `3.12`, `3.13` | Any Linux distribution with this GDAL version (Ubuntu 22.04: 3.4, Ubuntu 24.04: 3.8, Debian 13: 3.10...), and conda-forge on Linux |
| `ogr_H2GIS-windows-osgeo4w-gdal*.dll` | QGIS and QGIS LTR for Windows (OSGeo4W, standalone installers) |
| `ogr_H2GIS-conda-macos-arm64-gdal*.so`, `ogr_H2GIS-conda-windows-gdal*.dll` | QGIS installed with conda-forge |

The Linux binaries are built against the GDAL headers of conda-forge, on an
old distribution: they only depend on `libgdal.so.<N>`, whose name is set by
GDAL and is the same in every distribution, and on an old glibc. The workflow
checks them in the GDAL of several distributions.

Take the binary of the GDAL version of your QGIS (*Help > About*), rename it
`ogr_H2GIS.so` (`ogr_H2GIS.dll` on Windows) and put it in the `GDAL_DRIVER_PATH`
directory, with the H2GIS native library next to it. A plugin built for
another GDAL version is refused with a message: for another GDAL version,
build the plugin (below), it compiles with GDAL 3.4 to 3.13.

The H2GIS native library does not depend on GDAL: one `h2gis.so` for Linux,
one `h2gis.dll` for Windows, one `h2gis.dylib` per macOS processor.

The official QGIS application for macOS ships its own GDAL build is not covered yet.

## Version

This driver is linked to a specific version of the H2 database: the H2GIS
native library embeds one version of H2GIS, of H2 and of JTS (e.g. H2 2.6.260 for
H2GIS 2.2.7). H2 2.6.260 reads the databases written by H2 2.5.252 (H2GIS 2.2.6).

`ogrinfo` shows the versions of the library in the metadata of a database
(`JTS_VERSION` with a library of C API version 4 or later):

```
Metadata:
  H2GIS_VERSION=2.2.7
  H2_VERSION=2.6.260
  JTS_VERSION=1.20.0
```

### A database that does not open

If a database does not open, it may have been written by another version of
H2: H2 does not read the files of some other versions. The driver says so in
its error message, for example with a database written by H2 2.4.240 and opened
with H2GIS 2.2.6 (H2 2.5.252):

```
ERROR 4: H2GIS: cannot open the database: Failed to open H2 connection:
File corrupted while reading record: "mydb.mv.db". Possible solution: use the
recovery tool [90030-252] The database may have been written by another version
of H2 than the one of the H2GIS native library (H2 2.5.252) ...
```

To solve this issue, the database must be opened with the version of H2 that wrote
it, which needs Java and the H2 jar of this version.

**1. Close the database cleanly with its own version of H2.** A database that
was not closed cleanly (a process killed, a crash) keeps rows in the state of
their transaction, and newer versions of H2 store them differently. Opening
and closing it once with its own version is often enough:

```bash
java -cp h2-2.4.240.jar org.h2.tools.Shell -url jdbc:h2:/path/to/mydb -user sa -sql "SELECT H2VERSION()"
ogrinfo -ro mydb.mv.db
```

**2. Otherwise, migrate the tables in SQL.** Export the tables with the old
version of H2, then import them in a new database created by the driver:

```bash
# List the tables of the old database
java -cp h2-2.4.240.jar org.h2.tools.Shell -url jdbc:h2:/path/to/mydb -user sa -sql "SHOW TABLES"
# Export the tables (data, indexes and constraints) in an SQL script.
# TABLE: only these tables, not SPATIAL_REF_SYS that the new database already has
java -cp h2-2.4.240.jar org.h2.tools.Script -url jdbc:h2:/path/to/mydb -user sa \
     -script dump.sql -options TABLE BUILDINGS,ROADS
# Remove the H2GIS functions from the script: the new database already has them
grep -v -E '^CREATE FORCE (ALIAS|AGGREGATE) ' dump.sql > tables.sql
# Create the new database and run the script in it
ogrinfo -oo CREATE_IF_MISSING=YES newdb.mv.db -sql "RUNSCRIPT FROM 'tables.sql'"
ogrinfo -ro newdb.mv.db
```

On Windows, replace the `grep` command by
`findstr /v /b /c:"CREATE FORCE ALIAS " /c:"CREATE FORCE AGGREGATE " dump.sql > tables.sql`.

[H2MigrationTool](https://github.com/manticore-projects/H2MigrationTool) is
another way to migrate a database between versions of H2.



## Build

```sh
# Go to the root of the repository
cd ../../h2gis-gdal
# Delete the folder that contains the build of the h2gis-gdal lib
rm -rf build
# Prepare the compilation
# -S .        sources in the current directory (where CMakeLists.txt is)
# -B build    build files and result in build/, created if needed
# -DCMAKE_BUILD_TYPE=Release  optimized build, without debug information 
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
# Run the compilation. It produces the ogr_H2GIS.so lib in build folder
cmake --build build
```

If CMake finds another GDAL than the one QGIS uses, give its prefix:
`-DCMAKE_PREFIX_PATH=$(gdal-config --prefix)`, or `$CONDA_PREFIX` in a conda
environment. This produces `build/ogr_H2GIS.so` (`ogr_H2GIS.dll` on Windows).

### Run H2GIS driver and tests from the root folder 
```sh
# Go to the root of the repository
# Download the H2GIS native library for Linux next to the plugin.
# H2GIS_NATIVE_URL: the GitHub release of H2GIS to download it from
#   (a version, e.g. .../download/v2.2.7; or graalvm-snapshot: the latest build of master).
# The script downloads the library (h2gis-linux-x86_64.so) and the SHA256SUMS of the
# release, checks the checksum, and saves the library as build/h2gis.so: the name and
# the place where the plugin looks for it.
H2GIS_NATIVE_URL=https://github.com/orbisgis/H2GIS/releases/download/v2.2.7 \
  bash .github/scripts/download-h2gis.sh h2gis-linux-x86_64.so build/h2gis.so
export GDAL_DRIVER_PATH=$PWD/build
ogrinfo -ro /tmp/migisdb.mv.db
bash tests/smoke_test.sh
```

## QGIS plugin

![The H2GIS plugin in QGIS](docs/images/qgis_plugin.png)


The H2GIS plugin for QGIS (`qgis-plugin/`, QGIS 3.22 or later) is the easiest
way to use H2GIS databases in QGIS. Each release has it as
`h2gis-qgis-plugin.zip`, and a QGIS plugin repository, `plugins.xml`, so that
QGIS lists the plugin and offers its updates:

1. *Plugins > Manage and Install Plugins > Settings*, *Plugin Repositories >
   Add…*, with the URL
   `https://github.com/orbisgis/h2gis-gdal/releases/latest/download/plugins.xml`
   (the last release; for a pre-release, the URL of its own `plugins.xml`,
   `…/releases/download/<tag>/plugins.xml`, and *Show also experimental
   plugins*, as a pre-release is experimental);
2. *All* tab: search *H2GIS*, *Install Plugin*.

Without the repository, install the zip with *Install from ZIP* (no updates).

The plugin then:

- downloads and installs the driver of its release for the GDAL version of
  QGIS, in the QGIS profile (a message offers it at the first start, or
  *Database > H2GIS > Install or Update the H2GIS Driver*), and loads it at
  each start;
- adds *Layer > Create Layer > New H2GIS Layer…*. It offers the following features : 
  table (name, geometry type, CRS, fields) in a new or existing database,
  with its user and password, added to the project;
- adds an *H2GIS* entry to the Browser: the databases (connections, whose
  passwords are kept in the authentication database of QGIS), their tables
  and the columns of the tables, with context menus: new database, add an
  existing database, 
- *Execute SQL…* (the *H2GIS — SQL* panel: the database,
  an SQL editor with line numbers, scripts opened from and saved to .sql
  files, the result as a table; a script runs in a task of QGIS, its
  running statement marked in the editor, and *Stop* cancels it; tables and
  columns dragged from the Browser give their names to the editor; 
- *Format* (Ctrl+Shift+F) formats the SQL with sqlparse, shipped in `h2gis/ext`), 
- *Show in Files*, *File Properties…* (size, dates, H2
  and H2GIS versions, tables), database account, new table, delete a table,
  add a column, delete a column. Layers dropped on a database are copied
  into it;
*Export to H2GIS…* to the context menu of the vector layers, and the
  Processing algorithm *H2GIS > Export layers to an H2GIS database*.

*Database Account…* sets the user, the password and the open options of a
database: *Share the database with other programs* (`AUTO_SERVER`, on by
default: other programs using `AUTO_SERVER` too can open the database while
QGIS has it open, and the others are refused), the schemas listed (`SCHEMA`)
and the tables without geometry (`LIST_ALL_TABLES`). They are used by the
Browser, the dialogs and the layers.

The password of a database protected by one is written in the source of its
layers, so in the projects that use them.

To build the zip of a branch: `python3 qgis-plugin/build.py` (`dist/`).

The plugin follows the language of QGIS: its texts are translated in
`qgis-plugin/h2gis/i18n/h2gis_<language>.ts` (French for now). After a change
of the texts of the code, or to add a language (`de`, `es`...):

```sh
python3 qgis-plugin/translations.py update [de]   # the texts of the code -> the .ts files
# translate the .ts files (Qt Linguist, or a text editor), then:
python3 qgis-plugin/translations.py compile       # .ts -> .qm (Qt lrelease)
```

Commit the `.ts` and `.qm` files. `build.py` compiles them again when
`lrelease` is installed.

## Auto install

GDAL loads the plugins of the directories listed in `GDAL_DRIVER_PATH`. The
native library is searched in the `H2GIS_LIBRARY` configuration option, then
next to the plugin, then in the default library path.

A python script is provided to automatically install the last release of the H2GIS GDAL driver.
To check the releases go to https://github.com/orbisgis/h2gis-gdal/releases

```sh
# Go to the scripts folder. Run one of the following commands.
# Note : You can also download and run this script alone.
python3 install_h2gis_driver.py                    # Install the most recent release
python3 install_h2gis_driver.py --release v0.0.1   # Install a specific release
python3 install_h2gis_driver.py --dest DIR         # Install into another directory
python3 install_h2gis_driver.py --uninstall        # Uninstall the driver
```

## Use

```sh
ogrinfo --formats | grep H2GIS # Check driver

# Create an empty database
ogrinfo -oo CREATE_IF_MISSING=YES empty.mv.db

# List tables
ogrinfo -ro mydb.mv.db 
# Import a file
ogr2ogr -f GeoJSON roads.geojson mydb.mv.db ROADS
# Update a table
ogr2ogr -update -append mydb.mv.db roads.geojson -nln ROADS
```

A database can also be opened with the `H2GIS:` prefix, without extension:
`ogrinfo H2GIS:/path/to/mydb`.

An existing database is opened without ever creating one: a typo in the path
gives an error, not an empty database. A database without the H2GIS functions
is refused, so an H2 database is never converted. To create an empty
database, use the open option `CREATE_IF_MISSING=YES`: it gets the H2GIS
functions (about 11 MB, mostly `SPATIAL_REF_SYS`), `USER` and `PASSWORD`
become its administrator, and its directory must exist.

### SQL

SQL statements are run by H2, with all the H2GIS functions, like the
PostgreSQL driver does with PostgreSQL:

```sh
ogrinfo -ro mydb.mv.db -sql "SELECT TYPE, COUNT(*) AS N FROM BUILDING GROUP BY TYPE"
ogr2ogr -f GPKG zones.gpkg mydb.mv.db -nln ZONES \
  -sql "SELECT ID, ST_Buffer(THE_GEOM, 10) AS ZONE FROM ROADS"
ogrinfo mydb.mv.db -sql "CREATE TABLE BIG AS SELECT * FROM BUILDING WHERE ST_Area(THE_GEOM) > 500"
```

### Open options

| Option | Default | Description |
|---|---|---|
| `USER` | `sa` | User name |
| `PASSWORD` | empty | Password |
| `SCHEMA` | all | Schemas to list, as a SQL `LIKE` pattern (case sensitive) |
| `LIST_ALL_TABLES` | `YES` | Also list the tables without geometry |
| `CREATE_IF_MISSING` | `NO` | Create an empty H2GIS database when the file does not exist |
| `AUTO_SERVER` | `NO` | Share the database with other processes (H2 automatic mixed mode) |

### Sharing a database between processes

H2 locks the database file: a database opened by a process (QGIS, a Java
application) cannot be opened by another one. With `-oo AUTO_SERVER=YES`
(`;AUTO_SERVER=TRUE` in the JDBC URL of a Java application), the first process
that opens the database serves it to the others, over a local TCP port chosen
by H2 and written in the `.lock.db` file; when it closes the database, another
one takes over. Nothing has to be started: every process uses the option.

```sh
ogrinfo -ro -oo AUTO_SERVER=YES mydb.mv.db
ogr2ogr -update -append -doo AUTO_SERVER=YES mydb.mv.db roads.geojson -nln ROADS
```

### Layer creation options

| Option | Default | Description |
|---|---|---|
| `GEOMETRY_NAME` | `THE_GEOM` | Name of the geometry column |
| `FID` | `FID` | Name of the FID column (`BIGINT` identity primary key). <br/>A field of the data with this name is refused: give the FID column another name |
| `SPATIAL_INDEX` | `YES` | Create a spatial index, when the dataset is closed |
| `LAUNDER` | `YES` | Names of the table and of its columns in upper case letters, digits and `_` |
| `OVERWRITE` | `NO` | Replace an existing table of the same name (refused if a view depends on it) |


### Layers from SQL scripts

In the SQL panel, some functions have been added to interact with QGIS.

```sql
CALL QGIS_ADD_LAYER(source [, name [, style [, group]]]);
CALL QGIS_REMOVE_LAYER(name [, group]);
CALL QGIS_ZOOM_TO(target [, group]);
```

- `QGIS_ADD_LAYER` transforms a query or table as a QGIS layer.

- `source`: a query (`SELECT ...`, a read-only layer run again when it is
  drawn) or the name of a table. `name`: the name of the layer (the table, or
  *Query*). `style`: a `.qml` file (the style of QGIS by default). `group`: the
  group of the layer, `'Analysis/Indicators'` for a group in a group, made if
  missing.
- Each argument is a string in quotes (`''` for a quote in it) or `NULL` for
  its default.
- The path of a style works on Linux, Windows and macOS: `/` or `\` as
  separator, `~`, `$VAR`, `${VAR}` or `%VAR%` (`'%USERPROFILE%\styles\grid.qml'`,
  `'~/styles/grid.qml'`), and a relative path (`'styles/grid.qml'`) from the
  folder of the `.sql` file of the script, else of the QGIS project: a script
  with its styles next to it runs on all systems.
- A layer of the same name in the same group, from the same database, is
  replaced: its source changes, its place and its style stay, so a script can
  be run again.
- `QGIS_REMOVE_LAYER` removes the layers of the name in the group, or in all
  the project without group; `CALL QGIS_REMOVE_LAYER(NULL, 'Analysis')` removes the
  group and its layers. Removing what is not there is not an error.
- `QGIS_ZOOM_TO` zooms the map to the layers of the name (in the group, or in
  all the project without group), to all the layers of a group
  (`CALL QGIS_ZOOM_TO(NULL, 'Analysis')`), or to the geometries of a query
  (`CALL QGIS_ZOOM_TO('SELECT THE_GEOM FROM TOWNS WHERE NAME = ''Vannes''')`).
  The extent is reprojected to the CRS of the map, with a margin; a single
  point centers the map. A layer or a group not found is an error; a query
  without geometry is a warning, the map does not move.
- The CRS of a layer is the SRID of its geometries (a computed geometry keeps
  it), reprojected by QGIS to the CRS of the map. A layer whose geometries
  have no SRID (0) is added with a warning, as it is drawn as if it were in
  the CRS of the map: `ST_SetSRID(THE_GEOM, 2154)` in the query fixes it.

```sql
CALL QGIS_ADD_LAYER('SELECT ID, THE_GEOM FROM GRID WHERE TYPE = ''A''', 'Cells A', NULL, 'Analysis/Indicators');
CALL QGIS_ADD_LAYER('GRID', NULL, '/home/me/grid.qml', 'Analysis');
CALL QGIS_ZOOM_TO('Cells A', 'Analysis/Indicators');
```

## License

This librairy and the QGIS plugin are distributed under LGPL 3.0.

The QGIS plugin integrates [sqlparse](https://github.com/andialbrecht/sqlparse), under the BSD 3-Clause license.