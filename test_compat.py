import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from compat import convert, parse

class Compatibility(unittest.TestCase):
    def test_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'Example.zip'
            with ZipFile(path,'w') as z:
                z.writestr('movie.xml','<film><scene><action>ugc.c-123.walk.swf</action></scene></film>')
                z.writestr('ugc.xml','<theme id="ugc"><char id="c-123"/></theme>')
                z.writestr('ugc.char.c-123.xml','<cc_char><component type="bodyshape" theme_id="family" component_id="adam"/><component type="skeleton" theme_id="family" component_id="adam_001"/><component type="eye" theme_id="family" component_id="123456789"/></cc_char>')
            original = path.read_bytes()
            result = convert(path)
            self.assertTrue(Path(result["file"]).samefile(path.with_name("Example (repaired).zip")))
            self.assertEqual(original,path.read_bytes())
            self.assertEqual(result['characters'],1)
            with ZipFile(result['file']) as z:
                key = parse(z.read('ugc.xml'))[0].get('id')
                self.assertNotEqual(key,'c-123')
                self.assertIn(f'ugc.{key}.walk.swf'.encode(),z.read('movie.xml'))
                self.assertEqual(parse(z.read(f'ugc.char.{key}.xml'))[-1].get('component_id'),'009')
