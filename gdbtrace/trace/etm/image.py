"""Image du code (segments chargés de l'ELF) et classification des instructions Thumb-2.

La reconstruction du flot ETM a besoin, pour chaque instruction : sa taille, si c'est un
branchement direct (cible connue d'après l'opcode) ou indirect (cible donnée par la trace),
et si elle est conditionnelle. Le désassemblage est fait par capstone, avec un cache.

Blocs IT (Thumb-2) : la condition d'une instruction placée après un `it` n'est pas dans son
propre encodage (`bxeq lr` s'encode comme `bx lr`). Décodée seule, elle paraît
inconditionnelle. Chaque fonction est donc balayée d'un seul tenant (capstone suit l'état
IT), une fois, à la première demande d'une de ses adresses, d'après la table des symboles
(fonctions, zones de données `$d`) ; les instructions couvertes par un IT gardent leur vraie
condition.

ARMv8-M / ARMv8.1-M (Cortex-M33, M55, M85) : capstone 5 ne connaît ni les boucles à faible coût
(WLS, DLS, LE, LETP, LCTP), ni les « branch future » (BF*), ni CLRM, ni une partie de Helium
(MVE : VLDRW, VSTRW…). Elles sont décodées ici (`decode_v8m`) : LE est un branchement
conditionnel arrière (atome E : un tour de plus) et WLS un branchement conditionnel avant,
donc des points de passage de l'ETMv4 ; DLS et LCTP n'en sont pas. Une instruction que
capstone ne lit pas dans une image v8-M est une instruction ordinaire de la taille de son
encodage (16 ou 32 bits), au lieu d'un trou dans le flot. BF* : décodées (`branch_future` :
point de branchement, cible, appel) ; points de passage seulement si l'ETM suit les branch
future (TRCIDR0.BF, `flow4`), sinon instructions ordinaires (spécification ETMv4.5 : le
Cortex-M55 de la STM32N6 a TRCIDR0.BF = 0).
"""
from __future__ import annotations

import bisect
import threading
from dataclasses import dataclass

from elftools.elf.elffile import ELFFile

try:
    import capstone
    from capstone import arm as cs_arm
except ImportError:  # pragma: no cover - dépendance optionnelle (pip install capstone)
    capstone = None


NORMAL, DIRECT, INDIRECT = "normal", "direct", "indirect"

@dataclass(frozen=True)
class Instr:
    addr: int
    size: int
    kind: str                     # normal, direct, indirect
    target: int | None            # cible d'un branchement direct
    cond: bool                    # exécution conditionnelle (B<c>, CBZ...)
    call: bool                    # BL / BLX (appel de fonction)
    ret: bool                     # BX LR, POP {..., PC}... (retour probable)
    text: str                     # désassemblage
    op: str = ""                  # mnémonique de base, sans condition ni « .w » (bx, pop, ldr…)
    isb: bool = False             # ISB : point de passage (élément P0) de l'ETMv4
    #: « branch future » (BF, BFL, BFX, BFLX, BFCSEL) : sa branche implicite, ou None
    bf: "BranchFuture | None" = None

    @property
    def waypoint(self) -> bool:
        """Élément P0 de l'ETMv4 : tout branchement, et ISB (comme OpenCSD : DSB, DMB, WFI et
        WFE n'en sont pas sur un ETMv4.0)."""
        return self.kind != NORMAL or self.isb


@dataclass(frozen=True)
class BranchFuture:
    """Branche implicite annoncée par une instruction « branch future » (ARMv8.1-M, LOB) :
    au point de branchement `end` (LO_BRANCH_INFO.END_ADDR), le cœur branche vers `jump`
    (None : registre, BFX / BFLX) au lieu d'exécuter l'instruction qui s'y trouve ; `link` :
    appel (BFL, BFLX) ; `t16ind` : l'instruction remplacée fait 2 octets (adresse suivante
    si la branche n'est pas prise, BFCSEL dont la condition échoue, ou de retour d'un appel)."""
    end: int
    jump: int | None
    link: bool
    t16ind: bool


def _signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value >> (bits - 1) & 1 else value


def branch_future(addr: int, hw1: int, hw2: int) -> tuple[str, BranchFuture, str] | None:
    """Décode BF, BFL, BFX, BFLX ou BFCSEL (encodages d'ARMv8.1-M, vérifiés sur ceux de
    l'assembleur GNU) : (mnémonique, branche implicite, texte) ; None si ce n'en est pas un.
    Point de branchement : adresse + 4 + 2 × boff ; cibles en demi-mots depuis adresse + 4."""
    if hw1 & 0xF800 != 0xF000 or hw2 & 0xD001 != 0xC001 or not hw1 & 0x0780:
        return None
    end = (addr + 4 + ((hw1 >> 7) & 0xF) * 2) & 0xFFFFFFFF
    low = (hw2 & 0x7FE) | (hw2 >> 11 & 1)               # label[10:1], label[0]
    if not hw2 & 0x2000:                                # BFL : label sur 18 bits
        label = _signed((hw1 & 0x7F) << 11 | low, 18)
        op, link, t16 = "bfl", True, False
    elif not hw1 & 0x40:                                # BFCSEL : label sur 12 bits
        label = _signed((hw1 & 1) << 11 | low, 12)
        op, link, t16 = "bfcsel", False, not hw1 & 2    # bit T : instruction remplacée de 4 octets
    elif hw1 & 0x60 == 0x40:                            # BF : label sur 16 bits
        label = _signed((hw1 & 0x1F) << 11 | low, 16)
        op, link, t16 = "bf", False, False
    elif hw2 & 0x1FFE == 0:                             # BFX / BFLX Rn
        op = "bflx" if hw1 & 0x10 else "bfx"
        info = BranchFuture(end, None, op == "bflx", True)
        return op, info, f"{op} {end:#x}, {_reg(hw1 & 0xF)}"
    else:
        return None
    jump = (addr + 4 + label * 2) & 0xFFFFFFFF
    info = BranchFuture(end, jump, link, bool(t16))
    if op == "bfcsel":
        cond = ("eq", "ne", "hs", "lo", "mi", "pl", "vs", "vc",
                "hi", "ls", "ge", "lt", "gt", "le", "al", "nv")[(hw1 >> 2) & 0xF]
        return op, info, f"bfcsel {end:#x}, {jump:#x}, {end + (2 if t16 else 4):#x}, {cond}"
    return op, info, f"{op} {end:#x}, {jump:#x}"


#: Tag_CPU_arch (attributs ARM de l'ELF) des architectures ARMv8-M
ARCH_V8M_BASE, ARCH_V8M_MAIN, ARCH_V81M_MAIN = 16, 17, 21


def elf_cpu_arch(elf) -> int | None:
    """Tag_CPU_arch de la section .ARM.attributes (10 : v7, 13 : v7E-M, 17 : v8-M, 21 :
    v8.1-M), None sans attributs."""
    sec = elf.get_section_by_name(".ARM.attributes")
    if sec is None:
        return None
    try:
        for sub in sec.iter_subsections():
            for ss in sub.iter_subsubsections():
                for a in ss.iter_attributes():
                    if a.tag == "TAG_CPU_ARCH":
                        return int(a.value)
    except Exception:  # noqa: BLE001 - attributs illisibles : architecture inconnue
        return None
    return None


def is_thumb32(hw1: int) -> bool:
    """Premier demi-mot d'une instruction Thumb de 32 bits (0b11101, 0b11110, 0b11111)."""
    return (hw1 >> 11) in (0x1D, 0x1E, 0x1F)


def _reg(n: int) -> str:
    return ("sp", "lr", "pc")[n - 13] if n >= 13 else f"r{n}"


def decode_v8m(addr: int, code: bytes) -> "Instr | None":
    """Instructions ARMv8-M / v8.1-M que capstone 5 ne décode pas (ou mal) ; None sinon."""
    if len(code) < 2:
        return None
    hw1 = int.from_bytes(code[:2], "little")
    if not is_thumb32(hw1):
        if hw1 & 0xFF87 == 0x4704:                      # BXNS Rm
            rm = (hw1 >> 3) & 0xF
            return Instr(addr, 2, INDIRECT, None, False, False, rm == 14, f"bxns {_reg(rm)}", "bxns")
        if hw1 & 0xFF87 == 0x4784:                      # BLXNS Rm
            rm = (hw1 >> 3) & 0xF
            return Instr(addr, 2, INDIRECT, None, False, True, False, f"blxns {_reg(rm)}", "blxns")
        return None
    if len(code) < 4:
        return None
    hw2 = int.from_bytes(code[2:4], "little")
    if hw1 == 0xE89F:                                   # CLRM {registres}
        return Instr(addr, 4, NORMAL, None, False, False, False, f"clrm #{hw2:#06x}", "clrm")
    if hw1 & 0xF800 != 0xF000 or hw2 & 0xD000 != 0xC000:
        return None                                     # pas l'espace de BLX (imm) : LOB / BF
    if hw1 & 0x0780:                                    # boff ≠ 0 : BF, BFX, BFL, BFLX, BFCSEL
        bf = branch_future(addr, hw1, hw2)
        if bf is None:
            return Instr(addr, 4, NORMAL, None, False, False, False,
                         f".inst.w {hw1:#06x}{hw2:04x} (branch future)", "bf")
        op, info, text = bf
        # instruction ordinaire, sauf pour une trace qui suit les branch future (TRCIDR0.BF)
        return Instr(addr, 4, NORMAL, None, False, False, False, text, op, bf=info)
    rn = hw1 & 0xF
    imm = ((hw2 >> 1) & 0x3FF) << 2 | ((hw2 >> 11) & 1) << 1
    if hw2 & 0xF001 == 0xC001:
        if rn == 0xF:                                   # LE, LETP, LE sans LR (inconditionnel)
            kind = (hw1 >> 4) & 0x3
            op = ("le", "letp", "le", "le")[kind]
            target = (addr + 4 - imm) & 0xFFFFFFFF
            return Instr(addr, 4, DIRECT, target, kind != 2, False, False,
                         f"{op} {'lr, ' if kind != 2 else ''}#{target:#x}", op)
        tp = not hw1 & 0x40                             # WLSTP.<taille> / WLS
        op = "wlstp" if tp else "wls"
        target = (addr + 4 + imm) & 0xFFFFFFFF
        return Instr(addr, 4, DIRECT, target, True, False, False, f"{op} lr, {_reg(rn)}, #{target:#x}", op)
    if hw2 & 0xF001 == 0xE001:
        if hw1 == 0xF00F:
            return Instr(addr, 4, NORMAL, None, False, False, False, "lctp", "lctp")
        op = "dls" if hw1 & 0x40 else "dlstp"
        return Instr(addr, 4, NORMAL, None, False, False, False, f"{op} lr, {_reg(rn)}", op)
    return Instr(addr, 4, NORMAL, None, False, False, False, f".inst.w {hw1:#06x}{hw2:04x}", "")



class CodeImage:
    """Mémoire en lecture seule des segments PT_LOAD exécutables (et données) de l'ELF."""

    def __init__(self, elf_path: str, extra=()):
        """`extra` : autres ELF [(chemin, décalage)] dont le code s'ajoute à l'image
        (bootloader, image non sécurisée : `Session.add_symbols`)."""
        if capstone is None:
            raise RuntimeError("le module capstone est requis : pip install capstone")
        self.path = elf_path
        self.segments: list[tuple[int, bytes]] = []
        self.arch: int | None = None              # Tag_CPU_arch (v8-M : décodage complété)
        ends: dict[int, int] = {}                 # fonctions : début → fin (alias fusionnés)
        marks: list[tuple[int, str]] = []         # symboles de correspondance : t, a ou d
        for path, offset in [(elf_path, 0)] + list(extra):
            with open(path, "rb") as fh:
                elf = ELFFile(fh)
                if self.arch is None:
                    self.arch = elf_cpu_arch(elf)
                for seg in elf.iter_segments():
                    if seg["p_type"] == "PT_LOAD" and seg["p_filesz"]:
                        self.segments.append((seg["p_vaddr"] + offset, seg.data()))
                symtab = elf.get_section_by_name(".symtab")
                for sym in symtab.iter_symbols() if symtab is not None else ():
                    addr, name = (sym["st_value"] + offset) & ~1, sym.name
                    if sym["st_info"]["type"] == "STT_FUNC" and sym["st_size"]:
                        ends[addr] = max(ends.get(addr, 0), addr + sym["st_size"])
                    elif name[:2] in ("$t", "$a", "$d") and (len(name) == 2 or name[2] == "."):
                        marks.append((addr, name[1]))
        self.segments.sort()
        self._init_disasm(ends, marks)

    @classmethod
    def from_segments(cls, segments: list[tuple[int, bytes]], name: str = "mémoire",
                      arch: int | None = None) -> "CodeImage":
        """Image faite de copies de la mémoire de la cible [(adresse, octets)] : décoder une
        trace quand l'ELF ne correspond pas au code exécuté (autre build flashé, code généré
        à l'exécution). Sans table des symboles, pas de balayage des blocs IT : chaque
        instruction est décodée seule (une instruction conditionnée par un IT paraît
        inconditionnelle)."""
        if capstone is None:
            raise RuntimeError("le module capstone est requis : pip install capstone")
        img = cls.__new__(cls)
        img.path = name
        img.arch = arch
        img.segments = sorted((base, bytes(data)) for base, data in segments)
        img._init_disasm({}, [])
        return img

    @property
    def v8m(self) -> bool:
        """Image ARMv8-M (M23, M33, M55, M85) : SG, BXNS… (mode V8 de capstone) et décodage
        complété (`decode_v8m`)."""
        return self.arch is not None and self.arch >= ARCH_V8M_BASE

    def _init_disasm(self, ends: dict[int, int], marks: list[tuple[int, str]]) -> None:
        mode = capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS
        if self.v8m:
            mode |= capstone.CS_MODE_V8
        self.cs = capstone.Cs(capstone.CS_ARCH_ARM, mode)
        self.cs.detail = True
        self._cache: dict[int, Instr | None] = {}
        self._funcs = sorted(ends.items())
        self._func_starts = [a for a, _ in self._funcs]
        marks.sort()
        self._marks = marks
        self._mark_addrs = [a for a, _ in marks]
        self._swept: set[int] = set()
        self._it: dict[int, Instr] = {}           # instructions couvertes par un IT
        # décodage (fil ETM) et vues (thread GUI, précalcul de la couverture) se partagent
        # l'image : capstone n'est pas réentrant, et un balayage en cours n'est pas fini
        self._lock = threading.Lock()

    def read(self, addr: int, n: int) -> bytes | None:
        for base, data in self.segments:
            if base <= addr and addr + n <= base + len(data):
                return data[addr - base:addr - base + n]
        return None

    def contains(self, addr: int) -> bool:
        return self.read(addr, 2) is not None

    def instr(self, addr: int) -> Instr | None:
        """Instruction à `addr` (bit Thumb ignoré), ou None si hors image / indécodable."""
        addr &= ~1
        try:
            return self._cache[addr]
        except KeyError:
            pass
        with self._lock:
            if addr in self._cache:
                return self._cache[addr]
            self._sweep_function(addr)
            info = self._it.get(addr)
            if info is None:
                code = self.read(addr, 4) or self.read(addr, 2)
                if code is not None:
                    info = self._decode(addr, code)
            self._cache[addr] = info
            return info

    def _decode(self, addr: int, code: bytes) -> Instr | None:
        """Une instruction hors bloc IT : en v8-M, `decode_v8m` d'abord (capstone 5 lit BXNS
        comme BX et ignore les boucles à faible coût), puis capstone, puis la taille d'après
        l'encodage ; en v7-M / v6-M, capstone seul (rien de changé)."""
        if self.v8m:
            info = decode_v8m(addr, code)
            if info is not None:
                return info
        for ins in self.cs.disasm(code, addr, 1):
            return _classify(ins)
        if self.v8m:                     # Helium, CSEL… : instruction ordinaire
            hw1 = int.from_bytes(code[:2], "little")
            if is_thumb32(hw1) and len(code) >= 4:
                text = f".inst.w {hw1:#06x}{int.from_bytes(code[2:4], 'little'):04x}"
                return Instr(addr, 4, NORMAL, None, False, False, False, text, "")
            return Instr(addr, 2, NORMAL, None, False, False, False, f".inst.n {hw1:#06x}", "")
        return None

    def _sweep_function(self, addr: int) -> None:
        """Balaie une fois la fonction qui contient `addr` : condition réelle des
        instructions placées dans un bloc IT."""
        i = bisect.bisect_right(self._func_starts, addr) - 1
        if i < 0:
            return
        start, end = self._funcs[i]
        if not start <= addr < end or start in self._swept:
            return
        self._swept.add(start)
        for a, b in self._code_runs(start, end):
            code = self.read(a, b - a)
            if not code:
                continue
            left = 0
            off = 0
            while off < len(code):
                for ins in self.cs.disasm(code[off:], a + off):
                    if left:
                        self._it[ins.address] = _classify(ins)
                    left = len(ins.mnemonic) - 1 if ins.id == cs_arm.ARM_INS_IT else max(0, left - 1)
                    off = ins.address + ins.size - a
                if off + 2 > len(code):
                    break
                # capstone s'arrête à la première instruction qu'il ne lit pas (v8.1-M, Helium)
                hw1 = int.from_bytes(code[off:off + 2], "little")
                off += 4 if is_thumb32(hw1) else 2
                left = 0

    def _code_runs(self, start: int, end: int) -> list[tuple[int, int]]:
        """Plages de code de [start, end) : sans les zones de données (`$d` … `$t`)."""
        j = bisect.bisect_right(self._mark_addrs, start) - 1
        data = j >= 0 and self._marks[j][1] == "d"
        runs, cur = [], start
        for a, kind in self._marks[j + 1:]:
            if a >= end:
                break
            if kind == "d" and not data:
                if a > cur:
                    runs.append((cur, a))
                data = True
            elif kind != "d" and data:
                cur, data = a, False
        if not data and end > cur:
            runs.append((cur, end))
        return runs


def _classify(ins) -> Instr:
    """Classement d'après les groupes capstone (pas d'après le mnémonique : `bic` commence
    aussi par « b »).
    - direct : groupe `branch_relative` (B, B<c>, BL, CBZ, CBNZ), cible = opérande immédiat ;
    - indirect : groupe `jump`/`call` ou écriture de PC sans être relatif (BX, BLX Rm,
      POP {…, PC}, LDR PC, TBB/TBH, MOV PC…) : la cible n'est connue que par la trace."""
    groups = set(ins.groups)
    op = ins.insn_name() or ins.mnemonic.split(".")[0]   # sans condition : `bxeq` → `bx`
    ops = ins.operands
    writes_pc = cs_arm.ARM_REG_PC in ins.regs_write or any(
        op.type == cs_arm.ARM_OP_REG and op.reg == cs_arm.ARM_REG_PC and op.access & capstone.CS_AC_WRITE
        for op in ops)
    call = capstone.CS_GRP_CALL in groups
    cond = ins.cc not in (cs_arm.ARM_CC_AL, cs_arm.ARM_CC_INVALID) or op in ("cbz", "cbnz")
    kind, target, ret = NORMAL, None, False
    if capstone.CS_GRP_BRANCH_RELATIVE in groups:
        imm = [op.imm for op in ops if op.type == cs_arm.ARM_OP_IMM]
        kind, target = DIRECT, imm[-1] & 0xFFFFFFFF
    elif capstone.CS_GRP_JUMP in groups or call or writes_pc:
        kind = INDIRECT
        if op == "bx" and ops and ops[0].type == cs_arm.ARM_OP_REG and ops[0].reg == cs_arm.ARM_REG_LR:
            ret = True
        elif op in ("pop", "ldm", "ldmia") and writes_pc:
            ret = True
    return Instr(ins.address, ins.size, kind, target, cond, call, ret,
                 f"{ins.mnemonic} {ins.op_str}".strip(), op, isb=op == "isb")
