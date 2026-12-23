"""Back up the signed-in user's Character Creator library."""
import io
import re
from zipfile import ZipFile

ID = re.compile(r'c-[0-9]{1,24}')
THEME = re.compile(r'[A-Za-z0-9_-]{1,64}')


def unwrap(data, api):
    if data.startswith(b'PK'):
        with ZipFile(io.BytesIO(data)) as archive:
            names = [n for n in archive.namelist() if n.endswith('.xml')]
            if len(names) != 1:
                raise api.Missing('ambiguous XML package')
            data = archive.read(names[0])
    if data[:1] in (b'0', b'\0'):
        data = data[1:]
    return data


def definition(data, api):
    data = unwrap(data, api)
    root = api.xml(data)
    if root.tag != 'cc_char' or not len(root):
        raise api.Missing('no character definition')
    return data


def existing(root, api):
    found = {}
    themes = set()
    for path in (root / 'originals').glob('*.zip'):
        try:
            with ZipFile(path) as z:
                for name in z.namelist():
                    match = re.fullmatch(r'ugc\.char\.(c-[0-9]{1,24})\.xml', name)
                    if match:
                        found.setdefault(match[1], []).append(path)
                for node in api.xml(z.read('ugc.xml')).iter('char'):
                    theme = node.get('cc_theme_id', '')
                    if THEME.fullmatch(theme):
                        themes.add(theme)
        except Exception:
            continue
    return found, themes


def themes_from_xml(data, api):
    root = api.xml(unwrap(data, api))
    themes = set()
    for node in root.iter():
        for attr in ('cc_theme_id', 'ccThemeId', 'cc_theme', 'ccTheme'):
            value = node.get(attr, '')
            if THEME.fullmatch(value):
                themes.add(value)
        if node.tag.lower() in ('theme', 'cctheme', 'cc_theme'):
            key = node.get('id', '')
            if THEME.fullmatch(key) and key not in ('ugc', 'common', 'custom'):
                themes.add(key)
    return themes


def save_one(archive, api, row, projects, record):
    key = row['id']
    folder = archive.root / 'Characters' / key
    target = folder / ('ugc.char.' + key + '.xml')
    url = '/char_thumbs/' + key + '.png'
    if row.get('thumbnail_url') in (url, api.SITE + url):
        try:
            preview = folder / 'thumbnail.png'
            archive.cached(preview, url, lambda data: api.check_media('thumbnail.png', data) or data)
            record['thumbnail'] = preview.relative_to(archive.root).as_posix()
        except api.Missing:
            record['issues'].append('thumbnail unavailable')
    else:
        record['issues'].append('unrecognized thumbnail path')
    try:
        data = get_definition(archive, api, key, folder)
        record['source'] = 'library'
    except api.Missing as exc:
        record["library_error"] = str(exc)
        for project in projects.get(key, []):
            try:
                with ZipFile(project) as z:
                    data = definition(z.read(target.name), api)
                record['source'] = 'project snapshot'
                record['issues'].append('only the version from a project was recovered')
                break
            except Exception:
                continue
        else:
            record['issues'].append('definition unavailable')
            return
    api.atomic(target, data)
    record['file'] = target.relative_to(archive.root).as_posix()


def run(session, api):
    root = session.root
    archive = api.Archive(root, session.fetch)
    projects, themes = existing(root, api)
    themes.update(('family', 'cc2'))
    themes.update(session.args.cc_theme)
    report = {'themes': {}, 'characters': {}, 'errors': []}
    dest = root / 'Characters' / 'index.json'
    if dest.is_file():
        previous = api.json.loads(dest.read_bytes())
        if previous.get("characters") and not previous.get("errors") and all(
            r.get("file") and not r.get("issues") for r in previous["characters"].values()
        ):
            api.save(dest.with_suffix(".previous.json"), previous)
    common = dict(userId=session.uid, movieOwnerId=session.uid, themeId='custom', isLogin='1')
    try:
        available = themes_from_xml(session.fetch('/goapi/getThemeList/', dict(common, tlist='2016')), api)
        report['themeList'] = sorted(available)
        if not available:
            report['errors'].append('theme list empty or unrecognized')
        themes.update(available)
    except api.Stop:
        raise
    except Exception:
        report['errors'].append('theme discovery failed, using known themes')
    rows = {}
    print('Checking', len(themes), 'themes for your own characters', flush=True)
    for theme in sorted(themes):
        seen = set()
        print('Checking Character Creator library', theme, flush=True)
        for page in range(session.args.max_pages):
            try:
                data = session.fetch('/goapi/getUserAssetsXml/', catalog_form(common, theme, page))
                batch, more = api.listing(data, 'char', 1000)
                before = len(seen)
                for row in batch:
                    key = row.get('id', '')
                    if row.get('element') != 'char' or row.get('isCC') != 'Y' or not ID.fullmatch(key):
                        raise api.Missing('unexpected character listing')
                    if any(str(row.get(k,'')).lower() in ('y','1','true','yes') for k in
                           ('locked', 'protected', 'encrypted', 'isEncrypted')):
                        report['errors'].append(key + ' restricted, skipped')
                        continue
                    seen.add(key)
                    rows[key] = row
                if not more:
                    break
                if before == len(seen) or page + 1 == session.args.max_pages:
                    raise api.Missing('pagination incomplete')
            except api.Stop:
                raise
            except Exception as e:
                report['errors'].append(theme + ' ' + (str(e) if isinstance(e, api.Missing) else type(e).__name__))
                break
        report['themes'][theme] = len(seen)
        report.setdefault('themeIds', {})[theme] = sorted(seen)
        api.save(dest, report)
    for key, row in rows.items():
        report['characters'][key] = dict(meta=api.metadata(row), pending=True, issues=[])
    if not rows:
        print('No Character Creator designs returned. If you expected designs, check your Studio library.')
    api.save(dest, report)
    for i, (key, row) in enumerate(rows.items(), 1):
        print('Character', i, 'of', len(rows), key, flush=True)
        record = report['characters'][key]
        save_one(archive, api, row, projects, record)
        record.pop('pending')
        api.save(dest, report)
    count = sum('file' in rec for rec in report['characters'].values())
    print('Unique characters found', len(rows), 'across', len(themes), 'theme checks')
    print('Character definitions saved', count, 'of', len(rows), 'See Characters/index.json')
    return bool(report['errors'] or any(rec['issues'] for rec in report['characters'].values()))


def catalog_form(common, theme, page):
    return dict(common, type='char', is_cc='Y', cc_theme_id=theme,
                themeId=theme, page=page, count=1000)


def get_definition(archive, api, key, folder):
    return archive.cached(folder / 'original.xml', '/goapi/getCcCharCompositionXml/?assetId=' + key,
                          lambda b: definition(b, api), 'assetId=' + key)
