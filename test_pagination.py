import unittest
from unittest.mock import patch, Mock
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import backup as b


class ElementClickInterceptedException(Exception):
    pass


class Dashboard:
    current_url = b.SITE + "/dashboard/#videos"

    def __init__(self, total, mode):
        self.total, self.mode = total, mode
        self.now, self.count, self.clicks = 0, 10, 0
        self.due = None

    def find_elements(self, *args):
        return [] if self.mode == "hidden" else [self]

    def is_displayed(self):
        return True

    def click(self):
        if self.mode == "covered":
            raise ElementClickInterceptedException()
        self.clicks += 1
        if self.mode == "error" and self.clicks == 1:
            raise RuntimeError()
        if self.mode != "stall":
            self.due = self.now + ({"slow": 20, "late": 46}.get(self.mode, 1)
                                   if self.clicks == 1 else 1)

    def execute_script(self, script, *args):
        if script == b.CENTER_MORE:
            return
        if script == b.ACTIVATE_MORE:
            self.clicks += 1
            self.due = self.now + 1
            return True
        if script != b.SCAN:
            return self.mode == "challenge" and self.clicks > 0
        if self.due and self.now >= self.due:
            self.count = min(self.total, self.count + 10)
            self.due = None
        return dict(total=self.total, owners=["1"],
                    rows=[("Movie"+str(i), None, "draft") for i in range(self.count)])


class Pagination(unittest.TestCase):
    def scan(self, total, mode, answer=""):
        d = Dashboard(total, mode)
        clock = SimpleNamespace(monotonic=lambda: d.now, strftime=lambda _: "run",
                                sleep=lambda t: setattr(d, "now", d.now+t))
        with TemporaryDirectory() as folder, patch.object(b, "time", clock), \
                patch.object(b.sys, "stdin", Mock(isatty=lambda: True)), \
                patch("builtins.input", return_value=answer), patch("builtins.print"):
            self.session = b.Session(d, SimpleNamespace(out=Path(folder), delay=1,
                                      user_id=None, max_pages=100))
            self.session.scan()
        return self.session

    def test_full_inventory(self):
        for total, mode in [(14, "covered"), (99, "covered"), (219, "covered"), (218, "covered"), (69, "normal"), (218, "normal"), (218, "slow"),
                            (218, "error"), (218, "late")]:
            with self.subTest(mode=mode, total=total):
                session = self.scan(total, mode)
                self.assertEqual(len(session.cards), total)
                self.assertFalse(session.errors)
                self.assertEqual(session.d.clicks, (total-1)//10 + int(mode=="error"))

    def test_incomplete(self):
        for mode in ("hidden", "stall"):
            with self.assertRaises(b.Stop):
                self.scan(218, mode)
            self.assertEqual(len(self.session.report["dashboard_retries"]), 3)
        partial = self.scan(218, "stall", "PARTIAL")
        self.assertIn("dashboard count mismatch", partial.errors)
        self.assertEqual(len(partial.cards), 10)

    def test_challenge(self):
        with self.assertRaises(b.Stop):
            self.scan(218, "challenge")
        self.assertEqual(self.session.d.clicks, 1)

    def test_console(self):
        setter = Mock(return_value=True)
        restore = b.disable_quickedit(setter, 42, 0xE7)
        setter.assert_called_once_with(42, 0xA7)
        restore()
        setter.assert_called_with(42, 0xE7)
        self.assertIsNone(b.disable_quickedit(setter, 42, 0xA7))
