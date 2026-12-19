"""
The H2GIS driver for GDAL, installed and loaded by the plugin.

The driver is a GDAL plugin built for one GDAL version (major.minor): the
plugin downloads the zip of the GDAL version of QGIS from the release of
h2gis-gdal it belongs to (install_h2gis_driver.py, copied into the plugin
when it is built), installs it in the QGIS profile and registers it in the
running GDAL. GDAL_DRIVER_PATH is also set, for the GDAL programs started by
QGIS (Processing) and the next starts of QGIS.

This code is part of the H2GIS project, LGPL 3.0.
"""

import os

from osgeo import gdal
from qgis.core import Qgis, QgsApplication, QgsMessageLog, QgsTask
from qgis.PyQt.QtWidgets import QPushButton

from . import install_h2gis_driver as installer
from .i18n import tr

TAG = "H2GIS"
RELEASE_FILE = "RELEASE"


def log(message, level=Qgis.Info):
    QgsMessageLog.logMessage(message, TAG, level)


class DriverManager:
    def __init__(self, iface, release):
        self.iface = iface
        self.release = release  # tag of h2gis-gdal, or "latest"
        self.task = None
        self.offer = None
        self.on_loaded = []

    @staticmethod
    def available():
        return gdal.GetDriverByName("H2GIS") is not None

    @staticmethod
    def gdal_version():
        return installer.gdal_version()

    def destination(self):
        return installer.default_destination(self.gdal_version())

    def plugin_path(self):
        return os.path.join(self.destination(), installer.plugin_file_name())

    def installed_release(self):
        try:
            with open(os.path.join(self.destination(), RELEASE_FILE)) as f:
                return f.read().strip()
        except OSError:
            return None

    def _configure_environment(self):
        destination = self.destination()
        os.environ["GDAL_DRIVER_PATH"] = destination
        gdal.SetConfigOption("GDAL_DRIVER_PATH", destination)
        try:
            installer.configure_qgis(destination)
        except Exception as error:  # settings of QGIS: not essential
            log(f"Cannot set GDAL_DRIVER_PATH in the QGIS settings: {error}", Qgis.Warning)

    def load(self):
        """Register the installed driver; True if the driver is available."""
        if not self.available() and os.path.exists(self.plugin_path()):
            try:
                installer.register(self.plugin_path())
            except (OSError, RuntimeError, AttributeError) as error:
                log(f"Cannot load the H2GIS driver {self.plugin_path()}: {error}", Qgis.Critical)
                return False
        if self.available():
            self._configure_environment()
            for callback in self.on_loaded:
                callback()
            return True
        return False

    def check(self):
        """At start: load the driver, or offer to install or update it."""
        loaded = self.load()
        installed = self.installed_release()
        if not loaded:
            self._offer(tr("The H2GIS driver for GDAL {version} is not installed.").format(
                version=self.gdal_version()), tr("Install"), Qgis.Warning)
        elif self.release != "latest" and installed and installed != self.release:
            self._offer(tr("The H2GIS driver {installed} is installed; the plugin comes with {release}.").format(
                installed=installed, release=self.release), tr("Update"), Qgis.Info)

    def _offer(self, text, button_text, level):
        bar = self.iface.messageBar()
        widget = bar.createMessage("H2GIS", text)
        button = QPushButton(button_text)
        button.clicked.connect(self.install)
        widget.layout().addWidget(button)
        self.offer = bar.pushWidget(widget, level)

    def _close_offer(self):
        if self.offer is not None:
            try:
                self.iface.messageBar().popWidget(self.offer)
            except RuntimeError:  # already closed by the user
                pass
            self.offer = None

    def install(self, on_done=None):
        """Download and install the driver in a background task."""
        if self.task is not None:
            return
        self._close_offer()
        version = self.gdal_version()
        name = installer.zip_name(version)
        destination = self.destination()
        release = self.release
        was_loaded = self.available()

        def run(task):
            data = installer.read_zip(name, None, release)
            if task.isCanceled():
                return None
            installer.extract(data, destination)
            tag = release
            if tag == "latest":
                try:
                    tag = installer.latest_release()
                except RuntimeError:
                    pass
            with open(os.path.join(destination, RELEASE_FILE), "w") as f:
                f.write(tag + "\n")
            return tag

        def finished(exception, tag=None):
            self.task = None
            bar = self.iface.messageBar()
            bar.clearWidgets()  # the message "Downloading..."
            driver = "" if tag in (None, "latest") else f" {tag}"
            if exception is not None:
                log(f"Installation of the H2GIS driver failed: {exception}", Qgis.Critical)
                bar.pushCritical("H2GIS", tr("The driver could not be installed: {error}").format(error=exception))
            elif tag is not None:
                log(f"H2GIS driver {tag} installed in {destination}")
                if was_loaded:
                    bar.pushSuccess("H2GIS", tr("The H2GIS driver{version} is installed: restart QGIS to use it.").format(
                        version=driver))
                elif self.load():
                    bar.pushSuccess("H2GIS", tr("The H2GIS driver{version} is installed: H2GIS databases can be "
                                                "opened.").format(version=driver))
                else:
                    bar.pushCritical("H2GIS", tr("The driver was installed but GDAL refused it: "
                                                 "see the H2GIS messages of the log."))
            if on_done is not None:
                on_done(exception is None and tag is not None)

        self.task = QgsTask.fromFunction(tr("Installing the H2GIS driver for GDAL {version}").format(version=version),
                                         run, on_finished=finished)
        QgsApplication.taskManager().addTask(self.task)
        self.iface.messageBar().pushInfo("H2GIS", tr("Downloading the H2GIS driver for GDAL {version}...").format(
            version=version))
