"""
ui_help.py — Broadcast Backpack
In-app Help Guide viewer.

Renders help.html (the same file the browser guide uses) into a
formatted tk.Text: headings, paragraphs, bullet and numbered lists,
tables, tip/warning callouts, inline code and bold — with a section
list down the left that jumps to each heading. One renderer, shared
by the Help menu and the About tab, so both always show the same,
current guide.
"""

import html as _html
import logging
import tkinter as tk
import webbrowser
from html.parser import HTMLParser
from pathlib import Path

import customtkinter as ctk

log = logging.getLogger("icecat.help")

HELP_PATH = Path(__file__).parent / "help.html"

# Light "paper" palette so the guide reads like the browser version
_BG      = "#ffffff"
_TEXT    = "#1f2937"
_DIM     = "#6b7280"
_ACCENT  = "#1a73e8"
_CODE_BG = "#f3f4f6"
_TIP_BG  = "#ecfdf5"
_WARN_BG = "#fffbeb"
_SIDE_BG = "#f8fafc"

_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "li", "tr", "ul",
               "ol", "table", "hr", "details", "summary"}


class _HelpRenderer(HTMLParser):
    """Walks help.html and writes styled runs into a tk.Text."""

    def __init__(self, txt: tk.Text):
        super().__init__(convert_charrefs=True)
        self.txt = txt
        self.sections = []        # (title, mark_name) for the sidebar
        self._skip = 0            # inside <nav>, <style>, <script>, <head>
        self._styles = []         # inline style stack (bold, code, link…)
        self._block = []          # current block tag stack
        self._lists = []          # [("ul"|"ol", counter)]
        self._callout = None      # "tip" | "warn" | None
        self._callout_title = False
        self._in_cell = False
        self._cell_idx = 0
        self._row_is_head = False
        self._link_n = 0
        self._link_target = None
        self._heading_id = None
        self._heading_buf = ""
        self._at_line_start = True
        self._pending_space = False

    # ── helpers ────────────────────────────────────────────────────
    def _write(self, s: str, extra=()):
        if not s:
            return
        block = tuple(self._block_tags())
        tags = block + tuple(self._styles) + tuple(extra)
        if s.startswith(" ") and len(s) > 1 and self._styles:
            # keep the separating space out of link/code/bold styling
            self.txt.insert("end", " ", block)
            s = s[1:]
        self.txt.insert("end", s, tags)
        self._at_line_start = s.endswith("\n")

    def _block_tags(self):
        tags = []
        cur = self._block[-1] if self._block else "p"
        if cur in ("h1", "h2", "h3", "h4"):
            tags.append(cur)
        elif cur == "li":
            depth = max(1, len(self._lists))
            tags.append(f"li{min(depth, 3)}")
        elif cur == "tr":
            tags.append("th" if self._row_is_head else "td")
        else:
            tags.append("body")
        if self._callout:
            tags.append(self._callout)
        return tags

    def _newline(self, n: int = 1):
        # Collapse to at most n blank-line breaks
        end = self.txt.get("end-3c", "end-1c")
        have = len(end) - len(end.rstrip("\n"))
        if self.txt.index("end-1c") == "1.0":
            return
        if have < n:
            self.txt.insert("end", "\n" * (n - have),
                            ("callout_pad",) if self._callout else ())
        self._at_line_start = True
        self._pending_space = False

    # ── parser callbacks ──────────────────────────────────────────
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("nav", "style", "script", "head", "title"):
            self._skip += 1
            return
        if self._skip:
            return
        cls = a.get("class", "") or ""

        if tag == "div" and "callout" in cls:
            self._newline(2)
            self._callout = "warn" if "warn" in cls else "tip"
            self._callout_title = True
            return
        if tag == "div" and "step-num" in cls:
            return
        if tag == "div" and cls.split() and cls.split()[0] in ("hero",):
            self._newline(1)
            return

        if tag in ("h1", "h2", "h3", "h4"):
            self._newline(2 if tag in ("h1", "h2") else 1)
            self._block.append(tag)
            self._heading_id = a.get("id")
            self._heading_buf = ""
            if tag == "h2":
                mark = f"sec{len(self.sections)}"
                self.txt.mark_set(mark, "end-1c")
                self.txt.mark_gravity(mark, "left")
                if self._heading_id:
                    self.txt.mark_set(f"id_{self._heading_id}", "end-1c")
                    self.txt.mark_gravity(f"id_{self._heading_id}", "left")
                self.sections.append([None, mark])
            elif self._heading_id:
                self.txt.mark_set(f"id_{self._heading_id}", "end-1c")
                self.txt.mark_gravity(f"id_{self._heading_id}", "left")
        elif tag == "p":
            self._newline(1 if self._block and self._block[-1] == "li"
                          else 2 if not self._at_line_start else 1)
            self._block.append("p")
        elif tag in ("ul", "ol"):
            self._newline(1)
            self._lists.append([tag, 0])
        elif tag == "li":
            self._newline(1)
            self._block.append("li")
            if self._lists:
                kind = self._lists[-1]
                kind[1] += 1
                bullet = f"{kind[1]}. " if kind[0] == "ol" else "•  "
            else:
                bullet = "•  "
            self._write(bullet, ("bullet",))
        elif tag == "table":
            self._newline(2)
        elif tag == "tr":
            self._newline(1)
            self._block.append("tr")
            self._cell_idx = 0
            self._row_is_head = False
        elif tag in ("td", "th"):
            if tag == "th":
                self._row_is_head = True
            if self._cell_idx:
                self._write("\t")
            self._cell_idx += 1
            self._in_cell = True
        elif tag == "hr":
            self._newline(1)
            self.txt.insert("end", "\n", ("hr",))
        elif tag == "br":
            self._write("\n")
        elif tag in ("strong", "b", "h4x"):
            self._styles.append("bold")
        elif tag in ("em", "i"):
            self._styles.append("italic")
        elif tag in ("code", "kbd"):
            self._styles.append("code")
        elif tag == "a":
            href = a.get("href", "") or ""
            self._link_n += 1
            name = f"link{self._link_n}"
            self._link_target = (name, href)
            self._styles.append("link")
            self._styles.append(name)
        elif tag == "div" and "icon" in cls.split():
            self._styles.append("_drop")
        elif tag == "summary":
            self._newline(2)
            self._block.append("h4")

    def handle_endtag(self, tag):
        if tag in ("nav", "style", "script", "head", "title"):
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in ("h1", "h2", "h3", "h4", "summary"):
            if tag == "h2" and self.sections and self.sections[-1][0] is None:
                self.sections[-1][0] = self._heading_buf.strip()
            self._newline(1)
            if self._block:
                self._block.pop()
        elif tag == "p":
            if self._block and self._block[-1] == "p":
                self._block.pop()
        elif tag in ("ul", "ol"):
            if self._lists:
                self._lists.pop()
            self._newline(1)
        elif tag == "li":
            if self._block and self._block[-1] == "li":
                self._block.pop()
        elif tag == "tr":
            if self._block and self._block[-1] == "tr":
                self._block.pop()
        elif tag in ("td", "th"):
            self._in_cell = False
        elif tag == "table":
            self._newline(2)
        elif tag in ("strong", "b"):
            self._pop_style("bold")
            if self._callout and self._callout_title:
                # callout heading sits on its own line
                self._callout_title = False
                self._write("\n")
        elif tag in ("em", "i"):
            self._pop_style("italic")
        elif tag in ("code", "kbd"):
            self._pop_style("code")
        elif tag == "a":
            if self._link_target:
                name, href = self._link_target
                self._pop_style(name)
                self._pop_style("link")
                self._bind_link(name, href)
                self._link_target = None
        elif tag == "div":
            if "_drop" in self._styles:
                self._pop_style("_drop")
                return
            if self._callout:
                # A callout's inner markup has no nested divs, so the
                # first closing div ends it.
                self._newline(1)
                self._callout = None
                self._newline(2)

    def handle_data(self, data):
        if self._skip or "_drop" in self._styles:
            return
        if not data.strip():
            if data and not self._at_line_start:
                self._pending_space = True
            return
        # Collapse HTML whitespace
        lead = data[0].isspace()
        s = " ".join(data.split())
        if (lead or self._pending_space) and not self._at_line_start:
            s = " " + s
        if data[-1].isspace():
            self._pending_space = True
        else:
            self._pending_space = False
        if self._block and self._block[-1] in ("h1", "h2", "h3", "h4"):
            self._heading_buf += s
        self._write(s)

    def _pop_style(self, name):
        for i in range(len(self._styles) - 1, -1, -1):
            if self._styles[i] == name:
                del self._styles[i]
                return

    def _bind_link(self, name, href):
        t = self.txt

        def _go(_e=None):
            if href.startswith("#"):
                mark = f"id_{href[1:]}"
                try:
                    t.see("end")
                    t.see(mark)
                    t.yview(mark)
                except tk.TclError:
                    pass
            elif href:
                webbrowser.open(href)

        t.tag_bind(name, "<Button-1>", _go)
        t.tag_bind(name, "<Enter>", lambda e: t.configure(cursor="hand2"))
        t.tag_bind(name, "<Leave>", lambda e: t.configure(cursor=""))


def _configure_tags(t: tk.Text):
    f = "Segoe UI"
    t.tag_configure("body", font=(f, 11), spacing3=2,
                    lmargin1=4, lmargin2=4)
    t.tag_configure("h1", font=(f, 22, "bold"), foreground=_TEXT,
                    spacing1=6, spacing3=6)
    t.tag_configure("h2", font=(f, 17, "bold"), foreground=_TEXT,
                    spacing1=10, spacing3=6)
    t.tag_configure("h3", font=(f, 13, "bold"), foreground=_ACCENT,
                    spacing1=6, spacing3=2)
    t.tag_configure("h4", font=(f, 11, "bold"), foreground=_TEXT,
                    spacing1=4, spacing3=2)
    for d in (1, 2, 3):
        t.tag_configure(f"li{d}", font=(f, 11), spacing3=2,
                        lmargin1=16 * d, lmargin2=16 * d + 18)
    t.tag_configure("bullet", foreground=_ACCENT)
    t.tag_configure("td", font=(f, 10), lmargin1=12, lmargin2=170,
                    tabs=("170", "330"), spacing3=3)
    t.tag_configure("th", font=(f, 10, "bold"), lmargin1=12, lmargin2=12,
                    tabs=("170", "330"), spacing1=2, spacing3=3,
                    foreground=_DIM)
    t.tag_configure("tip", background=_TIP_BG, lmargin1=18, lmargin2=18,
                    rmargin=18)
    t.tag_configure("warn", background=_WARN_BG, lmargin1=18, lmargin2=18,
                    rmargin=18)
    t.tag_configure("bold", font=(f, 11, "bold"))
    t.tag_configure("italic", font=(f, 11, "italic"))
    t.tag_configure("code", font=("Consolas", 10), background=_CODE_BG,
                    foreground="#b91c1c")
    t.tag_configure("link", foreground=_ACCENT, underline=True)
    t.tag_configure("hr", font=(f, 4), spacing1=6, spacing3=6)
    # Headings win over inline bold/code fonts
    for h in ("h1", "h2", "h3", "h4"):
        t.tag_raise(h)
    t.tag_raise("bold")
    t.tag_raise("code")
    t.tag_raise("link")


def open_help_window(parent, modal: bool = False):
    """Open the in-app Help Guide. Returns the window, or None."""
    if not HELP_PATH.exists():
        from tkinter import messagebox
        messagebox.showerror("Help Not Found",
                             f"help.html not found at:\n{HELP_PATH}",
                             parent=parent)
        return None

    win = ctk.CTkToplevel(parent)
    win.title("Broadcast Backpack — Help Guide")
    win.geometry("1100x760")
    win.configure(fg_color=_BG)
    try:
        win.transient(parent.winfo_toplevel())
    except Exception:
        pass

    # Toolbar
    tb = ctk.CTkFrame(win, fg_color="#f3f4f6", corner_radius=0)
    tb.pack(fill="x")
    ctk.CTkLabel(tb, text="📖  Broadcast Backpack — Help Guide",
                 font=ctk.CTkFont("Segoe UI", 12, "bold"),
                 text_color=_TEXT).pack(side="left", padx=12, pady=8)
    ctk.CTkButton(tb, text="🌐 Open in Browser",
                  fg_color=_ACCENT, hover_color="#1557b0",
                  text_color="white", height=30,
                  font=ctk.CTkFont("Segoe UI", 11),
                  command=lambda: webbrowser.open(HELP_PATH.as_uri())
                  ).pack(side="right", padx=12, pady=6)

    body = tk.Frame(win, bg=_BG)
    body.pack(fill="both", expand=True)

    # Sidebar — section list
    side = tk.Frame(body, bg=_SIDE_BG, width=230)
    side.pack(side="left", fill="y")
    side.pack_propagate(False)
    tk.Label(side, text="CONTENTS", bg=_SIDE_BG, fg=_DIM,
             font=("Segoe UI", 9, "bold"), anchor="w"
             ).pack(fill="x", padx=12, pady=(10, 4))
    lst = tk.Listbox(side, bg=_SIDE_BG, fg=_TEXT, bd=0,
                     highlightthickness=0, activestyle="none",
                     selectbackground="#dbeafe", selectforeground=_TEXT,
                     font=("Segoe UI", 10))
    lst.pack(fill="both", expand=True, padx=6, pady=(0, 8))

    # Main text + scrollbar
    main = tk.Frame(body, bg=_BG)
    main.pack(side="left", fill="both", expand=True)
    sb = tk.Scrollbar(main, orient="vertical")
    sb.pack(side="right", fill="y")
    txt = tk.Text(main, wrap="word", bg=_BG, fg=_TEXT, relief="flat",
                  bd=0, padx=36, pady=18, yscrollcommand=sb.set,
                  font=("Segoe UI", 11), cursor="")
    txt.pack(side="left", fill="both", expand=True)
    sb.configure(command=txt.yview)
    _configure_tags(txt)

    try:
        raw = HELP_PATH.read_text(encoding="utf-8")
        r = _HelpRenderer(txt)
        r.feed(raw)
        r.close()
        sections = [(t or "", m) for t, m in r.sections]
    except Exception as e:
        log.warning("ui_help: render failed: %s", e)
        txt.delete("1.0", "end")
        txt.insert("1.0", "Couldn't display the guide here — use "
                          "\"Open in Browser\" above.\n\n" + str(e))
        sections = []

    for title, _m in sections:
        lst.insert("end", "  " + _html.unescape(title))

    def _jump(_e=None):
        sel = lst.curselection()
        if not sel:
            return
        mark = sections[sel[0]][1]
        txt.see("end")
        txt.yview(mark)

    lst.bind("<<ListboxSelect>>", _jump)

    # Read-only, but keep text selectable for copying
    txt.bind("<Key>", lambda e: None if (e.state & 0x4 and
                                         e.keysym.lower() in ("c", "a"))
             else "break")
    txt.bind("<MouseWheel>",
             lambda e: (txt.yview_scroll(int(-e.delta / 120) * 3,
                                         "units"), "break")[1])
    txt.focus_set()

    win.lift()
    win.focus_force()
    if modal:
        try:
            win.grab_set()
        except Exception:
            pass
    return win
