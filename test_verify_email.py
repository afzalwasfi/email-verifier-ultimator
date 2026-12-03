"""Tests for verify_email.py using a fake local SMTP server (no real mail servers contacted)."""
import socket
import socketserver
import threading
import time
import unittest

import verify_email as ve


def make_handler(catch_all: bool, banner: str = "220 stub ESMTP"):
    class Handler(socketserver.StreamRequestHandler):
        def send(self, line):
            self.wfile.write((line + "\r\n").encode())

        def handle(self):
            self.send(banner)
            if not banner.startswith("220"):
                return
            while True:
                raw = self.rfile.readline()
                if not raw:
                    return
                cmd = raw.decode().strip()
                up = cmd.upper()
                if up.startswith("EHLO") or up.startswith("HELO"):
                    self.send("250 stub")
                elif up.startswith("MAIL FROM"):
                    self.send("250 2.1.0 ok")
                elif up.startswith("RCPT TO"):
                    local = cmd.split("<", 1)[1].split("@", 1)[0].lower()
                    replies = {
                        "good": "250 2.1.5 ok",
                        "jane.doe": "250 2.1.5 ok",
                        "info": "250 2.1.5 ok",
                        "nouser": "550 5.1.1 The email account that you tried to reach does not exist",
                        "gone": "550 Requested action not taken: mailbox unavailable",
                        "full": "552 5.2.2 Mailbox full",
                        "grey": "450 4.7.1 Greylisted, please try again later",
                        "block": "554 5.7.1 Service unavailable; Client host [1.2.3.4] blocked using Spamhaus",
                        "policy": "550 Rejected by policy: your IP is listed",
                        "vague": "550 Rejected",
                        "ipblock": "550 Mail from 192.5.1.1 refused",
                        "m365gone": "550 5.4.1 Recipient address rejected: Access denied. AS(201806281)",
                        "busy": "452 4.3.1 Insufficient system resources",
                    }
                    if local == "hang":
                        time.sleep(3)
                        self.send("250 ok")
                    elif local in replies:
                        self.send(replies[local])
                    else:  # random catch-all probe address
                        fake = {True: "250 2.1.5 ok", False: "550 5.1.1 User unknown",
                                "m365": "550 5.4.1 Recipient address rejected: Access denied. AS(201806281)",
                                "defer": "450 4.7.1 Try again later",
                                "policy": "550 5.7.1 Recipient rejected by policy"}
                        self.send(fake[catch_all])
                elif up.startswith("RSET"):
                    self.send("250 ok")
                elif up.startswith("QUIT"):
                    self.send("221 bye")
                    return
                else:
                    self.send("502 not implemented")
    return Handler


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start(handler):
    srv = Server(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class SMTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.normal = start(make_handler(catch_all=False))
        cls.catchall = start(make_handler(catch_all=True))
        cls.refuse = start(make_handler(catch_all=False, banner="554 no service for you"))
        cls.defer = start(make_handler(catch_all="defer"))
        cls.policy = start(make_handler(catch_all="policy"))

    @classmethod
    def tearDownClass(cls):
        for s in (cls.normal, cls.catchall, cls.refuse, cls.defer, cls.policy):
            s.shutdown()

    def cfg(self, srv, timeout=2.0):
        return ve.Config(mx_override="127.0.0.1", port=srv.server_address[1],
                         timeout=timeout, delay=0, helo="test.local")

    def check(self, email, srv=None, **kw):
        return ve.verify(email, self.cfg(srv or self.normal, **kw))

    def test_deliverable(self):
        r = self.check("good@company.com")
        self.assertEqual(r["result"], "deliverable")
        self.assertEqual(r["score"], 100)
        self.assertFalse(r["checks"]["catch_all"])

    def test_role_deliverable(self):
        r = self.check("info@company.com")
        self.assertEqual((r["result"], r["score"]), ("deliverable", 90))

    def test_no_such_user(self):
        r = self.check("nouser@company.com")
        self.assertEqual((r["result"], r["score"]), ("undeliverable", 0))

    def test_mailbox_unavailable_text(self):
        self.assertEqual(self.check("gone@company.com")["result"], "undeliverable")

    def test_full(self):
        r = self.check("full@company.com")
        self.assertEqual((r["result"], r["score"]), ("risky", 30))

    def test_greylist_is_unknown(self):
        self.assertEqual(self.check("grey@company.com")["result"], "unknown")

    def test_blocklist_is_unknown_not_undeliverable(self):
        self.assertEqual(self.check("block@company.com")["result"], "unknown")
        self.assertEqual(self.check("policy@company.com")["result"], "unknown")

    def test_vague_550_is_unknown(self):
        self.assertEqual(self.check("vague@company.com")["result"], "unknown")

    def test_catch_all_is_risky(self):
        r = self.check("jane.doe@company.com", srv=self.catchall)
        self.assertEqual(r["result"], "risky")
        self.assertTrue(r["checks"]["catch_all"])
        self.assertEqual(r["score"], 65)
        r2 = self.check("info@company.com", srv=self.catchall)
        self.assertLess(r2["score"], r["score"])

    def test_disposable_accepted_is_risky(self):
        r = self.check("good@mailinator.com")
        self.assertEqual((r["result"], r["score"]), ("risky", 10))

    def test_timeout_is_unknown(self):
        r = self.check("hang@company.com", timeout=1.0)
        self.assertEqual(r["result"], "unknown")

    def test_refused_banner_is_unknown(self):
        r = self.check("good@company.com", srv=self.refuse)
        self.assertEqual(r["result"], "unknown")

    def test_catch_all_test_unanswered_is_not_deliverable(self):
        for srv in (self.defer, self.policy):
            r = self.check("good@company.com", srv=srv)
            self.assertEqual((r["result"], r["score"]), ("risky", 70))
            self.assertIsNone(r["checks"]["catch_all"])

    def test_ip_in_message_not_read_as_status_code(self):
        self.assertEqual(self.check("ipblock@company.com")["result"], "unknown")

    def test_452_system_resources_is_not_mailbox_full(self):
        self.assertEqual(self.check("busy@company.com")["result"], "unknown")

    def test_microsoft365_replies(self):
        """M365 says 'Access denied' for unknown mailboxes; a real one must come out deliverable."""
        srv = start(make_handler(catch_all="m365"))
        self.assertEqual(self.check("good@company.com", srv=srv)["result"], "deliverable")
        self.assertEqual(self.check("m365gone@company.com", srv=srv)["result"], "undeliverable")
        srv.shutdown()

    def test_idn_domain(self):
        r = self.check("good@b\u00fccher.de")
        self.assertEqual(r["result"], "deliverable")

    def test_nothing_listening_is_unknown(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        cfg = ve.Config(mx_override="127.0.0.1", port=port, timeout=1, delay=0)
        self.assertEqual(ve.verify("good@company.com", cfg)["result"], "unknown")


class SyntaxTests(unittest.TestCase):
    def test_bad_formats(self):
        cfg = ve.Config(skip_smtp=True, skip_smtp_reason="test")
        for bad in ["plainaddress", "a@@b.com", "@b.com", "a@", "a b@c.com", "a..b@c.com",
                    "a@-bad.com", "a@b", "x" * 65 + "@b.com"]:
            r = ve.verify(bad, cfg)
            self.assertEqual(r["result"], "undeliverable", bad)
            self.assertFalse(r["checks"]["format_valid"], bad)

    def test_good_formats(self):
        for good in ["a@b.co", "first.last+tag@sub.example.org", "o'brien@example.ie"]:
            ve.parse_address(good)

    def test_interpret(self):
        self.assertEqual(ve.interpret_reply(550, "5.1.1 user unknown")[0], "mailbox_gone")
        self.assertEqual(ve.interpret_reply(550, "5.7.1 relay denied")[0], "blocked")
        self.assertEqual(ve.interpret_reply(421, "try later")[0], "temporary")


class ImportTests(unittest.TestCase):
    def read(self, name, data):
        import os, tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, name)
            with open(p, "wb") as fh:
                fh.write(data)
            return ve.read_addresses(p)

    def test_files(self):
        want = ["jane@x.com", "bob@y.com"]
        self.assertEqual(self.read("a.csv", b"Email status,Email\nok,jane@x.com\nok,bob@y.com\n"), want)
        self.assertEqual(self.read("a.csv", b"Name;Email\r\nJos\xe9;jane@x.com\r\nB;bob@y.com\r\n"), want)
        self.assertEqual(self.read("a.csv", b"jane@x.com\nbob@y.com\n"), want)
        self.assertEqual(self.read("a.txt", "jane@x.com\nbob@y.com".encode("utf-16")), want)

    def test_words_inside_addresses_are_not_reasons(self):
        self.assertEqual(ve.interpret_reply(550, "<policy@marblehead.com>: User unknown")[0], "mailbox_gone")


class RefusedDNSTests(unittest.TestCase):
    """NordVPN's DNS can refuse mail-server lookups; the app must still get an answer (needs internet)."""
    def test_falls_back_to_dns_over_https(self):
        orig, used = ve._udp_query, []

        def refuse_plain(name, qtype, server, timeout):
            used.append(server)
            return orig(name, qtype, server, timeout) if server.startswith("https://") else (5, [])
        ve._udp_query = refuse_plain
        ve.refresh_network()
        try:
            self.assertEqual(ve._lookup_mx_stdlib("gmail.com", ve.Config())[0], "ok")
            self.assertEqual(ve._lookup_mx_stdlib("this-domain-does-not-exist-zq9x7k2.com", ve.Config())[0], "nxdomain")
            self.assertEqual(len([s for s in used[-1:] if s.startswith("https://")]), 1)
        finally:
            ve._udp_query = orig
            ve.refresh_network()


class Port25Tests(unittest.TestCase):
    def check(self, connect):
        orig, ve.socket.create_connection = ve.socket.create_connection, connect
        try:
            t0 = time.time()
            return ve.port25_open(timeout=1), time.time() - t0
        finally:
            ve.socket.create_connection = orig

    def test_blocked_respects_deadline(self):
        ok, took = self.check(lambda *a, **k: time.sleep(4))      # many addresses, all timing out
        self.assertFalse(ok)
        self.assertLess(took, 2)

    def test_open_needs_a_real_greeting(self):
        def fake(reply):
            def connect(*a, **k):
                ours, theirs = socket.socketpair()
                theirs.sendall(reply) if reply else None
                theirs.close()
                return ours
            return connect
        self.assertTrue(self.check(fake(b"220 mx ready"))[0])
        self.assertFalse(self.check(fake(b""))[0])                # accepted, then silence


class LiveDNSTests(unittest.TestCase):
    """Needs internet (DNS only - no SMTP)."""
    def setUp(self):
        self.cfg = ve.Config(skip_smtp=True, skip_smtp_reason="test")

    def test_real_domain_has_mx(self):
        r = ve.verify("someone@gmail.com", self.cfg)
        self.assertTrue(r["checks"]["domain_valid"])
        self.assertTrue(r["checks"]["mx_records"])
        self.assertEqual(r["result"], "unknown")

    def test_nonexistent_domain(self):
        r = ve.verify("a@this-domain-does-not-exist-zq9x7k2.com", self.cfg)
        self.assertEqual(r["result"], "undeliverable")

    def test_disposable_domain(self):
        self.assertEqual(ve.verify("x@mailinator.com", self.cfg)["result"], "risky")


if __name__ == "__main__":
    unittest.main(verbosity=2)
