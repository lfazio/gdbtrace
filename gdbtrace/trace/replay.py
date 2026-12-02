"""Retour arrière par la trace : l'état du cœur à n'importe quel point de l'exécution tracée
(`gdbtrace.replay`, vue Retour arrière, outils MCP replay_*).

**Instantané.** À chaque reprise (resume hook, comme le chrono), la cible arrêtée est relevée :
registres (cœur, msp, psp, control, primask, basepri, faultmask) et mémoire des sections
inscriptibles de l'ELF (.data, .bss…) et de la pile (de sp jusqu'au sommet de pile de la table
des vecteurs). L'instantané porte le numéro du premier événement de trace qui suit
(`EtmTrace.appended`) : la trace de cette exécution part de lui.

**Rejeu.** Depuis l'instantané, les instructions de la trace sont exécutées une à une par
Unicorn (Thumb, classe M, dépendance optionnelle) sur le code de l'ELF :
- chaque instruction est celle de la trace ; si Unicorn allait ailleurs alors que rien
  d'inconnu ne décidait du branchement, l'état est faux quelque part : les registres (sauf sp)
  deviennent inconnus (désynchronisation, comptée) ;
- les entrées et retours d'exception de la trace sont faits ici (Unicorn n'a pas de NVIC) :
  cadre de base empilé (étendu si CONTROL.FPCA), EXC_RETURN dans lr, mode Handler ; au retour,
  cadre dépilé, mode et pile d'après EXC_RETURN ;
- **inconnu** : une lecture de périphérique (0x40000000-0x5FFFFFFF, 0xE0000000 et plus) ou de
  mémoire hors instantané rend inconnu ce qu'elle produit ; l'inconnu se propage (registres
  lus → registres et octets écrits, drapeaux). Une valeur inconnue est dite, jamais inventée ;
- points de contrôle tous les `CHECKPOINT` événements : aller à une position ne rejoue que
  depuis le plus proche.

**Sans Unicorn** : la position seulement (instruction, fonction, ligne, pile d'appels
reconstituée par le flot d'appels de la trace).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

from .etm.qemu_log import MARKS, ExcEntry, ExcReturn, Step, TraceGap

PERIPHERALS = ((0x40000000, 0x60000000), (0xE0000000, 0x1_0000_0000))
CORE_REGS = [f"r{i}" for i in range(13)] + ["sp", "lr", "pc", "xpsr"]
SYSTEM_REGS = ["msp", "psp", "control", "primask", "basepri", "faultmask"]
CHECKPOINT = 2000
#: noms de capstone → noms des registres de gdb
_CS_NAMES = {"sb": "r9", "sl": "r10", "fp": "r11", "ip": "r12", "r13": "sp", "r14": "lr", "r15": "pc"}
PAGE = 0x1000
SNAPSHOT_LIMIT = 1 << 20             # octets relevés au plus par instantané

try:                                  # dépendance optionnelle
    import unicorn
    from unicorn import arm_const as _A
    HAVE_UNICORN = True
except ImportError:                   # pragma: no cover - selon l'installation
    unicorn = None
    _A = None
    HAVE_UNICORN = False


def in_peripherals(addr: int) -> bool:
    return any(a <= addr < b for a, b in PERIPHERALS)


# ====================================================================== instantané
@dataclass
class Snapshot:
    regs: dict[str, int]
    memory: list[tuple[int, bytes]]
    start: int                        # numéro absolu du premier événement de l'exécution
    stop_count: int = 0
    note: str = ""
    epoch: tuple = ()                 # trace d'ancrage (une remise à zéro rend l'instantané caduc)

    @property
    def size(self) -> int:
        return sum(len(b) for _a, b in self.memory)


def _merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for a, b in sorted(r for r in ranges if r[1] > r[0]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


@dataclass
class ElfLayout:
    """Ce que l'ELF dit de la mémoire : segments de code à charger, sections inscriptibles,
    sommet de pile (premier mot de la table des vecteurs)."""
    segments: list[tuple[int, bytes]] = field(default_factory=list)   # (adresse, contenu) chargés
    writable: list[tuple[int, int]] = field(default_factory=list)     # (début, fin) .data, .bss…
    stack_top: int | None = None

    @classmethod
    def read(cls, elf: str, extra: list[str] = ()) -> "ElfLayout":
        from elftools.elf.constants import SH_FLAGS
        from elftools.elf.elffile import ELFFile
        out = cls()
        for path in [elf, *extra]:
            with open(path, "rb") as fh:
                f = ELFFile(fh)
                for seg in f.iter_segments():
                    if seg["p_type"] == "PT_LOAD" and seg["p_filesz"]:
                        out.segments.append((seg["p_vaddr"], seg.data()))
                for sec in f.iter_sections():
                    flags = sec["sh_flags"]
                    if flags & SH_FLAGS.SHF_ALLOC and flags & SH_FLAGS.SHF_WRITE and sec["sh_size"]:
                        out.writable.append((sec["sh_addr"], sec["sh_addr"] + sec["sh_size"]))
                if out.stack_top is None:
                    vec = next((s for s in f.iter_sections()
                                if s.name in (".isr_vector", ".vectors", ".vector_table") and s["sh_size"] >= 4), None)
                    if vec is not None and vec["sh_type"] != "SHT_NOBITS":
                        out.stack_top = struct.unpack_from("<I", vec.data())[0]
        out.writable = _merge(out.writable)
        return out


def take_snapshot(session, layout: ElfLayout, start: int, limit: int = SNAPSHOT_LIMIT) -> Snapshot:
    """Instantané de la cible arrêtée (registres et mémoire inscriptible, pile comprise)."""
    regs = {n.lower(): v for n, v in session.registers()}
    regs = {k: regs[k] for k in CORE_REGS + SYSTEM_REGS if k in regs}
    ranges = list(layout.writable)
    sp = regs.get("sp")
    note = ""
    stacks = [v for v in (regs.get("msp"), regs.get("psp"), sp) if v]
    if layout.stack_top:
        for s in stacks:
            if s < layout.stack_top and layout.stack_top - s <= limit:
                ranges.append((s & ~3, layout.stack_top))
    ranges = _merge(ranges)
    mem, total = [], 0
    for a, b in ranges:
        if total + (b - a) > limit:
            note = f"mémoire relevée limitée à {limit} octets"
            b = a + max(0, limit - total)
        if b <= a:
            continue
        try:
            mem.append((a, session.read_memory(a, b - a)))
            total += b - a
        except Exception:  # noqa: BLE001 - zone illisible : inconnue au rejeu
            note = f"zone {a:#010x}-{b:#010x} illisible"
    return Snapshot(regs, mem, start, getattr(session, "stop_count", 0), note)


# ====================================================================== état rejoué
@dataclass
class ReplayState:
    """État à une position : registres (None : inconnu), position dans la trace."""
    k: int
    pc: int | None
    regs: dict[str, int | None]
    desyncs: int = 0
    notes: list[str] = field(default_factory=list)


class _Checkpoint:
    __slots__ = ("k", "regs", "memory", "taint", "mem_taint", "written", "pending", "desyncs", "fp",
                 "consumed", "doubtful", "block", "it_stack")

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class Replayer:
    """Rejoue `events` (ceux de l'exécution qui suit `snapshot`) ; position k = nombre
    d'événements appliqués (0 : l'instantané)."""

    def __init__(self, snapshot: Snapshot, events: list, layout: ElfLayout, core: str = "M3",
                 use_unicorn: bool = True):
        self.snapshot = snapshot
        self.events = events
        self.layout = layout
        self.core = core
        self.emulated = use_unicorn and HAVE_UNICORN
        self.k = 0
        self.desyncs = 0
        self.notes: list[str] = []
        self.checkpoints: list[_Checkpoint] = []
        if self.emulated:
            self._reset()

    # ------------------------------------------------------------------ Unicorn
    def _cpu_model(self) -> int:
        models = {"M0": "CORTEX_M0", "M0+": "CORTEX_M0", "M3": "CORTEX_M3", "M4": "CORTEX_M4",
                  "M7": "CORTEX_M7", "M33": "CORTEX_M33", "M55": "CORTEX_M33"}
        return getattr(_A, f"UC_CPU_ARM_{models.get(self.core, 'CORTEX_M4')}")

    def _reset(self) -> None:
        from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_THUMB | unicorn.UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(self._cpu_model())
        self.uc = uc
        self.md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        self.md.detail = True
        self.mapped: dict[int, str] = {}           # page → « ram », « mmio »
        self.known: list[tuple[int, int]] = []     # zones connues (code, instantané)
        for addr, data in self.layout.segments:
            self._map(addr, len(data))
            uc.mem_write(addr, data)
            self.known.append((addr, addr + len(data)))
        for addr, data in self.snapshot.memory:
            self._map(addr, len(data))
            uc.mem_write(addr, data)
            self.known.append((addr, addr + len(data)))
        self.known = _merge(self.known)
        self.taint: set[str] = set()               # registres inconnus (« flags » : NZCV)
        self.mem_taint: set[int] = set()           # octets inconnus
        self.written: set[int] = set()             # octets écrits avec une valeur connue
        self.pending_exc: int | None = None        # EXC_RETURN pris par la dernière instruction
        self.fp = False
        regs = self.snapshot.regs
        R = self._reg_id
        for name in ("xpsr", "control"):           # mode et pile d'abord, puis les piles
            if name in regs:
                uc.reg_write(R(name), regs[name])
        for name in [f"r{i}" for i in range(13)] + ["lr", "msp", "psp", "primask", "basepri", "faultmask"]:
            if name in regs:
                uc.reg_write(R(name), regs[name])
        for name in ("r0", "lr"):
            if name not in regs:
                self.taint.add(name)
        if "pc" in regs:
            uc.reg_write(R("pc"), regs["pc"] | 1)
        uc.hook_add(unicorn.UC_HOOK_MEM_READ, self._on_read)
        uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, self._on_write)
        uc.hook_add(unicorn.UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        self.k = 0
        self.desyncs = 0
        self.notes = [self.snapshot.note] if self.snapshot.note else []
        #: blocs IT interrompus par une exception, un par niveau d'exception : (Step du bloc
        #: restantes, registres qu'il écrit). Unicorn a déjà fini le bloc ; au retour, ses
        #: instructions restantes ne sont pas rejouées.
        self._it_stack: list[tuple[list[int], set[str]]] = []
        self.checkpoints = [self._save()]
        self._src_tainted = False
        self._read_tainted = False

    @staticmethod
    def _reg_id(name: str) -> int:
        return getattr(_A, f"UC_ARM_REG_{name.upper()}")

    def _map(self, addr: int, size: int, kind: str = "ram") -> None:
        first, last = addr & ~(PAGE - 1), (addr + size + PAGE - 1) & ~(PAGE - 1)
        for page in range(first, last, PAGE):
            if page in self.mapped:
                continue
            if kind == "mmio":
                self.uc.mmio_map(page, PAGE, self._mmio_read, None, self._mmio_write, None)
            else:
                self.uc.mem_map(page, PAGE)
            self.mapped[page] = kind

    def _on_unmapped(self, uc, access, address, size, value, user) -> bool:
        kind = "mmio" if in_peripherals(address) else "ram"
        try:
            self._map(address, max(1, size), kind)
        except Exception:  # noqa: BLE001 - adresse impossible à projeter : l'accès échoue
            return False
        if kind == "ram":
            self.notes_once(f"accès hors de la mémoire relevée à {address:#010x} : valeur inconnue")
        return True

    def _mmio_read(self, uc, offset, size, user) -> int:
        self._read_tainted = True                  # périphérique : valeur inconnue
        return 0

    def _mmio_write(self, uc, offset, size, value, user) -> None:
        return None

    def _known_byte(self, b: int) -> bool:
        if b in self.mem_taint:
            return False
        if b in self.written:
            return True
        return any(a <= b < e for a, e in self.known)

    def _on_read(self, uc, access, address, size, value, user) -> None:
        if in_peripherals(address) or not all(self._known_byte(b) for b in range(address, address + size)):
            self._read_tainted = True

    def _on_write(self, uc, access, address, size, value, user) -> None:
        if in_peripherals(address):
            return
        bad = self._src_tainted or self._read_tainted
        for b in range(address, address + size):
            if bad:
                self.mem_taint.add(b)
            else:
                self.mem_taint.discard(b)
                self.written.add(b)

    def notes_once(self, text: str) -> None:
        if text not in self.notes and len(self.notes) < 20:
            self.notes.append(text)

    # ------------------------------------------------------------------ points de contrôle
    def _save(self) -> _Checkpoint:
        uc = self.uc
        regs = {n: uc.reg_read(self._reg_id(n)) for n in CORE_REGS + SYSTEM_REGS}
        mem = {p: bytes(uc.mem_read(p, PAGE)) for p, kind in self.mapped.items() if kind == "ram"}
        return _Checkpoint(k=self.k, regs=regs, memory=mem, taint=set(self.taint),
                           mem_taint=set(self.mem_taint), written=set(self.written),
                           pending=self.pending_exc, desyncs=self.desyncs, fp=self.fp,
                           consumed=list(getattr(self, "_consumed", None) or []),
                           doubtful=getattr(self, "_doubtful", False),
                           block=set(getattr(self, "_block_writes", ())),
                           it_stack=[(list(c), set(w)) for c, w in getattr(self, "_it_stack", ())])

    def _restore(self, cp: _Checkpoint) -> None:
        uc = self.uc
        for page, data in cp.memory.items():
            uc.mem_write(page, data)
        for page, kind in list(self.mapped.items()):          # pages projetées après : à zéro
            if kind == "ram" and page not in cp.memory:
                uc.mem_write(page, bytes(PAGE))
        R = self._reg_id
        for name in ("xpsr", "control"):
            uc.reg_write(R(name), cp.regs[name])
        for name in [f"r{i}" for i in range(13)] + ["lr", "msp", "psp", "primask", "basepri", "faultmask"]:
            uc.reg_write(R(name), cp.regs[name])
        uc.reg_write(R("pc"), cp.regs["pc"] | 1)
        self.taint, self.mem_taint, self.written = set(cp.taint), set(cp.mem_taint), set(cp.written)
        self.pending_exc, self.desyncs, self.fp, self.k = cp.pending, cp.desyncs, cp.fp, cp.k
        self._consumed, self._doubtful, self._block_writes = list(cp.consumed), cp.doubtful, set(cp.block)
        self._it_stack = [(list(c), set(w)) for c, w in cp.it_stack]

    # ------------------------------------------------------------------ déplacement
    def goto(self, k: int) -> ReplayState:
        k = max(0, min(k, len(self.events)))
        if self.emulated:
            if k < self.k:
                cp = max((c for c in self.checkpoints if c.k <= k), key=lambda c: c.k)
                self._restore(cp)
            while self.k < k:
                self._apply(self.events[self.k])
                self.k += 1
                if self.k % CHECKPOINT == 0 and all(c.k != self.k for c in self.checkpoints):
                    self.checkpoints.append(self._save())
        else:
            self.k = k
        return self.state()

    def state(self) -> ReplayState:
        pc = self.pc_at(self.k)
        if not self.emulated:
            return ReplayState(self.k, pc, {}, 0, ["Unicorn absent : position seulement "
                                                   "(pip install unicorn pour les registres)"])
        uc = self.uc
        if pc is None:                           # après la dernière : là où l'émulation en est
            pc = uc.reg_read(self._reg_id("pc")) & ~1
        regs: dict[str, int | None] = {}
        for n in CORE_REGS + SYSTEM_REGS:
            v = uc.reg_read(self._reg_id(n))
            regs[n] = None if n in self.taint else v
        if pc is not None:
            regs["pc"] = pc
        ahead = set()                            # registres en avance : bloc IT déjà fini
        if getattr(self, "_consumed", None):     # dans un bloc IT exécuté d'un tenant
            ahead |= set(getattr(self, "_block_writes", ()))
        for consumed, writes in getattr(self, "_it_stack", ()):
            if consumed:                         # bloc interrompu par l'exception en cours
                ahead |= writes
        for n in ahead:
            if n == "flags":
                regs["xpsr"] = None
            elif n in regs:
                regs[n] = None
        if "flags" in self.taint and regs.get("xpsr") is not None:
            regs["xpsr"] = None                  # drapeaux inconnus
        return ReplayState(self.k, pc, regs, self.desyncs, list(self.notes))

    def pc_at(self, k: int) -> int | None:
        """Adresse de la prochaine instruction à la position k (la Step qui suit)."""
        for e in self.events[k:]:
            if isinstance(e, Step):
                return e.addr
            if isinstance(e, ExcEntry):
                return e.handler
        return None

    def read(self, addr: int, n: int) -> list[int | None]:
        """Octets à la position courante ; None : inconnu."""
        if not self.emulated:
            return [None] * n
        try:
            data = bytes(self.uc.mem_read(addr, n))
        except Exception:  # noqa: BLE001 - non projeté : inconnu
            return [None] * n
        return [None if (in_peripherals(addr + i) or not self._known_byte(addr + i)) else data[i]
                for i in range(n)]

    # ------------------------------------------------------------------ événements
    def _apply(self, e) -> None:
        if isinstance(e, Step):
            self._step(e)
        elif isinstance(e, ExcEntry):
            self._exc_entry(e)
        elif isinstance(e, ExcReturn):
            self._exc_return()
        elif isinstance(e, TraceGap):
            self._unknown_all("trace interrompue : ce qui s'est exécuté entre-temps n'est pas connu")
        elif isinstance(e, MARKS):
            return

    def _unknown_all(self, why: str, keep_sp: bool = False) -> None:
        self.taint |= set(f"r{i}" for i in range(13)) | {"lr", "flags"}
        if not keep_sp:
            self.taint.add("sp")
        self.notes_once(why)

    def _decode(self, addr: int):
        """(instruction capstone ou None, registres lus, registres écrits, conditionnelle,
        drapeaux écrits)."""
        try:
            code = bytes(self.uc.mem_read(addr, 4))
        except Exception:  # noqa: BLE001
            code = b""
        ins = next(self.md.disasm(code, addr, 1), None)
        if ins is None:
            return None, [], [], False, False
        try:
            r, w = ins.regs_access()
            rd = [_CS_NAMES.get(n, n) for n in (ins.reg_name(x) for x in r)]
            wr = [_CS_NAMES.get(n, n) for n in (ins.reg_name(x) for x in w)]
        except Exception:  # noqa: BLE001 - instruction sans détail
            rd, wr = [], []
        return ins, rd, wr, ins.cc not in (0, 15), bool(ins.update_flags)

    def _step(self, e: Step) -> None:
        uc = self.uc
        R = self._reg_id
        consumed = getattr(self, "_consumed", None)
        if consumed:
            if consumed[0] == e.addr:              # déjà exécutée avec son instruction IT
                consumed.pop(0)
                return
            self._consumed = []
        cur = uc.reg_read(R("pc"))
        if cur != e.addr:
            if getattr(self, "_doubtful", False):
                pass                              # branchement décidé par de l'inconnu : la trace dit vrai
            elif self.k > 0:
                self.desyncs += 1
                self._unknown_all("désynchronisation : l'émulation allait ailleurs que la trace "
                                  "(valeur modifiée hors de la trace ?)", keep_sp=True)
            uc.reg_write(R("pc"), e.addr | 1)
        ins, rd, wr, cond, flags = self._decode(e.addr)
        if ins is not None and ins.mnemonic.startswith("it"):
            # Unicorn exécute l'instruction IT avec tout son bloc : les Step suivantes du bloc
            # sont déjà faites ; leurs registres comptent ici, sous condition (drapeaux lus)
            block, addr = [], e.addr + ins.size
            for _ in range(len(ins.mnemonic) - 1):
                sub, srd, swr, _c, sflags = self._decode(addr)
                if sub is None:
                    break
                block.append(addr)
                rd, wr, flags = rd + srd, wr + swr, flags or sflags
                addr += sub.size
                ins = sub                          # la dernière décide du branchement
            self._consumed = block
            # au milieu du bloc, ces registres seraient en avance (le bloc est déjà fait) :
            # inconnus tant que la position est dans le bloc (`state`)
            self._block_writes = {r for r in wr if r not in ("pc", "itstate", "apsr")} | ({"flags"} if flags else set())
            cond = True
        self._src_tainted = any(r in self.taint for r in rd if r != "pc") or (cond and "flags" in self.taint)
        self._read_tainted = False
        self.pending_exc = None
        try:
            uc.emu_start(e.addr | 1, 0xFFFFFFFF, count=1)
        except unicorn.UcError:
            new = uc.reg_read(R("pc"))
            if new >= 0xFFFFFFF0 or 0xFEFFFFFE <= new <= 0xFEFFFFFF:
                self.pending_exc = new | 1         # retour d'exception (EXC_RETURN dans pc)
            # sinon : SVC, BKPT, instruction indéfinie… ; la trace dit la suite
        bad = self._src_tainted or self._read_tainted
        for r in wr:
            if r in ("pc", "itstate", "apsr"):
                continue
            (self.taint.add if bad else self.taint.discard)(r)
        if flags:
            (self.taint.add if bad else self.taint.discard)("flags")
        branch = ins is not None and ("pc" in wr or ins.mnemonic.startswith(("b", "cb")))
        self._doubtful = branch and bad

    def _sp_bank(self, exc_return: int) -> str:
        return "psp" if exc_return & 4 else "msp"

    def _exc_entry(self, e: ExcEntry) -> None:
        uc = self.uc
        R = self._reg_id
        # un bloc IT en cours : Unicorn l'a déjà fini (le cadre empilé porte l'état d'après le
        # bloc, et l'adresse qui le suit) ; ses Step restantes viendront après le retour
        it_block = (list(getattr(self, "_consumed", None) or []), set(getattr(self, "_block_writes", ())))
        self._consumed = []
        if e.tailchain and self.pending_exc is not None:
            exc = self.pending_exc                 # le cadre reste : nouveau gestionnaire
            xpsr = uc.reg_read(R("xpsr"))
            uc.reg_write(R("xpsr"), (xpsr & ~0x1FF) | (e.number & 0x1FF))
            uc.reg_write(R("lr"), exc)
            uc.reg_write(R("pc"), e.handler | 1)
            self.pending_exc = None
            self._doubtful = False                 # le gestionnaire vient de la trace
            return
        ret = uc.reg_read(R("pc"))
        if self.pending_exc is not None:           # retour suivi d'une entrée : rare, sans tail-chaining
            self._exc_return()
            it_block = (list(self._consumed), set(getattr(self, "_block_writes", ())))
            self._consumed = []
            ret = uc.reg_read(R("pc"))
        self._it_stack.append(it_block)
        xpsr = uc.reg_read(R("xpsr"))
        control = uc.reg_read(R("control"))
        handler_mode = bool(xpsr & 0x1FF)
        fpca = bool(control & 4)
        sp = uc.reg_read(R("sp"))
        size = 0x68 if fpca else 0x20
        new_sp = (sp - size) & ~7
        align = 1 if (sp - size) & 4 else 0
        vals = [uc.reg_read(R(n)) for n in ("r0", "r1", "r2", "r3", "r12", "lr")]
        frame = struct.pack("<8I", *vals, ret & ~1, (xpsr | (align << 9)) & 0xFFFFFFFF)
        names = ["r0", "r1", "r2", "r3", "r12", "lr", None, "flags"]
        self._src_tainted = False
        self._read_tainted = False
        uc.mem_write(new_sp, frame)
        for i, n in enumerate(names):              # chaque mot du cadre : connu ou non
            bad = n is not None and n in self.taint
            for b in range(new_sp + 4 * i, new_sp + 4 * i + 4):
                (self.mem_taint.add if bad else self.mem_taint.discard)(b)
                if not bad:
                    self.written.add(b)
        if fpca:
            self.notes_once("contexte flottant empilé : registres flottants non suivis (inconnus)")
            for b in range(new_sp + 0x20, new_sp + 0x68):
                self.mem_taint.add(b)
        if handler_mode:
            exc = 0xFFFFFFF1
        else:
            exc = 0xFFFFFFFD if control & 2 else 0xFFFFFFF9
        if fpca:
            exc &= ~0x10
        uc.reg_write(R("sp"), new_sp)
        msp, psp = uc.reg_read(R("msp")), uc.reg_read(R("psp"))
        uc.reg_write(R("xpsr"), (xpsr & 0xF8000000) | 0x01000000 | (e.number & 0x1FF))
        uc.reg_write(R("control"), control & ~0x6)
        uc.reg_write(R("msp"), msp)
        uc.reg_write(R("psp"), psp)
        uc.reg_write(R("lr"), exc)
        self.taint.discard("lr")
        uc.reg_write(R("pc"), e.handler | 1)
        self._doubtful = False                     # le gestionnaire vient de la trace

    def _exc_return(self) -> None:
        uc = self.uc
        R = self._reg_id
        exc = self.pending_exc
        self.pending_exc = None
        if self._it_stack:                         # bloc IT interrompu : ses Step restantes
            self._consumed, self._block_writes = self._it_stack.pop()   # sont déjà faites
        else:
            self._consumed = []
        if exc is None:
            lr = uc.reg_read(R("lr"))
            exc = lr if lr >= 0xFFFFFFE0 else None
        if exc is None:
            self._unknown_all("retour d'exception sans son entrée dans la trace : état inconnu")
            self._doubtful = True
            return
        bank = self._sp_bank(exc)
        sp = uc.reg_read(R(bank))
        try:
            frame = struct.unpack("<8I", bytes(uc.mem_read(sp, 32)))
        except Exception:  # noqa: BLE001 - pile hors mémoire : inconnu
            self._unknown_all("cadre d'exception illisible : état inconnu")
            self._doubtful = True
            return
        fp = not exc & 0x10
        names = ["r0", "r1", "r2", "r3", "r12", "lr", "pc", "xpsr"]
        for i, n in enumerate(names):
            if n in ("pc",):
                continue
            unknown = not all(self._known_byte(b) for b in range(sp + 4 * i, sp + 4 * i + 4))
            if n == "xpsr":
                (self.taint.add if unknown else self.taint.discard)("flags")
                continue
            uc.reg_write(R(n), frame[i])
            (self.taint.add if unknown else self.taint.discard)(n)
        xpsr = frame[7]
        new_sp = sp + (0x68 if fp else 0x20) + (4 if xpsr & (1 << 9) else 0)
        control = uc.reg_read(R("control"))
        control = (control & ~0x6) | (2 if exc & 4 else 0) | (0 if exc & 0x10 else 4)
        other = "msp" if bank == "psp" else "psp"
        other_val = uc.reg_read(R(other))
        uc.reg_write(R("xpsr"), xpsr & ~(1 << 9))
        uc.reg_write(R("control"), control)
        uc.reg_write(R(bank), new_sp)
        uc.reg_write(R(other), other_val)
        uc.reg_write(R("pc"), frame[6] | 1)
        # adresse de retour lue sur la pile : un écart avec la trace n'est excusable que si
        # elle est inconnue
        self._doubtful = not all(self._known_byte(b) for b in range(sp + 24, sp + 28))


# ====================================================================== position sans registres
def walk_stack(events: list, image, symbols):
    """Pile d'appels après chaque événement, reconstituée par le flot de la trace (BL/BLX :
    appel ; l'adresse de retour atteinte : retour ; exceptions empilées) : pour chaque
    événement, la liste [(fonction, index de son entrée)] de la plus ancienne à la courante ;
    les cadres ouverts avant le début ont None. La liste rendue est la même, modifiée en place :
    la copier pour la garder."""
    from .itm import exception_name
    stack: list[list] = []
    prev = None
    for i, e in enumerate(events):
        if isinstance(e, Step):
            ins = image.instr(e.addr) if image is not None else None
            returned = False
            for j in range(len(stack) - 1, -1, -1):
                if stack[j][2] == e.addr:
                    del stack[j:]
                    returned = True
                    break
            if (not returned and prev is not None and prev.ret and stack and stack[-1][2] is None
                    and e.addr != prev.addr + prev.size):
                stack.pop()                   # retour d'un cadre ouvert avant l'instantané
            if prev is not None and prev.call and e.addr != prev.addr + prev.size:
                f = symbols.function_at(e.addr) if symbols else None
                stack.append([f.name if f else f"{e.addr:#x}", i, prev.addr + prev.size])
            elif not stack:
                f = symbols.function_at(e.addr) if symbols else None
                stack.append([f.name if f else f"{e.addr:#x}", None, None])
            prev = ins
        elif isinstance(e, ExcEntry):
            if e.tailchain:                   # enchaînée : remplace l'exception qui finit
                for j in range(len(stack) - 1, -1, -1):
                    if stack[j][2] == "exc":
                        del stack[j:]
                        break
            stack.append([f"[{exception_name(e.number)}]", i, "exc"])
            prev = None
        elif isinstance(e, ExcReturn):
            for j in range(len(stack) - 1, -1, -1):
                if stack[j][2] == "exc":
                    del stack[j:]
                    break
            prev = None
        elif isinstance(e, TraceGap):
            stack, prev = [], None
        yield stack


def call_stack(events: list, k: int, image, symbols) -> list[tuple[str, int | None]]:
    """Pile d'appels après les k premiers événements : [(fonction, index de son entrée)], de
    la plus ancienne à la courante."""
    stack: list = []
    for n, st in enumerate(walk_stack(events[:k], image, symbols)):
        stack = st
    return [(name, idx) for name, idx, _r in stack]


def exception_depths(events: list) -> list[int]:
    """Profondeur d'exception relative de chaque événement (celle de l'instruction exécutée) :
    +1 à une entrée, -1 à un retour ; une entrée enchaînée remplace l'exception qui finit."""
    depth, out = 0, []
    for e in events:
        if isinstance(e, ExcEntry):
            if not e.tailchain:
                depth += 1
        elif isinstance(e, ExcReturn):
            depth -= 1
        out.append(depth)
    return out


def line_move(hist: list, first: int, last: int, pos: int, n: int, direction: int,
              line_of) -> int:
    """Position atteinte par `n` pas d'une ligne source (`direction` +1 ou -1) depuis `pos`
    (positions absolues : `hist[p - first]` ; `last` = l'état réel) ; `line_of(p)` : (fichier,
    ligne) de l'instruction en p, ou None. Comme un pas par ligne du débogueur, les
    gestionnaires d'exception pris pendant la ligne sont enjambés : une position ne compte que
    si sa profondeur d'exception est au plus celle du départ (depuis un gestionnaire, on en
    sort vers le code interrompu). En arrière, la position rendue est le début de la ligne."""
    depths = exception_depths(hist)

    def depth(p: int) -> int:
        return depths[p - first] if p < last else (depths[-1] if depths else 0)

    def steps(start: int, d: int):
        p = start + d
        while first <= p < last:
            if isinstance(hist[p - first], Step):
                yield p
            p += d

    for _ in range(max(1, n)):
        here, base = line_of(pos), depth(pos)
        nxt = pos if direction < 0 else last
        for p in steps(pos, direction):
            if depth(p) > base:
                continue
            ln = line_of(p)
            if ln is not None and ln != here:
                nxt = p
                break
        if direction < 0 and nxt != pos:      # au début de cette ligne
            target, level = line_of(nxt), depth(nxt)
            for p in steps(nxt, -1):
                if depth(p) > level:
                    continue
                if line_of(p) != target:
                    break
                nxt = p
        pos = nxt
    return pos


def return_position(events: list, k: int, image, symbols) -> int | None:
    """Premier k' > k où la fonction de la position k est sortie (pile moins profonde), ou
    None si elle ne sort pas avant la fin."""
    depth = None
    for i, st in enumerate(walk_stack(events, image, symbols)):
        if i == k:
            depth = len(st)
        elif depth is not None and i > k and len(st) < depth:
            return i
    return None


# ====================================================================== gestionnaire
PARTNO_CORE = {0xC20: "M0", 0xC60: "M0+", 0xC23: "M3", 0xC24: "M4", 0xC27: "M7", 0xD21: "M33",
               0xD22: "M55", 0xD20: "M0"}


class ReplayManager:
    """Instantanés à chaque reprise (une fois activé) et rejeux par exécution. Une position
    est un numéro absolu d'événement de la trace (`EtmTrace.appended` du prochain) ; l'index
    de Trace.List i (-1 : le dernier) est la position `appended + i`."""

    MAX_SNAPSHOTS = 16

    def __init__(self, trace_manager):
        from collections import deque
        self.tm = trace_manager
        self.enabled = False
        self.snapshots: deque[Snapshot] = deque(maxlen=self.MAX_SNAPSHOTS)
        self.layout: ElfLayout | None = None
        self.session = None
        self.error: str | None = None
        self._cache: dict[int, tuple[int, Replayer]] = {}   # début → (nombre d'événements, rejeu)

    def attach(self, session, elf: str, extra=()) -> None:
        """Branche le gestionnaire sur la session (resume hook, une fois) et l'ELF."""
        try:
            self.layout = ElfLayout.read(elf, list(extra))
        except Exception as exc:  # noqa: BLE001 - ELF illisible : pas de rejeu
            self.layout, self.error = None, f"ELF illisible pour le rejeu : {exc}"
        if self.session is not session:
            self.session = session
            # avant le hook de la trace : la trace de l'exécution précédente est alors finie
            # (conversion du journal QEMU, MTB) et la nouvelle pas encore commencée
            session.add_resume_hook(self._on_resume, first=True)
        self.snapshots.clear()
        self._cache.clear()

    def enable(self, on: bool = True) -> str:
        self.enabled = on
        if not on:
            self.snapshots.clear()
            self._cache.clear()
            return "retour arrière coupé"
        if self.tm.etm is None:
            return ("retour arrière : pas de trace d'instructions (--etm-sim ou --mtb-sim sous "
                    "QEMU, ETM ou MTB sur carte) ; instantanés pris quand même")
        return ("retour arrière activé : instantané à chaque reprise"
                + ("" if HAVE_UNICORN else " ; Unicorn absent : position seulement (pip install unicorn)"))

    @property
    def core(self) -> str:
        return PARTNO_CORE.get(getattr(self.tm, "core", None) or 0, "M4")

    def _on_resume(self) -> None:
        s = self.session
        if not self.enabled or s is None or self.layout is None or self.tm.etm is None:
            return
        self.tm.wait_etm()                    # trace de l'exécution précédente : toute décodée
        try:
            snap = take_snapshot(s, self.layout, self.tm.etm.appended)
        except Exception as exc:  # noqa: BLE001 - cible illisible : pas d'instantané
            self.error = f"instantané impossible : {exc}"
            return
        snap.epoch = self._epoch()
        self.snapshots.append(snap)

    def _epoch(self) -> tuple:
        etm = self.tm.etm
        return (id(etm), getattr(etm, "resets", 0))

    # ------------------------------------------------------------------ positions
    def bounds(self) -> tuple[int, int]:
        """(première, dernière) positions de la trace gardée ; la dernière = l'état réel."""
        etm = self.tm.etm
        if etm is None:
            return 0, 0
        return etm.appended - len(etm.history), etm.appended

    def position_of(self, index: int) -> int:
        """Position d'un index de Trace.List (-1 : le dernier événement ; 0 : l'état réel)."""
        return self.bounds()[1] + index

    def index_of(self, pos: int) -> int:
        return pos - self.bounds()[1]

    def segment(self, pos: int):
        """(instantané, événements de son exécution) qui contient la position, ou (None, None)."""
        first, last = self.bounds()
        epoch = self._epoch()
        snaps = [sp for sp in self.snapshots if sp.epoch == epoch and first <= sp.start <= pos]
        if not snaps:
            return None, None
        snap = max(snaps, key=lambda sp: sp.start)
        later = [sp.start for sp in self.snapshots if sp.epoch == epoch and sp.start > snap.start]
        stop = min(later) if later else last
        hist = self.tm.etm.last(self.tm.etm.history.maxlen or len(self.tm.etm.history))
        events = hist[snap.start - first: stop - first]
        return snap, events

    def replayer(self, pos: int):
        """(Rejeu, k) pour la position ; (None, raison) sans instantané qui la couvre."""
        if self.tm.etm is None:
            return None, "pas de trace d'instructions"
        snap, events = self.segment(pos)
        if snap is None:
            if not self.enabled:
                return None, "retour arrière non activé (gdbtrace.replay.enable(), --replay)"
            return None, "pas d'instantané avant cette position (exécution antérieure à l'activation, ou hors de la trace gardée)"
        key = (snap.epoch, snap.start)
        cached = self._cache.get(key)
        if cached is None or cached[0] != len(events):
            cached = (len(events), Replayer(snap, events, self.layout, self.core))
            self._cache[key] = cached
        return cached[1], pos - snap.start
