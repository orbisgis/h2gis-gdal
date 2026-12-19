"""
Translations of the H2GIS plugin for QGIS.

    python qgis-plugin/translations.py update [fr de ...]   # texts of the code -> i18n/h2gis_<lang>.ts
    python qgis-plugin/translations.py compile             # i18n/*.ts -> i18n/*.qm (Qt lrelease)

update reads the texts given to tr() and N_() in the code of the plugin, and
adds the new ones to the .ts files (unfinished), keeping the translations
already done; the texts no longer in the code are marked vanished. Translate
the .ts files with Qt Linguist (or any text editor), then compile them: the
plugin loads i18n/h2gis_<language of QGIS>.qm. The .qm files are committed,
so that a plugin built without lrelease is translated too.
"""

import ast
import glob
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.join(HERE, "h2gis")
I18N = os.path.join(PLUGIN, "i18n")
CONTEXT = "H2GIS"
SKIP = {"install_h2gis_driver.py"}  # not translated: shared with the installation script


def extract():
    """{text: [(file, line)]} of the tr() and N_() calls, in the order of the code."""
    texts = {}
    for path in sorted(glob.glob(os.path.join(PLUGIN, "*.py"))):
        if os.path.basename(path) in SKIP:
            continue
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), path)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in ("tr", "N_") and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                texts.setdefault(node.args[0].value, []).append((os.path.basename(path), node.lineno))
    return dict(sorted(texts.items(), key=lambda item: (item[1][0][0], item[1][0][1])))


def read_ts(path):
    """{source: (translation, type)} of a .ts file."""
    if not os.path.exists(path):
        return {}
    result = {}
    for message in ET.parse(path).getroot().iter("message"):
        source = message.findtext("source") or ""
        translation = message.find("translation")
        text = translation.text or "" if translation is not None else ""
        kind = translation.get("type", "") if translation is not None else "unfinished"
        result[source] = (text, kind)
    return result


def write_ts(path, language, texts, previous):
    root = ET.Element("TS", version="2.1", language=language)
    context = ET.SubElement(root, "context")
    ET.SubElement(context, "name").text = CONTEXT
    for source, locations in texts.items():
        message = ET.SubElement(context, "message")
        for file, line in locations:
            ET.SubElement(message, "location", filename=f"../{file}", line=str(line))
        ET.SubElement(message, "source").text = source
        text, kind = previous.get(source, ("", "unfinished"))
        translation = ET.SubElement(message, "translation")
        if kind in ("vanished", "obsolete"):
            kind = "" if text else "unfinished"  # back in the code
        if kind:
            translation.set("type", kind)
        translation.text = text
    for source, (text, kind) in previous.items():  # no longer in the code: kept for later
        if source not in texts and text:
            message = ET.SubElement(context, "message")
            ET.SubElement(message, "source").text = source
            ET.SubElement(message, "translation", type="vanished").text = text
    ET.indent(root, space="    ")
    with open(path, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS>\n')
        f.write(ET.tostring(root, encoding="unicode"))
        f.write("\n")


def update(languages):
    os.makedirs(I18N, exist_ok=True)
    texts = extract()
    paths = {os.path.basename(p)[6:-3]: p for p in glob.glob(os.path.join(I18N, "h2gis_*.ts"))}
    for language in languages:
        paths.setdefault(language, os.path.join(I18N, f"h2gis_{language}.ts"))
    for language, path in sorted(paths.items()):
        previous = read_ts(path)
        write_ts(path, language, texts, previous)
        done = sum(1 for t in texts if previous.get(t, ("", "unfinished"))[1] == "" and previous[t][0])
        print(f"{path}: {len(texts)} texts, {done} translated")


def lrelease():
    for name in ("lrelease", "lrelease-qt5", "lrelease-qt6", "/usr/lib/qt5/bin/lrelease"):
        path = shutil.which(name) or (name if os.path.isfile(name) else None)
        if path:
            return path
    return None


def compile_all(required=True):
    """Compile the .ts files to .qm; without lrelease, keep the committed .qm."""
    tool = lrelease()
    if tool is None:
        if required:
            sys.exit("lrelease not found: install the Qt tools (qttools5-dev-tools, qt5-tools...)")
        print("lrelease not found: the committed .qm files are used")
        return
    for path in sorted(glob.glob(os.path.join(I18N, "h2gis_*.ts"))):
        subprocess.run([tool, "-silent", path, "-qm", path[:-3] + ".qm"], check=True)
        print(f"{path[:-3]}.qm")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("update", "compile"):
        sys.exit(__doc__)
    if sys.argv[1] == "update":
        update(sys.argv[2:])
    else:
        compile_all()


if __name__ == "__main__":
    main()
