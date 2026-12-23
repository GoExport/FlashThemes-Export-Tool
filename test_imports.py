import json, io, tempfile, unittest
from types import SimpleNamespace
from pathlib import Path
from zipfile import ZipFile
import backup as b


def response(content, more=0):
    return json.dumps(
        {"status": "ok", "data": {"xml": f'<ugc more="{more}">{content}</ugc>'}}
    ).encode()


class ImportTests(unittest.TestCase):
    def test_sound(self):
        rows, more = b.listing(
            response(
                '<sound id="2222222222222222222.mp3" subtype="tts" enc_asset_id="a-123" name="TTS Clip"><tags>sample</tags></sound>',
                1,
            ),
            "sound",
            1000,
        )
        self.assertTrue(more)
        self.assertEqual(rows[0]["id"], "2222222222222222222.mp3")
        self.assertEqual(rows[0]["tags"], "sample")

    def test_starters(self):
        listing = response(
            '<movie title="Example" id="Demo1234" path="movie/thumb-Demo1234.png" thumbnail_url="https://flashthemes.net/assets/99999/assets/movie/thumb-Demo1234-00000000-0000-0000-0000-000000000000.png" enc_asset_id="s-123" numScene="1"><tags>demo</tags></movie>'
        )
        buf = io.BytesIO()
        with ZipFile(buf, "w") as z:
            z.writestr("movie.xml", "<film><scene/></film>")
            z.writestr("ugc.xml", "<theme/>")
        png = io.BytesIO()
        b.Image.new("RGB", (32, 32)).save(png, "PNG")
        log = []

        def fetch(path, form):
            log.append(path)
            if path == "/api_v2/assets/imported":
                self.assertEqual(form, dict(type="movie", count=50, page=0))
                return listing
            if path == "/goapi/getMovie/?userId=1234&movieId=Demo1234":
                return b"0" + buf.getvalue()
            if path.startswith("/assets/99999/assets/movie/thumb-Demo1234-"):
                return png.getvalue()
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as tmp:
            s = SimpleNamespace(
                root=Path(tmp),
                uid="1234",
                fetch=fetch,
                args=SimpleNamespace(starters_only=True, max_pages=5, catalog_dir=None),
            )
            self.assertFalse(b.run_imports(s))
            with ZipFile(next((s.root / "Starters").glob("*.zip"))) as z:
                self.assertEqual(z.read("thumbnail.png"), png.getvalue())
            s.args.catalog_dir = s.root
            (s.root / "Starters-0.json").write_bytes(listing)
            self.assertFalse(b.run_imports(s))
            self.assertEqual(len(log), 3)

    def test_categories(self):
        self.assertEqual(b.catalog_request("Videos", 0, "1")[1]["subtype"], "video")
        self.assertEqual(b.catalog_request("Characters", 0, "1")[1]["is_cc"], "N")
        self.assertEqual(
            b.listed_path("https://example.org/assets/1/assets/movie/a.png"), ""
        )
        self.assertNotIn("utk", b.metadata(dict(utk="test", id="1")))

class CaptureTests(unittest.TestCase):
    def test_each_page_once(self):
        from unittest.mock import Mock, patch
        for skip in (False, True):
            d = Mock()
            d.get.side_effect = lambda url: setattr(d, 'current_url', url)
            d.execute_script.return_value = []
            s = b.Session(d, SimpleNamespace(no_screenshots=False, skip_home=skip, max_pages=10, screenshot_more=3, page_wait=2))
            s.uid = '1234'
            shots = []
            s.expand_for_capture = Mock()
            s.shot = lambda name: shots.append(name) or True
            s.pause = s.record = lambda: None
            with patch.object(b, 'guard'), patch.object(b.time, 'sleep'):
                s.pages()
            expected = ['videos', 'home', 'badges', 'friends', 'profile', 'public-videos', 'favorites']
            if skip:
                expected.remove('home')
            self.assertEqual(shots, expected)
            self.assertFalse(s.errors)
            self.assertEqual(s.expand_for_capture.call_count, 5 if skip else 6)

    def test_preview(self):
        png = io.BytesIO()
        b.Image.new("RGB", (16,16)).save(png, "PNG")
        with tempfile.TemporaryDirectory() as tmp:
            archive = b.Archive(Path(tmp), lambda path,form: png.getvalue())
            row = dict(id='11112222.flv',asset_url='/assets/99999/assets/video/11112222.png')
            result = b.imported_file(archive,'1234','Videos',row)
            self.assertTrue(result['issues'])
            self.assertNotIn('file',result)
            self.assertTrue((archive.root/result['preview']).exists())

class Catalog17Tests(unittest.TestCase):
    def test_font_result(self):
        from unittest.mock import patch
        key = '1111111111111111111'
        path = f'/assets/99999/assets/font/{key}/{key}.swf'
        raw = json.dumps(dict(status='ok', result=[dict(id=key, fontPath=b.SITE+path)])).encode()
        rows, more = b.listing(raw, 'font', 50)
        self.assertFalse(more)
        with tempfile.TemporaryDirectory() as tmp, patch.object(b,'check_font',return_value=b'font'):
            a = b.Archive(Path(tmp),lambda url, form: b'font' if url == path else None)
            result = b.imported_file(a,'1234','Text',rows[0])
            self.assertEqual((a.root/result['file']).read_bytes(),b'font')
        self.assertEqual(b.listing(b'data:text/plain,<ugc moreChar="0"/>','char',1000),([],False))

    def test_video_parts(self):
        from unittest.mock import Mock
        data = b'FLV'+bytes(2097152)
        driver = Mock()
        driver.execute_async_script.side_effect = lambda js,a,z: b.base64.b64encode(data[a:z])
        self.assertEqual(b.video_parts(driver,len(data)), data)
        self.assertEqual(driver.execute_async_script.call_count,3)
        driver.execute_async_script.side_effect = lambda *args: 'AAAA'
        self.assertRaises(b.Missing,b.video_parts,driver,len(data))
        self.assertEqual(driver.execute_script.call_count,2)

class ContainerTests(unittest.TestCase):
    def test_mp4_at_flv_url(self):
        def box(tag):
            return (16).to_bytes(4,'big') + tag + bytes(8)
        data = box(b'ftyp') + box(b'moov') + box(b'mdat')
        self.assertRaises(b.Missing, b.check_media, '1.flv', data[:-1])
        self.assertRaises(b.Missing, b.check_media, '1.flv', data[:16])
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            a = b.Archive(Path(tmp),lambda url, form: calls.append(url) or data)
            for _ in range(2):
                item = b.imported_file(a,'1234','Videos',dict(id='11112222.flv'))
                self.assertEqual(item['file'],'imports/Videos/11112222.mp4')
                self.assertEqual((a.root/item['file']).read_bytes(),data)
            self.assertEqual(calls,['/goapi/getAsset/11112222.flv'])

class DiscoveryTests(unittest.TestCase):
    def test_xml_route(self):
        for label, entry in [('Starters','movie'), ('Backdrops','background'),
                             ('Props','prop'), ('Sound','sound'), ('Videos','prop subtype="video"')]:
            paths = []
            def fetch(path, form):
                paths.append(path)
                if path.startswith('/api'):
                    raise b.StudioUnavailable()
                self.assertEqual(form['movieOwnerId'], '123')
                return f'<ugc more="0"><{entry} id="123"/></ugc>'.encode()
            routes = {}
            session = SimpleNamespace(uid='123',fetch=fetch)
            rows, more = b.online_catalog(session,label,0,routes)
            self.assertEqual(len(rows),1)
            self.assertFalse(more)
            self.assertEqual(routes[label],'xml')
            self.assertEqual(paths,['/api_v2/assets/imported','/goapi/getUserAssetsXml/'])

    def test_reject_wrong_category_and_stop_on_challenge(self):
        s = SimpleNamespace(uid='123',fetch=lambda *args:b'<ugc><prop id="1.png"/></ugc>')
        self.assertRaises(b.Missing,b.online_catalog,s,'Videos',0,{'Videos':'xml'})
        def stop(*args):
            raise b.Stop('challenge')
        s.fetch = stop
        self.assertRaises(b.Stop,b.online_catalog,s,'Sound',0,{})

class FeedTests(unittest.TestCase):
    def test_feed_limits(self):
        from unittest.mock import Mock, patch
        for value, expected in [('0',0), ('3',3), ('all',5)]:
            driver = Mock(current_url=b.SITE+'/dashboard/#main')
            clicked = []
            def execute(script,*args):
                height = 1000 + 200*len(clicked)
                if script == b.PAGE_STATE:
                    return [True,True,height,1000,height,0,0]
                if script == b.MORE_STATE:
                    if len(clicked) == 5:
                        return [False,height,1000]
                    if args[0]:
                        clicked.append(True)
                    return [True,height,1000]
                raise AssertionError('unexpected page action')
            driver.execute_script.side_effect = execute
            session = b.Session(driver,SimpleNamespace(screenshot_more=b.screenshot_limit(value), page_wait=3))
            session.pause = lambda: None
            with patch.object(b,'guard'), patch.object(b.time,'sleep'):
                session.expand_for_capture('friends')
                self.assertFalse(clicked)
                session.expand_for_capture('home')
            self.assertEqual(len(clicked),expected)

class FolderTests(unittest.TestCase):
    def test_folder_message(self):
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'My exports' / '1234'
            for exists in (False, True):
                if exists:
                    folder.mkdir(parents=True)
                with redirect_stdout(io.StringIO()) as output:
                    b.show_folder(folder)
                self.assertIn(str(folder.resolve()), output.getvalue())
                self.assertEqual('folder not created' in output.getvalue(), not exists)
