"""Offline compatibility copies. Python 3.10+. Never modifies source archives."""

import sys, copy, io, re, subprocess, tempfile
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET


def parse(data):
    if b"<!DOCTYPE" in data.upper() or b"\0" in data:
        raise ValueError("Unsafe or unsupported XML")
    return ET.fromstring(data)


def parts(root):
    return {x.get("type"): x for x in root.findall("component")}


def unusual(x):
    return bool(re.fullmatch(r"(?:[a-zA-Z]+_)?[0-9]{8,}", x.get("component_id", "")))


def shape(root):
    return tuple(
        (x.get("theme_id"), x.get("component_id"))
        for x in root.findall("component")
        if x.get("type") in ("bodyshape", "skeleton")
    )


def audio(data):
    from mutagen.mp3 import MP3

    info = MP3(io.BytesIO(data)).info
    if info.sample_rate == 44100:
        return data
    encoder = None if getattr(sys, "frozen", False) else shutil.which("ffmpeg")
    if not encoder:
        import imageio_ffmpeg

        encoder = imageio_ffmpeg.get_ffmpeg_exe()
    with tempfile.TemporaryDirectory() as directory:
        dest = Path(directory) / "converted.mp3"
        subprocess.run(
            [
                encoder,
                "-v",
                "error",
                "-nostdin",
                "-f",
                "mp3",
                "-i",
                "pipe:0",
                "-map",
                "0:a:0",
                "-ar",
                "44100",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                "-map_metadata",
                "-1",
                str(dest),
            ],
            input=data,
            check=True,
        )
        result = dest.read_bytes()
        new = MP3(io.BytesIO(result)).info
        if new.sample_rate != 44100 or abs(new.length - info.length) > 0.15:
            raise ValueError("Audio duration or sample rate check failed")
        return result


import shutil, math, hashlib, zlib, struct

E = ET


def font(data):
    try:
        import cairo as ca
    except ImportError:
        import cairocffi as ca
    if data[:3] == b"CWS":
        obj = zlib.decompressobj()
        b = obj.decompress(data[8:], 32 << 20)
        if not obj.eof:
            raise ValueError("Font too large or truncated")
    elif data[:3] == b"FWS":
        b = data[8:]
    else:
        raise ValueError("Unsupported font")
    p = (5 + 4 * (b[0] >> 3) + 7) // 8 + 4
    while p + 2 <= len(b):
        h = int.from_bytes(b[p : p + 2], "little")
        p += 2
        n = h & 63
        if n == 63:
            n = int.from_bytes(b[p : p + 4], "little")
            p += 4
        if h >> 6 == 75:
            break
        p += n
    else:
        raise ValueError("No DefineFont3")
    t = b[p : p + n]
    a = 5 + t[4]
    ng = int.from_bytes(t[a : a + 2], "little")
    a += 2
    offset = struct.unpack_from("<" + ("I" if t[2] & 8 else "H") * (ng + 1), t, a)
    c = a + offset[-1]
    codes = struct.unpack_from("<" + "H" * ng, t, c)
    c += ng * 2
    adv = struct.unpack_from("<" + "h" * ng, t, c + 6)

    def glyph(ctx, i):
        data = t[a + offset[i] : a + offset[i + 1]]
        if not data:
            return
        if len(data) > 65536:
            raise ValueError("Glyph too large")
        bits = "".join(format(v, "08b") for v in data)
        pos = 0

        def read(n, s=False):
            nonlocal pos
            v = int(bits[pos : pos + n], 2) if n else 0
            pos += n
            return v - (1 << n) if s and n and v >= 1 << (n - 1) else v

        f, l = read(4), read(4)
        x = y = 0
        while True:
            if read(1):
                line = read(1)
                w = read(4) + 2
                if line:
                    if read(1):
                        x += read(w, 1)
                        y += read(w, 1)
                    elif read(1):
                        y += read(w, 1)
                    else:
                        x += read(w, 1)
                    ctx.line_to(x, y)
                else:
                    X = x + read(w, 1)
                    Y = y + read(w, 1)
                    xx = X + read(w, 1)
                    yy = Y + read(w, 1)
                    ctx.curve_to(
                        (x + 2 * X) / 3,
                        (y + 2 * Y) / 3,
                        (xx + 2 * X) / 3,
                        (yy + 2 * Y) / 3,
                        xx,
                        yy,
                    )
                    x, y = xx, yy
            else:
                flags = read(5)
                if not flags:
                    break
                if flags >= 16:
                    raise ValueError("Unsupported glyph")
                if flags & 1:
                    w = read(5)
                    x = read(w, 1)
                    y = read(w, 1)
                    ctx.move_to(x, y)
                if flags & 2:
                    read(f)
                if flags & 4:
                    read(f)
                if flags & 8:
                    read(l)
        ctx.set_fill_rule(ca.FILL_RULE_EVEN_ODD)
        ctx.fill()

    return ca, glyph, codes, adv


def render(item, bubble, txt, j, assets, face_data):
    ca, glyph, codes, adv = face_data
    w, h = [float(bubble.get(k)) for k in ("w", "h")]
    if not (
        0 < w <= 4096 and 0 < h <= 4096 and w * h <= 4000000 and len(txt.text) <= 4096
    ):
        raise ValueError("Caption size")
    size = int(txt.get("size"))
    scale = size / 20480

    def width(line):
        return sum(adv[codes.index(ord(ch))] for ch in line) * scale

    lines = []
    for para in txt.text.splitlines():
        line = ""
        for word in para.split():
            if line and width(line + " " + word) > w - 4:
                lines.append(line)
                line = ""
            line = (line + " " + word).strip()
        lines.append(line)

    surf = ca.ImageSurface(ca.FORMAT_ARGB32, math.ceil(w * 3), math.ceil(h * 3))
    ctx = ca.Context(surf)
    ctx.scale(3, 3)
    rgb = int(txt.get("rgb"))
    ctx.set_source_rgb(*[((rgb >> s) & 255) / 255 for s in (16, 8, 0)])
    for k, line in enumerate(lines):
        x = {"left": 2, "right": w - width(line) - 2, "center": (w - width(line)) / 2}[
            txt.get("align")
        ]
        y = (h - len(lines) * size * 1.25) / 2 + size * (1 + k * 1.25)
        for ch in line:
            i = codes.index(ord(ch))
            ctx.save()
            ctx.translate(x, y)
            ctx.scale(scale, scale)
            glyph(ctx, i)
            ctx.restore()
            x += adv[i] * scale
    out = io.BytesIO()
    surf.write_to_png(out)
    data = out.getvalue()
    key = hashlib.sha256(data).hexdigest()[:8] + ".png"
    assets["ugc.prop." + key] = data
    attr = dict(
        subtype="0",
        id="",
        name="",
        enable="Y",
        holdable="0",
        headable="0",
        placeable="1",
        facing="left",
    )
    attr.update(id=key, name="Caption " + str(j + 1) + ".png")

    item.tag = "prop"
    item.set("id", "PROP" + str(9000 + j))
    item.remove(bubble)
    file = E.Element("file")
    file.text = "ugc." + key
    item.insert(0, file)
    for axis in ["xscale", "yscale"]:
        item.find(axis).text = str(float(item.findtext(axis)) / 3)
    face = E.Element("face")
    face.text = "1"
    item.insert(5, face)
    for tag in ["fx", "fxdur"]:
        if item.find(tag) is not None:
            item.remove(item.find(tag))
    return E.tostring(item), E.tostring(E.Element("prop", attr))


STOCK = {
    "mouth": {
        "type": "mouth",
        "component_id": "201",
        "theme_id": "family",
        "x": "3",
        "y": "-2",
        "xscale": "0.86",
        "yscale": "0.86",
        "offset": "0",
        "rotation": "0",
    },
    "upper_body": {
        "type": "upper_body",
        "component_id": "adam_002",
        "theme_id": "family",
        "x": "0",
        "y": "0",
        "xscale": "1",
        "yscale": "1",
        "offset": "0",
        "rotation": "0",
    },
    "faceshape": {
        "type": "faceshape",
        "component_id": "033",
        "theme_id": "family",
        "x": "5",
        "y": "3",
        "xscale": "1.04",
        "yscale": "1.04",
        "offset": "0",
        "rotation": "0",
    },
    "eye": {
        "type": "eye",
        "component_id": "009",
        "theme_id": "family",
        "x": "5",
        "y": "3",
        "xscale": "0.55",
        "yscale": "0.55",
        "offset": "1",
        "rotation": "0",
    },
}


def convert(src, *, destination=None):
    automatic = destination is not None
    if automatic:
        dest = Path(destination)
    else:
        src = Path(src)
        if src.stem.endswith(" (repaired)"):
            raise ValueError("Choose the original ZIP")
        dest = src.with_name(src.stem + " (repaired).zip")
    warnings = []
    with ZipFile(src) as z:
        names = z.namelist()
        if (
            len(names) != len(set(names))
            or any(
                ".." in n.split("/") or n.startswith("/") or ":" in n or chr(92) in n
                for n in names
            )
            or sum(i.file_size for i in z.infolist()) > 2**31
        ):
            raise ValueError("Invalid or oversized ZIP")
        m = z.read("movie.xml")
        film = parse(m)
        u = z.read("ugc.xml") if "ugc.xml" in names else b'<theme id="ugc"></theme>'
        catalog = parse(u)
        updates = {}
        chars = {
            n: parse(z.read(n))
            for n in names
            if re.fullmatch(r"ugc\.char\.[\w-]+\.xml", n)
        }
        donors = [
            c
            for c in chars.values()
            if shape(c) and not any(map(unusual, c.findall("component")))
        ]
        for n, c in chars.items():
            for x in c.findall("component"):
                if not unusual(x):
                    continue
                k = x.get("type")
                replacement = None
                if (
                    shape(c) == (("family", "adam"), ("family", "adam_001"))
                    and k in STOCK
                    and x.get("theme_id") == "family"
                ):
                    replacement = ET.Element("component", STOCK[k])
                elif k not in ("bodyshape", "skeleton"):
                    replacement = next(
                        (
                            copy.deepcopy(parts(d)[k])
                            for d in donors
                            if shape(c) == shape(d)
                            and k in parts(d)
                            and parts(d)[k].get("theme_id") == x.get("theme_id")
                        ),
                        None,
                    )
                if replacement is None:
                    warnings.append(n + " unchanged part " + str(k))
                    continue
                replacement.tail = None
                c[list(c).index(x)] = replacement
                updates[n] = ET.tostring(c, encoding="utf-8", xml_declaration=True)
        for key in {(x.text or "").strip() for x in film.iter("sfile")}:
            name = key.replace(".", ".sound.", 1)
            if name in names and name.lower().endswith(".mp3"):
                try:
                    old = z.read(name)
                    new = audio(old)
                    if old != new:
                        updates[name] = new
                except Exception as err:
                    warnings.append(name + " unchanged " + str(err))
        fonts = {}
        caps = {}
        counter = 9000

        def caption(match):
            nonlocal counter
            raw = match.group()
            item = parse(raw)
            bubble = item.find("bubble")
            txt = item.find("bubble/text")
            if txt is None or not txt.get("font", "").startswith("ugc."):
                return raw
            face = txt.get("font")
            try:
                if (
                    bubble.get("type") != "BLANK"
                    or item.findtext("fx") not in ("easeNone", None, "")
                    or len(txt)
                    or not txt.text
                ):
                    raise ValueError("Unsupported caption style")
                if face not in fonts:
                    fonts[face] = font(z.read("FontFile" + face + ".swf"))
                while ("PROP" + str(counter)).encode() in m:
                    counter += 1
                assets = {}
                result, entry = render(
                    item, bubble, txt, counter - 9000, assets, fonts[face]
                )
                counter += 1
                for key in assets:
                    if key in names:
                        raise ValueError("Caption ID conflict")
                    caps.setdefault(key, entry)
                updates.update(assets)
                return result
            except Exception as err:
                warnings.append(face + " caption unchanged " + str(err))
                return raw

        m = re.sub(rb"<bubbleAsset\b.*?</bubbleAsset>", caption, m, flags=re.S)
        if caps:
            if b"</theme>" not in u:
                raise ValueError("Unsupported UGC catalog")
            u = u.replace(b"</theme>", b"".join(caps.values()) + b"</theme>", 1)
        if automatic and not (updates or chars or warnings):
            return None
        omit = set()
        if caps and not any(
            t.get("font", "").startswith("ugc.") for t in parse(m).iter("text")
        ):
            omit = {
                n
                for n in names
                if n.startswith("FontFileugc.") or n == "custom_font.json"
            }
        # Preserve the two ID namespaces used by the tested project.
        mapping = {}
        for e in parse(u):
            old = e.get("id", "").split(".")[0].encode()
            if not re.fullmatch(rb"[\w-]+", old):
                continue
            base = (
                old
                if "ugc.prop." + e.get("id") in caps
                else hashlib.sha256(b"ftcompat2026" + old).hexdigest()[:8].encode()
            )
            mapping[old] = (
                hashlib.sha256(b"Blocalweanimate" + base).hexdigest()[:8].encode()
            )
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("Asset ID collision")

        def change(match):
            return match[1] + mapping.get(match[2], match[2])

        m = re.sub(rb"(\bugc\.)([\w-]+)", change, m)
        u = re.sub(rb'(\b(?:id|enc_asset_id)=["\x27])([\w-]+)', change, u)
        updates.update({"movie.xml": m, "ugc.xml": u})
        dest.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            path = Path(tmp) / "copy.zip"
            with ZipFile(path, "w", 8) as out:
                for name in dict.fromkeys(names + list(updates)):
                    if name in omit:
                        continue
                    renamed = re.sub(
                        rb"^(ugc\.\w+\.)([\w-]+)", change, name.encode()
                    ).decode()
                    out.writestr(
                        renamed, updates[name] if name in updates else z.read(name)
                    )
            with ZipFile(path) as out:
                if out.testzip() or len(set(out.namelist())) != len(out.namelist()):
                    raise ValueError("ZIP verification failed")
                parse(out.read("movie.xml"))
                parse(out.read("ugc.xml"))
            path.replace(dest)
    for warning in warnings:
        print("Warning", warning)
    print("Project saved to", dest.resolve())
    return dict(
        file=str(dest.resolve()),
        warnings=warnings,
        captions=counter - 9000,
        characters=sum(n.startswith("ugc.char.") for n in updates),
    )

def check_runtime():
    try:
        import cairo
    except ImportError:
        import cairocffi as cairo
    import imageio_ffmpeg
    cairo.ImageSurface(cairo.FORMAT_ARGB32, 2, 2)
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-version"], check=True, timeout=15)
