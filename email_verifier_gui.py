"""
Email Verifier Ultimator - desktop app. Made by Afzal.
Paste or import addresses, press Verify, see deliverable / risky / undeliverable / unknown.
No email is ever sent. Built on verify_email.py (same folder).
"""
from __future__ import annotations

import csv
import json
import os
import queue
import re
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

import verify_email as ve

APP_NAME = "Email Verifier Ultimator"
APP_CREDIT = "Made by Afzal"
APP_VERSION = "1.1.0"

# ---- palette (flat; all text pairs checked for >= 4.5:1 contrast) ----------------------------
C = {
    "bg": "#F0FDFA",         # app background (teal-50)
    "card": "#FFFFFF",
    "fg": "#0F172A",         # main text
    "muted": "#475569",      # secondary text (7.6:1 on white)
    "border": "#CBD5E1",
    "primary": "#0F766E",    # white text on it = 5.5:1
    "primary_hover": "#115E59",
    "primary_disabled": "#94A3B8",
    "focus": "#0D9488",
}
RESULT_STYLE = {   # text colour, tint background (dark text on light tint)
    "deliverable":   ("#166534", "#DCFCE7"),
    "risky":         ("#92400E", "#FEF3C7"),
    "undeliverable": ("#991B1B", "#FEE2E2"),
    "unknown":       ("#334155", "#E2E8F0"),
}
RESULT_ORDER = ["deliverable", "risky", "undeliverable", "unknown"]
RESULT_HELP = {
    "deliverable": "Safe to send",
    "risky": "Uncertain, see score",
    "undeliverable": "Will bounce",
    "unknown": "No usable answer",
}


def resource(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def settings_path() -> str:
    root = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(root, "EmailVerifier", "settings.json")


def load_settings() -> dict:
    s = {"mail_from": "", "helo": "", "timeout": 10.0, "delay": 1.0}
    try:
        with open(settings_path(), encoding="utf-8") as fh:
            s.update({k: v for k, v in json.load(fh).items() if k in s})
    except (OSError, ValueError):
        pass
    return s


def save_settings(s: dict) -> None:
    os.makedirs(os.path.dirname(settings_path()), exist_ok=True)
    with open(settings_path(), "w", encoding="utf-8") as fh:
        json.dump(s, fh, indent=2)


def parse_input(text: str) -> tuple[list[str], int]:
    """Split pasted text into addresses. Understands 'Jane Doe <jane@x.com>'. Returns (unique, dupes)."""
    raw = []
    for line in text.splitlines():
        if line.strip().startswith("#"):
            continue
        named = re.search(r"<[^<>\s]+@[^<>\s]+>", line)
        for piece in re.split(r"[;,\t]", line):
            m = re.search(r"<([^<>\s]+@[^<>\s]+)>", piece)
            if m:
                raw.append(m.group(1))
                continue
            piece = piece.strip().strip("<>\"'")
            if not piece or (named and "@" not in piece):     # the 'Doe' in 'Doe, Jane <...>'
                continue
            raw += piece.split() if piece.count("@") > 1 else [piece]
    seen, out = set(), []
    for e in raw:
        if e.lower() not in seen:
            seen.add(e.lower())
            out.append(e)
    return out, len(raw) - len(out)


# ---------------------------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk, overrides: dict | None = None):
        self.root = root
        self.overrides = overrides or {}       # testing: {"mx_override":..., "port":...}
        self.settings = load_settings()
        self.q: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.results: list[dict] = []
        self.filter: str | None = None
        self.port25: bool | None = None
        self.sort_col, self.sort_rev = None, False
        self.total = 0
        self.busy = False
        self.counts = dict.fromkeys(RESULT_ORDER, 0)
        self.k = max(1.0, root.winfo_fpixels("1i") / 96)      # Windows display scaling

        self._fonts()
        self._style()
        self._build()
        self._bind_keys()
        self.root.after(60, self._poll)
        self.recheck_network()

    # ---- look ---------------------------------------------------------------------------------
    def _fonts(self):
        fam = "Segoe UI" if "Segoe UI" in tkfont.families() else "TkDefaultFont"
        self.f_body = tkfont.Font(family=fam, size=10)
        self.f_small = tkfont.Font(family=fam, size=9)
        self.f_bold = tkfont.Font(family=fam, size=10, weight="bold")
        self.f_title = tkfont.Font(family=fam, size=15, weight="bold")
        self.f_count = tkfont.Font(family=fam, size=18, weight="bold")
        self.f_mono = tkfont.Font(family="Consolas", size=10)

    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure(".", background=C["bg"], foreground=C["fg"], font=self.f_body,
                     bordercolor=C["border"], focuscolor=C["focus"])
        st.configure("Card.TFrame", background=C["card"])
        st.configure("Bg.TFrame", background=C["bg"])
        st.configure("Card.TLabel", background=C["card"], foreground=C["fg"])
        st.configure("Muted.TLabel", background=C["card"], foreground=C["muted"], font=self.f_small)
        st.configure("BgMuted.TLabel", background=C["bg"], foreground=C["muted"], font=self.f_small)
        st.configure("H.TLabel", background=C["card"], foreground=C["fg"], font=self.f_bold)
        st.configure("Title.TLabel", background=C["card"], foreground=C["fg"], font=self.f_title)

        pad = (16, 9)
        st.configure("Primary.TButton", background=C["primary"], foreground="#FFFFFF",
                     font=self.f_bold, padding=pad, borderwidth=0, focusthickness=2,
                     focuscolor="#FFFFFF")
        st.map("Primary.TButton",
               background=[("disabled", C["primary_disabled"]), ("pressed", C["primary_hover"]),
                           ("active", C["primary_hover"])],
               foreground=[("disabled", "#FFFFFF")])
        st.configure("TButton", background=C["card"], foreground=C["fg"], padding=(12, 7),
                     bordercolor=C["border"], lightcolor=C["card"], darkcolor=C["card"],
                     focusthickness=2, focuscolor=C["focus"])
        st.map("TButton", background=[("disabled", "#F1F5F9"), ("pressed", "#E2E8F0"),
                                      ("active", "#F1F5F9")],
               foreground=[("disabled", "#64748B")])
        st.configure("Teal.Horizontal.TProgressbar", troughcolor="#E2E8F0", background=C["primary"],
                     bordercolor="#E2E8F0", lightcolor=C["primary"], darkcolor=C["primary"],
                     thickness=8)

        line = self.f_body.metrics("linespace")
        st.configure("Treeview", background=C["card"], fieldbackground=C["card"],
                     foreground=C["fg"], rowheight=int(line * 1.9), borderwidth=0, font=self.f_body)
        st.configure("Treeview.Heading", background="#F1F5F9", foreground=C["fg"],
                     font=self.f_bold, relief="flat", padding=(8, 6), borderwidth=0)
        st.map("Treeview.Heading", background=[("active", "#E2E8F0")])
        st.map("Treeview", background=[("selected", "#CCFBF1")], foreground=[("selected", C["fg"])])
        st.configure("TEntry", fieldbackground="#FFFFFF", bordercolor=C["border"], padding=6)
        st.configure("TScrollbar", background="#E2E8F0", troughcolor=C["card"], bordercolor=C["card"],
                     arrowcolor=C["muted"])

    # ---- layout -------------------------------------------------------------------------------
    def _build(self):
        r = self.root
        r.title(APP_NAME)
        r.configure(bg=C["bg"])
        w = min(int(1180 * self.k), r.winfo_screenwidth() - 40)
        h = min(int(760 * self.k), r.winfo_screenheight() - 90)
        r.geometry(f"{w}x{h}")
        r.minsize(min(w, int(940 * self.k)), min(h, int(600 * self.k)))
        try:
            r.iconbitmap(default=resource(os.path.join("assets", "icon.ico")))
        except tk.TclError:
            pass
        try:
            self._icon_img = tk.PhotoImage(file=resource(os.path.join("assets", "icon.png")))
            r.iconphoto(True, self._icon_img)
            self._logo = self._icon_img.subsample(6, 6)   # ~43px
        except tk.TclError:
            self._logo = None

        # header
        head = tk.Frame(r, bg=C["card"], highlightthickness=0)
        head.pack(fill="x")
        tk.Frame(r, bg=C["border"], height=1).pack(fill="x")
        inner = ttk.Frame(head, style="Card.TFrame", padding=(20, 14))
        inner.pack(fill="x")
        if self._logo:
            ttk.Label(inner, image=self._logo, style="Card.TLabel").pack(side="left", padx=(0, 12))
        tbox = ttk.Frame(inner, style="Card.TFrame")
        tbox.pack(side="left")
        ttk.Label(tbox, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
        ttk.Label(tbox, text="Checks whether an address accepts mail, without sending a message.",
                  style="Muted.TLabel").pack(anchor="w")

        right = ttk.Frame(inner, style="Card.TFrame")
        right.pack(side="right")
        ttk.Button(right, text="Settings", command=self.open_settings).pack(side="right")
        self.btn_recheck = ttk.Button(right, text="Recheck network", command=self.recheck_network)
        self.btn_recheck.pack(side="right", padx=(0, 8))
        self.net_pill = tk.Label(right, text="Checking network...", font=self.f_bold,
                                 bg="#E2E8F0", fg="#334155", padx=12, pady=6, cursor="hand2")
        self.net_pill.pack(side="right", padx=(0, 12))
        self.net_pill.bind("<Button-1>", lambda e: self.explain_network())

        # status bar (packed before the body so it is never squeezed out)
        self.status = tk.StringVar(value="Paste addresses on the left, then press Verify  (Ctrl+Enter).")
        sb = ttk.Frame(r, style="Bg.TFrame", padding=(18, 0, 18, 10))
        sb.pack(side="bottom", fill="x")
        ttk.Label(sb, textvariable=self.status, style="BgMuted.TLabel").pack(side="left")
        ttk.Label(sb, text=f"{APP_CREDIT}   |   v{APP_VERSION}", style="BgMuted.TLabel").pack(side="right")

        # body
        body = ttk.Frame(r, style="Bg.TFrame", padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=0, minsize=int(340 * self.k))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        self._build_input(body)
        self._build_results(body)

    def _card(self, parent, **grid):
        outer = tk.Frame(parent, bg=C["border"])            # 1px flat border
        outer.grid(**grid)
        inner = ttk.Frame(outer, style="Card.TFrame", padding=16)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        return inner

    def _build_input(self, body):
        card = self._card(body, row=0, column=0, sticky="nsew", padx=(0, 16))
        card.rowconfigure(2, weight=1)
        card.columnconfigure(0, weight=1)
        ttk.Label(card, text="Addresses to check", style="H.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(card, text="One per line, or paste a whole column / comma-separated list.",
                  style="Muted.TLabel", wraplength=int(290 * self.k)).grid(row=1, column=0, sticky="w", pady=(2, 8))

        tf = tk.Frame(card, bg=C["border"])
        tf.grid(row=2, column=0, sticky="nsew")
        self.txt = tk.Text(tf, wrap="none", font=self.f_mono, relief="flat", bd=0, undo=True,
                           bg="#FFFFFF", fg=C["fg"], insertbackground=C["fg"], padx=8, pady=6,
                           highlightthickness=2, highlightbackground="#FFFFFF",
                           highlightcolor=C["focus"], width=34, height=10)
        ys = ttk.Scrollbar(tf, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=ys.set)
        self.txt.pack(side="left", fill="both", expand=True, padx=(1, 0), pady=1)
        ys.pack(side="right", fill="y", padx=(0, 1), pady=1)
        self.txt.bind("<<Modified>>", self._on_text_change)

        row = ttk.Frame(card, style="Card.TFrame")
        row.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        self.btn_import = ttk.Button(row, text="Import file...", command=self.import_file)
        self.btn_import.pack(side="left")
        self.btn_clear = ttk.Button(row, text="Clear", command=self.clear_input)
        self.btn_clear.pack(side="left", padx=(8, 0))
        self.count_var = tk.StringVar(value="0 addresses")
        ttk.Label(card, textvariable=self.count_var, style="Muted.TLabel").grid(
            row=8, column=0, sticky="w", pady=(10, 0))

        self.btn_verify = ttk.Button(card, text="Verify", style="Primary.TButton",
                                     command=self.start_verify, cursor="hand2")
        self.btn_verify.grid(row=4, column=0, sticky="ew", pady=(14, 0))
        self.btn_stop = ttk.Button(card, text="Stop", command=self.stop_verify, state="disabled")
        self.btn_stop.grid(row=5, column=0, sticky="ew", pady=(8, 0))

        self.prog = ttk.Progressbar(card, style="Teal.Horizontal.TProgressbar", mode="determinate")
        self.prog.grid(row=6, column=0, sticky="ew", pady=(14, 4))
        self.prog_var = tk.StringVar(value="")
        ttk.Label(card, textvariable=self.prog_var, style="Muted.TLabel").grid(row=7, column=0, sticky="w")

    def _build_results(self, body):
        wrap = ttk.Frame(body, style="Bg.TFrame")
        wrap.grid(row=0, column=1, sticky="nsew")
        wrap.rowconfigure(1, weight=1)
        wrap.columnconfigure(0, weight=1)

        # summary cards (also filters)
        cards = ttk.Frame(wrap, style="Bg.TFrame")
        cards.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self.card_widgets = {}
        self.count_vars = {}
        for i, key in enumerate(RESULT_ORDER):
            cards.columnconfigure(i, weight=1, uniform="cards")
            fg, tint = RESULT_STYLE[key]
            border = tk.Frame(cards, bg=C["border"], takefocus=1, cursor="hand2",
                              highlightthickness=2, highlightbackground=C["bg"],
                              highlightcolor=C["focus"])
            border.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 10, 0))
            box = tk.Frame(border, bg=C["card"], padx=14, pady=10)
            box.pack(fill="both", expand=True, padx=1, pady=1)
            top = tk.Frame(box, bg=C["card"])
            top.pack(fill="x")
            tk.Label(top, text=key.capitalize(), bg=tint, fg=fg, font=self.f_bold,
                     padx=8, pady=2).pack(side="left")
            var = tk.StringVar(value="0")
            self.count_vars[key] = var
            tk.Label(box, textvariable=var, bg=C["card"], fg=C["fg"], font=self.f_count,
                     anchor="w").pack(fill="x", pady=(6, 0))
            tk.Label(box, text=RESULT_HELP[key], bg=C["card"], fg=C["muted"], font=self.f_small,
                     anchor="w").pack(fill="x")
            for w in (border, box, top, *box.winfo_children(), *top.winfo_children()):
                w.bind("<Button-1>", lambda e, k=key: self.toggle_filter(k))
            border.bind("<Return>", lambda e, k=key: self.toggle_filter(k))
            border.bind("<space>", lambda e, k=key: self.toggle_filter(k))
            self.card_widgets[key] = border

        # table
        tcard = self._card(wrap, row=1, column=0, sticky="nsew")
        tcard.rowconfigure(1, weight=1)
        tcard.columnconfigure(0, weight=1)
        hdr = ttk.Frame(tcard, style="Card.TFrame")
        hdr.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        self.table_title = tk.StringVar(value="Results")
        ttk.Label(hdr, textvariable=self.table_title, style="H.TLabel").pack(side="left")
        self.btn_export = ttk.Button(hdr, text="Export CSV...", command=self.export_csv)
        self.btn_export.pack(side="right")
        self.btn_copy = ttk.Button(hdr, text="Copy deliverable", command=self.copy_deliverable)
        self.btn_copy.pack(side="right", padx=(0, 8))
        self.btn_showall = ttk.Button(hdr, text="Show all", command=lambda: self.toggle_filter(None))

        cols = ("email", "result", "score", "reason")
        self.tree = ttk.Treeview(tcard, columns=cols, show="headings", selectmode="extended", height=8)
        widths = {"email": 230, "result": 110, "score": 60, "reason": 250}
        for c in cols:
            self.tree.heading(c, text=c.capitalize(), command=lambda c=c: self.sort_by(c),
                              anchor="e" if c == "score" else "w")
            self.tree.column(c, width=int(widths[c] * self.k), minwidth=50, stretch=(c in ("email", "reason")),
                             anchor="e" if c == "score" else "w")
        for key, (fg, tint) in RESULT_STYLE.items():
            self.tree.tag_configure(key, background=tint, foreground=C["fg"])
        ys = ttk.Scrollbar(tcard, orient="vertical", command=self.tree.yview)
        xs = ttk.Scrollbar(tcard, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        ys.grid(row=1, column=1, sticky="ns")
        xs.grid(row=2, column=0, sticky="ew")
        self.tree.bind("<Double-1>", lambda e: self.show_details())
        self.tree.bind("<Return>", lambda e: self.show_details())

        self.empty_lbl = ttk.Label(tcard, text="No results yet. Results appear here as each address is checked.\n"
                                               "Double-click a row for the mail server's full answer.",
                                   style="Muted.TLabel", justify="center")
        self.empty_lbl.place(relx=0.5, rely=0.5, anchor="center")

    def _bind_keys(self):
        self.root.bind("<Control-Return>", lambda e: self.start_verify())
        self.root.bind("<Control-o>", lambda e: self.import_file())
        self.root.bind("<Control-s>", lambda e: self.export_csv())
        self.root.bind("<Escape>", lambda e: self.stop_verify())
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---- network status -----------------------------------------------------------------------
    def set_net(self, ok: bool | None, blocked: bool = False):
        self.port25 = ok
        self.app_blocked = blocked
        if ok is None:
            self.net_pill.configure(text="Checking network...", bg="#E2E8F0", fg="#334155")
        elif ok:
            self.net_pill.configure(text="Mailbox checks: ON", bg="#DCFCE7", fg="#166534")
        elif blocked:
            self.net_pill.configure(text="VPN is blocking this app's internet  (?)", bg="#FEE2E2", fg="#991B1B")
        else:
            self.net_pill.configure(text="Port 25 blocked - mailbox checks off  (?)",
                                    bg="#FEF3C7", fg="#92400E")

    def recheck_network(self):
        if self.overrides.get("mx_override"):
            self.set_net(True)
            return
        self.set_net(None)
        self.btn_recheck.state(["disabled"])

        def run():
            ve.refresh_network()
            ok = ve.port25_open(timeout=5)
            self.q.put(("net", (ok, not ok and ve.app_blocked())))
            self.q.put(("recheck_done", None))
        threading.Thread(target=run, daemon=True).start()

    def explain_network(self):
        if self.port25 is None:
            return
        if self.port25:
            messagebox.showinfo(APP_NAME, "Outbound port 25 is open, so the app can ask mail servers "
                                          "whether each mailbox exists.", parent=self.root)
            return
        if self.app_blocked:
            messagebox.showinfo(
                APP_NAME,
                "This app is not allowed to use the internet at all, so nothing can be checked properly.\n\n"
                "Usual cause: the app is on your VPN's split tunneling list while the VPN's Kill Switch is on. "
                "The Kill Switch blocks everything that doesn't go through the VPN.\n\n"
                "To fix: turn the Kill Switch off, or take this app off the split tunneling list. "
                "Then press 'Recheck network'.",
                parent=self.root)
            return
        messagebox.showinfo(
            APP_NAME,
            "Mail servers are asked about mailboxes on port 25, and this network blocks it.\n\n"
            "Usual causes:\n"
            "  - A VPN is on (NordVPN and most others block port 25).\n"
            "  - Your internet provider blocks it.\n\n"
            "What still works: format check, domain check, throwaway-domain check.\n"
            "What doesn't: the mailbox check (those come back 'unknown').\n\n"
            "To fix: turn the VPN off (or use the VPN's split tunneling to exclude this app), "
            "then press 'Recheck network'.",
            parent=self.root)

    # ---- input --------------------------------------------------------------------------------
    def _on_text_change(self, _e=None):
        if self.txt.edit_modified():
            emails, dupes = parse_input(self.txt.get("1.0", "end"))
            s = f"{len(emails)} address{'es' if len(emails) != 1 else ''}"
            self.count_var.set(s + (f"  ({dupes} duplicate{'s' if dupes != 1 else ''})" if dupes else ""))
            self.txt.edit_modified(False)

    def import_file(self):
        if self.running():
            return
        path = filedialog.askopenfilename(
            parent=self.root, title="Import addresses",
            filetypes=[("Lists", "*.csv *.txt"), ("CSV", "*.csv"), ("Text", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            emails = ve.read_addresses(path)
        except (OSError, UnicodeDecodeError) as e:
            messagebox.showerror(APP_NAME, f"Couldn't read that file:\n{e}", parent=self.root)
            return
        cur = self.txt.get("1.0", "end").strip()
        self.txt.insert("end", ("\n" if cur else "") + "\n".join(emails))
        self.status.set(f"Imported {len(emails)} addresses from {os.path.basename(path)}.")

    def clear_input(self):
        self.txt.delete("1.0", "end")

    # ---- run ----------------------------------------------------------------------------------
    def running(self) -> bool:
        return self.busy

    def start_verify(self):
        if self.running():
            return
        emails, dupes = parse_input(self.txt.get("1.0", "end"))
        if not emails:
            self.status.set("Add at least one address first.")
            self.txt.focus_set()
            return
        self.results.clear()
        self.counts = dict.fromkeys(RESULT_ORDER, 0)
        self.tree.delete(*self.tree.get_children())
        self.update_counts()
        self.total = len(emails)
        self.prog.configure(maximum=self.total, value=0)
        self.prog_var.set(f"0 of {self.total}")
        self.stop_event.clear()
        self._set_running(True)
        self.status.set("Checking network...")

        s = dict(self.settings)
        ov = dict(self.overrides)

        def run():
            stopped = False
            try:
                if ov.get("mx_override"):
                    smtp_ok = True
                else:
                    ve.refresh_network()            # VPN may have been switched on/off
                    smtp_ok = ve.port25_open(timeout=5)
                    self.q.put(("net", (smtp_ok, not smtp_ok and ve.app_blocked())))
                cfg = ve.Config(mail_from=s["mail_from"], helo=s["helo"],
                                timeout=float(s["timeout"]), delay=float(s["delay"]),
                                mx_override=ov.get("mx_override"), port=int(ov.get("port", 25)))
                if not smtp_ok:
                    cfg.skip_smtp = True
                    cfg.skip_smtp_reason = "port 25 blocked (VPN or ISP)"
                self.q.put(("status", "Verifying..." if smtp_ok else
                            "Port 25 is blocked: running format + domain checks only."))
                for e in emails:
                    if self.stop_event.is_set():
                        stopped = True
                        break
                    try:
                        r = ve.verify(e, cfg)
                    except Exception as ex:
                        r = ve.new_result(e)
                        r["reason"] = f"internal error: {type(ex).__name__}: {ex}"
                    self.q.put(("result", r))
            finally:
                self.q.put(("done", stopped))

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()
        if dupes:
            self.status.set(f"Skipping {dupes} duplicate address{'es' if dupes != 1 else ''}.")

    def stop_verify(self):
        if self.running():
            self.stop_event.set()
            self.status.set("Stopping after the current address...")

    def _set_running(self, on: bool):
        self.busy = on
        st = ["disabled"] if on else ["!disabled"]
        for b in (self.btn_verify, self.btn_import, self.btn_clear, self.btn_recheck):
            b.state(st)
        self.btn_stop.state(["!disabled"] if on else ["disabled"])
        self.txt.configure(state="disabled" if on else "normal")
        self.btn_verify.configure(text="Verifying..." if on else "Verify")

    def _poll(self):
        try:
            for _ in range(100):              # keep the window responsive on huge lists
                kind, val = self.q.get_nowait()
                if kind == "net":
                    self.set_net(*val)
                elif kind == "recheck_done":
                    if not self.running():
                        self.btn_recheck.state(["!disabled"])
                elif kind == "status":
                    self.status.set(val)
                elif kind == "result":
                    self.add_result(val)
                elif kind == "done":
                    self._set_running(False)
                    n = len(self.results)
                    self.status.set(("Stopped. " if val else "Done. ") + f"{n} of {self.total} checked."
                                    + ("" if self.port25 is not False else
                                       "  Mailbox checks were off (port 25 blocked)."))
        except queue.Empty:
            pass
        self.root.after(60, self._poll)

    # ---- results ------------------------------------------------------------------------------
    def add_result(self, r: dict):
        self.results.append(r)
        self.counts[r["result"]] += 1
        self.empty_lbl.place_forget()
        if self.filter in (None, r["result"]):
            self._insert_row(r)
        n = len(self.results)
        self.prog.configure(value=n)
        self.prog_var.set(f"{n} of {self.total}")
        self.update_counts()

    def _insert_row(self, r: dict):
        score = "" if r["score"] is None else r["score"]
        self.tree.insert("", "end", iid=str(id(r)),
                         values=(r["email"], r["result"].capitalize(), score, r["reason"]),
                         tags=(r["result"],))

    def update_counts(self):
        for k in RESULT_ORDER:
            self.count_vars[k].set(str(self.counts[k]))
        title = "Results" if not self.filter else f"Results - {self.filter} only"
        shown = self.counts[self.filter] if self.filter else len(self.results)
        self.table_title.set(f"{title}  ({shown})")

    def visible(self) -> list[dict]:
        return [r for r in self.results if self.filter in (None, r["result"])]

    def toggle_filter(self, key):
        self.filter = None if key is None or self.filter == key else key
        for k, w in self.card_widgets.items():
            w.configure(highlightbackground=C["primary"] if self.filter == k else C["bg"])
        if self.filter:
            self.btn_showall.pack(side="right", padx=(0, 8))
        else:
            self.btn_showall.pack_forget()
        self.refill()

    def refill(self):
        self.tree.delete(*self.tree.get_children())
        rows = self.visible()
        if self.sort_col:
            rows = sorted(rows, key=self._sort_key, reverse=self.sort_rev)
        for r in rows:
            self._insert_row(r)
        self.update_counts()

    def _sort_key(self, r):
        c = self.sort_col
        if c == "score":
            return -1 if r["score"] is None else r["score"]
        if c == "result":
            return RESULT_ORDER.index(r["result"])
        return str(r.get(c, "")).lower()

    def sort_by(self, col):
        self.sort_rev = (not self.sort_rev) if self.sort_col == col else False
        self.sort_col = col
        for c in ("email", "result", "score", "reason"):
            arrow = (" â–¼" if self.sort_rev else " â–²") if c == col else ""
            self.tree.heading(c, text=c.capitalize() + arrow)
        self.refill()

    def _result_for(self, iid):
        for r in self.results:
            if str(id(r)) == iid:
                return r
        return None

    def show_details(self):
        sel = self.tree.selection()
        if not sel:
            return
        r = self._result_for(sel[0])
        if not r:
            return
        c = r["checks"]
        yn = lambda v: "-" if v is None else ("yes" if v else "no")
        lines = [
            f"Result:        {r['result']}" + ("" if r["score"] is None else f"   (score {r['score']})"),
            f"Why:           {r['reason']}",
            "",
            f"Format valid:  {yn(c['format_valid'])}",
            f"Domain valid:  {yn(c['domain_valid'])}",
            f"Mail servers:  {', '.join(c['mx_records']) or '-'}",
            f"Asked server:  {r['mx_host'] or '-'}",
            f"Catch-all:     {yn(c['catch_all'])}",
            f"Disposable:    {yn(c['disposable'])}",
            f"Role address:  {yn(c['role_account'])}",
            f"Free webmail:  {yn(c['free_provider'])}",
            f"Server reply:  {c['smtp_code'] or '-'} {c['smtp_message'] or ''}",
        ]
        top = tk.Toplevel(self.root)
        top.title(r["email"])
        top.configure(bg=C["card"])
        top.transient(self.root)
        t = tk.Text(top, width=80, height=len(lines) + 1, font=self.f_mono, relief="flat",
                    bg=C["card"], fg=C["fg"], padx=16, pady=14, wrap="word")
        t.insert("1.0", "\n".join(lines))
        t.configure(state="disabled")
        t.pack(fill="both", expand=True)
        ttk.Button(top, text="Close", command=top.destroy).pack(pady=(0, 12))
        top.bind("<Escape>", lambda e: top.destroy())
        top.focus_set()

    def copy_deliverable(self):
        good = [r["email"] for r in self.results if r["result"] == "deliverable"]
        if not good:
            self.status.set("No deliverable addresses to copy yet.")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(good))
        self.status.set(f"Copied {len(good)} deliverable address{'es' if len(good) != 1 else ''}.")

    def export_csv(self):
        if not self.results:
            self.status.set("Nothing to export yet.")
            return
        rows = self.visible()
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Export results", defaultextension=".csv",
            initialfile="verified_emails.csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        try:
            self.write_csv(path, rows)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Couldn't save the file:\n{e}", parent=self.root)
            return
        self.status.set(f"Saved {len(rows)} rows to {path}")

    @staticmethod
    def write_csv(path, rows):
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(ve.CSV_COLUMNS)
            for r in rows:
                w.writerow(ve.csv_row(r))

    # ---- settings -----------------------------------------------------------------------------
    def open_settings(self):
        top = tk.Toplevel(self.root)
        top.title("Settings")
        top.configure(bg=C["card"])
        top.transient(self.root)
        top.resizable(False, False)
        frm = ttk.Frame(top, style="Card.TFrame", padding=20)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(0, weight=1)
        fields = [
            ("mail_from", "Sender address (MAIL FROM)",
             "Leave empty to use the null sender <>. A real address on a domain you own works best."),
            ("helo", "Server name (HELO)",
             "Leave empty for a neutral default. A real domain you own is accepted more often."),
            ("timeout", "Timeout per step (seconds)", "How long to wait for a mail server to answer."),
            ("delay", "Delay between checks (seconds)",
             "Pause between checks to the same mail server. Higher = less chance of being blocked."),
        ]
        vars_ = {}
        r = 0
        for key, label, hint in fields:
            ttk.Label(frm, text=label, style="H.TLabel").grid(row=r, column=0, sticky="w")
            v = tk.StringVar(value=str(self.settings[key]))
            e = ttk.Entry(frm, textvariable=v, width=44)
            e.grid(row=r + 1, column=0, sticky="ew", pady=(4, 2))
            ttk.Label(frm, text=hint, style="Muted.TLabel", wraplength=380).grid(
                row=r + 2, column=0, sticky="w", pady=(0, 12))
            vars_[key] = v
            r += 3
        err = tk.StringVar()
        ttk.Label(frm, textvariable=err, style="Muted.TLabel", foreground="#991B1B").grid(row=r, column=0, sticky="w")

        def save():
            new = {k: v.get().strip() for k, v in vars_.items()}
            try:
                new["timeout"] = float(new["timeout"])
                new["delay"] = float(new["delay"])
                if not (1 <= new["timeout"] <= 120) or not (0 <= new["delay"] <= 60):
                    raise ValueError
            except ValueError:
                err.set("Timeout must be 1-120 and delay 0-60 seconds.")
                return
            if new["mail_from"] and "@" not in new["mail_from"]:
                err.set("Sender address must contain @ (or be empty).")
                return
            self.settings.update(new)
            try:
                save_settings(self.settings)
            except OSError:
                pass
            top.destroy()
            self.status.set("Settings saved.")

        btns = ttk.Frame(frm, style="Card.TFrame")
        btns.grid(row=r + 1, column=0, sticky="e", pady=(8, 0))
        ttk.Button(btns, text="Cancel", command=top.destroy).pack(side="right")
        ttk.Button(btns, text="Save", style="Primary.TButton", command=save).pack(side="right", padx=(0, 8))
        top.bind("<Escape>", lambda e: top.destroy())
        top.bind("<Return>", lambda e: save())
        top.grab_set()

    def on_close(self):
        if self.running() and not messagebox.askyesno(
                APP_NAME, "A check is still running. Close and lose the results?", parent=self.root):
            return
        self.stop_event.set()
        self.root.destroy()


# ---------------------------------------------------------------------------------------------
def selftest(out_path: str) -> int:
    """Headless check that the packaged app can reach DNS and detect port 25. Writes JSON."""
    ve.refresh_network()
    report = {"version": APP_VERSION, "frozen": bool(getattr(sys, "frozen", False)),
              "dns_servers": ve.system_dns_servers(), "port25_open": ve.port25_open(timeout=5), "app_blocked": ve.app_blocked(),
              "icon_found": os.path.exists(resource(os.path.join("assets", "icon.ico")))}
    cfg = ve.Config(skip_smtp=not report["port25_open"], skip_smtp_reason="port 25 blocked")
    report["results"] = {e: ve.verify(e, cfg)["result"] for e in
                         ("someone@gmail.com", "x@this-domain-does-not-exist-zq9x7k2.com",
                          "nobody@example.com", "bad-address")}
    # Which network this app itself leaves through (shows whether VPN split tunneling applies to it).
    import urllib.request
    try:
        with urllib.request.urlopen("https://ipinfo.io/org", timeout=10) as resp:
            report["goes_out_through"] = resp.read(200).decode("utf-8", "replace").strip()
    except Exception as ex:
        report["goes_out_through"] = f"lookup failed: {type(ex).__name__}: {ex}"
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    return 0


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        sys.exit(selftest(sys.argv[2]))
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("EmailVerifierUltimator.App")
        except Exception:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
