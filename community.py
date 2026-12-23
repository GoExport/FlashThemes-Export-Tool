"""Make a separate compatibility copy for single-action community SWF characters."""

from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import hashlib, re, sys
from xml.etree import ElementTree as ET


def convert(source, destination):
    with ZipFile(source) as src:
        movie = ET.fromstring(src.read("movie.xml"))
        ugc = ET.fromstring(src.read("ugc.xml"))
        extras = {}
        lookup = {}
        replaced = set()
        excluded = set()
        for entry in list(ugc.findall("char")):
            actions = entry.findall(".//action")
            if entry.get("isCC") != "N" or len(actions) != 1:
                continue
            char = entry.get("id", "")
            action = actions[0].get("id", "")
            if not re.fullmatch(r"[0-9]+\.[0-9]+\.swf", char + "." + action):
                continue
            name = "ugc.char." + char + "." + action
            if name not in src.namelist():
                continue
            data = src.read(name)
            if data[:3] not in (b"CWS", b"FWS", b"ZWS"):
                continue
            key = hashlib.sha256(data).hexdigest()[:8] + ".swf"
            lookup["ugc." + char + "." + action] = key
            ugc.remove(entry)
            excluded.add(name)
            if "ugc.prop." + key not in extras:
                extras["ugc.prop." + key] = data
                ET.SubElement(
                    ugc,
                    "prop",
                    id=key,
                    name=entry.get("name", "Imported"),
                    subtype="0",
                    enable="Y",
                    placeable="1",
                    holdable="0",
                    headable="0",
                    facing=entry.get("facing", "left"),
                )
        used = {x.get("id") for x in movie.iter()}
        ids = {}
        for node in movie.iter("char"):
            action = node.find("action")
            if action is None or action.text not in lookup:
                continue
            old = node.get("id")
            if old not in ids:
                i = 9000 + len(ids)
                while "PROP" + str(i) in used:
                    i += 1
                ids[old] = "PROP" + str(i)
                used.add(ids[old])
            node.tag = "prop"
            node.set("id", ids[old])
            node.attrib.pop("raceCode", None)
            face = ET.Element("face")
            face.text = action.get("face", "1")
            key = lookup[action.text]
            action.clear()
            action.tag = "file"
            action.text = "ugc." + key
            node.insert(5, face)
            for child in list(node):
                if child.tag in ("color", "head"):
                    node.remove(child)
        if not ids:
            raise ValueError("No eligible SWF characters")
        for parent in movie.iter():
            for link in list(parent.findall("linkage")):
                if any("~~~" + key + "," in (link.text or "") for key in ids):
                    parent.remove(link)
        if set(extras) & set(src.namelist()):
            raise ValueError("Prop name collision")
        with ZipFile(destination, "x", ZIP_DEFLATED) as out:
            for n in src.namelist():
                if n not in excluded:
                    out.writestr(
                        n,
                        (
                            ET.tostring(
                                movie if n == "movie.xml" else ugc, encoding="utf-8"
                            )
                            if n in ("movie.xml", "ugc.xml")
                            else src.read(n)
                        ),
                    )
            for n, b in extras.items():
                out.writestr(n, b)
    with ZipFile(destination) as z:
        if z.testzip():
            raise ValueError("CRC error")
    print("SWF props:", len(extras))


if __name__ == "__main__":
    convert(*sys.argv[1:])
