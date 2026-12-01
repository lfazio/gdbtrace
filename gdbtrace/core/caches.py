"""CACHE.view : caches L1 des Cortex-M7, M55 et M85.

- **Géométrie** : CLIDR (caches présents), CTR, et CCSIDR de chaque cache, choisi par CSSELR
  (D puis I ; CSSELR rendu ensuite, et son écriture sondée comme MPU_RNR : un serveur qui
  l'ignore est dit). CCR dit si les caches sont actifs (IC, DC).
- **Maintenance** par le débogueur, cible arrêtée (registres de l'espace système, en écriture
  seule) : ICIALLU ; D-cache nettoyé (DCCSW), nettoyé et invalidé (DCCISW) ou invalidé (DCISW)
  par set/voie, ou par adresse de ligne (DCCMVAC, DCCIMVAC, DCIMVAC). Invalider sans nettoyer
  perd les lignes sales : c'est destructif.
- **Cohérence de la sonde** (`CacheController`) : un accès du débogueur passe par le bus, pas
  par le cache du cœur (M7 : port AXI de la matrice). Avec un D-cache actif en écriture
  différée, une ligne sale n'est pas en mémoire : à chaque arrêt visible, le D-cache est nettoyé
  avant que les vues ne lisent (option `--no-dcache-clean` pour s'en passer) ; avant une
  écriture du débogueur, les lignes visées sont nettoyées et invalidées ; à la reprise, les
  lignes écrites par gdb lui-même (`=memory-changed`) sont invalidées et l'I-cache aussi (code
  modifié). En marche, les lectures en direct d'une zone en écriture différée peuvent être
  périmées : dit.
- **Lignes** (M55, registres d'accès direct DCADCLR/DCADCRR, DCAICLR/DCAICRR, TRM r0p2 §4.11) :
  étiquette, valide, sale, données ; le M7 n'a pas d'accès du débogueur aux RAM de ses caches.

QEMU n'émule pas les caches (CLIDR lu à 0 sur mps2-an500 et mps3-an547) : dit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

SCB_CPUID = 0xE000ED00
SCB_CCR = 0xE000ED14
CCR_DC, CCR_IC, CCR_BP = 1 << 16, 1 << 17, 1 << 18
CLIDR, CTR, CCSIDR, CSSELR = 0xE000ED78, 0xE000ED7C, 0xE000ED80, 0xE000ED84
ICIALLU = 0xE000EF50
DCIMVAC, DCISW = 0xE000EF5C, 0xE000EF60
DCCMVAC, DCCSW = 0xE000EF68, 0xE000EF6C
DCCIMVAC, DCCISW = 0xE000EF70, 0xE000EF74
#: accès direct aux RAM de cache (Cortex-M55)
DCADCRR, DCAICRR, DCADCLR, DCAICLR = 0xE001E200, 0xE001E204, 0xE001E210, 0xE001E214
#: cœurs à caches L1 (CPUID.PARTNO) : M7, M55, M85
CACHED_PARTS = {0xC27: "Cortex-M7", 0xD22: "Cortex-M55", 0xD23: "Cortex-M85"}
DIRECT_ACCESS_PARTS = {0xD22}
#: au-delà, sans écriture groupée (OpenOCD), le nettoyage à chaque arrêt est sauté (trop long)
SLOW_OPS_LIMIT = 512
QEMU_NOTE = "CLIDR lu à 0 : pas de cache décrit (QEMU n'émule pas les caches)"

Read = Callable[[int], int]
Write = Callable[[int, int], None]


@dataclass
class CacheGeometry:
    kind: str                         # « I » ou « D »
    sets: int
    ways: int
    line: int                         # octets
    wt: bool = False
    wb: bool = False
    ra: bool = False
    wa: bool = False
    ccsidr: int = 0

    @property
    def size(self) -> int:
        return self.sets * self.ways * self.line

    @classmethod
    def from_ccsidr(cls, kind: str, v: int) -> "CacheGeometry":
        return cls(kind, ((v >> 13) & 0x7FFF) + 1, ((v >> 3) & 0x3FF) + 1, 1 << ((v & 7) + 4),
                   bool(v >> 31 & 1), bool(v >> 30 & 1), bool(v >> 29 & 1), bool(v >> 28 & 1), v)

    def policies(self) -> str:
        names = [n for n, on in (("WT", self.wt), ("WB", self.wb), ("RA", self.ra), ("WA", self.wa)) if on]
        return ", ".join(names) or "—"

    def set_way_words(self) -> list[int]:
        """Mots des opérations par set/voie (DC*SW) : voie dans les bits de poids fort, set à
        partir de log2(ligne)."""
        set_shift = self.line.bit_length() - 1
        way_bits = (self.ways - 1).bit_length()
        way_shift = 32 - way_bits
        return [((w << way_shift) if way_bits else 0) | (s << set_shift)
                for w in range(self.ways) for s in range(self.sets)]

    def describe(self) -> str:
        return f"{self.size // 1024} Ko, {self.ways} voie(s), {self.sets} sets, lignes de {self.line} octets"


@dataclass
class CacheLine:
    kind: str
    set: int
    way: int
    valid: bool
    dirty: bool = False
    address: int | None = None
    status: int = 0
    data: list[int] = field(default_factory=list)

    def row(self) -> tuple:
        state = ("sale" if self.dirty else "propre") if self.valid else "invalide"
        addr = f"{self.address:#010x}" if self.address is not None and self.valid else ""
        words = " ".join(f"{w:08x}" for w in self.data)
        return (str(self.set), str(self.way), state, addr, words)


@dataclass
class CacheState:
    core: str | None = None           # « Cortex-M7 »…, None : cœur sans cache
    clidr: int = 0
    ctr: int = 0
    ccr: int = 0
    caches: dict[str, CacheGeometry] = field(default_factory=dict)
    note: str = ""

    @property
    def enabled(self) -> dict[str, bool]:
        return {"I": bool(self.ccr & CCR_IC), "D": bool(self.ccr & CCR_DC)}

    @property
    def lines_readable(self) -> bool:
        return self.core == "Cortex-M55"

    def summary(self) -> str:
        if self.core is None:
            return self.note or "ce cœur n'a pas de cache L1"
        if not self.caches:
            return f"{self.core} : {self.note or 'aucun cache'}"
        parts = []
        for kind in ("I", "D"):
            g = self.caches.get(kind)
            if g is None:
                continue
            on = "actif" if self.enabled[kind] else "inactif"
            parts.append(f"cache {kind} {g.size // 1024} Ko ({g.ways} voies, lignes de {g.line} o) {on}")
        text = f"{self.core} : " + " ; ".join(parts)
        return text + (f" — {self.note}" if self.note else "")

    def as_dict(self) -> dict:
        return {"coeur": self.core, "clidr": self.clidr, "ctr": self.ctr, "ccr": self.ccr,
                "actifs": self.enabled, "note": self.note,
                "caches": {k: {"taille": g.size, "voies": g.ways, "sets": g.sets, "ligne": g.line,
                               "politiques": g.policies()} for k, g in self.caches.items()}}


def read_caches(read_u32: Read, write_u32: Write | None, part: int | None) -> CacheState:
    """Caches du cœur (cible arrêtée). `part` : CPUID.PARTNO ; un cœur sans cache n'est pas lu
    (zone réservée de l'espace système sur un ARMv6-M)."""
    name = CACHED_PARTS.get(part) if part is not None else None
    if name is None:
        return CacheState(None, note="ce cœur n'a pas de cache L1 (Cortex-M7, M55 et M85 en ont)")
    st = CacheState(name)
    st.clidr, st.ctr, st.ccr = read_u32(CLIDR), read_u32(CTR), read_u32(SCB_CCR)
    ctype = st.clidr & 7                     # niveau 1 : 1 I, 2 D, 3 I et D, 4 unifié
    kinds = {1: ["I"], 2: ["D"], 3: ["D", "I"], 4: ["D"]}.get(ctype, [])
    if not kinds:
        st.note = QEMU_NOTE
        return st
    sel0 = read_u32(CSSELR) & 0xF
    try:
        for kind in kinds:
            sel = 1 if kind == "I" else 0
            if write_u32 is not None:
                write_u32(CSSELR, sel)
                if read_u32(CSSELR) & 0xF != sel:
                    st.note = "écriture de CSSELR ignorée par ce serveur : géométrie du cache choisi par le firmware seulement"
                    if sel != sel0:
                        continue
            st.caches[kind] = CacheGeometry.from_ccsidr(kind, read_u32(CCSIDR))
    finally:
        if write_u32 is not None:
            try:
                write_u32(CSSELR, sel0)
            except Exception:  # noqa: BLE001 - serveur qui refuse : rien à rendre
                pass
    return st


def line_addresses(addr: int, size: int, line: int) -> list[int]:
    """Adresses des lignes qui couvrent [addr, addr+size)."""
    if size <= 0:
        return []
    first = addr & ~(line - 1)
    return list(range(first, addr + size, line))


# ====================================================================== lignes (M55)
def _set_bits(g: CacheGeometry) -> int:
    return (g.sets - 1).bit_length()


def read_line(read_u32: Read, write_u32: Write, g: CacheGeometry, set_: int, way: int,
              data: bool = False) -> CacheLine:
    """Une ligne par l'accès direct du M55 : étiquette (valide, état, adresse), données."""
    loc, rd = (DCADCLR, DCADCRR) if g.kind == "D" else (DCAICLR, DCAICRR)
    way_shift = 30
    base = (way << way_shift) | (set_ << 5)
    write_u32(loc, base)                         # RAMTYPE 0 : étiquette
    tag = read_u32(rd)
    sb = _set_bits(g)
    if g.kind == "D":
        valid, status = bool(tag >> 22 & 1), tag >> 23 & 7
        n = sb - 5                               # 4 Ko : N = 0 ; 32 Ko : N = 3
        tag_addr = ((tag & 0x3FFFFF) >> n) if n >= 0 else 0
        dirty = status >= 2
    else:
        valid, status, dirty = bool(tag >> 21 & 1), 0, False
        n = sb - 6
        tag_addr = ((tag & 0x1FFFFF) >> n) if n >= 0 else 0
    address = (tag_addr << (5 + sb)) | (set_ << 5)
    line = CacheLine(g.kind, set_, way, valid, dirty, address & 0xFFFFFFFF, status)
    if data and valid:
        for off in range(g.line // 4):
            write_u32(loc, base | (off << 2) | 1)       # RAMTYPE 1 : données
            line.data.append(read_u32(rd))
    return line


def read_lines(read_u32: Read, write_u32: Write, g: CacheGeometry, sets=None, data: bool = False,
               valid_only: bool = True) -> list[CacheLine]:
    out = []
    for s in (range(g.sets) if sets is None else sets):
        for w in range(g.ways):
            ln = read_line(read_u32, write_u32, g, s, w, data)
            if ln.valid or not valid_only:
                out.append(ln)
    return out


def set_of(g: CacheGeometry, addr: int) -> int:
    return (addr // g.line) % g.sets


# ====================================================================== cohérence de la sonde
class CacheController:
    """Caches d'une session : état (relu à chaque arrêt), maintenance, cohérence de la sonde.
    Posé par ScriptAPI : hook d'arrêt, hook d'écriture, resume hook."""

    def __init__(self, session, live: Callable[[], object] | None = None, part: Callable[[], int | None] | None = None):
        self.s = session
        self.live = live or (lambda: None)
        self.part_fn = part
        self.clean_on_stop = True
        self._state: CacheState | None = None
        self._stop = -1
        self._part: int | None | bool = False     # False : pas encore lu
        self.cleaned_stop = -1                    # stop_count du dernier nettoyage complet
        self.last_note = ""
        self.ops = 0                              # opérations de maintenance (tests, mesures)

    # ------------------------------------------------------------------ état
    def invalidate(self) -> None:
        """Programme ou cible changés : tout est relu."""
        self._state, self._stop, self._part = None, -1, False

    def _cpu_part(self) -> int | None:
        if self._part is False:
            if getattr(self.s, "riscv", False) or getattr(getattr(self.s, "target", None), "native", False):
                self._part = None
            else:
                try:
                    self._part = (self.s.read_u32(SCB_CPUID) >> 4) & 0xFFF
                except Exception:  # noqa: BLE001 - cible muette : pas de cache supposé
                    self._part = None
        return self._part

    def has_caches(self) -> bool:
        return self._cpu_part() in CACHED_PARTS

    def state(self, refresh: bool = False) -> CacheState:
        count = getattr(self.s, "stop_count", 0)
        if self._state is None or refresh or self._stop != count:
            self._state = read_caches(self.s.read_u32, self.s.write_u32, self._cpu_part())
            self._stop = count
        return self._state

    # ------------------------------------------------------------------ opérations
    def _write_many(self, reg: int, values: list[int]) -> None:
        """Écritures d'un registre de maintenance : en un seul aller-retour par le port TCL
        d'OpenOCD quand il est là, sinon une par une par gdb."""
        self.ops += len(values)
        live = self.live()
        if values and hasattr(live, "query") and len(values) > 4:
            for i in range(0, len(values), 256):
                chunk = " ".join(f"{v:#x}" for v in values[i:i + 256])
                reply = live.query(f"foreach v {{{chunk}}} {{write_memory {reg:#x} 32 [list $v]}}; list OK")
                if reply != "OK":
                    raise RuntimeError(f"maintenance du cache par OpenOCD : {reply}")
            return
        for v in values:
            self.s.write_u32(reg, v)

    def _need_d(self) -> CacheGeometry:
        g = self.state().caches.get("D")
        if g is None:
            raise RuntimeError(self.state().summary())
        return g

    def fast(self) -> bool:
        return hasattr(self.live(), "query")

    def clean_d(self, invalidate: bool = False) -> int:
        g = self._need_d()
        words = g.set_way_words()
        self._write_many(DCCISW if invalidate else DCCSW, words)
        self.cleaned_stop = getattr(self.s, "stop_count", 0)
        return len(words)

    def invalidate_d(self) -> int:
        """Invalide tout le D-cache SANS nettoyer : les lignes sales sont perdues."""
        g = self._need_d()
        words = g.set_way_words()
        self._write_many(DCISW, words)
        return len(words)

    def invalidate_i(self) -> None:
        self.ops += 1
        self.s.write_u32(ICIALLU, 0)

    def range_op(self, addr: int, size: int, op: str = "clean_invalidate") -> int:
        g = self._need_d()
        reg = {"clean": DCCMVAC, "clean_invalidate": DCCIMVAC, "invalidate": DCIMVAC}[op]
        lines = line_addresses(addr, size, g.line)
        self._write_many(reg, lines)
        return len(lines)

    def lines(self, kind: str = "D", addr: int | None = None, data: bool = False,
              valid_only: bool = True) -> list[CacheLine]:
        st = self.state()
        if not st.lines_readable:
            raise RuntimeError(f"{st.core or 'ce cœur'} : pas d'accès du débogueur aux RAM du cache "
                               "(le Cortex-M55 en a un)")
        g = st.caches.get(kind)
        if g is None:
            raise RuntimeError(f"pas de cache {kind}")
        if not st.enabled[kind]:
            raise RuntimeError(f"cache {kind} inactif (CCR) : ses RAM ne se lisent pas")
        sets = [set_of(g, addr)] if addr is not None else None
        out = read_lines(self.s.read_u32, self.s.write_u32, g, sets, data, valid_only)
        if addr is not None:
            out = [ln for ln in out if not ln.valid or ln.address == addr & ~(g.line - 1)] if valid_only else out
        return out

    # ------------------------------------------------------------------ hooks de la session
    def on_stop(self) -> None:
        """Arrêt visible (avant les lectures des vues) : D-cache actif → nettoyé."""
        self.last_note = ""
        if not self.clean_on_stop or not self.has_caches():
            return
        try:
            st = self.state(refresh=True)
        except Exception:  # noqa: BLE001 - lecture impossible : rien à faire
            return
        g = st.caches.get("D")
        if g is None or not st.enabled["D"]:
            return
        n = g.sets * g.ways
        if n > SLOW_OPS_LIMIT and not self.fast():
            self.last_note = (f"D-cache non nettoyé à l'arrêt ({n} opérations : trop long par ce serveur) : "
                              "la mémoire lue par la sonde peut être périmée — Caches › Nettoyer")
            return
        try:
            self.clean_d()
        except Exception as exc:  # noqa: BLE001 - serveur qui refuse : dit
            self.last_note = f"nettoyage du D-cache impossible : {exc}"

    def before_write(self, addr: int, size: int) -> None:
        """Écriture du débogueur : lignes visées nettoyées et invalidées d'abord (sinon une
        ligne sale l'écraserait, ou le cœur relirait l'ancienne valeur)."""
        if not self.has_caches() or (addr >= 0xE0000000):     # registres système : pas en cache
            return
        st = self.state()
        g = st.caches.get("D")
        if g is not None and st.enabled["D"]:
            lines = line_addresses(addr, size, g.line)
            self.ops += len(lines)
            for a in lines:
                self.s.write_u32(DCCIMVAC, a)

    def before_resume(self) -> None:
        """Reprise : lignes écrites par gdb lui-même invalidées (le D-cache a été nettoyé à
        l'arrêt : elles sont propres), I-cache invalidé (code ou breakpoints modifiés)."""
        changed = list(getattr(self.s, "changed_ranges", ()) or ())
        if hasattr(self.s, "changed_ranges"):
            self.s.changed_ranges.clear()
        if not self.has_caches():
            return
        st = self._state if self._state is not None else self.state()
        if not (st.enabled.get("D") or st.enabled.get("I")):
            return
        g = st.caches.get("D")
        if g is not None and st.enabled["D"] and changed:
            reg = DCIMVAC if self.cleaned_stop == getattr(self.s, "stop_count", 0) else DCCIMVAC
            for addr, size in changed:
                if addr < 0xE0000000:
                    for a in line_addresses(addr, size, g.line):
                        self.ops += 1
                        self.s.write_u32(reg, a)
        if st.enabled.get("I"):
            self.invalidate_i()
