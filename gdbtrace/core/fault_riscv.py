"""Fautes RISC-V (mode machine) : la cause en clair d'après mcause, l'instruction fautive
(mepc) avec sa fonction et sa ligne, et mtval (adresse fautive d'un accès, ou instruction
illégale). Même rapport que celui du Cortex-M (core/fault.FaultReport) : vue Faute,
`gdbtrace.fault()`, outil MCP `fault` ; `core/fault.py` aiguille ici d'après l'architecture.

En faute : le cœur est arrêté dans le gestionnaire de traps (`mtvec`, ou une fonction qu'il
appelle) et mcause est une exception (bit de poids fort à 0). Une interruption (minuterie,
externe) n'est pas une faute, ni `ebreak` / `ecall` (voulus).

Arrêt sur faute (`RiscvFaultCatch`) : ni vector catch ni table de vecteurs ; un breakpoint sur
le gestionnaire de traps, conditionné par mcause (exception, hors ebreak et ecall). gdb évalue
la condition à chaque trap, interruptions de la minuterie comprises : la cible ralentit."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .arch import EXCEPTIONS, cause_name
from .fault import FaultReport

#: mcause dont mtval est une adresse de donnée ou d'instruction
ADDRESS_CAUSES = {0, 1, 4, 5, 6, 7, 12, 13, 15}
#: exceptions voulues : ebreak, ecall depuis U, S et M
WANTED = {3, 8, 9, 11}
#: noms usuels du gestionnaire de traps, quand mtvec n'est pas encore écrit (arrêt au reset)
TRAP_NAMES = ("trap_handler", "freertos_risc_v_trap_handler", "trap_entry", "_trap_handler",
              "handle_trap", "trap_vector")


def is_fault_cause(mcause: int, xlen: int = 32) -> bool:
    """mcause d'une faute : exception connue, ni ebreak ni ecall."""
    if mcause >> (xlen - 1) & 1:
        return False
    return mcause in EXCEPTIONS and mcause not in WANTED


@dataclass
class RiscvFaultReport(FaultReport):
    mcause: int = 0
    trap: bool = False                          # arrêté dans le gestionnaire de traps
    handler: str | None = None                  # sa fonction (mtvec)

    @property
    def interrupt(self) -> bool:
        return bool(self.mcause >> 31 & 1)

    @property
    def exception(self) -> str | None:
        return cause_name(self.mcause) if self.trap else None

    @property
    def in_fault(self) -> bool:
        return self.trap and is_fault_cause(self.mcause)

    def summary(self) -> str:
        if not self.in_fault:
            return "pas de faute en cours" + (f" (trap : {self.exception})" if self.trap else "")
        text = f"{self.exception}"
        if self.address is not None:
            text += f", adresse {self.address:#x}"
        if self.fault_pc is not None:
            text += f" — {self.where()}"
        return text


def _reg(session, name: str) -> int | None:
    try:
        return session.register(name)
    except Exception:  # noqa: BLE001 - CSR absent du serveur
        return None


def _function(session, addr: int) -> str | None:
    try:
        name = session.symbol_at(addr)
    except Exception:  # noqa: BLE001
        return None
    return name.split(" in section")[0].split(" + ")[0].split("+")[0].strip() if name else None


def trap_address(session) -> int | None:
    """Adresse du gestionnaire de traps : mtvec (base, modes direct et vectorisé : les
    exceptions vont toutes à la base), sinon un symbole usuel de l'ELF (mtvec encore à 0)."""
    mtvec = _reg(session, "mtvec")
    if mtvec:
        return mtvec & ~3
    for name in TRAP_NAMES:
        try:
            return session.address_of_expr(name)
        except Exception:  # noqa: BLE001 - symbole absent : nom suivant
            continue
    return None


def trap_function(session) -> str | None:
    """Fonction du gestionnaire de traps (mtvec)."""
    addr = trap_address(session)
    return None if addr is None else _function(session, addr)


def in_fault(session) -> bool:
    """Arrêt dans une faute ? mcause d'abord (une lecture) ; la pile seulement si c'est une
    exception fautive."""
    mcause = _reg(session, "mcause")
    if mcause is None or not is_fault_cause(mcause):
        return False
    return analyze(session, full=False).in_fault


def analyze(session, full: bool = True) -> RiscvFaultReport:
    """Rapport de la faute en cours (cible arrêtée)."""
    mcause = _reg(session, "mcause") or 0
    handler = trap_function(session)
    try:
        frames = session.backtrace()
    except Exception:  # noqa: BLE001
        frames = []
    trap = handler is not None and any(f.func == handler for f in frames)
    report = RiscvFaultReport(arch="RISC-V", active=0, mcause=mcause, trap=trap, handler=handler)
    report.registers = {n: v for n in ("mcause", "mepc", "mtval", "mstatus", "mtvec")
                        if (v := _reg(session, n)) is not None}
    if not report.in_fault or not full:
        return report
    code = mcause & 0x7FFFFFFF
    report.causes.append((f"mcause {code}", EXCEPTIONS.get(code, f"exception {code}")))
    mepc, mtval = report.registers.get("mepc"), report.registers.get("mtval", 0)
    if code in ADDRESS_CAUSES and mtval:
        report.address = mtval
    elif code == 2 and mtval:
        report.notes.append(f"mtval : codage de l'instruction illégale {mtval:#010x}")
    if mepc is not None:
        report.fault_pc = mepc
        _source_line(session, report, mepc)
        report.fault_func = _function(session, mepc)
        try:
            ins = session.disassemble(mepc, mepc + 4)
            if ins:
                report.instruction = ins[0].get("inst", "").replace("\t", " ")
        except Exception:  # noqa: BLE001 - pc hors du code
            report.instruction = None
    report.notes.append(f"gestionnaire de traps : {handler} (mtvec)")
    return report


def _source_line(session, report: RiscvFaultReport, pc: int) -> None:
    """Fichier et ligne de `pc` (`info line`), chemin complet par le désassemblage avec source
    du début de la ligne (le mode source de gdb ne donne que les lignes qui commencent dans
    l'intervalle demandé)."""
    try:
        out = session.cli(f"info line *{pc:#x}")
    except Exception:  # noqa: BLE001 - adresse sans ligne
        return
    m = re.search(r'Line (\d+) of "([^"]+)"(?: starts at address (0x[0-9a-f]+))?', out)
    if not m:
        return
    report.fault_line, report.fault_file = int(m.group(1)), m.group(2)
    report.fault_fullname = report.fault_file
    begin = int(m.group(3), 16) if m.group(3) else pc
    try:
        res = session.gdb.command(f"-data-disassemble -s {begin:#x} -e {begin + 2:#x} -- 1")
    except Exception:  # noqa: BLE001
        return
    for line in res.get("asm_insns", []):
        if isinstance(line, dict) and line.get("fullname"):
            report.fault_fullname = line["fullname"]
            return


class RiscvFaultCatch:
    """Arrêt à l'entrée du gestionnaire de traps sur une faute (même interface que
    core/fault.FaultCatch)."""

    #: condition de gdb : exception (bit 31 de mcause à 0), ni ebreak ni ecall
    CONDITION = ("($mcause & 0x80000000) == 0 && $mcause != 3 && $mcause != 8 && $mcause != 9 "
                 "&& $mcause != 11")

    def __init__(self, session):
        self.s = session
        self.method: str | None = None
        self.breakpoints: list[str] = []

    def enable(self) -> str:
        self.disable()
        addr = trap_address(self.s)
        if addr is None:
            raise RuntimeError("arrêt sur faute : gestionnaire de traps inconnu (mtvec à 0 et "
                               "aucun symbole usuel) : réessayer une fois mtvec écrit")
        self.breakpoints.append(self.s.break_(f"*{addr:#x}", condition=self.CONDITION).number)
        self.method = "breakpoint"
        name = _function(self.s, addr) or f"{addr:#x}"
        return (f"arrêt sur faute : breakpoint conditionnel (mcause : exception) sur le "
                f"gestionnaire de traps {name}")

    def disable(self) -> None:
        for number in self.breakpoints:
            try:
                self.s.delete_break(number)
            except Exception:  # noqa: BLE001
                pass
        self.breakpoints = []
        self.method = None
