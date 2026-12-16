"""Registre des commandes de l'IHM (jalon 33) : chaque entrée de menu, bouton de la barre
d'outils et raccourci clavier y passe. Une commande a un identifiant stable (`run.go`,
`file.program`, `view.registers`…) : il est enregistré dans le layout (raccourcis modifiés,
commandes récentes de la palette).

Raccourcis : notation affichée et enregistrée `Ctrl+Maj+P`, `F5`, `Maj+F11`, `Alt+G`
(`normalize`, `to_tk`, `from_event`). Sans Ctrl ni Alt, seules les touches de fonction sont acceptées : une
autre touche (lettre, Suppr, Début…) agirait aussi dans les champs de saisie (`bind_all` passe
après les liaisons de classe des widgets). `Commands.bind` lie chaque raccourci par `bind_all` (rend
"break", comme avant le registre) ; une lettre est liée en minuscule et en majuscule (Verr.
Maj) ; Tk choisit la liaison la plus précise (Ctrl+Maj+P l'emporte sur Ctrl+P).

`fuzzy(requête, texte)` : correspondance floue de la palette (sous-suite, sans casse ni accents).
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any, Callable

#: (nom affiché, modificateur Tk, bit de `event.state` sous X11), dans l'ordre d'affichage
MODIFIERS = (("Ctrl", "Control", 0x4), ("Alt", "Alt", 0x8), ("Maj", "Shift", 0x1))
#: touches nommées : nom affiché ↔ keysym de Tk
NAMED = {"Suppr": "Delete", "Inser": "Insert", "Début": "Home", "Fin": "End",
         "PgPréc": "Prior", "PgSuiv": "Next", "Espace": "space", "Retour": "BackSpace",
         "Haut": "Up", "Bas": "Down", "Gauche": "Left", "Droite": "Right",
         ",": "comma", ".": "period", ";": "semicolon", "/": "slash", "-": "minus",
         "+": "plus", "=": "equal"}
KEYSYMS = {v: k for k, v in NAMED.items()}
#: touches qui ne font pas un raccourci à elles seules (modificateurs)
MODIFIER_KEYSYMS = {"Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
                    "Meta_L", "Meta_R", "Super_L", "Super_R", "Caps_Lock", "Num_Lock",
                    "ISO_Level3_Shift", "Mode_switch", "Hyper_L", "Hyper_R"}


class ShortcutError(ValueError):
    """Raccourci illisible ou refusé (message pour l'utilisateur)."""


def _is_fkey(key: str) -> bool:
    return len(key) >= 2 and key[0] == "F" and key[1:].isdigit() and 1 <= int(key[1:]) <= 35


def parse(text: str) -> tuple[frozenset[str], str]:
    """(modificateurs, touche) de « Ctrl+Maj+P » ; ShortcutError si illisible."""
    text = text.strip()
    if not text:
        raise ShortcutError("raccourci vide")
    if text.endswith("++"):                       # Ctrl++
        head, key = text[:-2], "+"
    elif text == "+":
        head, key = "", "+"
    else:
        head, _, key = text.rpartition("+")
    mods = set()
    aliases = {"ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "maj": "Maj", "shift": "Maj"}
    for m in filter(None, head.split("+")):
        name = aliases.get(m.strip().lower())
        if name is None:
            raise ShortcutError(f"modificateur inconnu : {m}")
        mods.add(name)
    key = key.strip()
    if len(key) == 1 and key.isascii() and key.isalnum():
        key = key.upper()
    elif _is_fkey(key.upper()):
        key = key.upper()
    else:
        low = {k.lower(): k for k in NAMED}
        if key.lower() not in low:
            raise ShortcutError(f"touche inconnue : {key}")
        key = low[key.lower()]
    return frozenset(mods), key


def normalize(text: str) -> str:
    """Notation canonique (« ctrl+shift+p » → « Ctrl+Maj+P ») ; "" reste "" (aucun)."""
    if not text or not text.strip():
        return ""
    mods, key = parse(text)
    return "+".join([m for m, _t, _b in MODIFIERS if m in mods] + [key])


def check(text: str) -> str:
    """`normalize`, et refus d'un raccourci qui casserait la saisie (caractère seul)."""
    norm = normalize(text)
    if not norm:
        return norm
    mods, key = parse(norm)
    if not mods & {"Ctrl", "Alt"} and not _is_fkey(key):
        raise ShortcutError(f"« {norm} » : sans Ctrl ni Alt, seules les touches F1 à F35 font "
                            "un raccourci (une autre touche agirait aussi dans les champs de "
                            "saisie)")
    return norm


def to_tk(text: str) -> list[str]:
    """Séquences Tk du raccourci (« Ctrl+O » → <Control-o> et <Control-O>)."""
    mods, key = parse(text)
    prefix = "".join(f"{tk}-" for m, tk, _b in MODIFIERS if m in mods)
    if len(key) == 1 and key.isalpha():
        if "Maj" in mods:
            return [f"<{prefix}{key.upper()}>"]
        return [f"<{prefix}{key.lower()}>", f"<{prefix}{key.upper()}>"]
    sym = NAMED.get(key, key)
    if len(key) == 1 and key.isdigit():
        sym = key
    return [f"<{prefix}KeyPress-{sym}>"]


def from_event(event) -> str | None:
    """Raccourci d'un événement clavier, ou None (touche de modification seule)."""
    sym = event.keysym
    if sym in MODIFIER_KEYSYMS:
        return None
    state = int(event.state) if isinstance(event.state, int) else 0
    mods = [m for m, _t, bit in MODIFIERS if state & bit]
    if len(sym) == 1:
        key = sym.upper()
    elif sym in KEYSYMS:
        key = KEYSYMS[sym]
    else:
        key = sym
    try:
        return normalize("+".join(mods + [key]))
    except ShortcutError:
        return None


# ====================================================================== correspondance floue
def fold(text: str) -> str:
    """Minuscules sans accents (« Évaluer » → « evaluer »)."""
    nfkd = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def fuzzy(query: str, text: str) -> float | None:
    """Score de `query` dans `text` (sous-suite, sans casse ni accents), None si absente.
    Plus grand = meilleur : une sous-chaîne en début de mot d'abord (le texte le plus court
    en tête : « Vue : Registres » avant « Registres (nouvelle fenêtre) »), puis une
    sous-suite, où débuts de mot et lettres consécutives comptent."""
    q, t = fold(query).strip(), fold(text)
    if not q:
        return 0.0
    if q in t:                                    # sous-chaîne : en tête des résultats
        i = t.index(q)
        word = i == 0 or not t[i - 1].isalnum()
        return 1000.0 + (200 if word else 0) - 0.1 * i - 0.5 * len(t)
    score, pos, run = 0.0, 0, 0
    for c in q:
        if c == " ":
            continue
        j = t.find(c, pos)
        if j < 0:
            return None
        start = j == 0 or not t[j - 1].isalnum()
        run = run + 1 if j == pos and pos else 0
        score += 1 + (8 if start else 0) + 4 * run - 0.05 * (j - pos)
        pos = j + 1
    return score - len(t) * 0.01


# ====================================================================== registre
@dataclass
class Command:
    id: str
    label: str
    fn: Callable[[], Any]
    category: str
    key: str = ""                       # raccourci par défaut
    variable: Any = None                # case à cocher : la variable Tk du menu
    remember: bool = True               # comptée parmi les commandes récentes (palette)


class Commands:
    """Commandes de l'App, leurs raccourcis (défaut, modifiés) et les entrées de menu qui les
    affichent."""

    MAX_RECENT = 10

    def __init__(self, safe: Callable[..., Any] | None = None):
        self._cmds: dict[str, Command] = {}
        self._keys: dict[str, str] = {}
        self._items: list[tuple[Any, int, str]] = []     # (menu, index, id)
        self._bound: list[str] = []
        self.root = None
        self.safe = safe or (lambda fn, *a: fn(*a))
        #: commandes lancées dernièrement (palette), la plus récente d'abord
        self.recent: list[str] = []
        #: rappelée après un changement de raccourci (infobulles de la barre d'outils)
        self.on_keys_changed: Callable[[], None] | None = None

    # ------------------------------------------------------------------ commandes
    def add(self, id: str, label: str, fn: Callable[[], Any], category: str, key: str = "",
            variable: Any = None, remember: bool = True) -> Command:
        if id in self._cmds:
            raise ValueError(f"commande en double : {id}")
        key = normalize(key)
        cmd = Command(id, label, fn, category, key, variable, remember)
        self._cmds[id] = cmd
        self._keys[id] = key
        return cmd

    def get(self, id: str) -> Command:
        return self._cmds[id]

    def __contains__(self, id: str) -> bool:
        return id in self._cmds

    def __iter__(self):
        return iter(list(self._cmds.values()))

    def run(self, id: str, from_menu: bool = False) -> Any:
        """Lance la commande (par `safe`) ; une case à cocher change d'abord d'état (le menu
        le fait lui-même)."""
        cmd = self._cmds[id]
        if cmd.variable is not None and not from_menu:
            cmd.variable.set(not cmd.variable.get())
        if cmd.remember:
            self.recent = [id] + [i for i in self.recent if i != id][:self.MAX_RECENT - 1]
        return self.safe(cmd.fn)

    # ------------------------------------------------------------------ raccourcis
    def key(self, id: str) -> str:
        return self._keys.get(id, "")

    def default(self, id: str) -> str:
        return self._cmds[id].key

    def owner(self, key: str, besides: str | None = None) -> str | None:
        """La commande qui porte `key` (autre que `besides`), ou None."""
        key = normalize(key)
        if not key:
            return None
        return next((i for i, k in self._keys.items() if k == key and i != besides), None)

    def set_key(self, id: str, key: str, steal: bool = False) -> None:
        """Change le raccourci de `id` ("" : aucun). Pris par une autre commande : refusé,
        sauf `steal` (l'autre le perd). Menus, liaisons et infobulles suivent."""
        if id not in self._cmds:
            raise KeyError(id)
        key = check(key)
        other = self.owner(key, besides=id)
        if other is not None:
            if not steal:
                raise ShortcutError(f"« {key} » est déjà pris par « {self._cmds[other].label} »")
            self._keys[other] = ""
        self._keys[id] = key
        self._refresh()

    def set_keys(self, keys: dict[str, str]) -> None:
        """Remplace tous les raccourcis (boîte Raccourcis clavier : appliqués d'un coup)."""
        for id, key in keys.items():
            if id in self._cmds:
                self._keys[id] = check(key)
        self._refresh()

    def reset(self) -> None:
        self._keys = {i: c.key for i, c in self._cmds.items()}
        self._refresh()

    def overrides(self) -> dict[str, str]:
        """Raccourcis qui diffèrent des défauts (enregistrés dans le layout)."""
        return {i: k for i, k in self._keys.items() if k != self._cmds[i].key}

    def load(self, overrides: dict | None) -> list[str]:
        """Applique des raccourcis enregistrés ; rend les refus (identifiant inconnu ignoré
        sans bruit : une commande retirée depuis)."""
        problems = []
        for id, key in (overrides or {}).items():
            if id not in self._cmds or not isinstance(key, str):
                continue
            try:
                key = check(key)
            except ShortcutError as exc:
                problems.append(f"raccourci de {id} ignoré : {exc}")
                continue
            other = self.owner(key, besides=id)
            if other is not None:
                self._keys[other] = ""
            self._keys[id] = key
        self._refresh()
        return problems

    # ------------------------------------------------------------------ Tk
    def bind(self, root) -> None:
        """(Re)lie tous les raccourcis sur `root` (`bind_all`)."""
        self.root = root
        for seq in self._bound:
            try:
                root.unbind_all(seq)
            except Exception:  # noqa: BLE001
                pass
        self._bound = []
        for id, key in self._keys.items():
            if not key:
                continue
            for seq in to_tk(key):
                root.bind_all(seq, lambda _e, i=id: (self.run(i), "break")[1])
                self._bound.append(seq)

    def menu_item(self, menu, id: str, label: str | None = None) -> None:
        """Entrée de menu de la commande (case à cocher si elle a une variable)."""
        cmd = self._cmds[id]
        opts = {"label": label or cmd.label, "accelerator": self.key(id),
                "command": lambda: self.run(id, from_menu=True)}
        if cmd.variable is not None:
            menu.add_checkbutton(variable=cmd.variable, **opts)
        else:
            menu.add_command(**opts)
        self._items.append((menu, menu.index("end"), id))

    def accelerators(self) -> list[tuple[str, str, str]]:
        """(identifiant, libellé, accélérateur) de chaque entrée de menu (tests)."""
        return [(id, menu.entrycget(i, "label"), menu.entrycget(i, "accelerator"))
                for menu, i, id in self._items]

    def _refresh(self) -> None:
        for menu, i, id in self._items:
            try:
                menu.entryconfigure(i, accelerator=self.key(id))
            except Exception:  # noqa: BLE001
                pass
        if self.root is not None:
            self.bind(self.root)
        if self.on_keys_changed:
            self.safe(self.on_keys_changed)
