"""Trace simulée d'un cœur RISC-V sous QEMU (pas de trace matérielle) : le journal d'exécution
de QEMU (`-d exec,nochain,int`, une instruction par bloc) devient des événements `Step`,
`ExcEntry`, `ExcReturn`, versés tels quels dans l'`EtmTrace` (comme la MTB : `feed_events`) ;
Trace.List, flot d'appels, couverture, timing, arbre d'appels et distributions s'en servent
comme d'une trace ETM.

- `RiscvImage` : le code de l'ELF désassemblé par capstone (RV32 + compressé), même interface
  que `etm.image.CodeImage` : `jal`/`c.jal` (et `jalr` qui écrit ra) sont des appels,
  `ret` / `c.jr ra` / `jalr x0, 0(ra)` des retours, `beq`… des branchements conditionnels,
  `mret` un retour d'exception ;
- `parse` : journal → événements. Les traps (`riscv_cpu_do_interrupt: … cause:…`) donnent
  une `ExcEntry` de numéro `RISCV_EXC_BASE + …` (noms : `arch.cause_name`), dont le
  gestionnaire est l'instruction suivante ; un `mret` exécuté donne une `ExcReturn`. Même piège
  que pour le Cortex-M : « Stopped execution of TB chain before <pc> » désigne une
  instruction annoncée mais non exécutée (interruption prise avant) ;
- `annotate` : cycles d'un modèle simple (QEMU n'en a pas) : 1 par instruction, 2 pour un
  chargement ou un branchement pris, 3 pour une multiplication, 20 pour une division.
"""
from __future__ import annotations

import bisect
import re
import threading
from dataclasses import replace

from .etm.image import DIRECT, INDIRECT, NORMAL, Instr
from .etm.qemu_log import _STOPPED, _TRACE, ExcEntry, ExcReturn, Step
from .etm.qemu_sim import QemuEtmSim

try:
    import capstone
except ImportError:  # pragma: no cover
    capstone = None

#: numéro d'exception des traps RISC-V dans les événements : base + (0x8000 si interruption) + code
RISCV_EXC_BASE = 0x10000
_INT = re.compile(r"riscv_cpu_do_interrupt: hart:(\d+), async:(\d), cause:([0-9a-f]+)")
BRANCHES = {"beq", "bne", "blt", "bge", "bltu", "bgeu", "beqz", "bnez", "blez", "bgez", "bltz",
            "bgtz", "bgt", "ble", "bgtu", "bleu"}


def trap_number(cause: int, interrupt: bool) -> int:
    return RISCV_EXC_BASE + (0x8000 if interrupt else 0) + (cause & 0x7FFF)


def trap_mcause(number: int) -> int:
    """mcause d'un numéro d'événement RISC-V."""
    n = number - RISCV_EXC_BASE
    return (1 << 31 if n & 0x8000 else 0) | (n & 0x7FFF)


def is_riscv_exception(number: int) -> bool:
    return number >= RISCV_EXC_BASE


class RiscvImage:
    """Code de l'ELF RISC-V, désassemblé à la demande (même interface que CodeImage)."""

    arch = None
    v8m = False

    def __init__(self, elf_path: str, extra=()):
        from elftools.elf.elffile import ELFFile
        if capstone is None:
            raise RuntimeError("le module capstone est requis : pip install capstone")
        self.path = elf_path
        self.segments: list[tuple[int, bytes]] = []
        for path, offset in [(elf_path, 0)] + list(extra):
            with open(path, "rb") as fh:
                elf = ELFFile(fh)
                for seg in elf.iter_segments():
                    if seg["p_type"] == "PT_LOAD" and seg["p_filesz"]:
                        self.segments.append((seg["p_vaddr"] + offset, seg.data()))
        self.segments.sort()
        self._bases = [b for b, _d in self.segments]
        self.cs = capstone.Cs(capstone.CS_ARCH_RISCV, capstone.CS_MODE_RISCV32 | capstone.CS_MODE_RISCVC)
        self.cs.detail = True
        self._cache: dict[int, Instr | None] = {}
        self._lock = threading.Lock()

    def read(self, addr: int, n: int) -> bytes | None:
        i = bisect.bisect_right(self._bases, addr) - 1
        if i >= 0:
            base, data = self.segments[i]
            if addr + n <= base + len(data):
                return data[addr - base:addr - base + n]
        return None

    def contains(self, addr: int) -> bool:
        return self.read(addr, 2) is not None

    def instr(self, addr: int) -> Instr | None:
        try:
            return self._cache[addr]
        except KeyError:
            pass
        with self._lock:
            code = self.read(addr, 4) or self.read(addr, 2)
            info = None
            if code is not None:
                for ins in self.cs.disasm(code, addr, 1):
                    info = classify(ins)
            self._cache[addr] = info
            return info


def classify(ins) -> Instr:
    """Appel, retour, branchement d'une instruction RISC-V (capstone : immédiats relatifs)."""
    from capstone import riscv as R
    m = ins.mnemonic
    op = m[2:] if m.startswith("c.") else m
    regs = [ins.reg_name(o.reg) for o in ins.operands if o.type == R.RISCV_OP_REG]
    imms = [o.imm for o in ins.operands if o.type == R.RISCV_OP_IMM]
    writes = {ins.reg_name(r) for r in ins.regs_write}
    text = f"{m} {ins.op_str}".strip()
    kind, target, cond, call, ret = NORMAL, None, False, False, False
    if op in ("jal", "j", "call", "tail"):
        kind = DIRECT
        target = (ins.address + imms[-1]) & 0xFFFFFFFF if imms else None
        call = op != "j" and ("ra" in writes or (regs and regs[0] not in ("zero",)))
    elif op in ("jalr", "jr", "ret"):
        kind = INDIRECT
        call = "ra" in writes or (op == "jalr" and m.startswith("c."))
        rs = regs[-1] if regs else "ra"
        ret = not call and (op == "ret" or rs == "ra")
    elif op in BRANCHES:
        kind, cond = DIRECT, True
        target = (ins.address + imms[-1]) & 0xFFFFFFFF if imms else None
    elif op in ("mret", "sret", "uret"):
        kind = INDIRECT
    return Instr(ins.address, ins.size, kind, target, cond, bool(call), ret, text, op)


def parse(lines, image, cpu: int | None = 0):
    """Événements du journal de QEMU d'un cœur RISC-V (voir le docstring du module)."""
    pending: int | None = None
    stopped: int | None = None
    trap: int | None = None
    other = False

    def step(addr):
        yield Step(addr)
        ins = image.instr(addr) if image is not None else None
        if ins is not None and ins.op == "mret":
            yield ExcReturn()

    for line in lines:
        m = _TRACE.match(line)
        if m:
            other = cpu is not None and int(m.group(1)) != cpu
            if other:
                continue
            addr = int(m.group(2), 16)
            if pending is not None:
                yield from step(pending)
            if trap is not None:
                yield ExcEntry(trap, addr, ret=stopped)
                trap = None
            pending, stopped = addr, None
            continue
        if other:
            continue
        m = _STOPPED.match(line)
        if m:
            if pending is not None and int(m.group(1), 16) == pending:
                pending = None                  # pas exécutée : interruption prise avant
                stopped = int(m.group(1), 16)
            continue
        m = _INT.match(line)
        if m:
            if cpu is not None and int(m.group(1)) != cpu:
                continue
            if pending is not None:             # instruction atteinte (fautive ou dernière)
                yield from step(pending)
                pending = None
            trap = trap_number(int(m.group(3), 16), m.group(2) == "1")
    if pending is not None:
        yield from step(pending)


def annotate(events: list, image) -> list:
    """Cycles du modèle simple (voir le docstring du module)."""
    out = []
    n = len(events)
    for i, e in enumerate(events):
        if isinstance(e, Step):
            ins = image.instr(e.addr) if image is not None else None
            c = 1
            if ins is not None:
                op = ins.op
                nxt = next((x for x in events[i + 1:i + 3] if isinstance(x, Step)), None) if i + 1 < n else None
                if op.startswith(("div", "rem")):
                    c = 20
                elif op.startswith("mul"):
                    c = 3
                elif op in ("lw", "lh", "lb", "lhu", "lbu", "lwsp"):
                    c = 2
                elif ins.kind != NORMAL and nxt is not None and nxt.addr != e.addr + ins.size:
                    c = 2                       # branchement pris, saut
            out.append(replace(e, cycles=c))
        elif isinstance(e, ExcEntry):
            out.append(replace(e, cycles=4))
        elif isinstance(e, ExcReturn):
            out.append(replace(e, cycles=2))
        else:
            out.append(e)
    return out


class QemuRiscvSim(QemuEtmSim):
    """Trace simulée RISC-V : même cycle reprise / arrêt que l'ETM simulé, événements versés
    sans encodeur."""

    def _parse(self, lines: list[str]) -> list:
        return list(parse(lines, self.image))

    def _convert(self, events: list, end_pc: int | None) -> int:
        events = annotate(events, self.image)    # cycles du modèle (QEMU n'en a pas)
        if self.filter is not None:              # plages et start / stop, sans limite matérielle
            events = self.filter.apply(events)
        self.etm.feed_events(events)
        return len(events)
