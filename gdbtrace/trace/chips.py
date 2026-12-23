"""Ce qui, dans la trace, dépend du microcontrôleur et pas du cœur : où sort le SWO, à quelle
horloge, comment s'allument les horloges de trace, et la chaîne CoreSight hors du cœur (funnel,
ETF, ETR, réplicateur) des puces qui en ont une.

Un Cortex-M3/M4/M7 a son TPIU à 0xE0040000, cadencé par le cœur : c'est le cas par défaut
(`chip=None` partout). Le STM32N6 (Cortex-M55) n'a pas ce TPIU :

- le SWO est un composant CoreSight à part (0xE008A000 : CODR = diviseur, SPPR = protocole),
  qui ne porte que l'ITM ; son horloge (ck_trace) est celle du cœur divisée par 8 (RM0486) ;
- DBGMCU_CR (0x44001004) doit allumer ck_sys_dbg et ck_trace (DBGCLKEN, TRACECLKEN) ;
- l'ETM passe par le funnel (entrée 0), l'ETF (FIFO de 4 Ko) puis le réplicateur, vers l'ETR
  (tampon en RAM, sortie 0) et le TPIU parallèle (sortie 1, filtrée : sinon il bloque le flux) ;
- l'ETR est un maître AXI derrière un RIMU (RIFSC_RIMC_ATTR0) qui sort du reset non sécurisé,
  CID 0 : la RAM, sécurisée par défaut, refuse alors ses écritures sans erreur visible. Il doit
  être déclaré sécurisé, privilégié, CID 1 (celui du cœur) ;
- l'horodatage de l'ETM vient du générateur de temps global (TSGEN, 0xE0086000), arrêté au
  reset : CNTCR.EN le démarre.

La RP2350 (deux Cortex-M33) n'a pas de SWO : ETM et ITM des deux cœurs passent par le funnel
(0x40147000, quatre entrées) vers le TPIU (0x40148000), dont la sortie va aux broches (port de
4 bits, GPIO 1 à 5) ou à la FIFO de capture de la puce, vidée en SRAM par le DMA (`rpfifo.py`) ;
générateur de temps à 0x40146000. Ces composants sont dans la fenêtre de débogage du bus système
(0x40140000), pas dans la table ROM des cœurs. Reconnue par SYSINFO.CHIP_ID (0x40000000), lu
seulement sur un Cortex-M33 (CPUID) : ailleurs, cette adresse peut n'avoir aucune mémoire.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TraceChip:
    name: str
    #: SWO : "tpiu" (TPIU du cœur, 0xE0040000) ou "coresight-swo" (composant SWO CoreSight)
    swo_kind: str = "tpiu"
    swo_base: int = 0xE0040000
    #: horloge du SWO = horloge du cœur / traceclk_div
    traceclk_div: int = 1
    #: registre et bits qui allument les horloges de trace (None : rien à faire)
    dbgmcu_cr: int | None = None
    dbgmcu_bits: int = 0
    #: chaîne CoreSight hors du cœur (None : absente)
    funnel: int | None = None
    funnel_etm_port: int = 0
    etf: int | None = None
    etr: int | None = None
    replicator: int | None = None
    replicator_etr_port: int = 0
    #: (adresse, valeur) des attributs du maître AXI de l'ETR (pare-feu de la puce)
    etr_master: tuple[int, int] | None = None
    #: générateur de temps global CoreSight (horodatage de l'ETM et de l'ITM) ; None : aucun
    tsgen: int | None = None
    #: entrées du funnel à ouvrir (masque) ; None : la seule entrée `funnel_etm_port`
    funnel_ports: int | None = None
    #: TPIU hors du cœur (None : celui du cœur, 0xE0040000, ou aucun)
    tpiu: int | None = None
    #: capture de la trace en RAM propre à la puce (« rp2350-fifo »), None : aucune
    capture: str | None = None

    @property
    def ram_trace(self) -> bool:
        """La trace d'instructions peut s'écrire en RAM (--etm-port etr) : ETR ou capture."""
        return self.etr is not None or self.capture is not None

    def start_timestamps(self, read_u32, write_u32) -> str | None:
        """Démarre le générateur de temps (CNTCR.EN) ; libellé pour le journal, ou None."""
        if self.tsgen is None:
            return None
        write_u32(self.tsgen, read_u32(self.tsgen) | 1)
        return f"générateur de temps ({self.tsgen:#010x}) démarré"


STM32N6 = TraceChip(
    name="STM32N6",
    swo_kind="coresight-swo", swo_base=0xE008A000, traceclk_div=8,
    dbgmcu_cr=0x44001004, dbgmcu_bits=1 << 20 | 1 << 21,     # DBGCLKEN, TRACECLKEN
    funnel=0xE0081000, funnel_etm_port=0,
    etf=0xE0082000, etr=0xE0083000,
    replicator=0xE0085000, replicator_etr_port=0,
    etr_master=(0x54024C10, 1 << 9 | 1 << 8 | 1 << 4),       # RIMC_ATTR0 : MPRIV, MSEC, CID 1
    tsgen=0xE0086000,
)

RP2350 = TraceChip(
    name="RP2350",
    swo_kind="none", swo_base=0,
    funnel=0x40147000, funnel_ports=0xF,                      # ETM et ITM des deux cœurs
    tpiu=0x40148000, tsgen=0x40146000,
    capture="rp2350-fifo",
)

CPUID = 0xE000ED00
CORTEX_M33 = 0xD21
#: SYSINFO.CHIP_ID de la RP2350 sans la révision (bits 31:28) : pièce 0x0004, fabricant 0x493
RP2350_CHIP_ID = (0x40000000, 0x0FFFFFFF, 0x0004927)

#: DBGMCU_IDCODE : (adresse, masque DEV_ID, valeur) → puce
_IDCODES = (
    (0x44001000, 0xFFF, 0x486, STM32N6),
)


def detect_chip(read_u32) -> TraceChip | None:
    """Puce reconnue (cible arrêtée) : RP2350 par SYSINFO.CHIP_ID sur un Cortex-M33, sinon
    par son DBGMCU_IDCODE ; None sinon (TPIU standard)."""
    try:
        part = read_u32(CPUID) >> 4 & 0xFFF
    except Exception:  # noqa: BLE001 - pas un Cortex-M lisible
        part = None
    if part == CORTEX_M33:
        addr, mask, value = RP2350_CHIP_ID
        try:
            if read_u32(addr) & mask == value:
                return RP2350
        except Exception:  # noqa: BLE001 - autre M33 : adresse sans mémoire
            pass
    for addr, mask, value, chip in _IDCODES:
        try:
            if read_u32(addr) & mask == value:
                return chip
        except Exception:  # noqa: BLE001 - adresse absente sur cette puce
            continue
    return None
