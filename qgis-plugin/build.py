"""
Builds the zip of the H2GIS plugin for QGIS (Plugins > Install from ZIP, or
plugins.qgis.org).

    python qgis-plugin/build.py [--release v1.1.0] [--output dist] [--plugins-xml [--experimental]]

The zip holds the folder h2gis/ with install_h2gis_driver.py (the
installation of the driver, shared with the script of the releases), the
LICENSE of h2gis-gdal (LGPL-3.0, the license of the plugin) and the
release of h2gis-gdal whose driver the plugin installs: the given tag (the
version of the plugin is the tag without its v), or "latest" by default (the
most recent release, for a build of a branch).

--plugins-xml also writes plugins.xml, a QGIS plugin repository of this
release (Plugins > Manage and Install Plugins > Settings > Add a repository):
QGIS then lists the plugin and offers its updates. --experimental marks it
experimental (a pre-release): QGIS shows it only with "Show also experimental
plugins".
"""

import argparse
import configparser
import datetime
import os
import re
import zipfile
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "qgis-plugin", "h2gis")
INSTALLER = os.path.join(ROOT, ".github", "scripts", "install_h2gis_driver.py")
LICENSE = os.path.join(ROOT, "LICENSE")


def build(release, output):
    import translations

    # i18n/*.ts -> i18n/*.qm with Qt lrelease, or the committed .qm without it
    translations.compile_all(required=False)
    version = release[1:] if re.match(r"^v\d", release) else "0.0.0"
    os.makedirs(output, exist_ok=True)
    name = os.path.join(output, "h2gis-qgis-plugin.zip")
    with zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED) as archive:
        for folder, dirs, files in os.walk(PLUGIN):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for file in sorted(files):
                if file.endswith((".pyc", ".ts")):  # the .qm of the .ts are in the zip
                    continue
                path = os.path.join(folder, file)
                arcname = os.path.join("h2gis", os.path.relpath(path, PLUGIN))
                if file == "metadata.txt":
                    with open(path, encoding="utf-8") as f:
                        text = re.sub(r"(?m)^version=.*$", f"version={version}", f.read())
                    archive.writestr(arcname, text)
                else:
                    archive.write(path, arcname)
        archive.write(INSTALLER, "h2gis/install_h2gis_driver.py")
        archive.write(LICENSE, "h2gis/LICENSE")
        archive.writestr("h2gis/RELEASE", release + "\n")
    print(f"{name}: version {version}, driver of the release {release}")
    return name


REPOSITORY = "orbisgis/h2gis-gdal"


def plugins_xml(release, output, experimental=False, repository=REPOSITORY):
    """plugins.xml of a release: a QGIS plugin repository with this plugin."""
    config = configparser.ConfigParser(interpolation=None)
    config.read(os.path.join(PLUGIN, "metadata.txt"), encoding="utf-8")
    meta = config["general"]
    version = release[1:] if re.match(r"^v\d", release) else "0.0.0"
    base = f"https://github.com/{repository}/releases/download/{release}"
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    minimum = meta.get("qgisMinimumVersion", "3.22")

    def element(tag, value, cdata=False):
        text = f"<![CDATA[{value}]]>" if cdata else escape(str(value))
        return f"    <{tag}>{text}</{tag}>"

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<plugins>",
        f'  <pyqgis_plugin name="{escape(meta["name"])}" version="{version}">',
        element("description", meta["description"], True),
        element("about", meta.get("about", ""), True),
        element("version", version),
        element("qgis_minimum_version", minimum),
        element("qgis_maximum_version", meta.get("qgisMaximumVersion", minimum.split(".")[0] + ".99")),
        element("homepage", meta.get("homepage", "")),
        # QGIS takes the id of the plugin from the file name, before the
        # first dot: "h2gis", the folder of the plugin, so that the
        # installed plugin gets the updates
        element("file_name", f"h2gis.{version}.zip"),
        element("icon", f"https://raw.githubusercontent.com/{repository}/{release}/qgis-plugin/h2gis/icon.png"),
        element("author_name", meta.get("author", "")),
        element("download_url", f"{base}/h2gis-qgis-plugin.zip"),
        element("uploaded_by", meta.get("author", "")),
        element("create_date", now),
        element("update_date", now),
        element("experimental", "True" if experimental else "False"),
        element("deprecated", "False"),
        element("tracker", meta.get("tracker", "")),
        element("repository", meta.get("repository", "")),
        element("tags", meta.get("tags", "")),
        element("downloads", "0"),
        element("average_vote", "0"),
        element("rating_votes", "0"),
        element("external_dependencies", ""),
        element("server", "False"),
        "  </pyqgis_plugin>",
        "</plugins>",
        "",
    ]
    path = os.path.join(output, "plugins.xml")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"{path}: {meta['name']} {version}{' (experimental)' if experimental else ''}")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--release", default="latest", help='tag of h2gis-gdal (v1.1.0), or "latest"')
    parser.add_argument("--output", default=os.path.join(ROOT, "dist"))
    parser.add_argument("--plugins-xml", action="store_true", help="also write plugins.xml")
    parser.add_argument("--experimental", action="store_true", help="plugins.xml: an experimental version")
    parser.add_argument("--repository", default=REPOSITORY, help="GitHub repository of the releases")
    args = parser.parse_args()
    release = args.release
    if re.match(r"^\d", release):
        release = "v" + release
    build(release, args.output)
    if args.plugins_xml:
        if release == "latest":
            parser.error("--plugins-xml needs --release: the zip of a release")
        plugins_xml(release, args.output, args.experimental, args.repository)


if __name__ == "__main__":
    main()
