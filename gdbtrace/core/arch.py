"""Architecture de la cible, d'après l'ELF : Cortex-M (ARM), RISC-V 32 bits, ou programme de
l'hôte. Ce qui en dépend : le QEMU qui l'émule (`qemu_for`), les registres montrés d'office,
et ce qui ne s'applique qu'au Cortex-M (SVD des puces ST, ITM, SWO, ETM, MTB, MPU, CoreSight,
TrustZone, SysTick, reset par la table des vecteurs).

RISC-V sous QEMU (`virt`, `-bios none`) : l'ELF est chargé par QEMU, le cœur part de la ROM de
reset (0x1000), qui saute à 0x80000000 ; registres de contrôle (CSR) lus par gdb ; fautes
d'après mcause / mepc / mtval (core/fault_riscv.py) ; trace simulée depuis le journal de QEMU
(trace/riscv_trace.py)."""
from __future__ import annotations

CORTEX_M, RISCV32, RISCV64, NATIVE = "cortex-m", "riscv32", "riscv64", "natif"

#: registres de la vue Registres, dans l'ordre (noms de gdb)
RISCV_CORE = ["pc", "ra", "sp", "gp", "tp", "t0", "t1", "t2", "fp", "s1", "a0", "a1", "a2", "a3",
              "a4", "a5", "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9", "s10", "s11",
              "t3", "t4", "t5", "t6"]
#: registres de contrôle et d'état (CSR) du mode machine, groupe CSR de la vue Registres
RISCV_CSR = ["mstatus", "misa", "mie", "mip", "mtvec", "mscratch", "mepc", "mcause", "mtval",
             "mhartid", "mcycle", "minstret"]


def elf_arch(path: str) -> str:
    """Architecture d'un ELF : `cortex-m`, `riscv32`, `riscv64` ou `natif` (tout autre)."""
    from elftools.elf.elffile import ELFFile
    with open(path, "rb") as fh:
        f = ELFFile(fh)
        machine = f["e_machine"]
        if machine == "EM_ARM":
            return CORTEX_M
        if machine == "EM_RISCV":
            return RISCV32 if f.elfclass == 32 else RISCV64
    return NATIVE


def is_riscv(arch: str | None) -> bool:
    return bool(arch) and arch.startswith("riscv")


def elf_is_riscv(path: str) -> bool:
    """ELF RISC-V (illisible : non)."""
    try:
        return is_riscv(elf_arch(path))
    except Exception:  # noqa: BLE001 - fichier absent ou illisible
        return False


def elf_entry(path: str) -> int:
    """Point d'entrée de l'ELF (reset d'un RISC-V : pc à l'entrée, pas de table de vecteurs)."""
    from elftools.elf.elffile import ELFFile
    with open(path, "rb") as fh:
        return ELFFile(fh)["e_entry"]


#: options propres au Cortex-M (ITM, SWO, ETM, MTB, DWT, Unicorn en Thumb, ST-LINK), refusées
#: pour un ELF RISC-V par `validate()` : (destination argparse, nom de l'option)
CORTEX_M_ONLY = (("swo_config", "--swo-config"), ("etm_config", "--etm-config"),
                 ("mtb", "--mtb"), ("mtb_sim", "--mtb-sim"), ("var_trace", "--var-trace"),
                 ("replay", "--replay"), ("stlink", "--stlink"), ("core", "--core"),
                 ("device", "--device"))


def cortex_m_options(args) -> list[str]:
    """Options propres au Cortex-M données dans `args` (None, False et liste vide : absentes)."""
    def given(v) -> bool:
        return not (v is None or v is False or (isinstance(v, list) and not v))
    return [name for dest, name in CORTEX_M_ONLY if given(getattr(args, dest, None))]


def qemu_for(arch: str) -> tuple[str, str, list[str]]:
    """(exécutable QEMU, machine par défaut, options en plus) pour une architecture."""
    if arch == RISCV32:
        return "qemu-system-riscv32", "virt", ["-bios", "none"]
    if arch == RISCV64:
        return "qemu-system-riscv64", "virt", ["-bios", "none"]
    return "qemu-system-arm", "mps2-an385", []


#: mcause : exceptions (bit 31 à 0) et interruptions (bit 31 à 1) du mode machine
EXCEPTIONS = {
    0: "instruction mal alignée", 1: "faute d'accès en lecture d'instruction",
    2: "instruction illégale", 3: "point d'arrêt (ebreak)", 4: "chargement mal aligné",
    5: "faute d'accès en chargement", 6: "rangement ou AMO mal aligné",
    7: "faute d'accès en rangement ou AMO", 8: "ecall depuis le mode U", 9: "ecall depuis le mode S",
    11: "ecall depuis le mode M", 12: "faute de page d'instruction", 13: "faute de page en chargement",
    15: "faute de page en rangement",
}
INTERRUPTS = {1: "interruption logicielle S", 3: "interruption logicielle M", 5: "minuterie S",
              7: "minuterie M", 9: "interruption externe S", 11: "interruption externe M"}


def cause_name(mcause: int, xlen: int = 32) -> str:
    """mcause en clair : « minuterie M », « instruction illégale »…"""
    interrupt = mcause >> (xlen - 1) & 1
    code = mcause & ((1 << (xlen - 1)) - 1)
    table = INTERRUPTS if interrupt else EXCEPTIONS
    return table.get(code, f"{'interruption' if interrupt else 'exception'} {code}")


def decode_misa(v: int, xlen: int = 32) -> str:
    """misa : largeur et extensions (« RV32 IMAC »)."""
    mxl = v >> (xlen - 2) & 3
    width = {1: "RV32", 2: "RV64", 3: "RV128"}.get(mxl, "RV?")
    return f"{width} " + "".join(chr(ord("A") + i) for i in range(26) if v >> i & 1)


def decode_mtvec(v: int) -> str:
    """mtvec : mode (direct, vectorisé) ; l'adresse du gestionnaire est `v & ~3`."""
    return {0: "direct", 1: "vectorisé"}.get(v & 3, "mode réservé")


PRIV = {0: "U (utilisateur)", 1: "S (superviseur)", 3: "M (machine)"}


def decode_mstatus(v: int) -> str:
    """mstatus : MIE, MPIE, MPP (mode précédent), FS."""
    mpp = {0: "U", 1: "S", 3: "M"}.get(v >> 11 & 3, "?")
    parts = ["MIE" if v >> 3 & 1 else "mie", "MPIE" if v >> 7 & 1 else "mpie", f"MPP={mpp}"]
    fs = v >> 13 & 3
    if fs:
        parts.append(f"FS={('off', 'initial', 'clean', 'dirty')[fs]}")
    return " ".join(parts)
