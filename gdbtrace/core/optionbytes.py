"""Option bytes des STM32 (F0, F1, G0, L0, L4, F4, F7) : lecture décodée et écriture sûre (F1, L0 et
L4 : lecture).

Puce reconnue par DBGMCU_IDCODE (0x40015800 sur un Cortex-M0/M0+, 0xE0042000 au-delà). Champs
et séquences d'après les manuels de référence de ST : RM0091 (F0 : FLASH_OBR, FLASH_WRPR, zone
0x1FFFF800 effacée puis reprogrammée par demi-mots, complément écrit par le matériel), RM0454
(G0x0 : FLASH_OPTR, WRP1AR/BR, OPTSTRT), RM0351 (L47x/L48x/L49x/L4Ax : FLASH_OPTR, PCROPxSR/ER,
WRPxAR/BR des deux banques), RM0377 (L0x1 : FLASH_OPTR, FLASH_WRPROT1/2), RM0008 et PM0075 (F1 :
FLASH_OBR, FLASH_WRPR ; RDP sans niveaux) ; ces trois-là lus seulement, l'écriture n'a été essayée
sur aucune carte), RM0390 (F446) et RM0385 (F74x/F75x) : FLASH_OPTCR
(+ OPTCR1 du F7, adresses de démarrage), OPTSTRT.

Écriture **sûre** : seulement les champs réversibles (BOR, chiens de garde, nRST_*,
démarrage, protection en écriture, octets libres du F0) ; le niveau de protection en lecture
(RDP) n'est jamais changé — passer au niveau 1 puis revenir au 0 efface la flash, le niveau 2
est irréversible — et une puce qui n'est pas au niveau 0 refuse toute écriture. Le mode PCROP
du F4 (SPRMOD) n'est pas touché, ni la double banque du G0. La STM32N6 n'a pas d'option bytes
(fusibles OTP du BSEC) : dit.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

CPUID = 0xE000ED00
IDCODE_M0 = 0x40015800
IDCODE_M3 = 0xE0042000
IDCODE_N6 = 0x44001000
KEY1, KEY2 = 0x45670123, 0xCDEF89AB
OPTKEY1, OPTKEY2 = 0x08192A3B, 0x4C5D6E7F

Read = Callable[[int], int]
Write = Callable[[int, int], None]


@dataclass(frozen=True)
class Field:
    name: str
    reg: str
    lsb: int
    width: int
    label: str
    values: dict[int, str] | None = None
    safe: bool = True

    def extract(self, regs: dict[str, int]) -> int:
        return regs[self.reg] >> self.lsb & ((1 << self.width) - 1)

    def text(self, v: int) -> str:
        if self.values and v in self.values:
            return self.values[v]
        return f"{v:#x}" if self.width > 4 else str(v)


def _flag(on: str, off: str) -> dict[int, str]:
    return {1: on, 0: off}


RDP_LEVELS = {0xAA: "niveau 0 : pas de protection en lecture", 0xCC: "niveau 2 : protection définitive"}
BOR_F4 = {0: "niveau 3", 1: "niveau 2", 2: "niveau 1", 3: "BOR inactif (POR/PDR seulement)"}


@dataclass
class Family:
    name: str
    flash: int                                   # base des registres FLASH
    regs: dict[str, int]                         # nom → adresse
    fields: list[Field]
    wrp_unit: str = "secteur"


F0 = Family("STM32F0", 0x40022000, {"OBR": 0x4002201C, "WRPR": 0x40022020}, [
    Field("WDG_SW", "OBR", 8, 1, "chien de garde", _flag("logiciel", "matériel (actif au reset)")),
    Field("nRST_STOP", "OBR", 9, 1, "entrée en Stop", _flag("sans reset", "reset")),
    Field("nRST_STDBY", "OBR", 10, 1, "entrée en Standby", _flag("sans reset", "reset")),
    Field("nBOOT0", "OBR", 11, 1, "nBOOT0 (F04x, F09x)"),
    Field("nBOOT1", "OBR", 12, 1, "nBOOT1 (démarrage avec BOOT0 = 1)"),
    Field("VDDA_MONITOR", "OBR", 13, 1, "surveillance de VDDA", _flag("active", "inactive")),
    Field("RAM_PARITY_CHECK", "OBR", 14, 1, "parité de la SRAM", _flag("non vérifiée", "vérifiée")),
    Field("BOOT_SEL", "OBR", 15, 1, "BOOT_SEL (F04x, F09x)"),
    Field("DATA0", "OBR", 16, 8, "octet libre 0"),
    Field("DATA1", "OBR", 24, 8, "octet libre 1"),
    Field("WRP", "WRPR", 0, 32, "protection en écriture (bit à 0 : pages protégées)"),
], wrp_unit="groupe de pages")

G0 = Family("STM32G0", 0x40022000, {"OPTR": 0x40022020, "WRP1AR": 0x4002202C, "WRP1BR": 0x40022030}, [
    Field("nRST_STOP", "OPTR", 13, 1, "entrée en Stop", _flag("sans reset", "reset")),
    Field("nRST_STDBY", "OPTR", 14, 1, "entrée en Standby", _flag("sans reset", "reset")),
    Field("IWDG_SW", "OPTR", 16, 1, "chien de garde indépendant", _flag("logiciel", "matériel")),
    Field("IWDG_STOP", "OPTR", 17, 1, "IWDG en Stop", _flag("compte", "gelé")),
    Field("IWDG_STDBY", "OPTR", 18, 1, "IWDG en Standby", _flag("compte", "gelé")),
    Field("WWDG_SW", "OPTR", 19, 1, "chien de garde fenêtré", _flag("logiciel", "matériel")),
    Field("nSWAP_BANK", "OPTR", 20, 1, "échange des banques (G0B0)", safe=False),
    Field("DUAL_BANK", "OPTR", 21, 1, "double banque (G0B0)", safe=False),
    Field("RAM_PARITY_CHECK", "OPTR", 22, 1, "parité de la SRAM", _flag("non vérifiée", "vérifiée")),
    Field("nBOOT_SEL", "OPTR", 24, 1, "source de BOOT0", _flag("option nBOOT0", "broche BOOT0")),
    Field("nBOOT1", "OPTR", 25, 1, "nBOOT1"),
    Field("nBOOT0", "OPTR", 26, 1, "nBOOT0 (si nBOOT_SEL = 1)"),
    Field("WRP1A_STRT", "WRP1AR", 0, 7, "zone A protégée : première page"),
    Field("WRP1A_END", "WRP1AR", 16, 7, "zone A protégée : dernière page"),
    Field("WRP1B_STRT", "WRP1BR", 0, 7, "zone B protégée : première page"),
    Field("WRP1B_END", "WRP1BR", 16, 7, "zone B protégée : dernière page"),
], wrp_unit="page")

F1 = Family("STM32F1", 0x40022000, {"OBR": 0x4002201C, "WRPR": 0x40022020}, [
    Field("WDG_SW", "OBR", 2, 1, "chien de garde", _flag("logiciel", "matériel (actif au reset)"), safe=False),
    Field("nRST_STOP", "OBR", 3, 1, "entrée en Stop", _flag("sans reset", "reset"), safe=False),
    Field("nRST_STDBY", "OBR", 4, 1, "entrée en Standby", _flag("sans reset", "reset"), safe=False),
    Field("DATA0", "OBR", 10, 8, "octet libre 0", safe=False),
    Field("DATA1", "OBR", 18, 8, "octet libre 1", safe=False),
    Field("WRP", "WRPR", 0, 32, "protection en écriture (bit à 0 : pages protégées)", safe=False),
], wrp_unit="groupe de pages")
#: XL (0x430) : deux banques, un bit de plus
F1_XL = Family("STM32F1", F1.flash, F1.regs, F1.fields[:3] + [
    Field("BFB2", "OBR", 5, 1, "démarrage sur la banque 2", _flag("inactif", "actif"), safe=False)] + F1.fields[3:],
    wrp_unit=F1.wrp_unit)

BOR_L0 = {8: "niveau 1 (~1,8 V)", 9: "niveau 2 (~2,0 V)", 10: "niveau 3 (~2,5 V)", 11: "niveau 4 (~2,7 V)",
          12: "niveau 5 (~3,0 V)", **{n: "BOR inactif" for n in range(8)}}
#: bits que RM0377 ne donne qu'à une catégorie de puces : DEV_ID → champs
L0_ONLY = {0x457: ("nBOOT_SEL", "nBOOT0"), 0x447: ("BFB2", "WRP2")}
L0 = Family("STM32L0", 0x40022000, {"OPTR": 0x4002201C, "WRPROT1": 0x40022020, "WRPROT2": 0x40022080}, [
    Field("WPRMOD", "OPTR", 8, 1, "mode des bits WRP", _flag("PCROP", "protection en écriture"), safe=False),
    Field("BOR_LEV", "OPTR", 16, 4, "seuil du BOR", BOR_L0, safe=False),
    Field("WDG_SW", "OPTR", 20, 1, "chien de garde", _flag("logiciel", "matériel"), safe=False),
    Field("nRST_STOP", "OPTR", 21, 1, "entrée en Stop", _flag("sans reset", "reset"), safe=False),
    Field("nRST_STDBY", "OPTR", 22, 1, "entrée en Standby", _flag("sans reset", "reset"), safe=False),
    Field("BFB2", "OPTR", 23, 1, "démarrage", _flag("mémoire système (banques)", "banque 1"), safe=False),
    Field("nBOOT_SEL", "OPTR", 29, 1, "source de BOOT0", _flag("option nBOOT0", "broche BOOT0"), safe=False),
    Field("nBOOT0", "OPTR", 30, 1, "nBOOT0 (si nBOOT_SEL = 1)", safe=False),
    Field("nBOOT1", "OPTR", 31, 1, "nBOOT1 (démarrage avec BOOT0 = 1)", safe=False),
    Field("WRP", "WRPROT1", 0, 32, "protection par secteur de 4 Ko (bit à 1 : protégé, inversé en PCROP)", safe=False),
    Field("WRP2", "WRPROT2", 0, 16, "protection des secteurs 32 à 47", safe=False),
], wrp_unit="secteur")

BOR_L4 = {0: "niveau 0 (~1,7 V)", 1: "niveau 1 (~2,0 V)", 2: "niveau 2 (~2,2 V)", 3: "niveau 3 (~2,5 V)",
          4: "niveau 4 (~2,8 V)"}


def _l4_zones() -> list[Field]:
    """Zones protégées des deux banques : PCROP (doubles mots) et WRP A et B (pages de 2 Ko)."""
    out = []
    for b in "12":
        out.append(Field(f"PCROP{b}_STRT", f"PCROP{b}SR", 0, 16, f"banque {b}, PCROP : premier double mot", safe=False))
        out.append(Field(f"PCROP{b}_END", f"PCROP{b}ER", 0, 16, f"banque {b}, PCROP : dernier double mot", safe=False))
        for z in "AB":
            out.append(Field(f"WRP{b}{z}_STRT", f"WRP{b}{z}R", 0, 8,
                             f"banque {b}, zone {z} protégée : première page", safe=False))
            out.append(Field(f"WRP{b}{z}_END", f"WRP{b}{z}R", 16, 8,
                             f"banque {b}, zone {z} protégée : dernière page", safe=False))
    return out


L4 = Family("STM32L4", 0x40022000, {
    "OPTR": 0x40022020, "PCROP1SR": 0x40022024, "PCROP1ER": 0x40022028, "WRP1AR": 0x4002202C,
    "WRP1BR": 0x40022030, "PCROP2SR": 0x40022044, "PCROP2ER": 0x40022048, "WRP2AR": 0x4002204C,
    "WRP2BR": 0x40022050}, [
    Field("BOR_LEV", "OPTR", 8, 3, "seuil du BOR", BOR_L4, safe=False),
    Field("nRST_STOP", "OPTR", 12, 1, "entrée en Stop", _flag("sans reset", "reset"), safe=False),
    Field("nRST_STDBY", "OPTR", 13, 1, "entrée en Standby", _flag("sans reset", "reset"), safe=False),
    Field("nRST_SHDW", "OPTR", 14, 1, "entrée en Shutdown", _flag("sans reset", "reset"), safe=False),
    Field("IWDG_SW", "OPTR", 16, 1, "chien de garde indépendant", _flag("logiciel", "matériel"), safe=False),
    Field("IWDG_STOP", "OPTR", 17, 1, "IWDG en Stop", _flag("compte", "gelé"), safe=False),
    Field("IWDG_STDBY", "OPTR", 18, 1, "IWDG en Standby", _flag("compte", "gelé"), safe=False),
    Field("WWDG_SW", "OPTR", 19, 1, "chien de garde fenêtré", _flag("logiciel", "matériel"), safe=False),
    Field("BFB2", "OPTR", 20, 1, "démarrage sur la banque 2", _flag("actif", "inactif"), safe=False),
    Field("DUALBANK", "OPTR", 21, 1, "double banque (puces de 256 et 512 Ko)", safe=False),
    Field("nBOOT1", "OPTR", 23, 1, "nBOOT1 (démarrage avec BOOT0 = 1)", safe=False),
    Field("SRAM2_PE", "OPTR", 24, 1, "parité de la SRAM2", _flag("non vérifiée", "vérifiée"), safe=False),
    Field("SRAM2_RST", "OPTR", 25, 1, "SRAM2 au reset", _flag("gardée", "effacée"), safe=False),
    Field("nSWBOOT0", "OPTR", 26, 1, "source de BOOT0 (L49x, L4Ax ; réservé sinon)", safe=False),
    Field("nBOOT0", "OPTR", 27, 1, "nBOOT0 (L49x, L4Ax ; réservé sinon)", safe=False),
] + _l4_zones(), wrp_unit="page")

F4 = Family("STM32F4", 0x40023C00, {"OPTCR": 0x40023C14}, [
    Field("BOR_LEV", "OPTCR", 2, 2, "seuil du BOR", BOR_F4),
    Field("WDG_SW", "OPTCR", 5, 1, "chien de garde", _flag("logiciel", "matériel")),
    Field("nRST_STOP", "OPTCR", 6, 1, "entrée en Stop", _flag("sans reset", "reset")),
    Field("nRST_STDBY", "OPTCR", 7, 1, "entrée en Standby", _flag("sans reset", "reset")),
    Field("nWRP", "OPTCR", 16, 8, "protection en écriture (bit à 0 : secteur protégé)"),
    Field("SPRMOD", "OPTCR", 31, 1, "mode des bits nWRP", _flag("PCROP", "protection en écriture"), safe=False),
])

F7 = Family("STM32F7", 0x40023C00, {"OPTCR": 0x40023C14, "OPTCR1": 0x40023C18}, [
    Field("BOR_LEV", "OPTCR", 2, 2, "seuil du BOR", BOR_F4),
    Field("WWDG_SW", "OPTCR", 4, 1, "chien de garde fenêtré", _flag("logiciel", "matériel")),
    Field("IWDG_SW", "OPTCR", 5, 1, "chien de garde indépendant", _flag("logiciel", "matériel")),
    Field("nRST_STOP", "OPTCR", 6, 1, "entrée en Stop", _flag("sans reset", "reset")),
    Field("nRST_STDBY", "OPTCR", 7, 1, "entrée en Standby", _flag("sans reset", "reset")),
    Field("nWRP", "OPTCR", 16, 8, "protection en écriture (bit à 0 : secteur protégé)"),
    Field("IWDG_STDBY", "OPTCR", 30, 1, "IWDG en Standby", _flag("compte", "gelé")),
    Field("IWDG_STOP", "OPTCR", 31, 1, "IWDG en Stop", _flag("compte", "gelé")),
    Field("BOOT_ADD0", "OPTCR1", 0, 16, "adresse de démarrage (BOOT0 = 0), × 16 Ko"),
    Field("BOOT_ADD1", "OPTCR1", 16, 16, "adresse de démarrage (BOOT0 = 1), × 16 Ko"),
])

#: DEV_ID (DBGMCU_IDCODE[11:0]) → famille ; les autres puces : non prises en charge, dit
DEV_IDS = {0x440: F0, 0x442: F0, 0x444: F0, 0x445: F0, 0x448: F0,
           0x460: G0, 0x456: G0, 0x466: G0,
           0x410: F1, 0x412: F1, 0x414: F1, 0x418: F1, 0x420: F1, 0x428: F1, 0x430: F1_XL,
           0x417: L0, 0x425: L0, 0x447: L0, 0x457: L0,
           0x415: L4, 0x461: L4,
           0x421: F4,
           0x449: F7, 0x452: F7}
SUPPORTED = "F0, F1, G0, L0x1, L47x à L4Ax, F446, F74x/F75x"
N6_DEV_ID = 0x486


@dataclass
class OptionValue:
    field: Field
    value: int

    @property
    def text(self) -> str:
        return self.field.text(self.value)


@dataclass
class OptionBytes:
    family: str | None
    dev_id: int | None = None
    rdp: int | None = None                        # octet RDP (0xAA, 0xCC, autre)
    level: int | None = None                      # niveau chargé (F0 : RDPRT), sinon d'après rdp
    regs: dict[str, int] = field(default_factory=dict)
    values: list[OptionValue] = field(default_factory=list)
    note: str = ""

    @property
    def rdp_level(self) -> int | None:
        if self.level is not None:
            return self.level
        if self.rdp is None:
            return None
        return 0 if self.rdp == 0xAA else 2 if self.rdp == 0xCC else 1

    def get(self, name: str) -> int:
        return next(v.value for v in self.values if v.field.name == name)

    def summary(self) -> str:
        if self.family is None:
            return self.note or "puce sans option bytes reconnus"
        lvl = self.rdp_level
        rdp = {0: RDP_LEVELS[0xAA], 2: RDP_LEVELS[0xCC]}.get(lvl, "niveau 1 : flash protégée en lecture")
        byte = f"{self.rdp:#04x}" if self.rdp is not None else "?"
        text = f"{self.family} (DEV_ID {self.dev_id:#05x}) : RDP {byte}, {rdp}"
        if lvl != 0:
            text += " — écriture des option bytes refusée hors du niveau 0"
        return text + (f" — {self.note}" if self.note else "")

    def rows(self) -> list[tuple[str, list[tuple[str, str, str]]]]:
        """Sections (nom, [(champ, valeur, détail)]) : onglet Option bytes, puce."""
        lvl = self.rdp_level
        prot = [("RDP", f"{self.rdp:#04x}" if self.rdp is not None else "?",
                 {0: RDP_LEVELS[0xAA], 2: RDP_LEVELS[0xCC]}.get(lvl, "niveau 1 : flash protégée en lecture"))]
        user = []
        for v in self.values:
            detail = v.field.label + ("" if v.field.safe else " (non modifiable ici)")
            value = v.text
            if v.field.name.startswith("BOOT_ADD"):
                value = f"{v.value:#06x} → {(v.value << 14) & 0x3FFFFFFF:#010x}"
            elif v.field.width > 1 and v.field.values is None:
                value = f"{v.value:#x}"
            if v.field.name in ("WRP", "nWRP"):
                prot.append((v.field.name, value, f"{detail} ; protégés : {self.protected() or 'aucun'}"))
            elif v.field.name.startswith(("WRP1", "WRP2", "PCROP")):
                prot.append((v.field.name, value, detail))
            else:
                user.append((v.field.name, value, detail))
        return [("Protection", prot), ("Utilisateur", user)]

    def protected(self) -> str:
        """Unités protégées en écriture, en clair."""
        if self.family == "STM32L0":
            names = [n for n in ("WRP", "WRP2") if any(v.field.name == n for v in self.values)]
            v = sum(self.get(n) << 32 * i for i, n in enumerate(names))
            if self.get("WPRMOD"):
                v = ~v                      # PCROP : un bit à 0 interdit la lecture et l'écriture
            return ", ".join(str(i) for i in range(48 if "WRP2" in names else 32) if v >> i & 1)
        if self.family in ("STM32F0", "STM32F1", "STM32F4", "STM32F7"):
            name = "WRP" if self.family in ("STM32F0", "STM32F1") else "nWRP"
            v = self.get(name)
            width = 32 if name == "WRP" else 8
            prot = [str(i) for i in range(width) if not v >> i & 1]
            return ", ".join(prot)
        if self.family == "STM32G0":
            out = []
            for z in "AB":
                s, e = self.get(f"WRP1{z}_STRT"), self.get(f"WRP1{z}_END")
                if s <= e:
                    out.append(f"pages {s}-{e}")
            return ", ".join(out)
        if self.family == "STM32L4":
            zones = [(b, self.get(f"WRP{b}{z}_STRT"), self.get(f"WRP{b}{z}_END")) for b in "12" for z in "AB"]
            return ", ".join(f"banque {b} pages {s}-{e}" for b, s, e in zones if s <= e)
        return ""

    def as_dict(self) -> dict:
        return {"famille": self.family, "dev_id": self.dev_id, "rdp": self.rdp, "niveau": self.rdp_level,
                "registres": dict(self.regs), "champs": {v.field.name: v.value for v in self.values},
                "note": self.note}


# ====================================================================== lecture
def detect(read_u32: Read) -> tuple[Family | None, int | None, str]:
    """(famille, DEV_ID, note) d'après CPUID puis DBGMCU_IDCODE."""
    try:
        part = (read_u32(CPUID) >> 4) & 0xFFF
    except Exception:  # noqa: BLE001
        return None, None, "CPUID illisible"
    addrs = {0xC20: IDCODE_M0, 0xC60: IDCODE_M0, 0xD22: IDCODE_N6}
    try:
        dev = read_u32(addrs.get(part, IDCODE_M3)) & 0xFFF
    except Exception:  # noqa: BLE001 - pas de DBGMCU (QEMU) : puce inconnue
        return None, None, "DBGMCU_IDCODE illisible : pas une puce STM32 (QEMU ?)"
    if dev == 0:
        return None, None, "DBGMCU_IDCODE lu à 0 : pas une puce STM32 (QEMU ?)"
    if dev == N6_DEV_ID:
        return None, dev, "STM32N6 : pas d'option bytes (fusibles OTP du BSEC, non pris en charge)"
    fam = DEV_IDS.get(dev)
    if fam is None:
        return None, dev, f"puce DEV_ID {dev:#05x} : option bytes non pris en charge ({SUPPORTED})"
    return fam, dev, ""


def read_option_bytes(read_u32: Read) -> OptionBytes:
    fam, dev, note = detect(read_u32)
    if fam is None:
        return OptionBytes(None, dev, note=note)
    others = {n for names in L0_ONLY.values() for n in names} - set(L0_ONLY.get(dev, ())) if fam is L0 else set()
    fields = [f for f in fam.fields if f.name not in others]     # sans ceux d'une autre catégorie
    regs = {name: read_u32(addr) for name, addr in fam.regs.items() if any(f.reg == name for f in fields)}
    ob = OptionBytes(fam.name, dev, regs=regs)
    if fam is F0:
        rdprt = regs["OBR"] >> 1 & 3                    # niveau chargé ; l'octet RDP lui-même
        ob.level = {0: 0, 1: 1, 3: 2}.get(rdprt, 1)     # est dans la zone des option bytes
        try:
            ob.rdp = read_u32(0x1FFFF800) & 0xFF
        except Exception:  # noqa: BLE001 - zone illisible : niveau seulement
            ob.rdp = None
        if regs["OBR"] & 1:
            ob.note = "OPTERR : option bytes incohérents (complément faux) au dernier chargement"
    elif fam.name == "STM32F1":                         # un seul niveau, et 0xA5 pour aucun
        ob.level = regs["OBR"] >> 1 & 1
        try:
            ob.rdp = read_u32(0x1FFFF800) & 0xFF
        except Exception:  # noqa: BLE001 - zone illisible : niveau seulement
            ob.rdp = None
        if regs["OBR"] & 1:
            ob.note = "OPTERR : option bytes incohérents (complément faux) au dernier chargement"
    elif fam in (G0, L0, L4):
        ob.rdp = regs["OPTR"] & 0xFF
    else:
        ob.rdp = regs["OPTCR"] >> 8 & 0xFF
    ob.values = [OptionValue(f, f.extract(regs)) for f in fields]
    return ob


# ====================================================================== écriture sûre
class OptionBytesError(RuntimeError):
    pass


def _wait(read_u32: Read, sr: int, busy: int, timeout: float = 2.0, sleep=time.sleep) -> int:
    t0 = time.monotonic()
    while True:
        v = read_u32(sr)
        if not v & busy:
            return v
        if time.monotonic() - t0 > timeout:
            raise OptionBytesError("contrôleur de flash occupé (BSY) : délai dépassé")
        sleep(0.005)


def plan_values(ob: OptionBytes, fam: Family, changes: dict[str, int]) -> dict[str, int]:
    """Registres d'options après `changes` (champs sûrs seulement, valeurs contrôlées)."""
    if ob.rdp_level != 0:
        raise OptionBytesError(f"protection en lecture de niveau {ob.rdp_level} : écriture refusée hors du "
                               "niveau 0 (le retour au niveau 0 efface la flash)")
    by_name = {f.name: f for f in fam.fields}
    regs = dict(ob.regs)
    for name, value in changes.items():
        if name.upper() == "RDP":
            raise OptionBytesError("RDP : jamais modifié par GdbTrace (niveau 1 : effacement au retour, "
                                   "niveau 2 : irréversible)")
        f = by_name.get(name)
        if f is None:
            raise OptionBytesError(f"{name} : champ inconnu de {fam.name} ({', '.join(by_name)})")
        if not f.safe:
            raise OptionBytesError(f"{name} : non modifiable ici ({f.label})")
        value = int(value)
        if not 0 <= value < 1 << f.width:
            raise OptionBytesError(f"{name} : {value} hors de [0, {(1 << f.width) - 1}]")
        mask = ((1 << f.width) - 1) << f.lsb
        regs[f.reg] = (regs[f.reg] & ~mask) | (value << f.lsb)
    if fam is F4 and ob.get("SPRMOD") and ("nWRP" in changes):
        raise OptionBytesError("SPRMOD = 1 (PCROP) : les bits nWRP ne se modifient pas ici")
    return regs


def write_option_bytes(read_u32: Read, write_u32: Write, changes: dict[str, int],
                       write_u16: Write | None = None, sleep=time.sleep) -> OptionBytes:
    """Écrit les champs sûrs `changes` (cible arrêtée, niveau RDP 0) ; rend les option bytes
    relus dans les registres (le chargement se fait au reset ou par OBL_LAUNCH : voir
    `launch`)."""
    ob = read_option_bytes(read_u32)
    fam = DEV_IDS.get(ob.dev_id) if ob.family else None
    if fam is None:
        raise OptionBytesError(ob.summary())
    new = plan_values(ob, fam, changes)
    if fam.name in ("STM32F1", "STM32L0", "STM32L4"):
        raise OptionBytesError(f"{fam.name} : option bytes lus seulement, l'écriture n'est pas prise en charge")
    if fam is F0:
        _write_f0(read_u32, write_u32, write_u16 or write_u32, new, sleep)
    elif fam is G0:
        _write_g0(read_u32, write_u32, new, sleep)
    else:
        _write_f47(read_u32, write_u32, fam, new, sleep)
    return read_option_bytes(read_u32)


def _write_f0(read_u32, write_u32, write_u16, new, sleep) -> None:
    base = F0.flash
    keyr, optkeyr, sr, cr = base + 0x04, base + 0x08, base + 0x0C, base + 0x10
    _wait(read_u32, sr, 1, sleep=sleep)
    if read_u32(cr) & 1 << 7:                       # LOCK
        write_u32(keyr, KEY1)
        write_u32(keyr, KEY2)
    if not read_u32(cr) & 1 << 9:                   # OPTWRE
        write_u32(optkeyr, KEY1)
        write_u32(optkeyr, KEY2)
    if not read_u32(cr) & 1 << 9:
        raise OptionBytesError("option bytes du F0 toujours verrouillés (OPTWRE à 0)")
    obr, wrpr = new["OBR"], new["WRPR"]
    halfwords = [0xAA,                              # RDP : niveau 0 (vérifié par plan_values)
                 obr >> 8 & 0xFF, obr >> 16 & 0xFF, obr >> 24 & 0xFF,
                 wrpr & 0xFF, wrpr >> 8 & 0xFF, wrpr >> 16 & 0xFF, wrpr >> 24 & 0xFF]
    write_u32(sr, 0x34)                             # EOP, WRPRTERR, PGERR effacés
    write_u32(cr, read_u32(cr) | 1 << 5)            # OPTER
    write_u32(cr, read_u32(cr) | 1 << 6)            # STRT
    v = _wait(read_u32, sr, 1, sleep=sleep)
    write_u32(cr, read_u32(cr) & ~(1 << 5))
    if v & 0x14:
        raise OptionBytesError(f"effacement des option bytes en erreur (FLASH_SR {v:#x})")
    write_u32(cr, read_u32(cr) | 1 << 4)            # OPTPG
    try:
        for i, byte in enumerate(halfwords):
            write_u32(sr, 0x34)
            write_u16(0x1FFFF800 + 2 * i, byte)     # complément écrit par le matériel
            v = _wait(read_u32, sr, 1, sleep=sleep)
            if v & 0x14:
                raise OptionBytesError(f"programmation de l'option byte {i} en erreur (FLASH_SR {v:#x})")
    finally:
        write_u32(cr, read_u32(cr) & ~(1 << 4))
        write_u32(cr, read_u32(cr) | 1 << 7)        # LOCK


def _write_g0(read_u32, write_u32, new, sleep) -> None:
    base = G0.flash
    keyr, optkeyr, sr, cr = base + 0x08, base + 0x0C, base + 0x10, base + 0x14
    _wait(read_u32, sr, 1 << 16, sleep=sleep)
    if read_u32(cr) & 1 << 31:                      # LOCK
        write_u32(keyr, KEY1)
        write_u32(keyr, KEY2)
    if read_u32(cr) & 1 << 30:                      # OPTLOCK
        write_u32(optkeyr, OPTKEY1)
        write_u32(optkeyr, OPTKEY2)
    if read_u32(cr) & 1 << 30:
        raise OptionBytesError("option bytes du G0 toujours verrouillés (OPTLOCK)")
    write_u32(sr, 0x83FA)                           # erreurs effacées (écrire 1)
    for name in ("OPTR", "WRP1AR", "WRP1BR"):
        write_u32(G0.regs[name], new[name])
    _wait(read_u32, sr, 1 << 16, sleep=sleep)
    write_u32(cr, read_u32(cr) | 1 << 17)           # OPTSTRT
    v = _wait(read_u32, sr, 1 << 16, sleep=sleep)
    if v & 0x83FA:
        raise OptionBytesError(f"programmation des option bytes en erreur (FLASH_SR {v:#x})")
    write_u32(cr, read_u32(cr) | 1 << 31)           # LOCK (et OPTLOCK)


def _write_f47(read_u32, write_u32, fam, new, sleep) -> None:
    base = fam.flash
    optkeyr, sr, optcr = base + 0x08, base + 0x0C, base + 0x14
    _wait(read_u32, sr, 1 << 16, sleep=sleep)
    if read_u32(optcr) & 1:                         # OPTLOCK
        write_u32(optkeyr, OPTKEY1)
        write_u32(optkeyr, OPTKEY2)
    if read_u32(optcr) & 1:
        raise OptionBytesError(f"option bytes du {fam.name} toujours verrouillés (OPTLOCK)")
    write_u32(sr, 0xF3)                             # EOP et erreurs effacés (écrire 1)
    if "OPTCR1" in new:
        write_u32(fam.regs["OPTCR1"], new["OPTCR1"])
    value = new["OPTCR"] & ~0x3                     # OPTLOCK et OPTSTRT à 0
    write_u32(optcr, value)
    write_u32(optcr, value | 1 << 1)                # OPTSTRT
    v = _wait(read_u32, sr, 1 << 16, sleep=sleep)
    if v & 0xF2:
        raise OptionBytesError(f"programmation des option bytes en erreur (FLASH_SR {v:#x})")
    write_u32(optcr, read_u32(optcr) | 1)           # OPTLOCK


def launch(read_u32: Read, write_u32: Write, family: str) -> bool:
    """Chargement des option bytes écrits : OBL_LAUNCH (F0, G0 : la puce redémarre) ; F4, F7 :
    au prochain reset (rend False : à faire par l'appelant)."""
    if family == "STM32F0":
        base = F0.flash
        cr = base + 0x10
        if read_u32(cr) & 1 << 7:                   # LOCK
            write_u32(base + 0x04, KEY1)
            write_u32(base + 0x04, KEY2)
        if not read_u32(cr) & 1 << 9:               # OPTWRE
            write_u32(base + 0x08, KEY1)
            write_u32(base + 0x08, KEY2)
        write_u32(cr, read_u32(cr) | 1 << 13)       # OBL_LAUNCH : la puce redémarre
        return True
    if family == "STM32G0":
        base = G0.flash
        cr = base + 0x14
        if read_u32(cr) & 1 << 31:
            write_u32(base + 0x08, KEY1)
            write_u32(base + 0x08, KEY2)
        if read_u32(cr) & 1 << 30:
            write_u32(base + 0x0C, OPTKEY1)
            write_u32(base + 0x0C, OPTKEY2)
        write_u32(cr, read_u32(cr) | 1 << 27)
        return True
    return False
