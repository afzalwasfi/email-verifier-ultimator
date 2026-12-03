#!/usr/bin/env python3
"""
verify_email.py - check whether an email address will accept mail, WITHOUT sending a message.

How it works
  1. Syntax:  is the address well-formed?
  2. DNS:     does the domain exist, and does it publish a mail server (MX)?
  3. SMTP:    connect to that mail server and ask "would you accept mail for this mailbox?"
              (EHLO -> MAIL FROM -> RCPT TO -> RSET/QUIT). The DATA step is never sent,
              so no email is ever delivered.
  4. Catch-all: ask the same about a random, made-up mailbox at the domain. If the server
              says yes to that too, it accepts everything and the answer proves nothing.

Results
  deliverable    the server confirmed the mailbox. Safe to send.          score 90-100
  risky          mail is accepted but may not reach a person (catch-all,  score 10-70
                 full mailbox, throwaway domain). Higher score = better.
  undeliverable  the address/domain is invalid or the mailbox does not    score 0
                 exist. It will bounce.
  unknown        the server gave no usable answer (blocked, greylisted,   no score
                 timed out, port 25 closed).

Usage
  python verify_email.py someone@example.com other@example.org
  python verify_email.py -f list.txt            # one address per line
  python verify_email.py -f contacts.csv --csv results.csv
  python verify_email.py someone@example.com --json

Requires Python 3.8+. No third-party packages.
NOTE: the SMTP step needs outbound TCP port 25, which most home ISPs and many cloud hosts
block. Without it you still get syntax and domain checks; mailbox checks return "unknown".
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import queue
import random
import re
import smtplib
import socket
import string
import struct
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field

__version__ = "1.0.0"

# --------------------------------------------------------------------------- reference lists

ROLE_ACCOUNTS = {
    "admin", "administrator", "billing", "careers", "contact", "customerservice", "enquiries",
    "feedback", "hello", "help", "hostmaster", "hr", "info", "inquiries", "jobs", "legal",
    "mail", "marketing", "media", "news", "newsletter", "noc", "no-reply", "noreply", "office",
    "orders", "postmaster", "press", "privacy", "abuse", "recruiting", "sales", "security",
    "service", "support", "team", "webmaster", "accounts", "accounting", "finance",
}

DISPOSABLE_DOMAINS = {
    "10minutemail.com", "20minutemail.com", "33mail.com", "anonaddy.me", "burnermail.io",
    "discard.email", "dispostable.com", "emailondeck.com", "fakeinbox.com", "getairmail.com",
    "getnada.com", "guerrillamail.com", "guerrillamail.net", "guerrillamail.org",
    "guerrillamailblock.com", "harakirimail.com", "inboxbear.com", "maildrop.cc",
    "mailinator.com", "mailinator.net", "mailnesia.com", "mailpoof.com", "mintemail.com",
    "moakt.com", "mohmal.com", "mytemp.email", "sharklasers.com", "spam4.me", "spamgourmet.com",
    "temp-mail.io", "temp-mail.org", "tempail.com", "tempmail.com", "tempmail.net",
    "tempmailo.com", "tempr.email", "throwawaymail.com", "trashmail.com", "trashmail.de",
    "yopmail.com", "yopmail.fr", "yopmail.net", "mailcatch.com", "emailfake.com",
}

FREE_PROVIDERS = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com", "hotmail.com",
    "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me",
    "protonmail.com", "gmx.com", "gmx.net", "mail.com", "zoho.com", "yandex.com", "web.de",
}

# Reply text that means "the problem is YOU (the checker), not the mailbox". These must never
# be read as "mailbox doesn't exist" - residential/cloud IPs hit them constantly.
SENDER_BLOCK_HINTS = (
    "spamhaus", "spamcop", "barracuda", "sorbs", "dnsbl", "rbl", "blocklist", "block list",
    "blacklist", "blocked", "listed", "reputation", "policy", "ptr", "reverse dns", "rdns",
    "dynamic ip", "residential", "client host", "not authorized", "unauthorized",
    "authentication required", "relay access denied", "relaying denied", "relay not permitted",
    "too many", "rate limit", "try again later", "access denied", "helo", "sender",
    "spf", "dmarc",
)

SENDER_BLOCK_RE = re.compile(r"\b(?:" + "|".join(map(re.escape, SENDER_BLOCK_HINTS)) + r")\b")

# Reply text that clearly means "this mailbox does not exist / is disabled".
MAILBOX_GONE_HINTS = (
    "does not exist", "doesn't exist", "no such user", "no such mailbox", "no such recipient",
    "user unknown", "unknown user", "unknown recipient", "recipient unknown", "user not found",
    "recipient not found", "mailbox not found", "mailbox unavailable", "mailbox is unavailable",
    "invalid recipient", "invalid mailbox", "not a valid mailbox", "no mailbox", "address rejected",
    "recipient rejected", "account disabled", "account has been disabled", "mailbox disabled",
    "is disabled", "inactive", "doesn't have a", "no longer", "unrouteable address",
)

MAILBOX_FULL_HINTS = ("mailbox full", "mailbox is full", "over quota", "quota exceeded",
                      "insufficient storage", "exceeded storage", "out of storage")

# Enhanced status code (e.g. 5.1.1) only counts at the START of a reply line, so an IP address
# like "192.5.1.1" inside the text is never mistaken for one.
ENHANCED_CODE_RE = re.compile(r"^\s*([245]\.\d{1,3}\.\d{1,3})\b", re.MULTILINE)

LOCAL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
DOMAIN_RE = re.compile(r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]{0,62}$")

PREFLIGHT_HOSTS = ("gmail-smtp-in.l.google.com", "mx01.mail.icloud.com",
                   "outlook-com.olc.protection.outlook.com")


# --------------------------------------------------------------------------- config / result

@dataclass
class Config:
    mail_from: str = ""            # "" -> MAIL FROM:<> (null sender, as mail servers use for callouts)
    helo: str = ""                 # "" -> [127.0.0.1], never this PC's name
    port: int = 25
    timeout: float = 10.0
    delay: float = 1.0             # minimum seconds between SMTP probes to the same domain
    mx_override: str | None = None # testing: talk to this host instead of looking up MX
    dns_servers: tuple = ("1.1.1.1", "8.8.8.8", "9.9.9.9")  # fallbacks after the system's own
    dns_servers_explicit: bool = False
    skip_smtp: bool = False
    skip_smtp_reason: str = ""
    max_mx_hosts: int = 3
    _mx_cache: dict = field(default_factory=dict)
    _last_probe: dict = field(default_factory=dict)


def new_result(email: str) -> dict:
    return {
        "email": email,
        "result": "unknown",
        "score": None,
        "reason": "",
        "checks": {
            "format_valid": None,
            "domain_valid": None,
            "mx_records": [],
            "smtp_connected": None,
            "smtp_code": None,
            "smtp_message": None,
            "catch_all": None,
            "disposable": None,
            "role_account": None,
            "free_provider": None,
        },
        "mx_host": None,
    }


# --------------------------------------------------------------------------- syntax

def parse_address(email: str):
    """Return (local, ascii_domain) or raise ValueError with a reason."""
    email = email.strip()
    if email.count("@") != 1:
        raise ValueError("address must contain exactly one @")
    local, domain = email.rsplit("@", 1)
    if not local or not domain:
        raise ValueError("missing local part or domain")
    if len(local) > 64:
        raise ValueError("local part longer than 64 characters")
    try:
        domain_ascii = domain.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ValueError("domain is not a valid internet name")
    if len(local) + 1 + len(domain_ascii) > 254:
        raise ValueError("address longer than 254 characters")
    if not LOCAL_RE.match(local):
        raise ValueError("local part contains characters that are not allowed")
    if not DOMAIN_RE.match(domain_ascii):
        raise ValueError("domain is not a valid internet name")
    return local, domain_ascii


# --------------------------------------------------------------------------- DNS

class DNSFailure(Exception):
    pass


def _read_name(data: bytes, off: int) -> str:
    labels, jumps = [], 0
    while True:
        if off >= len(data):
            raise DNSFailure("truncated DNS name")
        ln = data[off]
        if ln & 0xC0 == 0xC0:                       # compression pointer
            off = ((ln & 0x3F) << 8) | data[off + 1]
            jumps += 1
            if jumps > 20:
                raise DNSFailure("DNS name pointer loop")
            continue
        if ln == 0:
            return ".".join(labels)
        labels.append(data[off + 1: off + 1 + ln].decode("ascii", "replace"))
        off += 1 + ln


def _skip_name(data: bytes, off: int) -> int:
    while True:
        ln = data[off]
        if ln & 0xC0 == 0xC0:
            return off + 2
        if ln == 0:
            return off + 1
        off += 1 + ln


# Some VPNs refuse mail-server lookups on their own DNS and block everyone else's; these get through.
DNS_OVER_HTTPS = ("https://1.1.1.1/dns-query", "https://8.8.8.8/dns-query")


def _udp_query(name: str, qtype: int, server: str, timeout: float):
    tid = random.randint(0, 0xFFFF)
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split(".") if p) + b"\x00"
    packet = struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0) + qname + struct.pack(">HH", qtype, 1)
    if server.startswith("https://"):               # encrypted DNS over the normal web port
        req = urllib.request.Request(server, data=packet, headers={
            "Content-Type": "application/dns-message", "Accept": "application/dns-message"})
        with urllib.request.urlopen(req, timeout=timeout + 3) as resp:
            return _parse_reply(resp.read(65535), qtype)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.sendto(packet, (server, 53))
        while True:
            data, _ = s.recvfrom(4096)
            if len(data) >= 12 and struct.unpack(">H", data[:2])[0] == tid:
                break
    return _parse_reply(data, qtype)


def _parse_reply(data: bytes, qtype: int):
    _, flags, qd, an, _, _ = struct.unpack(">HHHHHH", data[:12])
    rcode = flags & 0x000F
    if flags & 0x0200 and an == 0:
        raise DNSFailure("truncated DNS reply")   # don't mistake it for "no records"
    off = 12
    for _ in range(qd):
        off = _skip_name(data, off) + 4
    answers = []
    for _ in range(an):
        off = _skip_name(data, off)
        rtype, _, _, rdlen = struct.unpack(">HHIH", data[off: off + 10])
        off += 10
        if rtype == 15 and qtype == 15:
            pref = struct.unpack(">H", data[off: off + 2])[0]
            answers.append((pref, _read_name(data, off + 2)))
        elif rtype == qtype:
            answers.append(data[off: off + rdlen])
        off += rdlen
    return rcode, answers


_SYSTEM_DNS = None
_LAST_GOOD_DNS = None      # the server that answered last time; tried first


def refresh_network() -> None:
    """Forget the cached DNS servers (call when a VPN may have been switched on/off)."""
    global _SYSTEM_DNS, _LAST_GOOD_DNS
    _SYSTEM_DNS = _LAST_GOOD_DNS = None


def system_dns_servers() -> list:
    """The DNS servers this machine is configured to use (VPNs often block all others)."""
    global _SYSTEM_DNS
    if _SYSTEM_DNS is not None:
        return _SYSTEM_DNS
    found = []
    ipv4 = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
    try:
        if sys.platform.startswith("win"):
            import subprocess
            quiet = dict(capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                out = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                     "Get-DnsClientServerAddress -AddressFamily IPv4 | "
                     "ForEach-Object { $_.ServerAddresses }"], **quiet).stdout
                found = ipv4.findall(out)
            except Exception:
                found = []
            if not found:   # fallback: parse "DNS Servers" from ipconfig /all
                out = subprocess.run(["ipconfig", "/all"], **quiet).stdout
                grab = False
                for line in out.splitlines():
                    if "DNS Servers" in line:
                        grab = True
                        found += ipv4.findall(line.split(":", 1)[-1])
                    elif grab and line.startswith(" " * 20) and ipv4.search(line):
                        found += ipv4.findall(line)
                    else:
                        grab = False
        else:
            with open("/etc/resolv.conf") as fh:
                for line in fh:
                    if line.strip().startswith("nameserver"):
                        found += ipv4.findall(line)
    except Exception:
        pass
    _SYSTEM_DNS = [s for i, s in enumerate(found) if s not in found[:i] and not s.startswith("127.")]
    return _SYSTEM_DNS


def _lookup_mx_stdlib(domain: str, cfg: Config):
    """Returns ('ok', [(pref, host)]) | ('nxdomain', []) | ('nodata', [])."""
    global _LAST_GOOD_DNS
    last_err = None
    servers = list(cfg.dns_servers) if cfg.dns_servers_explicit else system_dns_servers() + [
        s for s in DNS_OVER_HTTPS + cfg.dns_servers if s not in system_dns_servers()]
    servers.sort(key=lambda s: s != _LAST_GOOD_DNS)
    for server in servers:
        try:
            rcode, ans = _udp_query(domain, 15, server, 2.0)
        except (OSError, DNSFailure, struct.error, IndexError) as e:
            last_err = e
            continue
        if rcode in (0, 3):
            _LAST_GOOD_DNS = server
        if rcode == 3:
            return "nxdomain", []
        if rcode != 0:
            last_err = DNSFailure(f"DNS server {server} returned error code {rcode}")
            continue
        return ("ok", ans) if ans else ("nodata", [])
    raise DNSFailure(f"could not reach a DNS server ({last_err})")


def _lookup_mx_windows(domain: str):
    """Ask Windows' own resolver, which always follows the current network / VPN settings."""
    import ctypes
    from ctypes import wintypes as w

    class Rec(ctypes.Structure):
        pass
    Rec._fields_ = [("next", ctypes.POINTER(Rec)), ("name", w.LPWSTR), ("type", w.WORD),
                    ("length", w.WORD), ("flags", w.DWORD), ("ttl", w.DWORD), ("reserved", w.DWORD),
                    ("exchange", w.LPWSTR), ("preference", w.WORD), ("pad", w.WORD)]
    api = ctypes.WinDLL("dnsapi")
    api.DnsQuery_W.argtypes = [w.LPCWSTR, w.WORD, w.DWORD, ctypes.c_void_p,
                               ctypes.POINTER(ctypes.POINTER(Rec)), ctypes.c_void_p]
    api.DnsQuery_W.restype = w.DWORD
    api.DnsFree.argtypes = [ctypes.c_void_p, ctypes.c_int]
    api.DnsFree.restype = None
    head = ctypes.POINTER(Rec)()
    status = api.DnsQuery_W(domain, 15, 0x1000, None, ctypes.byref(head), None)  # MX, name is complete
    try:
        if status == 9003:
            return "nxdomain", []
        if status == 9501:
            return "nodata", []
        if status != 0:
            raise DNSFailure(f"Windows DNS error {status}")
        out, rec = [], head
        while rec:
            if rec.contents.type == 15:
                out.append((rec.contents.preference, rec.contents.exchange or ""))
            rec = rec.contents.next
        return ("ok", out) if out else ("nodata", [])
    finally:
        if head:
            api.DnsFree(head, 1)


def _lookup_mx(domain: str, cfg):
    # Direct first: with a VPN on, Windows waits ~11 s for the blocked router before it will say
    # "no such domain". Its resolver is the safety net if no server answers us directly.
    try:
        return _lookup_mx_stdlib(domain, cfg)
    except DNSFailure:
        if sys.platform.startswith("win") and not cfg.dns_servers_explicit:
            return _lookup_mx_windows(domain)
        raise


def _has_address_record(domain: str) -> bool:
    try:
        return bool(socket.getaddrinfo(domain, None))
    except socket.gaierror as e:
        if e.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", None), 11001, 11004):
            return False
        raise DNSFailure(str(e))                   # temporary failure, not "no such record"


def get_mail_hosts(domain: str, cfg: Config):
    """
    Returns (status, hosts):
      'ok'        hosts = MX hosts, best first (or the domain itself via its A record)
      'nxdomain'  domain does not exist
      'null_mx'   domain explicitly says it accepts no mail (RFC 7505 "MX 0 .")
      'no_mail'   domain exists but has no MX and no A/AAAA record
    Raises DNSFailure when DNS itself could not be reached.
    """
    if domain in cfg._mx_cache:
        return cfg._mx_cache[domain]
    status, recs = _lookup_mx(domain, cfg)

    if status == "nxdomain":
        out = ("nxdomain", [])
    elif status == "ok":
        recs = sorted(recs)
        hosts = [h.rstrip(".") for _, h in recs if h.rstrip(".")]
        out = ("ok", hosts) if hosts else ("null_mx", [])
    else:  # no MX: RFC 5321 says fall back to the domain's own address record
        out = ("ok", [domain]) if _has_address_record(domain) else ("no_mail", [])
    cfg._mx_cache[domain] = out
    return out


# --------------------------------------------------------------------------- SMTP

def app_blocked() -> bool:
    """True if Windows forbids this program any network access (e.g. VPN Kill Switch + split tunneling)."""
    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=4):
            return False
    except OSError as e:
        return getattr(e, "winerror", None) == 10013


def port25_open(timeout: float = 5.0) -> bool:
    """
    True if a real mail server answers us on port 25 (tries hosts in parallel). A greeting is
    required: some VPNs and antivirus tools accept the connection and then say nothing.
    """
    answers: queue.Queue = queue.Queue()

    def attempt(host):
        try:
            with socket.create_connection((host, 25), timeout=timeout) as s:
                answers.put(s.recv(64)[:3].isdigit())
        except OSError:
            answers.put(False)

    # Daemon threads + one overall deadline: a host with many IP addresses would otherwise retry
    # each in turn (30 s when blocked) and keep the app alive after its window is closed.
    for host in PREFLIGHT_HOSTS:
        threading.Thread(target=attempt, args=(host,), daemon=True).start()
    deadline = time.monotonic() + timeout
    for _ in PREFLIGHT_HOSTS:
        try:
            if answers.get(timeout=max(0.01, deadline - time.monotonic())):
                return True
        except queue.Empty:
            break
    return False


def _raw(msg) -> str:
    if isinstance(msg, bytes):
        msg = msg.decode("utf-8", "replace")
    return str(msg)


def _decode(msg) -> str:
    return " ".join(_raw(msg).split())


def smtp_probe(hosts, email: str, domain: str, cfg: Config) -> dict:
    """
    Ask the mail server about `email` without sending a message.
    Returns a dict with: connected, host, stage, code, message, catch_all, error.
    """
    last = {"connected": False, "host": None, "stage": "connect", "code": None,
            "message": None, "catch_all": None, "error": "no mail host to try"}

    for host in hosts[: cfg.max_mx_hosts]:
        smtp = smtplib.SMTP(timeout=cfg.timeout)
        # A bare PC name is refused by many servers (and leaks the name): use the standard
        # [ip-address] form unless a real domain was configured.
        helo = cfg.helo or "[127.0.0.1]"
        try:
            code, msg = smtp.connect(host, cfg.port)
            if code != 220:
                last = {"connected": True, "host": host, "stage": "banner", "code": code,
                        "message": _decode(msg), "catch_all": None, "error": None}
                continue
            code, msg = smtp.ehlo(helo)
            if not 200 <= code < 300:
                code, msg = smtp.helo(helo)
                if not 200 <= code < 300:
                    return {"connected": True, "host": host, "stage": "helo", "code": code,
                            "message": _decode(msg), "catch_all": None, "error": None}
            code, msg = smtp.mail(cfg.mail_from)
            if not 200 <= code < 300:
                return {"connected": True, "host": host, "stage": "mail_from", "code": code,
                        "message": _decode(msg), "catch_all": None, "error": None}

            code, msg = smtp.rcpt(email)
            out = {"connected": True, "host": host, "stage": "rcpt", "code": code,
                   "message": _decode(msg), "raw": _raw(msg), "catch_all": None, "error": None}

            if 200 <= code < 300:
                # Catch-all test: ask about a made-up mailbox in a fresh transaction.
                # True = it accepted the fake too; False = it clearly said "no such user";
                # None = any other answer (blocked, deferred, ...), i.e. we couldn't tell.
                try:
                    smtp.rset()
                    c1, _ = smtp.mail(cfg.mail_from)
                    if 200 <= c1 < 300:
                        fake_local = "".join(random.choices(string.ascii_lowercase + string.digits, k=18))
                        c2, m2 = smtp.rcpt(f"{fake_local}@{domain}")
                        v2, _ = interpret_reply(c2, _raw(m2))
                        out["catch_all"] = {"accepted": True, "mailbox_gone": False}.get(v2)
                except (smtplib.SMTPException, OSError):
                    out["catch_all"] = None
            try:
                smtp.rset()
                smtp.quit()
            except (smtplib.SMTPException, OSError):
                pass
            return out
        except (smtplib.SMTPException, OSError) as e:   # timeouts, refused, dropped
            last = {"connected": last.get("connected", False), "host": host, "stage": "connect",
                    "code": None, "message": None, "catch_all": None,
                    "error": f"{type(e).__name__}: {e}" if str(e) else type(e).__name__}
        finally:
            try:
                smtp.close()
            except Exception:
                pass
    return last


# --------------------------------------------------------------------------- classification

def interpret_reply(code: int, message: str) -> tuple[str, str]:
    """
    Map an SMTP reply to (verdict, reason), verdict in:
      accepted | mailbox_gone | mailbox_full | blocked | temporary | unclear
    """
    # Drop quoted addresses and links so words inside them can't be mistaken for the reason.
    text = re.sub(r"\S+@\S+|https?://\S+", " ", (message or "").lower())
    m = ENHANCED_CODE_RE.search(text)
    enh = m.group(1) if m else ""

    if 200 <= code < 300:
        return "accepted", "server accepted the recipient"
    if enh in ("4.2.2", "5.2.2") or any(h in text for h in MAILBOX_FULL_HINTS):
        return "mailbox_full", "mailbox exists but is full"
    if 400 <= code < 500:
        return "temporary", f"temporary failure {code} (greylisting or rate limit) - retry later"
    if enh.startswith("5.7.") or enh.startswith("5.3."):
        return "blocked", f"server refused the check itself ({enh}), not the mailbox"
    # Microsoft 365 answers "5.4.1 Recipient address rejected: Access denied" for unknown mailboxes.
    if enh == "5.4.1" and "recipient address rejected" in text:
        return "mailbox_gone", "server says the mailbox does not exist (5.4.1)"
    if enh in ("5.1.1", "5.1.10", "5.1.6", "5.2.1"):
        return "mailbox_gone", f"server says the mailbox does not exist ({enh})"
    if SENDER_BLOCK_RE.search(text):
        return "blocked", "server refused the check (blocklist/policy), not the mailbox"
    if any(h in text for h in MAILBOX_GONE_HINTS):
        return "mailbox_gone", "server says the mailbox does not exist"
    return "unclear", f"rejected with {code} but the reason was not clear"


def risky_score(local: str, checks: dict, why: str) -> int:
    if why == "disposable":
        return 10
    if why == "mailbox_full":
        return 30
    # catch-all: the server accepts anything; judge how plausible the address looks
    score = 50
    if re.match(r"^[a-z]+[._-][a-z]+$", local.lower()):   # first.last style
        score += 15
    elif re.match(r"^[a-z][._-]?[a-z]{2,}$", local.lower()):  # jsmith / j.smith
        score += 10
    if checks["role_account"]:
        score -= 15
    if re.search(r"\d{3,}", local):
        score -= 10
    return max(10, min(70, score))


def verify(email: str, cfg: Config) -> dict:
    r = new_result(email.strip())
    c = r["checks"]

    # 1. syntax
    try:
        local, domain = parse_address(email)
    except ValueError as e:
        c["format_valid"] = False
        r.update(result="undeliverable", score=0, reason=f"invalid format: {e}")
        return r
    c["format_valid"] = True
    c["disposable"] = domain in DISPOSABLE_DOMAINS
    c["role_account"] = local.lower().split("+")[0] in ROLE_ACCOUNTS
    c["free_provider"] = domain in FREE_PROVIDERS

    # 2. DNS
    if cfg.mx_override:
        status, hosts = "ok", [cfg.mx_override]
    else:
        try:
            status, hosts = get_mail_hosts(domain, cfg)
        except DNSFailure as e:
            r.update(result="unknown", reason=f"DNS lookup failed: {e}")
            return r
    if status != "ok":
        c["domain_valid"] = False
        reason = {"nxdomain": "domain does not exist",
                  "null_mx": "domain publishes a 'no mail accepted' record (null MX)",
                  "no_mail": "domain has no mail server (no MX or A record)"}[status]
        r.update(result="undeliverable", score=0, reason=reason)
        return r
    c["domain_valid"] = True
    c["mx_records"] = hosts

    # 3. SMTP
    if cfg.skip_smtp:
        if c["disposable"]:
            r.update(result="risky", score=risky_score(local, c, "disposable"),
                     reason="disposable/throwaway domain (mailbox not checked: " + cfg.skip_smtp_reason + ")")
        else:
            r.update(result="unknown", reason="domain accepts mail; mailbox not checked: " + cfg.skip_smtp_reason)
        return r

    # Pace by mail server, not by domain: thousands of domains share Google/Microsoft servers.
    key = hosts[0]
    wait = cfg.delay - (time.monotonic() - cfg._last_probe.get(key, -1e9))
    if wait > 0:
        time.sleep(wait)
    probe = smtp_probe(hosts, f"{local}@{domain}", domain, cfg)
    cfg._last_probe[key] = time.monotonic()

    r["mx_host"] = probe["host"]
    c["smtp_connected"] = probe["connected"]
    c["smtp_code"] = probe["code"]
    c["smtp_message"] = probe["message"]
    c["catch_all"] = probe["catch_all"]

    if probe["code"] is None:
        r.update(result="unknown", reason=f"could not talk to the mail server ({probe['error']})")
        return r
    if probe["stage"] != "rcpt":
        r.update(result="unknown",
                 reason=f"server refused the check at {probe['stage']} ({probe['code']}), mailbox never asked")
        return r

    verdict, why = interpret_reply(probe["code"], probe.get("raw") or probe["message"])
    if verdict == "accepted":
        if probe["catch_all"]:
            r.update(result="risky", score=risky_score(local, c, "catch_all"),
                     reason="domain is catch-all: it accepts any address, so this mailbox can't be confirmed")
        elif probe["catch_all"] is None:
            r.update(result="risky", score=70,
                     reason="mailbox accepted, but the server wouldn't answer the catch-all test, so it can't be confirmed")
        elif c["disposable"]:
            r.update(result="risky", score=risky_score(local, c, "disposable"),
                     reason="mailbox exists but is on a disposable/throwaway domain")
        else:
            r.update(result="deliverable", score=90 if c["role_account"] else 100,
                     reason="mail server confirmed the mailbox exists"
                            + (" (role/shared address)" if c["role_account"] else ""))
    elif verdict == "mailbox_gone":
        r.update(result="undeliverable", score=0, reason=why)
    elif verdict == "mailbox_full":
        r.update(result="risky", score=risky_score(local, c, "mailbox_full"), reason=why)
    else:
        r.update(result="unknown", reason=why)
    return r


# --------------------------------------------------------------------------- CLI

def read_addresses(path: str) -> list[str]:
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")          # older Excel exports
    if not path.lower().endswith(".csv"):
        return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]

    first = text.split("\n", 1)[0]
    delim = max(",;\t", key=first.count)                     # Excel uses ; in many countries
    rows = [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=delim) if r]
    if not rows:
        return []
    # Use the column that actually holds addresses, not e.g. "Email status".
    width = max(len(r) for r in rows)
    col = max(range(width), key=lambda i: sum(1 for r in rows if len(r) > i and "@" in r[i]))
    if "@" not in (rows[0][col] if len(rows[0]) > col else "") and len(rows) > 1:
        rows = rows[1:]                                      # header row
    return [r[col].strip() for r in rows if len(r) > col and r[col].strip()]


CSV_COLUMNS = ["email", "result", "score", "reason", "mx_host", "format_valid", "domain_valid",
               "catch_all", "disposable", "role_account", "free_provider", "smtp_code", "smtp_message"]


def csv_row(r: dict) -> list:
    c = r["checks"]
    return [r["email"], r["result"], r["score"], r["reason"], r["mx_host"],
            c["format_valid"], c["domain_valid"], c["catch_all"], c["disposable"],
            c["role_account"], c["free_provider"], c["smtp_code"], c["smtp_message"]]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="Check whether email addresses will accept mail, without sending any.")
    p.add_argument("emails", nargs="*", help="addresses to check")
    p.add_argument("-f", "--file", help="file of addresses (.txt one per line, or .csv with an email column)")
    p.add_argument("--json", action="store_true", help="print results as JSON")
    p.add_argument("--csv", metavar="OUT", help="also write results to this CSV file")
    p.add_argument("--from", dest="mail_from", default="",
                   help="MAIL FROM address to use (default: null sender <>)")
    p.add_argument("--helo", default="", help="name to announce in EHLO (default: [127.0.0.1])")
    p.add_argument("--timeout", type=float, default=10.0, help="seconds per SMTP step (default 10)")
    p.add_argument("--delay", type=float, default=1.0,
                   help="min seconds between checks on the same domain (default 1)")
    p.add_argument("--port", type=int, default=25, help=argparse.SUPPRESS)
    p.add_argument("--mx", dest="mx_override", help=argparse.SUPPRESS)   # testing: force a mail host
    p.add_argument("--dns-server", action="append",
                   help="DNS server IP to use (repeatable; default 1.1.1.1, 8.8.8.8, 9.9.9.9)")
    p.add_argument("--skip-smtp", action="store_true", help="only check syntax and domain")
    p.add_argument("--force-smtp", action="store_true",
                   help="try SMTP even if the port-25 preflight check fails")
    p.add_argument("--version", action="version", version=__version__)
    a = p.parse_args(argv)

    emails = list(a.emails)
    if a.file:
        emails += read_addresses(a.file)
    if not emails:
        p.error("give at least one address, or -f FILE")

    cfg = Config(mail_from=a.mail_from, helo=a.helo, port=a.port, timeout=a.timeout,
                 delay=a.delay, mx_override=a.mx_override, skip_smtp=a.skip_smtp)
    if a.dns_server:
        cfg.dns_servers = tuple(a.dns_server)
        cfg.dns_servers_explicit = True
    if a.skip_smtp:
        cfg.skip_smtp_reason = "--skip-smtp was given"

    if not cfg.skip_smtp and cfg.port == 25 and not cfg.mx_override and not a.force_smtp:
        if not port25_open():
            cfg.skip_smtp = True
            cfg.skip_smtp_reason = "outbound port 25 is blocked on this network"
            print("WARNING: outbound port 25 is blocked here, so mail servers can't be asked about\n"
                  "         mailboxes. Syntax and domain checks still run; mailbox checks will be 'unknown'.\n"
                  "         Common causes: a VPN (NordVPN etc. block port 25) or your ISP. Turn the VPN\n"
                  "         off, or run this on a server with port 25 open, for full results.\n",
                  file=sys.stderr)

    # Results are printed and saved one by one, so stopping a long run (Ctrl+C) loses nothing.
    results = []
    width = max([len(e.strip()) for e in emails] + [5])
    csv_fh = open(a.csv, "w", newline="", encoding="utf-8") if a.csv else None
    csv_wr = csv.writer(csv_fh) if csv_fh else None
    if csv_wr:
        csv_wr.writerow(CSV_COLUMNS)
    if not a.json:
        print(f"{'EMAIL':<{width}}  {'RESULT':<13}  {'SCORE':>5}  REASON")
        print(f"{'-' * width}  {'-' * 13}  {'-' * 5}  {'-' * 40}")
    try:
        for e in emails:
            try:
                r = verify(e, cfg)
            except Exception as ex:   # never let one odd address kill a whole batch
                r = new_result(e.strip())
                r["reason"] = f"internal error: {type(ex).__name__}: {ex}"
            results.append(r)
            if not a.json:
                score = "" if r["score"] is None else str(r["score"])
                print(f"{r['email']:<{width}}  {r['result']:<13}  {score:>5}  {r['reason']}", flush=True)
            if csv_wr:
                csv_wr.writerow(csv_row(r))
                csv_fh.flush()
    except KeyboardInterrupt:
        print("\nStopped early.", file=sys.stderr)
    finally:
        if csv_fh:
            csv_fh.close()

    if a.json:
        print(json.dumps(results if len(results) != 1 else results[0], indent=2))
    else:
        counts = {k: sum(1 for r in results if r["result"] == k)
                  for k in ("deliverable", "risky", "undeliverable", "unknown")}
        print(f"\n{len(results)} checked: " + ", ".join(f"{v} {k}" for k, v in counts.items()))
    if a.csv:
        print(f"Wrote {a.csv}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
