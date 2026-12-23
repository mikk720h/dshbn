"""The link to your server on the main page."""

import unittest
from dataclasses import replace
from unittest import mock

from tests.test_window_fit import HAVE_QT, WindowFitTests as _Base

if HAVE_QT:
    from discrip.gui.serverlink import server_text, server_url


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class AddressTests(unittest.TestCase):
    def test_web_addresses(self):
        for typed, opened in (("http://nas:8096", "http://nas:8096"), ("nas:8096", "http://nas:8096"),
                              (" 192.168.1.10 ", "http://192.168.1.10"),
                              ("https://film.example/web/#/home", "https://film.example/web/#/home")):
            self.assertEqual(server_url(typed).toString(), opened)
        self.assertEqual(server_text("http://nas:8096/"), "nas:8096")

    def test_folders(self):
        self.assertTrue(server_url("\\\\NAS\\M1").isLocalFile())
        self.assertEqual(server_url("\\\\NAS\\M1").host().lower(), "nas")
        self.assertTrue(server_url("Z:\\").isLocalFile())

    def test_nothing_else_is_opened(self):
        for typed in ("", "   ", "javascript://x/%0aalert(1)", "ftp://nas", "http://"):
            self.assertIsNone(server_url(typed), typed)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ServerButtonTests(_Base):
    def test_shown_only_with_a_link_and_opens_it(self):
        win = self.open()
        self.assertTrue(win.server_box.isHidden())
        win.cfg = replace(win.cfg, behavior=replace(win.cfg.behavior, server_link="nas:8096"))
        win._show_server_link()
        self.assertFalse(win.server_box.isHidden())
        self.assertEqual(win.server_btn.text(), "nas:8096")
        with mock.patch("PySide6.QtGui.QDesktopServices.openUrl", return_value=True) as opened:
            win.server_btn.click()
        self.assertEqual(opened.call_args[0][0].toString(), "http://nas:8096")
        win.cfg = replace(win.cfg, behavior=replace(win.cfg.behavior, server_link=""))
        win._show_server_link()
        self.assertTrue(win.server_box.isHidden())
        self.close(win)


if __name__ == "__main__":
    unittest.main()
