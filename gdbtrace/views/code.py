"""List.Mix / List.Asm : vues source et désassemblage, breakpoints par double-clic."""
from __future__ import annotations

import math
import os
import re
import tkinter as tk
from tkinter import ttk

from ..gui import highlight, hover, theme
from ..gui.view_base import View

BP_MARK = "●"
GUTTER = 9           # largeur de la marge de la Source : marque, couverture, numéro de ligne
COV_TAG = {"ok": "cov_ok", "partiel": "cov_partial", "jamais": "cov_never"}
COV_MARK = {"ok": "✔", "partiel": "½", "jamais": "✘"}


_IDENT = re.compile(r"[A-Za-z_]\w*")


def word_at(text: str, col: int) -> str:
    """Identifiant C de `text` qui contient la colonne `col` (ou qui finit juste avant), ou ""."""
    for m in _IDENT.finditer(text):
        if m.start() <= col <= m.end():
            return "" if m.group()[0].isdigit() else m.group()
    return ""


class NavHistory:
    """Historique de navigation de la Source (Alt+Gauche / Alt+Droite) : la position quittée
    est empilée avant chaque saut (définition, Aller à la ligne, vues qui montrent une ligne) ;
    le suivi du PC n'empile rien."""

    def __init__(self, limit: int = 50):
        self.limit = limit
        self.back_stack: list[tuple[str, int]] = []
        self.forward_stack: list[tuple[str, int]] = []

    def jump(self, here: tuple[str, int] | None) -> None:
        """Saut depuis `here` : il devient la position précédente ; plus de position suivante."""
        if here and (not self.back_stack or self.back_stack[-1] != here):
            self.back_stack.append(here)
            del self.back_stack[:-self.limit]
        self.forward_stack.clear()

    def back(self, here: tuple[str, int] | None) -> tuple[str, int] | None:
        if not self.back_stack:
            return None
        if here:
            self.forward_stack.append(here)
        return self.back_stack.pop()

    def forward(self, here: tuple[str, int] | None) -> tuple[str, int] | None:
        if not self.forward_stack:
            return None
        if here:
            self.back_stack.append(here)
        return self.forward_stack.pop()


class _CodeText(theme.Text):
    """Zone de code (Source, Désassemblage) : couleurs des tags d'après la palette du thème."""

    def __init__(self, master, font, **kw):
        super().__init__(master, font=font, wrap="none", **kw)
        self._font = font
        self.apply_palette(theme.palette())
        self.configure(state="disabled", cursor="arrow")

    def apply_palette(self, p: theme.Palette) -> None:
        font = self._font
        family, size = font.actual("family"), font.actual("size")
        bold = (family, size, "bold")
        # ordre de création = priorité croissante : fonds du curseur et des lignes à breakpoint,
        # puis la ligne courante, puis la coloration (encres lisibles sur ces trois fonds)
        self.tag_configure("cursor", background=p.cursor_bg)
        self.tag_configure("bp_line", background=p.bp_bg)
        self.tag_configure("current", background=p.current, foreground=p.on(p.current))
        for tag in highlight.TAGS:
            self.tag_configure(tag, foreground=getattr(p, tag))
        self.tag_configure("syn_comment", font=(family, size, "italic"))
        self.tag_configure("syn_keyword", font=bold)
        self.tag_configure("bp", foreground=p.danger)
        self.tag_configure("gutter", foreground=p.gutter)
        self.tag_configure("func", foreground=p.func, font=bold)
        self.tag_configure("src", foreground=p.src, background=p.src_bg)      # List.Mix : ligne C
        self.tag_configure("srcno", foreground=p.srcno, background=p.src_bg)
        # couverture (après les autres : prioritaires) : ok, partiel, jamais ; note d'instruction
        self.tag_configure("cov_ok", background=p.cov_ok_bg)
        self.tag_configure("cov_partial", background=p.cov_partial_bg)
        self.tag_configure("cov_never", background=p.cov_never_bg)
        self.tag_configure("covnote", foreground=p.note)
        self.tag_configure("covmark_ok", foreground=p.cov_ok_ink, font=bold)
        self.tag_configure("covmark_partiel", foreground=p.cov_partial_ink, font=bold)
        self.tag_configure("covmark_jamais", foreground=p.cov_never_ink, font=bold)
        # marge « Exécutions » / « Profil » : trois niveaux de chaleur, note de fin de ligne
        for k, bg in enumerate(p.heat, 1):
            self.tag_configure(f"heat{k}", background=bg, foreground=p.on(bg))
        self.tag_configure("note", foreground=p.note)
        # recherche (Ctrl+F) : toutes les occurrences, et l'occurrence choisie encadrée
        self.tag_configure("hit", background=p.hit, foreground=p.on(p.hit))
        self.tag_configure("hit_current", background=p.hit, foreground=p.on(p.hit),
                           relief="solid", borderwidth=1, underline=True)


HEAT_TAGS = ("heat1", "heat2", "heat3")


def heat_level(value: float, top: float) -> int:
    """Niveau de chaleur (1 à 3) d'un compte rapporté au plus grand, en échelle logarithmique
    (une boucle de 10 000 tours ne doit pas écraser les lignes passées 10 fois)."""
    if value <= 0 or top <= 0:
        return 0
    k = math.log1p(value) / math.log1p(top)
    return 1 if k < 0.5 else 2 if k < 0.85 else 3


def count_note(n: int) -> str:
    """`◂ 1 234×` (espace fine insécable entre les milliers)."""
    return f"   ◂ {n:,}×".replace(",", "\u202f")


def share_note(pct: float) -> str:
    """`◂ 12,5 %`."""
    return f"   ◂ {pct:.1f} %".replace(".", ",")


def _put_notes(text: tk.Text, notes: list[tuple[int, str]]) -> None:
    """Notes de fin de ligne (tag `note`) : un seul appel Tcl pour toutes (chaque appel Tk
    attend le GIL des fils de trace)."""
    if notes:
        w = str(text)
        text.tk.eval("\n".join(f"{w} insert {ln}.end {{{note}}} note" for ln, note in notes))


def _drop_notes(text: tk.Text) -> None:
    """Retire les notes de fin de ligne (du bas vers le haut : les index restent justes)."""
    r = text.tag_ranges("note")
    if r:
        w = str(text)
        text.tk.eval("\n".join(f"{w} delete {r[i]} {r[i + 1]}" for i in range(len(r) - 2, -1, -2)))


def _menu_state(ok: bool) -> str:
    return "normal" if ok else "disabled"


def _short(expr: str, n: int = 28) -> str:
    return expr if len(expr) <= n else expr[:n - 1] + "…"


class _CodeMenu:
    """Menu contextuel commun à la Source et au Désassemblage (clic droit, Maj+F10), sur la
    ligne du curseur : breakpoint, Go jusqu'ici, Placer le PC ici, Watch, Mémoire, définition,
    Désassemblage / Source, Chercher dans la trace, Copier. Les entrées qui demandent une cible
    arrêtée sont grisées sinon."""

    menu = None

    def _right_click(self, event) -> str:
        self.hover.cancel()
        self._clicked(event)
        self.context_menu(event.x_root, event.y_root)
        return "break"

    def context_menu(self, x: int | None = None, y: int | None = None) -> None:
        m = self.build_menu()
        if m is None:
            return
        if x is None or y is None:               # clavier : sous la ligne du curseur
            box = self.text.bbox(f"{self._cursor_row()}.0") or (0, 0, 0, 0)
            x = self.text.winfo_rootx() + box[0] + 40
            y = self.text.winfo_rooty() + box[1] + box[3]
        try:
            m.tk_popup(x, y)
        finally:
            m.grab_release()

    def build_menu(self):
        """Menu de la ligne du curseur (None sans ligne), entrées selon l'état de la cible."""
        loc = self.cursor_location()
        if loc is None:
            return None
        app, cmds = self.app, self.app.commands
        stopped = self.stopped
        if self.menu is not None:
            try:
                self.menu.destroy()
            except tk.TclError:
                pass
        m = self.menu = theme.Menu(self, tearoff=False)
        has_bp = app._breakpoint_at(**loc) is not None
        m.add_command(label="Retirer le breakpoint" if has_bp else "Breakpoint ici",
                      accelerator=cmds.key("source.toggle_bp"), state=_menu_state(stopped),
                      command=lambda: app.toggle_bp_at_cursor(self))
        m.add_command(label="Breakpoint avec options…", state=_menu_state(stopped),
                      command=lambda: app.breakpoint_with_options(self))
        m.add_separator()
        m.add_command(label="Go jusqu'ici", accelerator=cmds.key("run.to_cursor"),
                      state=_menu_state(stopped), command=lambda: app.run_to_cursor(self))
        m.add_command(label="Placer le PC ici", state=_menu_state(stopped),
                      command=lambda: app.set_pc_at_cursor(self))
        m.add_separator()
        expr, word = self.expression_at_cursor(), self.word_at_cursor()
        if expr:
            m.add_command(label=f"Ajouter « {_short(expr)} » au Watch", state=_menu_state(self.connected),
                          command=lambda: app.add_watch(expr))
            m.add_command(label=f"Afficher « {_short(expr)} » en mémoire", state=_menu_state(stopped),
                          command=lambda: app.memory_of(expr))
        if word:
            m.add_command(label=f"Aller à la définition de « {_short(word)} »",
                          accelerator=cmds.key("source.definition"),
                          command=lambda: app.goto_definition(word))
        self._other_view_entry(m, loc, stopped)
        if "addr" in loc:
            query = f"{loc['addr']:#x}"
            label = "Chercher l'instruction dans la trace"
        else:
            query = f"ligne {os.path.basename(loc['file'])}:{loc['line']}"
            label = "Chercher la ligne dans la trace"
        m.add_command(label=label, state=_menu_state(app.has_instruction_trace()),
                      command=lambda: app.find_in_trace(query))
        m.add_separator()
        m.add_command(label="Copier", command=self.copy_selection_or_line)
        return m

    def copy_selection_or_line(self) -> str:
        t = self.text
        try:
            text = t.get("sel.first", "sel.last")
        except tk.TclError:
            text = self._line_text(self._cursor_row())
        t.clipboard_clear()
        t.clipboard_append(text)
        return text

    def _cursor_row(self) -> int:
        return getattr(self, "cursor_line", None) or getattr(self, "cursor_row", None) or 1

    def _line_text(self, row: int) -> str:
        """Texte de la ligne `row`, sans la marge ni la note de fin de ligne."""
        line = self.text.get(f"{row}.0", f"{row}.end")[self._text_col(row):]
        r = self.text.tag_nextrange("note", f"{row}.0", f"{row}.end")
        if r:
            line = line[:len(line) - len(self.text.get(*r))]
        return line


class SourceView(_CodeMenu, View):
    title = "Source"
    kind = "source"

    def __init__(self, master, app, **kw):
        super().__init__(master, app, **kw)
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.bar = bar
        theme.button(bar, "", app.nav_back, glyph="◀", icon="arrow-left", icon_only=True,
                     kind="secondary-link", tip="Position précédente (Alt+Gauche)").pack(side="left")
        theme.button(bar, "", app.nav_forward, glyph="▶", icon="arrow-right", icon_only=True,
                     kind="secondary-link", tip="Position suivante (Alt+Droite)").pack(side="left")
        self.file_var = tk.StringVar()
        self.files = ttk.Combobox(bar, textvariable=self.file_var, state="readonly", width=60)
        self.files.pack(side="left", padx=2, pady=1)
        self.files.bind("<<ComboboxSelected>>", lambda _e: self._file_chosen())
        self.follow = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Suivre PC", variable=self.follow).pack(side="left", padx=6)
        ttk.Label(bar, text="Marge :").pack(side="left", padx=(8, 2))
        self.margin_var = tk.StringVar(value=app.source_margin)
        self.margin = ttk.Combobox(bar, textvariable=self.margin_var, state="readonly", width=11,
                                   values=app.MARGINS)
        self.margin.pack(side="left", pady=1)
        self.margin.bind("<<ComboboxSelected>>",
                         lambda _e: self.app.set_source_margin(self.margin_var.get()))
        self._build_findbar()
        self.text = _CodeText(self, self.mono)
        sb = ttk.Scrollbar(self, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.text.bind("<Double-1>", self._toggle_bp)
        self.text.bind("<ButtonRelease-1>", self._clicked, add="+")
        self.text.bind("<Button-3>", self._right_click)
        self.current_file: str | None = None
        self.lines: list[str] = []
        self.cursor_line: int | None = None
        #: dernier point cliqué (ligne, colonne dans le texte du fichier) : mot de F12, du menu
        self.click: tuple[int, int] | None = None
        self.pc_line: tuple[str, int] | None = None
        self.hover = hover.HoverController(self, self.text, self._hover_expr)
        self._populate_files()

    #: pas de valeur au survol d'un commentaire, d'une chaîne, d'un mot-clé, d'un type, d'un nombre
    NO_HOVER = ("syn_comment", "syn_string", "syn_keyword", "syn_type", "syn_number", "syn_preproc")

    def _hover_expr(self, index: str) -> str:
        """Expression survolée : la sélection sous le pointeur (si elle ne change rien), sinon
        le nom et sa chaîne de membres (`hover.expression_at`)."""
        ln, col = (int(x) for x in index.split("."))
        if col < GUTTER or not 0 < ln <= len(self.lines):
            return ""
        t = self.text
        if any(tag in self.NO_HOVER for tag in t.tag_names(index)):
            return ""
        try:
            if t.compare("sel.first", "<=", index) and t.compare(index, "<", "sel.last"):
                sel = t.get("sel.first", "sel.last").strip()
                return sel if hover.safe_expression(sel) else ""
        except tk.TclError:
            pass
        return hover.expression_at(self.lines[ln - 1], col - GUTTER)

    def _file_chosen(self) -> None:
        path = self.file_var.get()
        if path != self.current_file:
            self.app.nav.jump(self.position())
        self.show_file(path)

    def position(self) -> tuple[str, int] | None:
        """(fichier, ligne) affichés : la ligne du curseur, sinon la première ligne visible."""
        if not self.current_file:
            return None
        if self.cursor_line:
            return self.current_file, self.cursor_line
        return self.current_file, int(self.text.index("@0,0").split(".")[0])

    def cursor_location(self) -> dict | None:
        if not self.current_file or not self.cursor_line or not self.lines:
            return None
        return {"file": self.current_file, "line": self.cursor_line}

    def expression_at_cursor(self) -> str:
        """Sélection (si elle ne change rien), sinon l'expression au dernier point cliqué."""
        try:
            sel = self.text.get("sel.first", "sel.last").strip()
        except tk.TclError:
            sel = ""
        if sel:
            return sel if hover.safe_expression(sel) else ""
        if self.click and self.click[0] == self.cursor_line and 0 < self.click[0] <= len(self.lines):
            return hover.expression_at(self.lines[self.click[0] - 1], self.click[1])
        return ""

    def _text_col(self, row: int) -> int:
        return GUTTER

    def _line_text(self, row: int) -> str:
        return self.lines[row - 1] if 0 < row <= len(self.lines) else ""

    def _other_view_entry(self, m, loc: dict, stopped: bool) -> None:
        m.add_command(label="Désassemblage de la ligne", state=_menu_state(stopped),
                      command=self._disassemble_line)

    def _disassemble_line(self) -> None:
        loc = self.cursor_location()
        if loc is None:
            return
        addrs = self.app._line_addresses(loc["file"], loc["line"])
        if not addrs:
            self.app.status.set(f"{os.path.basename(loc['file'])}:{loc['line']} : pas de code à cette ligne")
            return
        self.app.show_disassembly(addrs[0])

    def word_at_cursor(self) -> str:
        """Sélection (une ligne), sinon l'identifiant au dernier point cliqué."""
        try:
            sel = self.text.get("sel.first", "sel.last").strip()
        except tk.TclError:
            sel = ""
        if sel and "\n" not in sel:
            return sel
        if self.click and 0 < self.click[0] <= len(self.lines):
            return word_at(self.lines[self.click[0] - 1], self.click[1])
        return ""

    # ------------------------------------------------------------------ recherche (Ctrl+F)
    def _build_findbar(self) -> None:
        """Barre de recherche, repliée : `start_find` la montre."""
        fb = ttk.Frame(self)
        self.findbar = fb
        ttk.Label(fb, text="Chercher :").pack(side="left", padx=(2, 2))
        self.find_var = tk.StringVar(value="")
        self.find_entry = ttk.Entry(fb, textvariable=self.find_var, width=28)
        self.find_entry.pack(side="left", pady=1)
        self.find_entry.bind("<Return>", lambda _e: (self.find_next(1), "break")[1])
        self.find_entry.bind("<Shift-Return>", lambda _e: (self.find_next(-1), "break")[1])
        self.find_entry.bind("<KP_Enter>", lambda _e: (self.find_next(1), "break")[1])
        self.find_entry.bind("<Escape>", lambda _e: (self.close_find(), "break")[1])
        theme.button(fb, "", lambda: self.find_next(-1), glyph="◀", icon="chevron-up", icon_only=True,
                     kind="secondary-link", tip="Précédente (Maj+Entrée)").pack(side="left")
        theme.button(fb, "", lambda: self.find_next(1), glyph="▶", icon="chevron-down", icon_only=True,
                     kind="secondary-link", tip="Suivante (Entrée)").pack(side="left")
        self.find_case = tk.BooleanVar(value=False)
        ttk.Checkbutton(fb, text="Casse", variable=self.find_case,
                        command=self._find_changed).pack(side="left", padx=6)
        self.find_info = ttk.Label(fb, text="")
        self.find_info.pack(side="left", padx=6)
        theme.button(fb, "", self.close_find, glyph="✕", icon="x-lg", icon_only=True,
                     kind="secondary-link", tip="Fermer (Échap)").pack(side="right")
        self.find_var.trace_add("write", lambda *_a: self._find_changed())
        self._hits: list[tuple[int, int, int]] = []
        self._hit_pos = -1
        self._hits_key = None

    def start_find(self) -> None:
        """Édition › Chercher (Ctrl+F) : barre de recherche, avec la sélection s'il y en a une."""
        if not self.findbar.winfo_ismapped():
            self.findbar.pack(fill="x", after=self.bar)
        try:
            sel = self.text.get("sel.first", "sel.last")
        except tk.TclError:
            sel = ""
        if sel and "\n" not in sel:
            self.find_var.set(sel)
        self.find_entry.focus_set()
        self.find_entry.select_range(0, "end")

    def close_find(self) -> None:
        self.text.tag_remove("hit", "1.0", "end")
        self.text.tag_remove("hit_current", "1.0", "end")
        self._hits, self._hit_pos, self._hits_key = [], -1, None
        self.find_info.configure(text="")
        if self.findbar.winfo_ismapped():
            self.findbar.pack_forget()
        self.text.focus_set()

    def _find_changed(self) -> None:
        """Requête ou casse changée : toutes les occurrences recalculées et marquées."""
        self._hits_key = None
        self._search()
        self._hit_pos = -1
        self.find_info.configure(text=f"{len(self._hits)} occurrence(s)" if self._hits else
                                 ("aucune occurrence" if self.find_var.get() else ""))

    def _search(self) -> list[tuple[int, int, int]]:
        """Occurrences [(ligne, col0, col1)] de la requête dans le fichier (colonnes du texte du
        fichier, sans la marge) ; marquées par le tag `hit`, en un seul appel Tk."""
        q = self.find_var.get()
        key = (q, self.find_case.get(), self.current_file)
        if key == self._hits_key:
            return self._hits
        self._hits_key = key
        hits: list[tuple[int, int, int]] = []
        if q:
            needle = q if self.find_case.get() else q.lower()
            for ln, line in enumerate(self.lines, 1):
                hay = line if self.find_case.get() else line.lower()
                i = hay.find(needle)
                while i >= 0:
                    hits.append((ln, i, i + len(q)))
                    i = hay.find(needle, i + max(1, len(q)))
        self._hits = hits
        t = self.text
        t.tag_remove("hit", "1.0", "end")
        t.tag_remove("hit_current", "1.0", "end")
        if hits:
            t.tag_add("hit", *self._indices(hits))
        return hits

    def find_next(self, step: int = 1) -> tuple[int, int] | None:
        """Occurrence suivante (`step` = 1) ou précédente (-1), à partir de la ligne du curseur
        la première fois ; rend (ligne, colonne) dans le fichier, ou None."""
        hits = self._search()
        if not hits:
            self.find_info.configure(text="aucune occurrence" if self.find_var.get() else "")
            return None
        if self._hit_pos < 0:
            here = self.cursor_line or 0
            after = [k for k, h in enumerate(hits) if h[0] > here or (h[0] == here and step < 0)]
            if step > 0:
                self._hit_pos = after[0] if after else 0
            else:
                before = [k for k, h in enumerate(hits) if h[0] < (here or 10 ** 9)]
                self._hit_pos = before[-1] if before else len(hits) - 1
        else:
            self._hit_pos = (self._hit_pos + step) % len(hits)
        ln, c0, c1 = hits[self._hit_pos]
        t = self.text
        t.tag_remove("hit_current", "1.0", "end")
        t.tag_add("hit_current", f"{ln}.{c0 + GUTTER}", f"{ln}.{c1 + GUTTER}")
        self.set_cursor(ln)
        t.see(f"{ln}.{c0 + GUTTER}")
        self.find_info.configure(text=f"{self._hit_pos + 1} / {len(hits)}")
        return ln, c0

    @staticmethod
    def _indices(spans) -> list[str]:
        out: list[str] = []
        for ln, c0, c1 in spans:
            out += [f"{ln}.{c0 + GUTTER}", f"{ln}.{c1 + GUTTER}"]
        return out

    # ------------------------------------------------------------------ curseur, lignes
    def _clicked(self, event) -> None:
        ln, col = (int(x) for x in self.text.index(f"@{event.x},{event.y}").split("."))
        self.click = (ln, max(0, col - GUTTER))
        self.set_cursor(ln)

    def set_cursor(self, line: int | None) -> None:
        """Ligne du curseur (clic, Ctrl+G, recherche, navigation) : fond léger."""
        t = self.text
        t.tag_remove("cursor", "1.0", "end")
        last = len(self.lines)
        if line is None or not last:
            self.cursor_line = None
            return
        line = max(1, min(line, last))
        self.cursor_line = line
        t.tag_add("cursor", f"{line}.0", f"{line + 1}.0")

    def goto_line(self, line: int) -> None:
        """Édition › Aller à la ligne (Ctrl+G)."""
        self.set_cursor(line)
        if self.cursor_line:
            self.text.see(f"{self.cursor_line}.0")

    def _populate_files(self) -> None:
        if self.app.symbols:
            self.files["values"] = self.app.symbols.source_files()

    def show_file(self, path: str, line: int | None = None) -> None:
        if path != self.current_file:
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    lines = fh.read().splitlines()
                found = True
            except OSError:
                lines, found = [f"<{path} introuvable>"], False
            t = self.text
            t.configure(state="normal")
            t.delete("1.0", "end")
            # un seul appel Tk pour tout le fichier : un appel par ligne attend, à chaque fois,
            # le GIL tenu par les fils de trace (des secondes pour tasks.c)
            args: list = []
            for i, src in enumerate(lines, 1):
                args += [f"  {i:5d}  ", "gutter", src + "\n", ()]
            if args:
                t.insert("end", *args)
            # coloration : un seul `tag_add` par tag, toutes les plages à la fois
            if found:
                for tag, spans in highlight.ranges(path, lines).items():
                    t.tag_add(tag, *self._indices(spans))
            t.configure(state="disabled")
            self._bp_marked = []
            self._cov_marked = []
            self.lines = lines if found else []
            self.current_file = path
            self.cursor_line = None
            self.file_var.set(path)
            self.title = f"Source: {os.path.basename(path)}"
            if self.findbar.winfo_ismapped() and self.find_var.get():
                self._find_changed()
        self._decorate()
        if line:
            self.text.see(f"{line}.0")

    def _decorate(self) -> None:
        t = self.text
        t.configure(state="normal")
        t.tag_remove("current", "1.0", "end")
        t.tag_remove("bp", "1.0", "end")
        # retirer les marques précédentes (colonne 0) : seulement les lignes marquées
        t.tag_remove("bp_line", "1.0", "end")
        for i in getattr(self, "_bp_marked", []):
            if t.get(f"{i}.0") == BP_MARK:
                t.delete(f"{i}.0")
                t.insert(f"{i}.0", " ", "gutter")
        self._bp_marked: list[int] = []
        if self.current_file and self.connected:
            for bp in self.app.cached_breakpoints:
                if bp.line and bp.file and self._same(bp.file) and bp.line not in self._bp_marked:
                    t.delete(f"{bp.line}.0")
                    t.insert(f"{bp.line}.0", BP_MARK, "bp")
                    # la ligne garde sa coloration, sur un fond teinté
                    t.tag_add("bp_line", f"{bp.line}.{GUTTER}", f"{bp.line + 1}.0")
                    self._bp_marked.append(bp.line)
        if self.pc_line and self.pc_line[0] == self.current_file:
            n = self.pc_line[1]
            t.tag_add("current", f"{n}.0", f"{n + 1}.0")
        self._decorate_margin()
        t.configure(state="disabled")

    def _decorate_margin(self) -> None:
        """Marge (`app.source_margin`) : couverture, exécutions par ligne (trace
        d'instructions) ou part du profil, en note de fin de ligne et en chaleur de la marge."""
        t = self.text
        _drop_notes(t)
        for tag in HEAT_TAGS:
            t.tag_remove(tag, "1.0", "end")
        self.margin_values: dict[int, float] = {}
        self._decorate_coverage()
        mode = self.app.source_margin
        if mode not in ("Exécutions", "Profil") or not self.current_file or not self.lines:
            return
        if mode == "Exécutions":
            etm = self.app.trace.shown_etm
            if etm is None:
                return
            key = (self.current_file, id(etm.cov), etm.cov.generation)
            if getattr(self, "_hits_key", None) != key:
                self._hits_cache = etm.cov.line_hits(self.current_file)
                self._hits_key = key
            values: dict[int, float] = dict(self._hits_cache)
            note = count_note
        else:
            prof = self.app.profile_data()
            values = prof.line_shares(self.current_file) if prof is not None else {}
            note = share_note
        last = len(self.lines)
        values = {ln: v for ln, v in values.items() if 0 < ln <= last and v > 0}
        self.margin_values = values
        if not values:
            return
        top = max(values.values())
        spans: dict[str, list[str]] = {tag: [] for tag in HEAT_TAGS}
        for ln, v in values.items():
            spans[HEAT_TAGS[heat_level(v, top) - 1]] += [f"{ln}.1", f"{ln}.{GUTTER - 1}"]
        for tag, idx in spans.items():
            if idx:
                t.tag_add(tag, *idx)
        _put_notes(t, sorted((ln, note(v)) for ln, v in values.items()))

    def _decorate_coverage(self) -> None:
        """Marge : couverture de chaque ligne (✔ ok, ½ partiel, ✘ jamais), d'après la trace ETM
        (vue Couverture, « Annoter Source et Désassemblage »)."""
        t = self.text
        for tag in COV_TAG.values():
            t.tag_remove(tag, "1.0", "end")
        for line in getattr(self, "_cov_marked", []):
            if t.get(f"{line}.1") in COV_MARK.values():
                t.delete(f"{line}.1")
                t.insert(f"{line}.1", " ", "gutter")
        self._cov_marked: list[int] = []
        etm = self.app.trace.shown_etm
        if not getattr(self.app, "coverage_in_source", False) or etm is None or not self.current_file:
            return
        key = (self.current_file, id(etm.cov), etm.cov.generation)
        if getattr(self, "_cov_key", None) != key:
            self._cov_cache = {ln: c.status for ln, c in etm.cov.lines(self.current_file).items()}
            self._cov_key = key
        last = int(t.index("end").split(".")[0]) - 1
        for line, st in self._cov_cache.items():
            if line > last:
                continue
            t.delete(f"{line}.1")
            t.insert(f"{line}.1", COV_MARK[st], ("gutter", COV_TAG[st], f"covmark_{st}"))
            t.tag_add(COV_TAG[st], f"{line}.0", f"{line}.8")
            self._cov_marked.append(line)

    def _same(self, name: str) -> bool:
        return bool(self.current_file) and (name == self.current_file
                                            or os.path.basename(name) == os.path.basename(self.current_file))

    def refresh(self) -> None:
        self._populate_files()
        if not self.stopped:
            return
        fr = self.app.current_frame
        if fr and fr.fullname and fr.line:
            self.pc_line = (fr.fullname, fr.line)
            if self.follow.get() or self.current_file is None:
                self.show_file(fr.fullname, fr.line)
                return
        else:
            self.pc_line = None
        self._decorate()

    def on_running(self) -> None:
        self.hover.cancel()
        self.pc_line = None
        self._decorate()

    def _toggle_bp(self, event) -> str:
        if not self.current_file or not self.connected:
            return "break"
        line = int(self.text.index(f"@{event.x},{event.y}").split(".")[0])
        self.app.toggle_breakpoint_at(file=self.current_file, line=line)
        return "break"

    def on_program_changed(self) -> None:
        self._populate_files()
        path, self.current_file = self.current_file, None       # relu : il a pu changer
        if path:
            self.show_file(path)

    def apply_theme(self, p) -> None:
        self.text.apply_palette(p)

    def get_state(self) -> dict:
        return {"file": self.current_file, "follow": self.follow.get(), "margin": self.app.source_margin}

    def set_state(self, state: dict) -> None:
        self.follow.set(state.get("follow", True))
        if state.get("margin") in self.app.MARGINS:
            self.app.source_margin = state["margin"]
            self.margin_var.set(state["margin"])
        if state.get("file"):
            self.show_file(state["file"])


_SOURCE_CACHE: dict[str, list[str]] = {}


def clear_source_cache() -> None:
    """Après une recompilation, les sources ont pu changer."""
    _SOURCE_CACHE.clear()


def source_lines(path: str) -> list[str]:
    """Lignes d'un fichier source (mises en cache) ; liste vide s'il est introuvable."""
    if path not in _SOURCE_CACHE:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                _SOURCE_CACHE[path] = fh.read().splitlines()
        except OSError:
            _SOURCE_CACHE[path] = []
    return _SOURCE_CACHE[path]


class DisasmView(_CodeMenu, View):
    """List.Asm / List.Mix : désassemblage, avec option source C intercalée."""
    title = "Désassemblage"
    kind = "disasm"
    MAX_GAP = 6          # lignes C sans code (déclarations, commentaires) montrées en plus

    def __init__(self, master, app, **kw):
        super().__init__(master, app, **kw)
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Label(bar, text="Adresse :").pack(side="left")
        self.addr_var = tk.StringVar(value="")
        e = ttk.Entry(bar, textvariable=self.addr_var, width=24)
        e.pack(side="left", padx=2, pady=1)
        e.bind("<Return>", lambda _e: self._goto())
        self.follow = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Suivre PC", variable=self.follow).pack(side="left", padx=6)
        self.mixed = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="Source mêlée", variable=self.mixed,
                        command=self._toggle_mixed).pack(side="left", padx=6)
        self.text = _CodeText(self, self.mono)
        sb = ttk.Scrollbar(self, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.text.bind("<Double-1>", self._toggle_bp)
        self.text.bind("<ButtonRelease-1>", self._clicked, add="+")
        self.text.bind("<Button-3>", self._right_click)
        self.cursor_row: int | None = None
        self.click: tuple[int, int] | None = None     # (ligne de texte, colonne)
        self.line_addr: dict[int, int] = {}
        self.line_src: dict[int, tuple[str, int]] = {}     # ligne de texte -> (fichier, ligne C)
        self.line_col: dict[int, int] = {}       # ligne de texte -> colonne de l'instruction / du C
        self.window: tuple[int, int] | None = None
        self._center: int | None = None
        self._pc: int | None = None
        self.hover = hover.HoverController(self, self.text, self._hover_expr)

    # ------------------------------------------------------------------ curseur, menu
    def _clicked(self, event) -> None:
        row, col = (int(x) for x in self.text.index(f"@{event.x},{event.y}").split("."))
        self.click = (row, col)
        self.set_cursor(row)

    def set_cursor(self, row: int | None) -> None:
        """Ligne du curseur : une instruction ou une ligne C intercalée."""
        t = self.text
        t.tag_remove("cursor", "1.0", "end")
        if row not in self.line_addr and row not in self.line_src:
            self.cursor_row = None
            return
        self.cursor_row = row
        t.tag_add("cursor", f"{row}.0", f"{row + 1}.0")

    def set_cursor_addr(self, addr: int) -> None:
        row = next((r for r, a in self.line_addr.items() if a == addr), None)
        self.set_cursor(row)
        if row:
            self.text.see(f"{row}.0")

    def cursor_location(self) -> dict | None:
        row = self.cursor_row
        if row in self.line_addr:
            return {"addr": self.line_addr[row]}
        if row in self.line_src:
            file, line = self.line_src[row]
            return {"file": file, "line": line}
        return None

    def _text_col(self, row: int) -> int:
        return self.line_col.get(row, 0)

    def _click_text(self) -> tuple[str, int] | None:
        """(texte C, colonne) du dernier clic s'il est sur la ligne C du curseur."""
        if not self.click or self.click[0] != self.cursor_row or self.cursor_row not in self.line_src:
            return None
        row, col = self.click
        start = self.line_col.get(row, 0)
        if col < start:
            return None
        return self.text.get(f"{row}.0", f"{row}.end")[start:], col - start

    def expression_at_cursor(self) -> str:
        try:
            sel = self.text.get("sel.first", "sel.last").strip()
        except tk.TclError:
            sel = ""
        if sel:
            return sel if hover.safe_expression(sel) else ""
        at = self._click_text()
        return hover.expression_at(*at) if at else ""

    def word_at_cursor(self) -> str:
        at = self._click_text()
        return word_at(*at) if at else ""

    def _other_view_entry(self, m, loc: dict, stopped: bool) -> None:
        if "addr" in loc:
            syms = self.app.symbols
            le = syms.line_at(loc["addr"]) if syms else None
            m.add_command(label="Source de l'instruction", state=_menu_state(le is not None),
                          command=lambda: le and self.app.show_source(le.file, le.line))
        else:
            m.add_command(label="Ligne dans la Source",
                          command=lambda: self.app.show_source(loc["file"], loc["line"]))

    def _hover_expr(self, index: str) -> str:
        """Registre survolé dans une instruction (cible arrêtée), expression C dans une ligne de
        source intercalée."""
        ln, col = (int(x) for x in index.split("."))
        start = self.line_col.get(ln)
        if start is None or col < start:
            return ""
        text = self.text.get(f"{ln}.0", f"{ln}.end")
        if ln in self.line_addr:
            if not self.stopped:
                return ""
            first = text.find(" ", start)              # après le mnémonique
            if first < 0 or col <= first:
                return ""
            return hover.register_at(text, col, riscv=bool(getattr(self.app, "riscv", False)))
        return hover.expression_at(text[start:], col - start)

    def _toggle_mixed(self) -> None:
        self.window = None
        if self._center is not None and self.stopped:
            self._show(self._center)

    def _goto(self) -> None:
        s = self.addr_var.get().strip()
        if not s or not self.stopped:
            return
        try:
            addr = int(s, 0)
        except ValueError:
            addr = self.session.address_of(s)
        self.follow.set(False)
        self._show(addr)

    def _show(self, center: int) -> None:
        syms = self.app.symbols
        f = syms.function_at(center) if syms else None
        if f and f.size and f.size < 4096:
            start, end = f.start, f.end
        else:
            start, end = max(0, center - 32), center + 64
        self._center = center
        if self.window != (start, end):
            insns = self.session.disassemble(start, end)
            mixed = self.mixed.get() and syms is not None and bool(syms.lines)
            t = self.text
            t.configure(state="normal")
            t.delete("1.0", "end")
            self.line_addr.clear()
            self.line_src.clear()
            self.line_col.clear()
            last_func = None
            last_src: tuple[str, int] | None = None
            n = 1
            for ins in insns:
                fn = ins.get("func-name")
                if fn and fn != last_func:
                    t.insert("end", f"{fn}:\n", "func")
                    n += 1
                    last_func = fn
                if mixed:
                    le = syms.line_at(ins["address"])
                    if le is not None and (le.file, le.line) != last_src:
                        first = le.line
                        if last_src and last_src[0] == le.file and 0 < le.line - last_src[1] <= self.MAX_GAP:
                            first = last_src[1] + 1          # lignes intermédiaires sans code
                        src = source_lines(le.file)
                        for ln in range(first, le.line + 1):
                            text = src[ln - 1].rstrip() if 0 < ln <= len(src) else ""
                            prefix = f"  {os.path.basename(le.file)}:{ln:<5}"
                            t.insert("end", prefix, "srcno")
                            t.insert("end", f" {text}\n", "src")
                            self.line_src[n] = (le.file, ln)
                            self.line_col[n] = len(prefix) + 1
                            n += 1
                        last_src = (le.file, le.line)
                t.insert("end", "  ", "gutter")
                head = f"{ins['address']:08x}  {ins.get('opcodes', ''):<12} "
                t.insert("end", f"{head}{ins['inst'].replace(chr(9), ' ')}\n")
                self.line_addr[n] = ins["address"]
                self.line_col[n] = 2 + len(head)
                n += 1
            t.configure(state="disabled")
            self.window = (start, end)
            self.cursor_row = None
        self._decorate(center)

    def _decorate(self, pc: int | None) -> None:
        self._pc = pc
        t = self.text
        t.configure(state="normal")
        t.tag_remove("current", "1.0", "end")
        bp_addrs = set()
        for bp in self.app.cached_breakpoints:
            if bp.addr and bp.addr.startswith("0x"):
                bp_addrs.add(int(bp.addr, 16))
        for line, addr in self.line_addr.items():
            mark = BP_MARK if addr in bp_addrs else " "
            t.delete(f"{line}.0")
            t.insert(f"{line}.0", mark, "bp" if addr in bp_addrs else "gutter")
            if addr == pc:
                t.tag_add("current", f"{line}.0", f"{line + 1}.0")
                t.see(f"{line}.0")
        self._decorate_coverage()
        t.configure(state="disabled")

    def _decorate_coverage(self) -> None:
        """Couverture : adresse colorée (ok, partiel, jamais) et, pour une instruction partielle,
        l'issue manquante en fin de ligne ; lignes C intercalées colorées comme dans la Source."""
        from ..trace.coverage import I_NEVER, I_OK, NEVER, OK, PARTIAL, TAG_HELP
        t = self.text
        ranges = t.tag_ranges("covnote")
        for i in range(len(ranges) - 2, -1, -2):
            t.delete(ranges[i], ranges[i + 1])
        for tag in COV_TAG.values():
            t.tag_remove(tag, "1.0", "end")
        _drop_notes(t)
        for tag in HEAT_TAGS:
            t.tag_remove(tag, "1.0", "end")
        etm = self.app.trace.shown_etm
        if self.app.source_margin == "Exécutions" and etm is not None:
            self._decorate_hits(etm.cov)
            return
        if not getattr(self.app, "coverage_in_source", False) or etm is None:
            return
        cov = etm.cov
        for line, addr in self.line_addr.items():
            if not cov.measured(addr):
                continue
            tag = cov.tag(addr)
            st = OK if tag == I_OK else NEVER if tag == I_NEVER else PARTIAL
            t.tag_add(COV_TAG[st], f"{line}.2", f"{line}.10")
            if st == PARTIAL:
                t.insert(f"{line}.end", f"   ◂ {TAG_HELP[tag]}", "covnote")
        files: dict[str, dict] = {}
        for row, (file, ln) in self.line_src.items():
            if file not in files:
                files[file] = {k: c.status for k, c in cov.lines(file).items()}
            st = files[file].get(ln)
            if st:
                t.tag_add(COV_TAG[st], f"{row}.0", f"{row}.end")

    def _decorate_hits(self, cov) -> None:
        """Marge « Exécutions » : compte de chaque instruction (E + N) en fin de ligne, chaleur
        sur l'adresse ; lignes C intercalées : le compte de la ligne."""
        counts = {row: cov.instr_hits(addr) for row, addr in self.line_addr.items()}
        counts = {row: n for row, n in counts.items() if n}
        files: dict[str, dict[int, int]] = {}
        src: dict[int, int] = {}
        for row, (file, ln) in self.line_src.items():
            if file not in files:
                files[file] = cov.line_hits(file)
            n = files[file].get(ln)
            if n:
                src[row] = n
        if not counts and not src:
            return
        top = max(list(counts.values()) + list(src.values()))
        spans: dict[str, list[str]] = {tag: [] for tag in HEAT_TAGS}
        for row, n in counts.items():
            spans[HEAT_TAGS[heat_level(n, top) - 1]] += [f"{row}.2", f"{row}.10"]
        for tag, idx in spans.items():
            if idx:
                self.text.tag_add(tag, *idx)
        notes = sorted([(row, count_note(n)) for row, n in counts.items()]
                       + [(row, count_note(n)) for row, n in src.items()])
        _put_notes(self.text, notes)

    def refresh(self) -> None:
        if not self.stopped:
            return
        fr = self.app.current_frame
        if fr is None:
            return
        if self.follow.get() or self.window is None:
            self._show(fr.pc)
        else:
            self._decorate(fr.pc)

    def on_running(self) -> None:
        self.hover.cancel()
        self._decorate(None)

    def _toggle_bp(self, event) -> str:
        line = int(self.text.index(f"@{event.x},{event.y}").split(".")[0])
        if line in self.line_addr and self.connected:
            self.app.toggle_breakpoint_at(addr=self.line_addr[line])
        elif line in self.line_src and self.connected:          # ligne C : breakpoint source
            file, ln = self.line_src[line]
            self.app.toggle_breakpoint_at(file=file, line=ln)
        return "break"

    def on_program_changed(self) -> None:
        self.window = None
        self._center = None

    def apply_theme(self, p) -> None:
        self.text.apply_palette(p)

    def get_state(self) -> dict:
        return {"mixed": self.mixed.get()}

    def set_state(self, state: dict) -> None:
        self.mixed.set(state.get("mixed", True))
