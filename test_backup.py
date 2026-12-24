import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile
from PIL import Image
import backup as b


def sample():
    out = io.BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr(
            "movie.xml",
            "<film><meta><title>Test / one</title></meta><scene><bg><file>ugc.100.png</file></bg><char><action>ugc.c-7.walk.xml</action></char></scene><sound><sfile>ugc.123.mp3</sfile></sound></film>",
        )
        z.writestr(
            "ugc.xml",
            '<theme><background id="100.png"/><prop id="222.png"/><prop protected="Y" id="333.png"/><char id="c-7"/></theme>',
        )
        z.writestr(
            "ugc.char.c-7.xml", '<cc_char><component type="upper_body"/></cc_char>'
        )
    return out.getvalue()


class Tests(unittest.TestCase):
    def test_archive(self):
        data = sample()
        self.assertEqual(b.parse_zip(data), b.parse_zip(b"0" + data))
        buf = io.BytesIO()
        Image.new("RGB", (20, 10)).save(buf, "PNG")
        calls = []

        def fetch(path, form):
            calls.append(path)
            if form:
                self.assertEqual(path, "/goapi/getMovie/?userId=42&movieId=AbC")
                return b"\0" + data
            if path.endswith(".mp3"):
                return b"<html>login</html>"
            return buf.getvalue()

        with TemporaryDirectory() as folder:
            root = Path(folder)
            for _ in range(2):
                result = b.Archive(root, fetch).movie(
                    "42", "AbC", "//movie_thumbs/thumb-AbC.png"
                )
            self.assertEqual(len(calls), 6)
            copy = root / "videos" / "Wrapper Offline" / result["file"]
            self.assertEqual(Path(result["compatibility"]["file"]), copy)
            self.assertTrue(copy.is_file())
            self.assertFalse(any("333" in p for p in calls))
            self.assertEqual(len(result["issues"]), 2)
            with ZipFile(root / "videos" / result["file"]) as z, ZipFile(
                io.BytesIO(data)
            ) as original:
                for n in original.namelist():
                    self.assertEqual(z.read(n), original.read(n))
                for n in ["thumbnail.png", "ugc.bg.100.png", "ugc.prop.222.png"]:
                    self.assertEqual(z.read(n), buf.getvalue())
                self.assertNotIn("ugc.sound.123.mp3", z.namelist())

    def test_interrupt(self):
        def fetch(path, form):
            if form:
                return sample()
            raise b.Stop()

        with TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(b.Stop):
                b.Archive(root, fetch).movie("42", "x", None)
            self.assertEqual(
                next((root / "videos").glob("*.zip")).read_bytes(),
                next((root / "originals").glob("*.zip")).read_bytes(),
            )

    def test_invalid(self):
        with self.assertRaises(ValueError):
            b.parse_zip(b"<html>")
        with self.assertRaises(Exception):
            b.check_media("x.png", b"bad")
        self.assertNotIn("/", b.clean("a/b"))


if __name__ == "__main__":
    unittest.main()
