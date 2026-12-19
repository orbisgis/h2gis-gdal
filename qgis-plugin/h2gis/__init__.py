"""H2GIS plugin for QGIS: H2GIS databases (.mv.db) with the H2GIS driver for GDAL."""


def classFactory(iface):
    from .plugin import H2GISPlugin

    return H2GISPlugin(iface)
