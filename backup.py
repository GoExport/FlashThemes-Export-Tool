"""FlashThemes Export Tool 1.0.9"""

import argparse, base64, hashlib, io, json, os, re, sys, time
from pathlib import Path
from urllib.parse import urlencode, urlsplit
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED
from PIL import Image
from mutagen.mp3 import MP3

SITE = "https://flashthemes.net"
ID = r"[A-Za-z0-9_-]{1,80}"
MEDIA = ID + r"\.(?:mp3|png|jpe?g|gif|webp|wav|ogg|mp4|flv|swf|m4a)"
KINDS = {
    "background": "bg",
    "bg": "bg",
    "prop": "prop",
    "sound": "sound",
    "video": "video",
}


class StudioUnavailable(Exception):
    pass


class Stop(Exception):
    pass


class Missing(Exception):
    pass


def digest(b):
    return hashlib.sha256(b).hexdigest()


def atomic(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def save(path, obj):
    atomic(path, json.dumps(obj, indent=2, ensure_ascii=False).encode())


def xml(data):
    if b"<!DOCTYPE" in data.upper() or b"\0" in data:
        raise ValueError()
    return ET.fromstring(data)


def validate_mp4(data):
    # Walk the top-level boxes, including extended lengths and final open-ended mdat.
    pos = 0
    required = {b"ftyp", b"moov", b"mdat"}
    while pos < len(data):
        size = int.from_bytes(data[pos:pos+4], "big")
        tag = data[pos+4:pos+8]
        header = 8
        if size == 1:
            header = 16
            size = int.from_bytes(data[pos+8:pos+16], "big")
        elif not size:
            size = len(data) - pos
        if size < header or pos + size > len(data):
            raise Missing("invalid or truncated MP4 box")
        if size > header:
            required.discard(tag)
        pos += size
    if required:
        raise Missing("incomplete MP4 container")


def check_media(name, data):
    ext = name.lower().split(".")[-1]
    if ext in ("png", "jpg", "jpeg", "gif", "webp"):
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("PNG", "JPEG", "GIF", "WEBP"):
                raise ValueError()
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()
    elif ext == "mp3":
        audio = MP3(io.BytesIO(data))
        if audio.info.length <= 0 or audio.info.sketchy:
            raise ValueError()
    elif ext in ("flv", "mp4") and data[4:8] == b"ftyp":
        validate_mp4(data)
    elif ext == "flv" and (len(data) < 16 or not data.startswith(b"FLV")):
        kind = "MP4" if data[4:8] == b"ftyp" else "PNG preview" if data.startswith(b"\x89PNG") else "unexpected format"
        raise Missing(f"expected FLV, received {kind} ({len(data)} bytes)")
    elif ext == "wav":
        import wave

        with wave.open(io.BytesIO(data)) as w:
            if (
                w.getnframes() <= 0
                or len(w.readframes(w.getnframes()))
                != w.getnframes() * w.getsampwidth() * w.getnchannels()
            ):
                raise ValueError()
    elif len(data) < 16 or not (
        (ext in ("mp4", "m4a") and data[4:8] == b"ftyp")
        or (ext == "flv" and data.startswith(b"FLV"))
        or (ext == "ogg" and data.startswith(b"OggS"))
        or (ext == "swf" and data[:3] in (b"FWS", b"CWS", b"ZWS"))
    ):
        raise ValueError()


def check_font(key, data):
    """Inspect the SWF tag stream without running any ActionScript."""
    import zlib

    size = int.from_bytes(data[4:8], "little")
    if not 16 <= size <= 32 * 1024 * 1024:
        raise ValueError("font size")
    body = data[8:]
    if data[:3] == b"CWS":
        dec = zlib.decompressobj()
        body = dec.decompress(body, size)
        if not dec.eof:
            raise ValueError("truncated font")
    elif data[:3] != b"FWS":
        raise ValueError("unsupported font")
    if len(body) != size - 8:
        raise ValueError("font length")
    pos = (5 + 4 * (body[0] >> 3) + 7) // 8 + 4
    while pos + 2 <= len(body):
        header = int.from_bytes(body[pos : pos + 2], "little")
        pos += 2
        length = header & 63
        if length == 63:
            length = int.from_bytes(body[pos : pos + 4], "little")
            pos += 4
        if pos + length > len(body) or header == 0:
            break
        if header >> 6 in (48, 75) and length >= 5:
            tag = body[pos : pos + length]
            if tag[5 : 5 + tag[4]].rstrip(b"\0") == ("ugc." + key).encode():
                return data
        pos += length
    raise ValueError("missing matching embedded font")


def font_refs(z, film, needed, issues):
    refs = {
        x.get("font")[4:]
        for x in film.iter("text")
        if x.get("font", "").startswith("ugc.")
    }
    if not refs:
        return
    try:
        items = json.loads(z.read("custom_font.json"))
        paths = {str(x["id"]): x["fontPath"] for x in items}
    except (KeyError, TypeError, ValueError):
        paths = {}
    for key in sorted(refs):
        if not re.fullmatch(r"[0-9]{1,32}", key):
            issues.append("unsupported font identifier")
            continue
        name = "FontFileugc." + key + ".swf"
        if name in z.namelist():
            try:
                check_font(key, z.read(name))
            except Exception:
                issues.append("invalid " + name)
            continue
        path = str(paths.get(key, ""))
        if re.fullmatch(
            r"https://flashthemes\.net/assets/[0-9]+/assets/font/"
            + key
            + "/"
            + key
            + r"\.swf",
            path,
        ):
            needed[name] = path[len(SITE) :]
        else:
            issues.append("missing or unsupported font path " + name)


def parse_zip(data):
    if data[1:5] == b"PK\x03\x04":
        data = data[1:]
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError()
    with ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        if (
            len(set(names)) != len(names)
            or sum(i.file_size for i in z.infolist()) > 2**31
        ):
            raise ValueError()
        if any(
            n.startswith("/") or ".." in n.split("/") or "\\" in n or ":" in n
            for n in names
        ):
            raise ValueError()
        if z.testzip():
            raise ValueError()
        film = xml(z.read("movie.xml"))
        if film.tag != "film":
            raise ValueError()
        title = film.findtext("meta/title") or "Untitled"
        refs = {}
        chars = set()
        issues = []
        denied = set()

        def add(kind, key):
            if re.fullmatch(MEDIA, key, re.I):
                refs["ugc." + kind + "." + key] = key
            else:
                issues.append("unsupported " + kind + " reference")

        for parent in film.iter():
            for x in parent:
                v = (x.text or "").strip()
                if not v.startswith("ugc."):
                    continue
                key = v[4:]
                if x.tag == "sfile":
                    add("sound", key)
                elif x.tag == "action" and re.fullmatch(r"[0-9]+\.[0-9]+\.swf", key):
                    if "ugc.char." + key not in names:
                        issues.append("missing community SWF " + key)
                elif x.tag in ("action", "file") and key.endswith(".xml"):
                    chars.add(key.split(".")[0])
                elif x.tag == "file" and parent.tag in KINDS:
                    add(KINDS[parent.tag], key)
                elif x.tag == "file":
                    issues.append("unsupported movie file reference")
        try:
            theme = xml(z.read("ugc.xml"))
            if theme.tag != "theme":
                raise ValueError()
            for x in theme:
                key = x.get("id", "")
                if any(
                    x.get(k, "").lower() in ("1", "y", "yes", "true")
                    for k in ("encrypted", "protected", "isEncrypted")
                ):
                    denied.add(key)
                    issues.append("protected entry skipped")
                elif x.tag in KINDS:
                    add(KINDS[x.tag], key)
                elif x.tag != "char":
                    issues.append("unrecognized ugc.xml entry")
        except (KeyError, ET.ParseError, ValueError):
            issues.append("missing or invalid ugc.xml")
        for key in chars:
            if not re.fullmatch(ID, key):
                issues.append("unrecognized character")
                continue
            name = "ugc.char." + key + ".xml"
            try:
                xml(z.read(name))
            except Exception:
                issues.append("missing or invalid " + name)
        needed = {}
        for name, key in refs.items():
            if name in names:
                try:
                    check_media(name, z.read(name))
                except Exception:
                    issues.append("invalid embedded " + name)
            elif (
                key.lower().endswith(".swf")
                or key in denied
                or not key.split(".")[0].isdigit()
            ):
                issues.append("skipped " + name)
            else:
                needed[name] = key
        if "thumbnail.png" in names:
            try:
                check_media("thumbnail.png", z.read("thumbnail.png"))
            except Exception:
                issues.append("invalid embedded thumbnail.png")
        else:
            needed["thumbnail.png"] = None
        font_refs(z, film, needed, issues)
        return data, title, needed, sorted(set(issues))


def clean(title):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", title).strip(" .")
    return s.encode()[:95].decode(errors="ignore").rstrip(" .") or "Untitled"


class Archive:
    def __init__(self, root, fetch):
        self.root = root
        self.fetch = fetch
        self.failed = {}

    def cached(self, path, url, validate, form=None, alternate=None):
        if alternate and alternate.exists() and Path(str(alternate) + ".sha256").exists():
            saved = alternate.read_bytes()
            if digest(saved) == Path(str(alternate) + ".sha256").read_text() and saved[4:8] == b"ftyp":
                return validate(saved)
        stamp = path.with_name(path.name + ".sha256")
        if path.exists() and stamp.exists():
            data = path.read_bytes()
            if digest(data) == stamp.read_text():
                return validate(data)
        if url in self.failed:
            raise Missing(self.failed[url])
        try:
            data = self.fetch(url, form)
            result = validate(data)
        except Stop:
            raise
        except Exception as e:
            reason = (
                str(e)
                if isinstance(e, Missing)
                else "transfer or validation failed (" + type(e).__name__ + ")"
            )
            self.failed[url] = reason
            raise Missing(reason) from None
        if alternate and data[4:8] == b"ftyp":
            path = alternate
            stamp = Path(str(path) + ".sha256")
        atomic(path, data)
        atomic(stamp, digest(data).encode())
        return result

    def asset(self, key):
        if not re.fullmatch(MEDIA, key, re.I) or not key.split(".")[0].isdigit():
            raise Missing("unsupported ID")
        return self.cached(
            self.root / "uploads" / key,
            "/goapi/getAsset/" + key,
            lambda b: check_media(key, b) or b,
            alternate=self.video_path(key) if key.lower().endswith(".flv") else None,
        )

    def video_path(self, key):
        return self.root / "imports" / "Videos" / (key[:-4] + ".mp4")

    def movie(self, user, mid, thumb, original_only=False, starter=False, display=""):
        assert re.fullmatch(ID, mid) and user.isdigit()
        token = mid + "-" + digest(mid.encode())[:10]
        form = urlencode({"userId": user, "movieId": mid})
        data, title, needed, issues = self.cached(
            self.root / "originals" / (token + ".zip"),
            "/goapi/getMovie/?" + form,
            parse_zip,
            form,
        )
        target = (
            self.root
            / ("Starters" if starter else "videos")
            / ("[" + token + "] " + clean(display or title) + ".zip")
        )

        def package(extra):
            buf = io.BytesIO(data)
            if extra:
                with ZipFile(buf, "a", ZIP_DEFLATED) as out:
                    for n, b in extra.items():
                        out.writestr(n, b)
            with ZipFile(buf) as z:
                if z.testzip():
                    raise ValueError()
            return buf.getvalue()

        if not target.exists():
            atomic(target, package({}))
        if original_only:
            return dict(file=target.name, pending=list(needed), issues=issues)
        extras = {}
        for i, (name, key) in enumerate(needed.items(), 1):
            print(f"  {i}/{len(needed)} {name}", flush=True)
            try:
                if name.startswith("FontFileugc."):
                    fid = name.split(".")[1]
                    if not re.fullmatch(rf"/assets/[0-9]+/assets/font/{fid}/{fid}\.swf", key):
                        raise Missing("unexpected font path")
                    extras[name] = self.cached(
                        self.root / "fonts" / name, key, lambda b: check_font(fid, b)
                    )
                elif key:
                    extras[name] = self.asset(key)
                elif thumb and re.fullmatch(
                    r"/+(?:movie_thumbs|assets/[0-9]+/assets/movie)/thumb-"
                    + re.escape(mid)
                    + r"(?:-[\da-fA-F-]{24,40})?\.png",
                    thumb,
                ):
                    extras[name] = self.cached(
                        self.root / "thumbs" / (token + ".png"),
                        thumb,
                        lambda b: check_media(name, b) or b,
                    )
                else:
                    raise Missing("URL unavailable")
            except Missing as e:
                issues.append(name + " " + str(e))
        # A temporary failure must not replace a richer copy from an earlier run.
        if issues and target.exists():
            try:
                with ZipFile(target) as prior, ZipFile(io.BytesIO(data)) as raw:
                    if prior.read("movie.xml") == raw.read("movie.xml"):
                        for name in needed.keys() - extras.keys():
                            if name in prior.namelist():
                                old = prior.read(name)
                                check_media(name, old)
                                extras[name] = old
            except Exception:
                pass
        # Convert in memory. Publish only a verified ZIP, never a second project.
        packed = package(extras)
        compatibility = None
        try:
            from compat import convert
            compatibility = convert(io.BytesIO(packed), destination=target)
        except Exception as exc:
            print("Project repair failed", exc)
            compatibility = {"error": str(exc)}
            issues.append("Project repair failed. Check the archive before importing.")
            # Keep a previous completed export if a retry fails.
            if not target.exists() or target.read_bytes() == data:
                atomic(target, packed)
        else:
            if compatibility is None:
                atomic(target, packed)
            elif compatibility["warnings"]:
                issues.extend(compatibility["warnings"])
        return dict(
            file=target.name,
            sha256=digest(target.read_bytes()),
            added=list(extras),
            compatibility=compatibility,
            issues=issues,
        )


# Return only card metadata, never markup, login form data or cookies.
SCAN = r"""
const block=document.querySelector('#animation_block');
if(!block)return null;
const h=block.querySelector('h2'), count=h&&h.innerText.match(/\(([\d,]+)\)/);
const rows=[],owners=new Set();
for(const s of block.querySelectorAll('script')){
 const rx=/updateMovieStatus\([^)]*?["']#animation_([\w-]+)["']\s*,\s*["']\1["']\s*,\s*["'](\d+)["']/g;
 let m;while((m=rx.exec(s.textContent)))owners.add(m[2]);
}
for(const card of block.querySelectorAll('.animation[id^="animation_"]')){
 if(!card.getClientRects().length)continue;
 const id=card.id.slice(10),img=card.querySelector('.image_block img');
 let thumb=null;
 if(img&&img.src){const url=new URL(img.src,document.baseURI);
 if(url.origin===location.origin && /^\/+movie_thumbs\/thumb-[\w-]+\.png$/.test(url.pathname))thumb=url.pathname;}
 rows.push([id,thumb,['draft','private','public','unlisted'].find(x=>card.classList.contains(x))||'other'])
}
return {owners:Array.from(owners),total:count?Number(count[1].replace(/,/g,'')):null,rows:rows};
"""
FETCH = """
const path=arguments[0], form=arguments[1], done=arguments[2];
const cfg={credentials:'same-origin',redirect:'follow',mode:'same-origin'};
if(form && typeof form==='object'){
 if(!window.__ftCatalogBody){done([-3,null]);return;}
 cfg.method='POST';cfg.body=window.__ftCatalogBody(path,form);
 if(!cfg.body){done([-3,null]);return}
 cfg.headers={'Content-Type':path==='/api_v2/assets/imported'?'application/json':'application/x-www-form-urlencoded'};
 cfg.redirect='error';
}
else if(form){cfg.method='POST';cfg.body=form;cfg.headers={'Content-Type':'application/x-www-form-urlencoded'}}
fetch(location.origin+path,cfg).then(async r=>{
 if(!r.ok){
 const h=r.headers.get("Retry-After")||"";
 const wait=/^[0-9]+$/.test(h)?Number(h):Math.ceil((Date.parse(h)-Date.now())/1000);
 done([r.status,null,Number.isFinite(wait)?Math.max(0,wait):0]);return;}
 const blob=await r.blob();
 if(path.endsWith('.flv') && blob.size>1048576){
  window.__ftVideoBlob=blob;
  done([r.status,null,0,blob.size]);return;
 }
 const reader=new FileReader();
 reader.onload=()=>done([r.status,reader.result.split(',')[1]]);
 reader.onerror=()=>done([-1,null]);reader.readAsDataURL(blob);
}).catch(()=>done([-2,null]));
"""


VIDEO_PART = """
const [start,end,done]=arguments;
const reader=new FileReader();
reader.onload=()=>done(reader.result.split(',')[1]);
reader.onerror=()=>done(null);
reader.readAsDataURL(window.__ftVideoBlob.slice(start,end));
"""


def video_parts(driver, size):
    data = bytearray()
    step = 1024 * 1024
    try:
        for start in range(0, size, step):
            end = min(size, start + step)
            part = driver.execute_async_script(VIDEO_PART, start, end)
            if not part:
                raise Missing("browser could not read video chunk")
            data.extend(base64.b64decode(part, validate=True))
            if len(data) != end:
                raise Missing("incomplete video chunk")
            if end == size or end % (step * 8) == 0:
                print(f"Video transfer {end}/{size} bytes", flush=True)
        return bytes(data)
    finally:
        driver.execute_script("delete window.__ftVideoBlob")


CENTER_MORE = """
arguments[0].scrollIntoView({block:'center',inline:'center',behavior:'instant'});
"""
ACTIVATE_MORE = """
const a=arguments[0];
if(!a.isConnected || !a.matches('#more_animations .loaded a') ||
   !a.getClientRects().length || a.closest('[inert],[aria-disabled="true"],[disabled]') ||
   [...document.querySelectorAll('dialog[open],[aria-modal="true"],iframe[src*="challenges.cloudflare.com"]')]
     .some(e=>e.getClientRects().length)) return false;
a.click();
return true;
"""


def visible(d, css):
    return [e for e in d.find_elements("css selector", css) if e.is_displayed()]


def guard(d):
    if not d.current_url.startswith(SITE + "/") or d.execute_script("""
 return /anubis|making sure you're not a bot|access denied|too many requests/i.test(document.title)
 || !!document.querySelector('#anubis_challenge')
 || Array.from(document.querySelectorAll('input[type=password]')).some(x=>x.getClientRects().length)
 """):
        raise Stop("Login or challenge detected. Resolve in browser and resume.")


def wait_for(test, seconds=18):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = test()
        if result:
            return result
        time.sleep(0.4)
    return None


# Wait for async tab content separately from browser document readiness.
PAGE_STATE = r"""
const root=document.scrollingElement || document.documentElement;
const text=document.body.innerText.replace(/[•\s]+/g,' ').trim();
const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
const imgs=Array.from(document.images).filter(visible);
const heading=Array.from(document.querySelectorAll("h1,h2,h3,.title"))
    .filter(visible).map(e=>e.innerText).join(' ');
let ok=document.readyState==='complete';
switch(location.hash){
 case '#main': ok=ok && /news\s*feed/i.test(text);break;
 case '#videos': ok=ok && !!Array.from(document.querySelectorAll('#animation_block')).find(visible);break;
 case '#friends': {
   const block=document.querySelector('#friend_block');
   const list=block && block.querySelector('#friend_container #friends');
   const title=block && block.querySelector('h2');
   const count=title && title.innerText.match(/\(\s*([0-9,]+)\s*\)/);
   ok=!!(ok && block && visible(block) && title && visible(title) && list &&
        ((count && Number(count[1].replace(/,/g,''))===0) ||
         Array.from(list.querySelectorAll('.friend')).some(visible)));
   break;
 }
 case '#badges': ok=ok && (/badges/i.test(heading)||/your badges|my badges/i.test(text));break;
 default: ok=ok && !!heading.trim();
}
const busy=!!(window.jQuery && window.jQuery.active) ||
 Array.from(document.querySelectorAll('[aria-busy=true],.loading')).some(visible);
const pending=imgs.some(i=>i.src && !i.complete);
return [ok,!busy && !pending && (!document.fonts||document.fonts.status==='loaded'),
 root.scrollHeight,root.scrollWidth,text.length,imgs.length,imgs.filter(i=>i.naturalWidth>0).length];
"""


# Scope expansion to a single unambiguous append control. Never follow page links.
MORE_STATE = r"""
const start=arguments[0];
const root=document.scrollingElement || document.documentElement;
const dimensions=[root.scrollHeight, root.scrollWidth];
const controls=Array.from(document.querySelectorAll('a,button,[role=button]')).filter(e=>{
 const text=e.innerText.trim().replace(/\s+/g,' ');
 if(!/^(?:(?:load|show) )?more(?:\.{3}|…)?$/i.test(text))return false;
 if(!e.getClientRects().length || getComputedStyle(e).visibility!=='visible' ||
    e.disabled || e.closest('form,nav,footer,.page_nav,.disablednav,[aria-disabled=true]'))return false;
 const href=(e.getAttribute('href')||'').trim();
 return !href || href==='#' || /^javascript:\s*(?:;|void\s*\(0\);?|goVoid\(\);?)$/i.test(href);
});
if(controls.length!==1)return [false,...dimensions];
if(start){
 const e=controls[0];
 e.scrollIntoView({block:'center'});
 e.click();
}
return [true,...dimensions];
"""


def screenshot_limit(value):
    if value == 'all':
        return None
    if not re.fullmatch(r'[0-9]{1,6}', value):
        raise argparse.ArgumentTypeError("Choose 0, a positive number, or all")
    return int(value)


def prepare_page(d, timeout):
    guard(d)
    d.execute_script("window.scrollTo(0,0)")
    deadline = time.monotonic() + timeout
    for phase in range(2):
        last = None
        stable = 0
        while True:
            guard(d)
            state = d.execute_script(PAGE_STATE)
            if state != last:
                last = state
                stable = time.monotonic()
            if state[0] and state[1] and time.monotonic() - stable >= 1.2:
                break
            if time.monotonic() >= deadline:
                if not state[0]:
                    raise TimeoutError("expected page content missing")
                if phase:
                    raise TimeoutError("page still loading")
                break
            time.sleep(0.35)
        if phase == 0:
            # Trigger IntersectionObserver, scroll handlers and native lazy images.
            d.execute_script(
                "document.querySelectorAll('img[loading=lazy]').forEach(i=>i.loading='eager')"
            )
            step = max(1, int(d.execute_script("return innerHeight") * 0.8))
            try:
                for y in range(step, state[2], step):
                    d.execute_script("window.scrollTo(0,arguments[0])", y)
                    time.sleep(0.18)
            finally:
                d.execute_script("window.scrollTo(0,0)")
            deadline = time.monotonic() + timeout
    return state


def screenshot(d, path, timeout=30):
    state = prepare_page(d, timeout)

    def commit(data):
        guard(d)
        current = d.execute_script(PAGE_STATE)
        if not current[0] or current[2:4] != state[2:4]:
            raise TimeoutError("layout changed during capture")
        atomic(path, data)

    # Hide form inputs, including any autofilled fields.
    style = d.execute_script(
        """let s=document.createElement('style');s.textContent='input,textarea,[contenteditable=true]{visibility:hidden!important}';document.head.appendChild(s);return s"""
    )
    try:
        if d.capabilities.get("browserName") == "firefox" and hasattr(
            d, "get_full_page_screenshot_as_png"
        ):
            try:
                b = d.get_full_page_screenshot_as_png()
                check_media("page.png", b)
                commit(b)
                return
            except Exception:
                pass
        w, h, vw, vh = d.execute_script(
            "let e=document.scrollingElement || document.documentElement;return [e.scrollWidth,e.scrollHeight,Math.min(innerWidth,e.clientWidth),Math.min(innerHeight,e.clientHeight)]"
        )
        if w * h > 160000000 or min(vw, vh) < 1:
            raise ValueError()
        out = Image.new("RGB", (w, h))
        for y in range(0, h, vh):
            for x in range(0, w, vw):
                d.execute_script("window.scrollTo(arguments[0],arguments[1])", x, y)
                time.sleep(0.16)
                guard(d)
                left, top, iw, ih = d.execute_script(
                    "return [scrollX,scrollY,innerWidth,innerHeight]"
                )
                im = Image.open(io.BytesIO(d.get_screenshot_as_png())).resize((iw, ih))
                out.paste(
                    im.crop(
                        (x - left, y - top, min(x + vw, w) - left, min(y + vh, h) - top)
                    ),
                    (x, y),
                )
        buf = io.BytesIO()
        out.save(buf, "PNG")
        commit(buf.getvalue())
    finally:
        d.execute_script("arguments[0].remove();window.scrollTo(0,0)", style)


# Catalog queries use the signed-in Studio form, entirely within the same tab.
STUDIO = r"""
const done=arguments[arguments.length-1];
fetch('/videomaker/custom/full',{credentials:'same-origin',mode:'same-origin'}).then(async r=>{
 if(!r.ok){done(r.status);return}
 const page=await r.text();
 if(/anubis_challenge|<title>.*captcha/i.test(page)){done(403);return}
 // Also accept HTML-escaped FlashVars and percent-encoded form fields.
 const fields=page.replace(/&(?:quot|#34|#x22);/gi,'"').replace(/&amp;/gi,'&')
   .replace(/%22/gi,'"').replace(/%3D/gi,'=').replace(/%3A/gi,':').replace(/%26/gi,'&')
   .replace(/\\"/g,'"');
 const field=name=>{
   const re=new RegExp('\\b'+name+'["\']?\\s*[:=]\\s*["\']?([A-Za-z0-9_-]+)','i');
   const match=fields.match(re);
   return match && !/^(null|undefined|false)$/i.test(match[1]) ? match[1] : null;
 };
 const value=field('utk')||field('userToken')||field('user_token');
 const ut=field('ut');
 window.__ftCatalogBody=(path,data)=>{
  if(path==='/api_v2/assets/imported')return value?JSON.stringify({utk:value,data}):null;
  if(['/goapi/getUserAssetsXml/','/goapi/getUserFontList/','/goapi/getThemeList/','/goapi/getCcCharCompositionXml/'].includes(path))
   return new URLSearchParams(Object.assign({},data,ut?{ut}:{})).toString();
  throw Error('Invalid route');
 };
 done(200)
}).catch(()=>done(-1));
"""
CATALOGS = {
    "Starters": ("movie", 50),
    "Backdrops": ("bg", 50),
    "Characters": ("char", 1000),
    "Props": ("prop", 1000),
    "Text": ("font", 50),
    "Videos": ("video", 50),
    "Sound": ("sound", 1000),
}


def listing(raw, kind, count):
    raw = raw.strip().removeprefix(b"data:application/json,").removeprefix(b"data:text/plain,")
    if raw[:1] in (b"0", b"\0") and raw[1:2] in (b"<", b"{", b"["):
        raw = raw[1:]
    if raw.startswith(b"PK"):
        with ZipFile(io.BytesIO(raw)) as z:
            raw = z.read("ugc.xml")
    if raw.startswith(b"<"):
        obj = raw
    else:
        obj = json.loads(raw, parse_int=str)
        if isinstance(obj, dict):
            if obj.get("status", "ok") not in ("ok", "success"):
                raise Missing("catalog status not ok")
            obj = obj.get("data", obj.get("result", obj))
        if isinstance(obj, dict):
            obj = obj.get("xml", obj.get("fonts", obj.get("items", obj)))
    if isinstance(obj, (str, bytes)):
        root = xml(obj.encode() if isinstance(obj, str) else obj)
        if root.tag not in ("theme", "ugc", "assets", "fonts", "fontlist"):
            raise Missing("unknown catalog XML")
        flags = [
            str(v).lower()
            for k, v in root.attrib.items()
            if k.lower().startswith("more")
        ]
        rows = [
            dict(
                x.attrib,
                element=x.tag,
                tags=x.findtext("tags", ""),
                actions=[a.get("id", "") for a in x.iter("action")],
            )
            for x in root
        ]
        return rows, (
            any(v in ("1", "true", "y", "yes") for v in flags)
            if flags
            else len(rows) >= count
        )
    if isinstance(obj, list) and all(isinstance(x, dict) for x in obj):
        return obj, len(obj) >= count and kind != "font"
    raise Missing("unrecognized catalog layout")


def catalog_request(label, page, user):
    kind, count = CATALOGS[label]
    data = dict(type=kind, page=page, count=count)
    if kind == "video":
        data.update(type="prop", subtype="video")
    if kind in ("char", "font"):
        data.update(userId=user, movieOwnerId=user, themeId="custom", isLogin="1")
        if kind == "char":
            data["is_cc"] = "N"
            return "/goapi/getUserAssetsXml/", data
        return "/goapi/getUserFontList/", dict(
            userId=user, movieOwnerId=user, themeId="custom", isLogin="1"
        )
    return "/api_v2/assets/imported", data


def metadata(row):
    fields = "id name title subtype duration type tags published isPublished enable enc_asset_id element numScene width height downloadtype cc_theme_id isCC facing default thumb".split()
    result = {
        k: str(row[k])
        for k in fields
        if k in row
        and isinstance(row[k], (str, int, float))
        and not re.search(r"://|cookie:|token=|utk=", str(row[k]), re.I)
    }
    result["actions"] = [
        v
        for v in row.get("actions", [])
        if isinstance(v, str) and re.fullmatch(r"[\w.-]{1,100}", v)
    ]
    return result


def listed_path(v):
    if not isinstance(v, str):
        return ""
    if v.startswith(SITE + "/"):
        v = v[len(SITE) :]
    if (
        re.fullmatch(
            r"/assets/[0-9]+/assets/(?:movie|char|bg|prop|font|video|sound)/[\w./-]+", v
        )
        and ".." not in v
    ):
        return v
    return ""


def imported_file(archive, user, label, row):
    key = str(row.get("id", ""))
    if any(
        str(row.get(k, "")).lower() in ("1", "true", "y", "yes")
        for k in ("protected", "encrypted", "isEncrypted")
    ):
        raise Missing("protected")
    if label == "Starters":
        if not re.fullmatch(ID, key):
            raise Missing("unknown starter ID")
        thumb = listed_path(row.get("thumbnail_url"))
        return archive.movie(
            user, key, thumb, starter=True, display=str(row.get("title", ""))
        )
    if label == "Text":
        path = listed_path(row.get("fontPath"))
        if (
            not re.fullmatch("[0-9]+", key)
            or not re.fullmatch(rf"/assets/[0-9]+/assets/font/{key}/{key}\.swf", path)
        ):
            raise Missing("font metadata only")
        target = archive.root / "fonts" / ("FontFileugc." + key + ".swf")
        archive.cached(target, path, lambda b: check_font(key, b))
    elif label == "Characters":
        path = listed_path(row.get("thumbnail_url"))
        if (
            row.get("isCC") != "N"
            or not re.fullmatch("/assets/" + user + r"/assets/char/[0-9]+\.swf", path)
            or path.split("/")[-1] not in row.get("actions", [])
        ):
            raise Missing("catalog only, no verified character file")
        target = archive.root / "imports" / label / path.split("/")[-1]
        archive.cached(target, path, lambda b: check_media("character.swf", b) or b)
    else:
        if not re.fullmatch(MEDIA, key, re.I) or not key.split(".")[0].isdigit():
            raise Missing("unsupported filename")
        if key.lower().endswith(".swf"):
            path = listed_path(row.get("asset_url"))
            if (
                label not in ("Props", "Backdrops")
                or path != f"/assets/{user}/assets/{CATALOGS[label][0]}/{key}"
            ):
                raise Missing("unverified SWF skipped")
            target = archive.root / "imports" / label / key
            archive.cached(target, path, lambda b: check_media(key, b) or b)
        else:
            target = archive.root / "uploads" / key
            if label == "Videos" and key.endswith(".flv"):
                result = {"issues": []}
                preview = key[:-4] + ".png"
                path = listed_path(row.get("thumbnail_url") or row.get("asset_url"))
                if re.fullmatch(r"/assets/[0-9]+/assets/video/" + re.escape(preview), path):
                    dest = archive.root / "imports" / label / preview
                    try:
                        archive.cached(dest, path, lambda b: check_media(preview, b) or b)
                        result["preview"] = dest.relative_to(archive.root).as_posix()
                    except Missing as e:
                        result["issues"].append("preview " + str(e))
                try:
                    video = archive.asset(key)
                    if video[4:8] == b"ftyp":
                        target = archive.video_path(key)
                        result["container"] = "mp4"
                    result["file"] = target.relative_to(archive.root).as_posix()
                except Missing as e:
                    result["issues"].append("video " + str(e))
                return result
            path = listed_path(row.get("asset_url"))
            if label in ("Backdrops", "Props") and re.fullmatch(
                r"/assets/[0-9]+/assets/" + CATALOGS[label][0] + "/" + re.escape(key), path
            ):
                try:
                    archive.cached(target, path, lambda b: check_media(key, b) or b)
                except Missing:
                    archive.asset(key)
            else:
                archive.asset(key)
    return dict(file=target.relative_to(archive.root).as_posix(), issues=[])


def online_catalog(session, label, page, routes):
    kind, count = CATALOGS[label]
    path, form = catalog_request(label, page, session.uid)
    if routes.get(label) != "xml":
        try:
            raw = session.fetch(path, form)
        except StudioUnavailable:
            if path != "/api_v2/assets/imported":
                raise Missing("Studio form unavailable") from None
        else:
            routes[label] = "studio" if path.startswith("/api") else "form"
            return listing(raw, kind, count)
    if page and routes.get(label) != "xml":
        raise Missing("Studio session changed during pagination")
    routes[label] = "xml"
    print("Trying the signed-in XML library for", label, flush=True)
    form.update(userId=session.uid, movieOwnerId=session.uid, themeId="custom", isLogin="1")
    raw = session.fetch("/goapi/getUserAssetsXml/", form)
    rows, more = listing(raw, kind, count)
    allowed = {"movie": {"movie"}, "bg": {"background", "bg"},
               "sound": {"sound"}, "prop": {"prop"}, "video": {"prop", "video"}}
    if not rows:
        # Some old servers return a generic empty UGC document for unknown types.
        raise Missing("XML library returned no entries. Check this category in Studio.")
    if any(r.get("element") not in allowed[kind] or not r.get("id") for r in rows):
        raise Missing("XML library returned the wrong category")
    if kind == "video" and any(r["element"] == "prop" and r.get("subtype") != "video" for r in rows):
        raise Missing("XML library did not return video props")
    return rows, more


def run_characters(session):
    import characters
    return characters.run(session, sys.modules[__name__])


def export_libraries(session):
    args = session.args
    if args.screenshots_only or args.skip_imports:
        return False
    if args.characters_only:
        return run_characters(session)
    imports_failed = run_imports(session)
    if imports_failed:
        session.errors.append("See imports/index.json")
    characters_failed = False
    if not args.starters_only and not args.skip_characters and not args.catalog_dir:
        characters_failed = run_characters(session)
        if characters_failed:
            session.errors.append("See Characters/index.json")
    return imports_failed or characters_failed


def run_imports(session):
    root = session.root
    archive = Archive(root, session.fetch)
    report = {"categories": {}, "errors": [], "routes": {}}
    dest = (
        root
        / "imports"
        / ("starters.json" if session.args.starters_only else "index.json")
    )

    if dest.exists():
        old = json.loads(dest.read_bytes())
        if old.get("categories") and not old.get("errors") and all(
            row.get("file") and not row.get("issues") and not row.get("pending")
            for group in old["categories"].values() for row in group
        ):
            save(dest.with_suffix(".previous.json"), old)

    def write():
        save(dest, report)

    for label in (["Starters"] if session.args.starters_only else CATALOGS):
        kind, count = CATALOGS[label]
        records = report["categories"][label] = []
        seen = set()
        for page in range(session.args.max_pages):
            print("Listing", "Imported SWF characters" if label == "Characters" else label, "page", page + 1, flush=True)
            try:
                if session.args.catalog_dir:
                    src = session.args.catalog_dir / f"{label}-{page}.json"
                    if page == 0 and not src.exists():
                        print("No local catalog for", label)
                        raise Missing("missing " + label + "-0.json")
                    raw = src.read_bytes()
                    rows, more = listing(raw, kind, count)
                    report["routes"][label] = "local"
                else:
                    rows, more = online_catalog(session, label, page, report["routes"])
                print(label, "entries on this page", len(rows), flush=True)
            except Stop:
                raise
            except Exception as e:
                report["errors"].append(
                    label
                    + " "
                    + (str(e) if isinstance(e, Missing) else type(e).__name__)
                )
                print(report["errors"][-1])
                write()
                break
            batch = []
            new = 0
            for row in rows:
                info = metadata(row)
                uid = (info.get("id"), info.get("enc_asset_id"))
                if uid in seen and uid != (None, None):
                    continue
                seen.add(uid)
                new += 1
                records.append(dict(meta=info, pending=True))
                batch.append((row, records[-1]))
            write()
            for i, (row, row_record) in enumerate(batch):
                info = row_record["meta"]

                print(f"{label} {len(records)-new+i+1}/{len(records)}", flush=True)
                try:
                    row_record.update(imported_file(archive, session.uid, label, row))
                except Stop:
                    raise
                except Exception as e:
                    row_record["issues"] = [
                        str(e) if isinstance(e, Missing) else type(e).__name__
                    ]
                row_record.pop("pending")
                if label == "Starters" or i % 20 == 0:
                    write()
            write()
            if not more:
                break
            if not new or page + 1 == session.args.max_pages:
                report["errors"].append(label + " pagination incomplete")
                break
    write()
    gaps = sum(
        bool(r.get("issues")) for rows in report["categories"].values() for r in rows
    )
    print(
        "Imports with issues:",
        gaps,
        "Catalog errors:",
        len(report["errors"]),
        "See imports/index.json",
    )
    return bool(gaps or report["errors"])


class Session:
    def __init__(self, d, args):
        self.d = d
        self.args = args
        self.errors = []
        self.report = {"errors": self.errors, "movies": {}}
        self.cards = {}

    def pause(self):
        now = time.monotonic()
        remaining = getattr(self, "_next", now) - now
        if remaining > 0:
            time.sleep(remaining)
        self._next = time.monotonic() + self.args.delay

    def fetch(self, path, form):
        for mid in getattr(self.args, "skip_thumbnail", []):
            if re.fullmatch(ID, mid) and re.fullmatch(
                r"/+(?:movie_thumbs|assets/[0-9]+/assets/movie)/thumb-"
                + re.escape(mid)
                + r"(?:-[0-9a-fA-F-]{36})?\.png",
                path,
            ):
                raise Missing("thumbnail skipped by request")
        while True:
            try:
                return self.request(path, form)
            except Stop as problem:
                print(problem, flush=True)
                print(
                    "Browser paused. Check login or verification. For rate limits wait for Retry-After. Return to Dashboard > Videos on the same account."
                )
                try:
                    choice = (
                        input("Enter to retry this file, or Q to quit: ")
                        .strip()
                        .lower()
                    )
                except EOFError:
                    raise problem
                if choice:
                    raise problem
                guard(self.d)
                state = self.d.execute_script(SCAN)
                if not state or state["owners"] != [self.uid]:
                    raise Stop(
                        "Could not verify the original dashboard owner. Restart when ready."
                    )

    def request(self, path, form):
        self.pause()
        guard(self.d)
        if urlsplit(self.d.current_url).path.rstrip("/") != "/dashboard":
            raise Stop("Left dashboard")
        if not self.d.execute_script(
            "return !!document.querySelector('#animation_block')"
        ):
            raise Stop("Dashboard no longer visible")
        if isinstance(form, dict) and not self.d.execute_script(
            "return !!window.__ftCatalogBody"
        ):
            status = self.d.execute_async_script(STUDIO)
            if status != 200:
                raise Stop(
                    "Studio session unavailable. Check login and verification before retrying."
                )
            self.pause()
        status, payload, *retry = self.d.execute_async_script(FETCH, path, form)
        if status in (429, 503) or (retry and retry[0]):
            wait = max(60, retry[0] if retry else 0)
            self._next = time.monotonic() + wait
            self.args.delay = max(4, self.args.delay)
            raise Stop(f"HTTP {status}. Cooldown of {wait}s enforced before retry.")
        if status == -3:
            raise StudioUnavailable()
        if status == -2:
            raise Stop(
                "Fetch failed. Check network or a blocked cross-origin redirect."
            )
        chunked = len(retry) == 2 and path.endswith(".flv") and status == 200
        if status == 206:
            raise Missing("HTTP 206 partial content")
        if status in (0, 401, 403, 429, 503) or (status == 200 and payload is None and not chunked):
            raise Stop(
                f"HTTP {status}, redirect, or challenge. Stop and check browser before resuming. Respect any Retry-After."
            )
        if not payload and not chunked:
            raise Missing("HTTP " + str(status) if status > 0 else "network error")
        data = video_parts(self.d, retry[1]) if chunked else base64.b64decode(payload, validate=True)
        head = data[:65536].lower()
        html = head.lstrip().startswith((b"<!doctype html", b"<html"))
        if b"anubis_challenge" in head or (
            html
            and any(
                mark in head
                for mark in (
                    b"anubis",
                    b"captcha",
                    b"checking your browser",
                    b"access denied",
                    b"too many requests",
                    b"just a moment",
                    b"verify you are human",
                    b"loginform",
                    b"siteloginbox",
                    b"password",
                )
            )
        ):
            raise Stop("Verification or login page received. Check the browser.")
        if html:
            if path.lstrip("/").startswith("movie_thumbs/"):
                raise Missing("server returned HTML instead of an image")
            raise Stop("Unexpected page. Check browser before resuming.")
        return data

    def record(self):
        if getattr(self.args, "characters_only", False) or getattr(self.args, "imports_only", False) or getattr(
            self.args, "starters_only", False
        ):
            return
        save(
            self.root
            / (
                "screenshots.json"
                if getattr(self.args, "screenshots_only", False)
                else "report.json"
            ),
            self.report,
        )

    def shot(self, label):
        if self.args.no_screenshots:
            return
        print("Capturing", label, flush=True)
        for attempt in range(2):
            try:
                screenshot(
                    self.d,
                    self.root / "pages" / self.runid / (label + ".png"),
                    getattr(self.args, "page_wait", 30),
                )
                return True
            except Stop:
                raise
            except TimeoutError as exc:
                if not attempt:
                    print("Waiting again:", exc, flush=True)
                    continue
                reason = str(exc)
            except Exception as exc:
                reason = type(exc).__name__
            error = f"Screenshot failed {label}: {reason}"
            print(error)
            self.errors.append(error)
            self.record()
            return False

    def scan(self):
        d = self.d

        def ready():
            state = d.execute_script(SCAN)
            return state if state and (state["rows"] or state["total"] == 0) else None

        state = wait_for(ready)
        if not state:
            raise Stop(
                "No video cards. Open Dashboard > Videos in the selected browser."
            )
        owners = state["owners"]
        if len(owners) > 1:
            raise Stop("Mixed dashboard owner IDs")
        self.uid = owners[0] if owners else self.args.user_id
        if (
            not self.uid
            or not self.uid.isdigit()
            or (self.args.user_id and self.args.user_id != self.uid)
        ):
            raise Stop(
                "Owner missing or mismatched. Check your numeric profile ID with --user-id."
            )
        self.root = self.args.out / self.uid
        self.runid = time.strftime("%Y%m%d-%H%M%S")
        self.report["expected"] = total = state["total"]
        if total is None:
            self.errors.append("unknown dashboard total")
        for page in range(1, self.args.max_pages + 1):
            guard(d)
            if any(o != self.uid for o in state["owners"]):
                raise Stop("Dashboard account changed")
            for mid, thumb, status in state["rows"]:
                if re.fullmatch(ID, mid):
                    self.cards[mid] = (thumb, status)
            print(f"Dashboard {len(self.cards)}/{total}", flush=True)
            self.report["inventory"] = {k: v[1] for k, v in self.cards.items()}
            self.record()
            if total is not None and len(self.cards) >= total:
                break
            if page == self.args.max_pages:
                self.errors.append("Dashboard page limit reached")
                break
            state = self.next_video_batch(ready)
            if not state:
                self.errors.append("More did not add any videos")
                break
        if len(self.cards) != total:
            self.errors.append("dashboard count mismatch")
            self.record()
            expected = total if total is not None else "unknown"
            print(f"WARNING: Incomplete dashboard. Found {len(self.cards)} of {expected} videos.",
                  "No more videos will be downloaded unless you retry.", flush=True)
            if not sys.stdin or not sys.stdin.isatty() or input(
                "Press Enter to stop and run again later, or type PARTIAL to save only the videos found: "
            ).strip().upper() != "PARTIAL":
                raise Stop("Incomplete dashboard. Run again in the same backup folder.")
        self.record()

    def next_video_batch(self, ready):
        d = self.d

        def changed():
            guard(d)
            current = ready()
            if current:
                if any(o != self.uid for o in current["owners"]):
                    raise Stop("Dashboard account changed")
                if any(re.fullmatch(ID, row[0]) and row[0] not in self.cards
                       for row in current["rows"]):
                    return current

        def available():
            # A late response can arrive while the button is hidden or during backoff.
            fresh = changed()
            if fresh:
                return fresh, None
            buttons = visible(d, "#more_animations .loaded a")
            if buttons:
                return None, buttons[0]

        reason = "More button unavailable"
        for attempt in range(1, 4):
            if attempt > 1:
                time.sleep(2 ** (attempt - 1))
            self.pause()
            try:
                result = wait_for(available, 10)
                if result:
                    current, button = result
                    if current:
                        return current
                    d.execute_script(CENTER_MORE, button)
                    try:
                        button.click()
                    except Exception as exc:
                        if type(exc).__name__ != "ElementClickInterceptedException":
                            raise
                        current = changed()
                        if current:
                            return current
                        if not d.execute_script(ACTIVATE_MORE, button):
                            raise
                        print("More was covered. Activated the dashboard link directly.", flush=True)
                    current = wait_for(changed, 45)
                    if current:
                        return current
                    reason = "No new videos after 45 seconds"
                else:
                    reason = "More button unavailable"
            except Stop:
                raise
            except Exception as exc:
                reason = type(exc).__name__
            message = f"After {len(self.cards)} videos, attempt {attempt}/3: {reason}"
            self.report.setdefault("dashboard_retries", []).append(message)
            print(message, flush=True)
        return changed()

    def download(self):
        archive = Archive(self.root, self.fetch)
        for first in (True, False):
            print("Saving original projects" if first else "Restoring media")
            for i, (mid, (thumb, status)) in enumerate(self.cards.items(), 1):
                if not first and "file" not in self.report["movies"][mid]:
                    continue
                print(f"[{i}/{len(self.cards)}] {mid} ({status})", flush=True)
                try:
                    entry = archive.movie(self.uid, mid, thumb, first)
                except Stop:
                    raise
                except Exception as e:
                    entry = self.report["movies"].get(mid, {})
                    entry["issues"] = [
                        str(e) if isinstance(e, Missing) else type(e).__name__
                    ]
                self.report["movies"][mid] = entry
                if entry["issues"]:
                    print("  Incomplete:", entry["issues"][0])
                self.record()

    def expand_for_capture(self, label):
        limit = self.args.screenshot_more
        if limit == 0 or label not in ("home", "profile", "public-videos", "favorites"):
            return
        d = self.d
        url = d.current_url
        count = 0
        timeout = self.args.page_wait

        def ready():
            guard(d)
            if d.current_url != url:
                raise Stop("Page changed during screenshot preparation")
            state = d.execute_script(PAGE_STATE)
            return state if state[0] and state[1] else None

        while limit is None or count < limit:
            before = wait_for(ready, timeout)
            if not before:
                break
            found, height, width = d.execute_script(MORE_STATE, False)
            if not found:
                break
            if width * (height + max(height // (count + 1), 1000)) > 155000000:
                self.errors.append(label + " stopped expanding near the screenshot size limit")
                break
            self.pause()
            guard(d)
            if d.current_url != url or not d.execute_script(MORE_STATE, True)[0]:
                break
            count += 1
            print("Loading more", label, count, flush=True)

            def grew():
                after = ready()
                return after and after[2] > height and (after[4] > before[4] or after[5] > before[5])

            if not wait_for(grew, timeout):
                self.errors.append(label + " stopped expanding because the page did not grow")
                break
            time.sleep(0.5)
        self.report.setdefault("screenshot_expansions", {})[label] = count

    def pages(self):
        if self.args.no_screenshots:
            return
        d = self.d
        self.shot("videos")
        self.record()
        profile = "/user/" + self.uid
        for label, path in [
            ("home", "/dashboard/#main"),
            ("badges", "/dashboard/#badges"),
            ("friends", "/dashboard/#friends"),
            ("profile", profile),
            ("public-videos", profile + "#animation"),
            ("favorites", profile + "#recommendations"),
        ]:
            if label == "home" and getattr(self.args, "skip_home", False):
                continue
            try:
                self.pause()
                d.get(SITE + path)
                time.sleep(2)
                guard(d)
                if d.current_url.rstrip("/") != (SITE + path).rstrip("/"):
                    self.errors.append("redirect " + label)
                    continue
                self.expand_for_capture(label)
                self.shot(label)
            except Stop:
                raise
            except Exception:
                self.errors.append("failed page " + label)
            self.record()


def startup_error(stage, exc):
    message = getattr(exc, "msg", "") or ""
    lines = []
    for line in message.splitlines()[:4]:
        if re.search(
            r"cookie|password|token|authorization|session.?id|https?://|secret",
            line,
            re.I,
        ):
            continue
        lines.append(re.sub(r"[A-Za-z0-9_=-]{40,}", "[redacted]", line.strip())[:240])
    return Stop(f"{stage} ({type(exc).__name__}): " + " ".join(lines))


def launch(a):
    from selenium import webdriver
    from selenium.common.exceptions import InvalidArgumentException

    firefox = a.browser in ("firefox", "waterfox")
    o = webdriver.FirefoxOptions() if firefox else webdriver.ChromeOptions()
    if a.binary:
        o.binary_location = str(a.binary.resolve())
    if a.profile and not a.profile.is_dir():
        raise Stop("Profile directory not found")
    if firefox:
        if a.profile:
            o.add_argument("-profile")
            o.add_argument(str(a.profile.resolve()))
        driver = webdriver.Firefox(
            options=o,
            service=webdriver.FirefoxService(
                executable_path=a.driver, log_output=os.devnull
            ),
        )
    else:
        if a.profile:
            o.add_argument("--user-data-dir=" + str(a.profile.resolve()))
            o.add_argument("--profile-directory=" + a.profile_name)
        if a.browser == "edge":
            edge = webdriver.EdgeOptions()
            for arg in o.arguments:
                edge.add_argument(arg)
            if a.binary:
                edge.binary_location = o.binary_location
            driver = webdriver.Edge(
                options=edge,
                service=webdriver.EdgeService(
                    executable_path=a.driver, log_output=os.devnull
                ),
            )
        else:
            driver = webdriver.Chrome(
                options=o,
                service=webdriver.ChromeService(
                    executable_path=a.driver, log_output=os.devnull
                ),
            )
    for setting, apply in [
        ("script timeout", lambda: driver.set_script_timeout(180)),
        ("window size", lambda: driver.set_window_size(1500, 950)),
    ]:
        try:
            apply()
        except InvalidArgumentException as exc:
            print(startup_error(setting, exc), "Continuing with the browser default.")

    return driver


def list_profiles():
    """List standard profile paths only. The browser handles authentication."""
    home = Path.home()
    if os.name == "nt":
        local = Path(os.environ["LOCALAPPDATA"])
        roaming = Path(os.environ["APPDATA"])
        dirs = {
            "chrome": local / "Google/Chrome/User Data",
            "chromium": local / "Chromium/User Data",
            "edge": local / "Microsoft/Edge/User Data",
            "waterfox": roaming / "Waterfox/Profiles",
            "firefox": roaming / "Mozilla/Firefox/Profiles",
        }
    elif sys.platform == "darwin":
        base = home / "Library/Application Support"
        dirs = {
            "chrome": base / "Google/Chrome",
            "chromium": base / "Chromium",
            "edge": base / "Microsoft Edge",
            "waterfox": base / "Waterfox/Profiles",
            "firefox": base / "Firefox/Profiles",
        }
    else:
        base = home / ".config"
        dirs = {
            "chrome": base / "google-chrome",
            "chromium": base / "chromium",
            "edge": base / "microsoft-edge",
            "waterfox": home / ".waterfox",
            "firefox": home / ".mozilla/firefox",
        }
    found = False
    for name, root in dirs.items():
        if not root.is_dir():
            continue
        for child in root.iterdir():
            if not child.is_dir():
                continue
            if name in ("waterfox", "firefox"):
                if not (child / "prefs.js").is_file():
                    continue
                print(f'--browser {name} --profile "{child}"')
            else:
                if not re.fullmatch(r"Default|Profile [0-9]+", child.name):
                    continue
                print(
                    f'--browser {name} --profile "{root}" --profile-name "{child.name}"'
                )
            found = True
    if not found:
        print("No standard profiles found. Use a fresh login or specify --profile.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--audit", nargs="+", type=Path, help="check local ZIPs without network access"
    )
    p.add_argument("--out", type=Path, default=Path("FlashThemes-backup"))
    p.add_argument(
        "--browser",
        choices=["chrome", "chromium", "edge", "firefox", "waterfox"],
        default="chrome",
    )
    p.add_argument("--binary", type=Path)
    p.add_argument("--driver")
    p.add_argument(
        "--profile",
        type=Path,
        help="Closed Firefox profile or Chromium user data directory",
    )
    p.add_argument("--profile-name", default="Default")
    p.add_argument(
        "--user-id", help="numeric profile ID to verify or use when unavailable"
    )
    p.add_argument(
        "--delay",
        type=float,
        default=1,
        help="Minimum seconds between request starts (default 1)",
    )
    p.add_argument(
        "--chromium-profile", type=Path, help="Full Profile Path from chrome://version"
    )
    p.add_argument("--max-pages", type=int, default=100)
    p.add_argument("--screenshot-more", type=screenshot_limit, default=3, metavar="N|all",
                   help="Load up to N more batches per feed before one screenshot (default 3, 0 skips, all until exhausted or size limit)")
    p.add_argument("--skip-home", action="store_true", help="Omit the news feed")
    p.add_argument("--no-screenshots", action="store_true")
    p.add_argument(
        "--list-profiles",
        action="store_true",
        help="Show standard profile paths without reading cookies",
    )
    p.add_argument(
        "--skip-thumbnail",
        action="append",
        default=[],
        metavar="MOVIE_ID",
        help="Skip fetching one thumbnail while preserving the project and media",
    )
    p.add_argument(
        "--screenshots-only",
        action="store_true",
        help="Capture pages without downloading projects or replacing report.json",
    )
    p.add_argument(
        "--page-wait", type=int, default=30, help="Seconds per page readiness phase"
    )
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--characters-only", action="store_true", help="Save Character Creator designs and thumbnails only")
    p.add_argument("--skip-characters", action="store_true", help="Skip the separate Character Creator library")
    p.add_argument("--cc-theme", action="append", default=[], type=str, help="Additional Character Creator theme ID")
    modes.add_argument("--imports-only", action="store_true")
    modes.add_argument("--starters-only", action="store_true")
    modes.add_argument("--skip-imports", action="store_true")
    p.add_argument(
        "--catalog-dir",
        type=Path,
        help="Read saved Response JSON instead of live Studio listings",
    )
    p.add_argument("--version", action="version", version=__doc__)
    p.add_argument("--convert", nargs="+", type=Path, help="Repair existing ZIPs offline and save beside the inputs")
    p.add_argument("--check-runtime", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.check_runtime:
        from compat import check_runtime
        check_runtime()
        return 0
    if a.convert:
        from compat import convert
        failed = False
        for src in a.convert:
            try:
                result = convert(src)
                failed |= bool(result["warnings"])
            except Exception as exc:
                print("Could not convert", src, exc)
                failed = True
        return int(failed)
    if getattr(sys, "frozen", False) and len(sys.argv) == 1:
        a.out = Path.home() / "FlashThemes-backup"
        print("FlashThemes Export Tool 1.0.9")
        print("1. Sign in to your own account in the browser that opens.")
        print("2. Go to Dashboard > Videos. Come back here and press Enter.")
        print("3. Leave the browser open while your videos, imports, characters and pages are saved.")
    if any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", x) for x in a.cc_theme):
        p.error("Invalid theme ID")
    if a.characters_only and (a.catalog_dir or a.screenshots_only or a.skip_characters):
        p.error("Character Creator discovery needs a live sign-in")
    if a.catalog_dir and not any(a.catalog_dir.glob("*-0.json")):
        p.error("No category-0.json files found")
    if (a.imports_only or a.starters_only) and a.screenshots_only:
        p.error("Select one mode")
    if a.page_wait < 3 or (a.screenshots_only and a.no_screenshots):
        p.error("Use a page wait of at least 3 seconds and only one screenshot mode")
    if a.list_profiles:
        list_profiles()
        return 0
    if a.chromium_profile:
        folder = a.chromium_profile.resolve()
        if a.profile or not a.binary or not (folder / "Preferences").is_file():
            p.error(
                "Use --binary and the full Chromium Profile Path including Default or Profile N, without --profile"
            )
        a.browser, a.profile, a.profile_name = "chromium", folder.parent, folder.name
    if a.browser == "waterfox" and not a.binary and not a.audit:
        p.error("Specify --binary pointing to Waterfox")
    if not re.fullmatch(r"[A-Za-z0-9 _-]+", a.profile_name):
        p.error("Invalid profile name")
    if a.audit:
        bad = False
        for path in a.audit:
            try:
                _, title, needed, issues = parse_zip(path.read_bytes())
                print(
                    clean(title), len(needed), "missing", *needed, *issues, sep="\n  "
                )
                bad |= bool(needed or issues)
            except Exception:
                print("Invalid archive")
                bad = True
        return int(bad)
    if not 1 <= a.delay <= 3600 or a.max_pages < 1:
        p.error("delay must be 1 to 3600 seconds and max-pages positive")
    if a.profile and (
        a.profile.resolve().is_relative_to(a.out.resolve())
        or a.out.resolve().is_relative_to(a.profile.resolve())
    ):
        p.error("Keep browser profiles outside backup folders")
    a.out = a.out.resolve()
    print("Backup destination:", a.out, flush=True)
    import selenium

    print("Selenium", selenium.__version__)
    if a.driver and a.browser in ("chrome", "chromium"):
        import subprocess

        output = subprocess.run(
            [str(Path(a.driver).resolve()), "--version"],
            capture_output=True,
            timeout=10,
        )
        match = re.search(rb"ChromeDriver [0-9.]+", output.stdout)
        if match:
            print(match.group().decode())
    try:
        d = launch(a)
    except Stop:
        raise
    except Exception as exc:
        raise startup_error("Browser startup", exc) from None
    print("Browser started", d.capabilities.get("browserVersion", ""))
    s = Session(d, a)
    try:
        try:
            d.get(SITE + "/dashboard/#videos")
        except Exception as exc:
            raise startup_error("Dashboard navigation", exc) from None
        if not wait_for(lambda: d.execute_script(SCAN), 5):
            input(
                "Sign in or complete verification in the browser. Open Dashboard > Videos, then press Enter here. "
            )
        guard(d)
        if urlsplit(d.current_url).path.rstrip("/") != "/dashboard":
            raise Stop("Expected Dashboard > Videos")
        if a.imports_only or a.starters_only or a.characters_only:
            info = wait_for(lambda: d.execute_script(SCAN))
            if not info or len(info["owners"]) != 1:
                raise Stop("Cannot verify dashboard owner")
            s.uid = info["owners"][0]
            if a.user_id and a.user_id != s.uid:
                raise Stop("Owner mismatch")
            s.root = a.out / s.uid
            print("Your export folder:", s.root, flush=True)
            return int(export_libraries(s))
        s.scan()
        print("Your export folder:", s.root.resolve(), flush=True)
        if not a.screenshots_only:
            s.download()
        export_libraries(s)
        s.pages()
        s.record()
        if a.screenshots_only:
            print("See pages folder and screenshots.json")
            return int(bool(s.errors))
        movies = s.report["movies"]
        print(
            len([m for m in movies.values() if "file" in m]),
            "ZIPs saved. See report.json.",
        )
        if "dashboard count mismatch" in s.errors:
            print("WARNING: Partial backup. Run again to find the remaining videos.")
        return int(bool(s.errors or any(m["issues"] for m in movies.values())))
    except (Stop, KeyboardInterrupt) as reason:
        if hasattr(s, "root"):
            s.errors.append("interrupted")
            s.record()
        if isinstance(reason, Stop) and not hasattr(s, "uid"):
            print(reason)
            input("Press Enter to close the browser. ")
        raise
    finally:
        try:
            d.quit()
        finally:
            show_folder(getattr(s, "root", a.out))


def show_folder(folder):
    folder = folder.resolve()
    print("\nYOUR BACKUP FOLDER" if folder.is_dir() else "\nBACKUP DESTINATION (folder not created)", flush=True)
    print(folder, flush=True)
    if folder.is_dir() and sys.platform == "win32":
        print("Press Windows + R, paste the path above and press Enter.", flush=True)


def protect_console():
    """Temporarily disable QuickEdit on a Windows console input handle."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        handle = kernel.GetStdHandle(-10)
        mode = wintypes.DWORD()
        if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            return disable_quickedit(kernel.SetConsoleMode, handle, mode.value)
    except (AttributeError, OSError, ValueError):
        pass
    return None


def disable_quickedit(set_mode, handle, original):
    quick_edit, extended = 0x40, 0x80
    if original & quick_edit and set_mode(handle, (original | extended) & ~quick_edit):
        return lambda: set_mode(handle, original | extended)
    return None


def run():
    try:
        return main()
    except Stop as e:
        print(e)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Run again to resume.")
        return 130
    except Exception as e:
        print(type(e).__name__, "Check browser, driver, profile and disk space.")
        return 2

if __name__ == "__main__":
    restore = protect_console()
    try:
        code = run()
    finally:
        if restore:
            restore()
    if getattr(sys, "frozen", False) and len(sys.argv) == 1:
        print("Export finished." if not code else "Some items may be missing. Check the messages above. Run again to resume.")
        try:
            input("Press Enter to close. ")
        except (EOFError, KeyboardInterrupt):
            pass
    sys.exit(code)
