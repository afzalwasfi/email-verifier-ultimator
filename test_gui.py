"""
Drives the real Email Verifier window (no clicks needed) in both network states:
  - "VPN off"  : port 25 open  -> full mailbox checks (against the local fake mail server)
  - "VPN on"   : port 25 blocked -> format + domain checks only, clear message, no hang
plus a live run on this machine's real network. Saves screenshots to ./test_screens/.
"""
import os
import time
import tkinter as tk
import unittest

import email_verifier_gui as gui
import verify_email as ve
from test_verify_email import make_handler, start

HERE = os.path.dirname(os.path.abspath(__file__))
SHOTS = os.path.join(HERE, "test_screens")


def pump_until(root, cond, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        root.update()
        if cond():
            return True
        time.sleep(0.02)
    return False


def screenshot(root, name):
    """Save a picture of the app's OWN window. Never grabs the screen, so nothing else can leak in."""
    import ctypes
    from ctypes import wintypes as w
    from PIL import Image
    os.makedirs(SHOTS, exist_ok=True)
    root.update()
    u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for f in (u.GetDC, g.CreateCompatibleDC, g.CreateCompatibleBitmap, g.SelectObject):
        f.restype = ctypes.c_void_p
    u.GetDC.argtypes = [w.HWND]
    u.ReleaseDC.argtypes = [w.HWND, ctypes.c_void_p]
    u.PrintWindow.argtypes = [w.HWND, ctypes.c_void_p, w.UINT]
    g.CreateCompatibleDC.argtypes = g.DeleteDC.argtypes = g.DeleteObject.argtypes = [ctypes.c_void_p]
    g.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    g.GetBitmapBits.argtypes = [ctypes.c_void_p, w.LONG, ctypes.c_void_p]
    hwnd, width, height = root.winfo_id(), root.winfo_width(), root.winfo_height()
    dc = u.GetDC(hwnd)
    mem = g.CreateCompatibleDC(dc)
    bmp = g.CreateCompatibleBitmap(dc, width, height)
    old = g.SelectObject(mem, bmp)
    u.PrintWindow(hwnd, mem, 2)
    buf = ctypes.create_string_buffer(width * height * 4)
    g.GetBitmapBits(bmp, len(buf), buf)
    g.SelectObject(mem, old)
    g.DeleteObject(bmp)
    g.DeleteDC(mem)
    u.ReleaseDC(hwnd, dc)
    Image.frombuffer("RGB", (width, height), buf, "raw", "BGRX", 0, 1).save(os.path.join(SHOTS, name))


def rows(app):
    return {app.tree.set(i, "email"): app.tree.set(i, "result") for i in app.tree.get_children()}


class PasteTests(unittest.TestCase):
    def test_parse(self):
        p = lambda s: gui.parse_input(s)[0]
        self.assertEqual(p("Jane Doe <jane@x.com>"), ["jane@x.com"])
        self.assertEqual(p("Doe, Jane <jane@x.com>; bob@y.com"), ["jane@x.com", "bob@y.com"])
        self.assertEqual(p("a@x.com b@y.com\nA@x.com"), ["a@x.com", "b@y.com"])
        self.assertEqual(p("not-an-email"), ["not-an-email"])


class GuiBase(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.geometry("1180x760+40+40")
        self.root.lower()                           # stay behind the user's windows
        self.scaling = self.root.tk.call("tk", "scaling")

    def tearDown(self):
        try:
            self.root.tk.call("tk", "scaling", self.scaling)
            self.root.destroy()
        except tk.TclError:
            pass

    def run_app(self, app, text):
        app.txt.insert("1.0", text)
        app.start_verify()
        ok = pump_until(self.root, lambda: not app.running() and app.btn_verify.cget("text") == "Verify"
                        and len(app.results) > 0, timeout=90)
        self.assertTrue(ok, "verification never finished")
        pump_until(self.root, lambda: False, timeout=0.3)   # let last queue items land


class VpnOffPort25Open(GuiBase):
    """Port 25 reachable: full mailbox verification (fake mail server stands in for the internet)."""
    @classmethod
    def setUpClass(cls):
        cls.srv = start(make_handler(catch_all=False))

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_full_run(self):
        app = gui.App(self.root, overrides={"mx_override": "127.0.0.1",
                                            "port": self.srv.server_address[1]})
        app.settings.update(delay=0, timeout=2)
        self.run_app(app, "good@acme.com\nnouser@acme.com\nfull@acme.com\ngrey@acme.com\n"
                          "not-an-email\ngood@acme.com\ninfo@acme.com, jane.doe@acme.com")
        got = rows(app)
        self.assertEqual(got, {
            "good@acme.com": "Deliverable", "nouser@acme.com": "Undeliverable",
            "full@acme.com": "Risky", "grey@acme.com": "Unknown", "not-an-email": "Undeliverable",
            "info@acme.com": "Deliverable", "jane.doe@acme.com": "Deliverable"})   # duplicate dropped
        self.assertEqual(app.count_vars["deliverable"].get(), "3")
        self.assertIn("Mailbox checks: ON", app.net_pill.cget("text"))
        screenshot(self.root, "vpn_off_results.png")

        # filter + sort + export
        app.toggle_filter("deliverable")
        self.assertEqual(len(app.tree.get_children()), 3)
        app.toggle_filter("deliverable")
        self.assertEqual(len(app.tree.get_children()), 7)
        app.sort_by("score")
        out = os.path.join(SHOTS, "export_test.csv")
        os.makedirs(SHOTS, exist_ok=True)
        app.write_csv(out, app.visible())
        with open(out, encoding="utf-8-sig") as fh:
            self.assertEqual(len(fh.read().strip().splitlines()), 8)

    def test_display_scaling_150(self):
        self.root.tk.call("tk", "scaling", 2.0)
        app = gui.App(self.root, overrides={"mx_override": "127.0.0.1", "port": self.srv.server_address[1]})
        app.settings.update(delay=0, timeout=2)
        self.run_app(app, "good@acme.com\nnouser@acme.com")
        screenshot(self.root, "scaled_150.png")

    def test_stop(self):
        app = gui.App(self.root, overrides={"mx_override": "127.0.0.1",
                                            "port": self.srv.server_address[1]})
        app.settings.update(delay=0.3, timeout=2)
        app.txt.insert("1.0", "\n".join(f"good{i}@acme.com" for i in range(40)))
        app.start_verify()
        pump_until(self.root, lambda: len(app.results) >= 2, timeout=20)
        app.stop_verify()
        self.assertTrue(pump_until(self.root, lambda: not app.running(), timeout=20))
        pump_until(self.root, lambda: False, timeout=0.3)
        self.assertLess(len(app.results), 40)
        self.assertIn("Stopped", app.status.get())
        self.assertEqual(str(app.btn_verify.cget("text")), "Verify")


class VpnOnPort25Blocked(GuiBase):
    """Port 25 blocked (what NordVPN does): app must say so and still do format/domain checks."""
    def setUp(self):
        super().setUp()
        self._orig = ve.port25_open
        ve.port25_open = lambda timeout=5: False

    def tearDown(self):
        ve.port25_open = self._orig
        super().tearDown()

    def test_blocked_run(self):
        app = gui.App(self.root)
        t0 = time.time()
        self.run_app(app, "someone@gmail.com\nx@this-domain-does-not-exist-zq9x7k2.com\n"
                          "nobody@example.com\nbad-address\nx@mailinator.com")
        self.assertLess(time.time() - t0, 60, "blocked mode should not hang")
        got = rows(app)
        self.assertEqual(got["someone@gmail.com"], "Unknown")
        self.assertEqual(got["x@this-domain-does-not-exist-zq9x7k2.com"], "Undeliverable")
        self.assertEqual(got["nobody@example.com"], "Undeliverable")
        self.assertEqual(got["bad-address"], "Undeliverable")
        self.assertEqual(got["x@mailinator.com"], "Risky")
        self.assertIn("blocked", app.net_pill.cget("text"))
        self.assertIn("Mailbox checks were off", app.status.get())
        screenshot(self.root, "vpn_on_results.png")

    def test_app_blocked_by_kill_switch_is_explained(self):
        orig, ve.app_blocked = ve.app_blocked, lambda: True
        try:
            app = gui.App(self.root)
            self.run_app(app, "bad-address")
            self.assertIn("VPN is blocking", app.net_pill.cget("text"))
        finally:
            ve.app_blocked = orig

    def test_switching_vpn_while_open(self):
        """Port 25 state is re-checked on every Verify, so toggling the VPN mid-session works."""
        app = gui.App(self.root)
        self.run_app(app, "someone@gmail.com")
        self.assertIn("blocked", app.net_pill.cget("text"))
        ve.port25_open = lambda timeout=5: True                 # "VPN turned off"
        calls = []
        orig_verify = ve.verify
        ve.verify = lambda e, cfg: (calls.append(cfg.skip_smtp), orig_verify(e, ve.Config(
            skip_smtp=True, skip_smtp_reason="test")))[1]
        try:
            app.start_verify()
            pump_until(self.root, lambda: not app.running() and len(app.results) == 1
                       and app.btn_verify.cget("text") == "Verify", timeout=30)
            pump_until(self.root, lambda: False, timeout=0.3)
        finally:
            ve.verify = orig_verify
        self.assertEqual(calls, [False])                       # SMTP was enabled this time
        self.assertIn("ON", app.net_pill.cget("text"))


class LiveNetwork(GuiBase):
    """Real network of this machine, nothing faked."""
    def test_live(self):
        app = gui.App(self.root)
        self.run_app(app, "someone@gmail.com\nx@this-domain-does-not-exist-zq9x7k2.com\nbad-address")
        got = rows(app)
        self.assertEqual(got["x@this-domain-does-not-exist-zq9x7k2.com"], "Undeliverable")
        self.assertEqual(got["bad-address"], "Undeliverable")
        self.assertEqual(got["someone@gmail.com"], "Undeliverable" if app.port25 else "Unknown")   # disabled mailbox
        self.assertNotIn("DNS lookup failed", app.results[0]["reason"])
        print(f"\n  live: port25_open={app.port25}  gmail -> {got['someone@gmail.com']}"
              f" ({app.results[0]['reason']})")
        screenshot(self.root, "live_network.png")


if __name__ == "__main__":
    unittest.main(verbosity=2)
