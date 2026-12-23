import io
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from zipfile import ZipFile
import characters
import backup


class Characters(unittest.TestCase):
    def test_character_library(self):
        image = io.BytesIO()
        backup.Image.new('RGB',(12,12)).save(image,'PNG')
        design = b'<cc_char><component type="hair" component_id="custom"/></cc_char>'
        calls = []
        def fetch(path, form):
            calls.append(path)
            if 'getThemeList' in path:
                return b'<themes><theme id="family"/><theme id="extra"/></themes>'
            if 'getUserAssetsXml' in path:
                self.assertEqual(form['is_cc'],'Y')
                if form['themeId'] == 'extra':
                    return b'<ugc moreChar="0"/>'
                n = '1' if form['themeId']=='family' else '2'
                return f'<ugc moreChar="0"><char isCC="Y" id="c-{n}" name="Untitled" enc_asset_id="c-90" thumbnail_url="/char_thumbs/c-{n}.png"/></ugc>'.encode()
            if 'thumb' in path:
                return image.getvalue()
            if 'c-1' in path:
                return design
            raise backup.Missing('not available')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'originals').mkdir()
            with ZipFile(root/'originals'/'sample.zip','w') as z:
                z.writestr('ugc.char.c-2.xml',design)
            session = SimpleNamespace(uid='123',args=SimpleNamespace(max_pages=2,cc_theme=[]),root=root,fetch=fetch)
            for _ in range(2):
                self.assertTrue(backup.run_characters(session))
            for n in ('1','2'):
                self.assertEqual((root/'Characters'/('c-'+n)/f'ugc.char.c-{n}.xml').read_bytes(),design)
            self.assertEqual(calls.count('/char_thumbs/c-1.png'),1)
            self.assertFalse(any('c-90' in p for p in calls))
            self.assertEqual(backup.json.loads((root/'Characters/index.json').read_text())['characters']['c-2']['source'],'project snapshot')

    def test_invalid_response(self):
        with self.assertRaises(backup.Missing):
            characters.definition(b'<html><body/></html>',backup)

class MainExport(unittest.TestCase):
    def test_library_modes(self):
        from unittest.mock import patch
        for mode in ('normal','imports_only','skip_imports','skip_characters',
                     'characters_only','screenshots_only','starters_only','catalog_dir'):
            args = SimpleNamespace(**{flag: flag == mode for flag in (
                'imports_only','skip_imports','skip_characters','characters_only',
                'screenshots_only','starters_only','catalog_dir')})
            session = SimpleNamespace(args=args,errors=[])
            with patch.object(backup,'run_imports',return_value=True) as imports, patch.object(
                    backup,'run_characters',return_value=False) as creator:
                backup.export_libraries(session)
                self.assertEqual(creator.call_count,int(mode in ('normal','imports_only','characters_only')))
                self.assertEqual(imports.call_count,int(mode not in ('skip_imports','characters_only','screenshots_only')))
