"""Trace de la RP2350 écrite en SRAM par sa FIFO de capture et le DMA, lue à chaque arrêt.

La RP2350 (deux Cortex-M33) n'a ni SWO ni ETR. L'ETM et l'ITM de chaque cœur passent par le
funnel (0x40147000) vers le TPIU (0x40148000). La sortie de 32 bits du TPIU est aussi
échantillonnée par une FIFO de la puce (CORESIGHT_TRACE, 0x50700000, 8 mots), que le DMA vide en
SRAM (DREQ 53). Comme l'ETR du STM32N6 : programmée cible arrêtée, lue à l'arrêt, relancée à la
reprise (l'ETM repart par une synchronisation : chaque exécution se décode seule).

- TPIU : port de 32 bits (la FIFO prend tout le bus), formateur en mode normal (FFCR.EnFTC) :
  la FIFO ne pousse un mot que si TRACECTL est bas, donc pas les cycles de repos. Elle
  rencontre une synchro de trame toutes les FSCR trames, que le déformateur cherche quand
  l'anneau a tourné.
- DMA : canal réservé (15 par défaut), lecture fixe de la FIFO, écriture en anneau
  (RING_SIZE ≤ 15 : 32 Ko au plus, tampon aligné sur sa taille). Le compte de transferts est
  « normal », de 2^28 - 1 mots : le nombre de mots écrits (compte initial - TRANS_COUNT) dit
  si l'anneau a tourné et où est la donnée la plus ancienne.
- ACCESSCTRL.CORESIGHT_TRACE.DMA : après un reset, le DMA n'a pas accès à la FIFO.

À l'arrêt : ETM coupé (TRCPRGCTLR = 0, puis IDLE), TPIU vidé (FFCR.FOnMan), mots en vol
laissés au DMA, puis FIFO tenue vide (FLUSH) et canal arrêté ; l'anneau est lu par gdb. À la
reprise : canal réarmé au début du tampon, TPIU vidé encore (FIFO tenue vide) pour que la
capture commence en début de trame, FIFO relâchée, ETM rallumé. Une session qui finit cible en
marche laisse une trame entamée dans la chaîne (cœur arrêté au vol par la connexion suivante) ;
elle ne sort qu'au premier relâchement de la FIFO, pas au vidage, et la première exécution
commençait parfois par elle (ITM en erreur) : `setup` fait un cycle à vide, cœur arrêté, qui
l'absorbe (`_prime`). La FIFO capture aussi des mots nuls (TPIU au repos, vidage) : hors
d'une trame, le déformateur les rend au flux courant, ou à aucun au début. Un reset système efface
la programmation : elle est refaite quand ACCESSCTRL n'a plus le bit DMA. Le runtime du Pico SDK
remet aussi le DMA à zéro au démarrage du firmware (runtime_init) : l'exécution qui suit un reset
perd son canal, et sa trace (`lost`, dit) ; l'anneau, périmé, n'est pas lu.

Entrées du funnel (mesurées une à une) : 0 ITM du cœur 0, 1 ETM du cœur 0, 2 ITM du cœur 1,
3 ETM du cœur 1 ; le cœur d'une session est lu dans SIO.CPUID. Seules les entrées tracées sont
ouvertes, deux au plus : avec trois (ITM et ETM des deux cœurs), la FIFO déborde à chaque
exécution de plus de quelques dizaines de ms, quel que soit le temps de maintien du funnel ;
avec deux, jamais (mesuré : 14,5 Mo/s). L'ITM est alors laissé de côté, et dit (`notes`).
Les paquets de synchronisation de l'ITM (TCR.SYNCENA) la font déborder aussi : coupés
(trace/config.py). L'ETM de l'autre cœur (`add_core`, ID de trace 3) y passe aussi : son flux est
rendu à part (`last_streams`). Son ETM n'est coupé et rallumé que par sa session, cœur arrêté
(gdb ne lit rien cible en marche) ; s'il tournait pendant l'arrêt du cœur de la session (pas
d'arrêt croisé par les CTI), son flux est coupé là où la FIFO a été tenue vide : `core_cut` le
dit, un trou dans sa trace. Un cœur qui tourne sans arrêt croisé quand le cœur de la session
repart (Go du cœur affiché seul, CTI non armés) ne s'arrêtera pas avec lui : son entrée du funnel
reste fermée le temps de cette exécution (`left_out`, dit). Sinon sa trace remplit l'anneau et
recouvre celle du cœur de la session (mesuré dans le GUI : 0 instruction du cœur 0, 480 000 du
cœur 1). L'ITM du cœur de la session (ID 1, `--swo-config`) est rendu de même et décodé comme un
SWO (`FifoItmSource`) ; `etm=False` : capture de l'ITM seul.

Mesuré sur une RP2350 à 150 MHz (démo FreeRTOS, -O0) : 1 à 3 Mo/s de trames pour le cœur 0,
~12 Mo/s pour la boucle serrée du cœur 1 (un appel et un retour par tour) ; 32 Ko gardent donc
de 2,5 à 25 ms d'exécution. La sonde (debugprobe, USB Full Speed) ne suivrait pas une lecture
en marche : le tampon n'est lu qu'à l'arrêt.
"""
from __future__ import annotations

import time
from typing import Callable

from .chips import TraceChip
from .swo import SwoSource
from .tpiu import TpiuDeformatter

ACCESSCTRL_TRACE = 0x40060058        # ACCESSCTRL.CORESIGHT_TRACE
ACCESSCTRL_PASSWORD = 0xACCE0000
ACCESSCTRL_DMA = 1 << 6
RESETS_RESET, RESETS_DONE, RESETS_CLR = 0x40020000, 0x40020008, 0x40023000
RESETS_DMA = 1 << 2
FIFO_CTRL, FIFO_DATA = 0x50700000, 0x50700004
FIFO_FLUSH, FIFO_OVERFLOW = 1 << 0, 1 << 1
DREQ_CORESIGHT = 53
DMA_BASE = 0x50000000
DMA_ABORT = DMA_BASE + 0x464         # CHAN_ABORT
DMA_CHANNELS = 16
READ_ADDR, WRITE_ADDR, TRANS_COUNT, CTRL_TRIG = 0x0, 0x4, 0x8, 0xC
CTRL_EN, CTRL_HIGH_PRIORITY, CTRL_INCR_WRITE, CTRL_RING_WRITE = 1, 1 << 1, 1 << 6, 1 << 12
CTRL_BUSY = 1 << 26
CTRL_CONFIG = (1 << 26) - 1 & ~CTRL_BUSY   # champs de configuration (sans BUSY ni erreurs)
CTRL_ERRORS = 0x7 << 29              # AHB_ERROR, READ_ERROR, WRITE_ERROR
COUNT0 = 0x0FFFFFFF                  # mode normal, 2^28 - 1 mots
# TPIU et funnel (CoreSight SoC-600)
CSPSR, SPPR, FFSR, FFCR, FSCR, LAR = 0x004, 0x0F0, 0x300, 0x304, 0x308, 0xFB0
FFCR_ENFTC, FFCR_ENFCONT, FFCR_FONFLIN, FFCR_FONMAN = 1 << 0, 1 << 1, 1 << 4, 1 << 6
FFCR_STOPFL = 1 << 12
FFSR_FLINPROG, FFSR_FTSTOPPED = 1 << 0, 1 << 1
UNLOCK = 0xC5ACCE55
MAX_RING = 1 << 15                   # RING_SIZE de 4 bits : 2^15 octets
SIO_CPUID = 0xD0000000               # numéro du cœur qui lit (0 ou 1)
MAX_SOURCES = 2                      # entrées ouvertes du funnel (voir l'en-tête)
GDB_CHUNK = 16 * 1024
PAUSE_MAX = 2.0
CTI_WAIT = 1.0                       # arrêt croisé : attente de l'arrêt vu par l'autre session
PRIME_TIME = 0.01                    # cycle à vide de `setup` : la trame restée en route sort
# ETMv4 du cœur de la session
ETM_BASE = 0xE0041000
TRCPRGCTLR, TRCSTATR = ETM_BASE + 0x004, ETM_BASE + 0x00C

#: symboles du tampon réservé par le firmware
SYMBOLS = ("__trace_buffer__", "trace_buffer")


def ring_size(size: int) -> int:
    """RING_SIZE du DMA pour un anneau de `size` octets (puissance de 2, 1 Ko à 32 Ko)."""
    if size < 1024 or size > MAX_RING or size & (size - 1):
        raise ValueError("tampon de la capture : 1 Ko à 32 Ko, puissance de 2 (anneau du DMA)")
    return size.bit_length() - 1


class RpCapture:
    """Ce que les captures de la trace d'une RP2350 partagent : entrées du funnel, ETM des autres
    cœurs, flux séparés par ID de trace. La FIFO de capture (`FifoCapture`) et le port de trace
    capturé par une sonde (`rpprobe.PinCapture`) en héritent ; l'interface est celle
    d'`EtrCapture` (`setup`, `restart`, `collect`, `poll`, `describe`)."""

    label = ""
    #: où est le tampon (`TraceManager._source_label`)
    where = "en RAM"

    def __init__(self, session, chip: TraceChip, trace_id: int = 2, timestamps: bool = False,
                 etm: bool = True):
        if chip.tpiu is None or chip.funnel is None:
            raise ValueError(f"{chip.name} : pas de TPIU ni de funnel connus")
        self.s = session
        self.chip = chip
        self.trace_id = trace_id
        self.etm = etm                      # False : ITM seul (l'ETM du cœur n'est pas touché)
        self.itm = False                    # ITM du cœur de la session capturé (start_itm_fifo)
        self.notes: list[str] = []
        self.ports = 0                      # entrées ouvertes du funnel
        self.timestamps = timestamps
        self.stream = False                 # jamais lu en marche (voir l'en-tête)
        self.stream_ptr = None
        self.size = 0
        self.runs = 0
        self.wraps = 0
        self.bytes = 0
        self.overflows = 0                  # trace perdue par un tampon plein en route
        self.lost = 0                       # exécutions sans capture
        self.overruns = 0
        self.streamed = 0
        self.lagging = False
        self.last_raw = b""
        self.last_wrapped = False
        self.last_streams: dict[int, bytes] = {}    # octets par ID de flux (autres cœurs, ITM)
        self.cores: dict[str, object] = {}  # autres cœurs : leur session (ETM coupé, rallumé)
        self.core_cut: dict[str, bool] = {}  # flux du cœur coupé à la dernière lecture
        self.left_out: list[str] = []       # cœurs hors du funnel pour l'exécution en cours
        self._etm_port: dict[str, int] = {}  # entrée du funnel de l'ETM de chaque autre cœur
        self._me: int | None = None         # cœur de la session (SIO.CPUID, lu une fois)
        self.pause: Callable[[], None] = lambda: None

    # ------------------------------------------------------------------ accès
    def _w(self, addr: int, value: int) -> None:
        self.s.write_u32(addr, value)

    def _r(self, addr: int) -> int:
        return self.s.read_u32(addr)

    def _wait(self, addr: int, mask: int, want: bool, tries: int = 200) -> bool:
        for _ in range(tries):
            if bool(self._r(addr) & mask) == want:
                return True
        return False

    def _etm_off(self) -> None:
        """ETM du cœur de la session coupé, sa FIFO vidée (IDLE)."""
        if self.etm:
            self._w(TRCPRGCTLR, 0)
            self._wait(TRCSTATR, 1, True)

    def _lose_run(self) -> bytes:
        """Exécution sans trace : rien n'est rendu."""
        self.lost += 1
        self.last_raw, self.last_wrapped = b"", False
        self.last_streams = {}
        return b""

    def _split(self, raw: bytes, synced: bool) -> bytes:
        """Octets TPIU d'une exécution → flux par ID (`last_streams`) ; rend celui de l'ETM du
        cœur de la session. `synced` : trames alignées dès le premier octet, sinon alignement
        par la première synchro complète. Les synchros entre les trames sont retirées."""
        streams: dict[int, bytearray] = {}
        for sid, chunk in TpiuDeformatter(synced=synced).feed(raw):
            streams.setdefault(sid, bytearray()).extend(chunk)
        self.last_streams = {sid: bytes(b) for sid, b in streams.items()}
        data = self.last_streams.get(self.trace_id, b"")
        self.bytes += len(data)
        return data

    def _flush_tpiu(self) -> None:
        """Vidage du TPIU (FFCR.FOnMan, propagé aux sources par l'ATB) : la trame entamée
        sort, complétée."""
        tpiu = self.chip.tpiu
        self._w(tpiu + FFCR, self._r(tpiu + FFCR) | FFCR_FONMAN)
        self._wait(tpiu + FFSR, FFSR_FLINPROG, False)

    def _formatter(self, continuous: bool) -> None:
        """Formateur du TPIU en mode continu (port sans TRACECTL : la sonde de rpprobe) ou
        normal. Le TPIU de la RP2350 ignore EnFCont formateur en marche (mesuré, dans les deux
        sens) : arrêté d'abord (StopFl, vidage manuel, FtStopped). Un reset système ne remet pas
        le TPIU : le mode laissé par une autre session reste."""
        tpiu = self.chip.tpiu
        mode = (FFCR_ENFCONT if continuous else FFCR_ENFTC) | FFCR_FONFLIN
        if bool(self._r(tpiu + FFCR) & FFCR_ENFCONT) == continuous:
            self._w(tpiu + FFCR, mode)
            return
        stop = FFCR_ENFTC | FFCR_FONFLIN | FFCR_STOPFL
        self._w(tpiu + FFCR, stop)
        self._w(tpiu + FFCR, stop | FFCR_FONMAN)
        self._wait(tpiu + FFSR, FFSR_FTSTOPPED, True)
        self._w(tpiu + FFCR, mode)
        if bool(self._r(tpiu + FFCR) & FFCR_ENFCONT) != continuous:
            if continuous:
                raise RuntimeError("TPIU : mode continu refusé (FFCR.EnFCont relu à 0) ; sans "
                                   "lui, le port n'a pas de repos reconnaissable (pas de broche "
                                   "TRACECTL)")
            raise RuntimeError("TPIU : mode continu laissé par une autre session, impossible à "
                               "retirer (FFCR.EnFCont relu à 1) : la FIFO de capture ne recevrait "
                               "que des synchros")

    def poll(self, read) -> tuple[bytes, bool]:
        return b"", False

    @staticmethod
    def _core_index(session) -> int:
        try:
            return session.read_u32(SIO_CPUID) & 1
        except Exception:  # noqa: BLE001 - illisible : cœur 0
            return 0

    def _funnel(self, skip: tuple | list = ()) -> list[str]:
        """Entrées du funnel : celles qui sont tracées, deux au plus (l'ITM cède la place) ;
        `skip` : autres cœurs laissés dehors pour une exécution (`ports` reste l'ensemble)."""
        if self._me is None:
            self._me = self._core_index(self.s)
        me = self._me
        for name, s in self.cores.items():  # lu cœur arrêté, gardé : un cœur en marche ne se lit pas
            if name not in self._etm_port:
                self._etm_port[name] = 2 * self._core_index(s) + 1
        etms = ([2 * me + 1] if self.etm else []) + [self._etm_port[n] for n in self.cores]
        itm = [2 * me] if self.itm else []
        self.notes = []
        if itm and len(etms) + 1 > MAX_SOURCES:
            itm = []
            self.notes.append("ITM non capturé : avec l'ETM des deux cœurs, trois entrées du "
                              "funnel feraient déborder la FIFO de capture (deux au plus)")
        ports = 0
        for p in etms + itm:
            ports |= 1 << p
        if self.chip.funnel_ports is not None:
            ports &= self.chip.funnel_ports
        self.ports = ports
        for name in skip:
            ports &= ~(1 << self._etm_port[name])
        self._w(self.chip.funnel + LAR, UNLOCK)
        self._w(self.chip.funnel, 3 << 8 | ports)
        return [f"funnel ({self.chip.funnel:#010x}) : entrées {ports:#x}"] + self.notes

    def _route_cores(self) -> None:
        """Avant une reprise du cœur de la session : les autres cœurs qui tournent sans arrêt
        croisé (pas de CTI armé) ne s'arrêteront pas avec lui, leur trace recouvrirait la sienne
        dans l'anneau ; leur entrée du funnel reste fermée pour cette exécution."""
        skip = [n for n, s in self.cores.items()
                if getattr(s, "state", "") == "running" and not getattr(s, "_cti_hooks", None)]
        if skip != self.left_out:           # seulement s'il change : chaque accès SWD compte
            notes = self.notes              # (port de trace qui bat) ; `_program` le garde
            try:
                self._funnel(skip)
            finally:
                self.notes = notes
            self.left_out = skip            # écrit : sinon réessayé à la reprise suivante

    def _left_out_note(self) -> list[str]:
        return [_left_out_text(self.left_out)] if self.left_out else []

    def set_itm(self, on: bool = True) -> list[str]:
        """ITM du cœur de la session capturé ou non (cible arrêtée) ; journal."""
        self.itm = on
        return self._funnel()

    def add_core(self, name: str, session) -> list[str]:
        """ETM d'un autre cœur derrière le même funnel (déjà programmé par sa session, cible
        arrêtée) ; journal."""
        self.cores[name] = session
        return self._funnel()

    def _cores_etm(self, on: bool) -> None:
        """ETM des autres cœurs arrêtés coupés (vidés) ou rallumés ; ceux qui tournent : leur
        flux est coupé (`core_cut`)."""
        for name, s in self.cores.items():
            if not on and getattr(s, "_cti_hooks", None):   # arrêt croisé : il s'arrête aussi,
                end = time.monotonic() + CTI_WAIT              # sa session le sait un peu après
                while getattr(s, "state", "") == "running" and time.monotonic() < end:
                    time.sleep(0.01)
            stopped = getattr(s, "state", "") == "stopped"
            if not on:
                self.core_cut[name] = not stopped
            if not stopped:
                continue
            try:
                s.write_u32(TRCPRGCTLR, 1 if on else 0)
                if not on:
                    for _ in range(200):
                        if s.read_u32(TRCSTATR) & 1:
                            break
            except Exception:  # noqa: BLE001 - session du cœur fermée : son flux est coupé
                self.core_cut[name] = True

class FifoCapture(RpCapture):
    """Capture de la trace d'une RP2350 en anneau de `size` octets à `buffer`, par la FIFO de
    capture et le DMA."""

    label = "la FIFO de capture"

    def __init__(self, session, chip: TraceChip, buffer: int, size: int, trace_id: int = 2,
                 timestamps: bool = False, stream: bool = False, channel: int = DMA_CHANNELS - 1,
                 etm: bool = True):
        if chip.capture != "rp2350-fifo" or chip.tpiu is None:
            raise ValueError(f"{chip.name} : pas de FIFO de capture de la trace")
        ring = ring_size(size)
        if buffer % size:
            raise ValueError(f"tampon de la capture à {buffer:#x} : aligné sur sa taille "
                             f"({size >> 10} Ko, anneau du DMA)")
        if not 0 <= channel < DMA_CHANNELS:
            raise ValueError(f"canal DMA {channel} : 0 à {DMA_CHANNELS - 1}")
        super().__init__(session, chip, trace_id, timestamps, etm)
        self.buffer, self.size = buffer, size
        self.channel = channel
        self.ch = DMA_BASE + 0x40 * channel
        self.ctrl = (CTRL_EN | CTRL_HIGH_PRIORITY | 2 << 2 | CTRL_INCR_WRITE | ring << 8
                     | CTRL_RING_WRITE | channel << 13 | DREQ_CORESIGHT << 17 | 1 << 23)
        self.dma_errors = 0
        self.last_words = 0                 # mots écrits par le DMA pendant la dernière exécution

    # ------------------------------------------------------------------ programmation
    def _program(self) -> list[str]:
        """Accès du DMA, TPIU et funnel : perdus à chaque reset système."""
        c, log = self.chip, []
        if not self._r(RESETS_DONE) & RESETS_DMA:
            self._w(RESETS_CLR, RESETS_DMA)                 # DMA sorti du reset
            self._wait(RESETS_DONE, RESETS_DMA, True)
            log.append("DMA sorti du reset")
        acc = self._r(ACCESSCTRL_TRACE) & 0xFF
        self._w(ACCESSCTRL_TRACE, ACCESSCTRL_PASSWORD | acc | ACCESSCTRL_DMA)
        if not self._r(ACCESSCTRL_TRACE) & ACCESSCTRL_DMA:
            raise RuntimeError("ACCESSCTRL.CORESIGHT_TRACE verrouillé : le DMA ne peut pas lire "
                               "la FIFO de capture (ACCESSCTRL.LOCK posé par le firmware)")
        self._w(c.tpiu + LAR, UNLOCK)
        self._w(c.tpiu + CSPSR, 1 << 31)                    # port de 32 bits : tout le bus
        self._w(c.tpiu + SPPR, 0)                           # port parallèle synchrone
        self._formatter(continuous=False)                   # formateur, TRACECTL (mode normal)
        log.append(f"TPIU ({c.tpiu:#010x}) : port de 32 bits, formateur")
        if not self.etm and self._r(TRCPRGCTLR) & 1:
            self._w(TRCPRGCTLR, 0)                          # resté allumé par une autre session
        log += self._funnel(self.left_out)                  # sans rouvrir un cœur laissé dehors
        if self.timestamps:
            line = c.start_timestamps(self._r, self._w)
            if line:
                log.append(line)
        return log

    def _arm(self) -> None:
        """Canal arrêté puis réarmé au début du tampon ; la FIFO reste tenue vide."""
        self._w(FIFO_CTRL, FIFO_FLUSH | FIFO_OVERFLOW)
        self._w(DMA_ABORT, 1 << self.channel)
        self._wait(DMA_ABORT, 1 << self.channel, False)
        self._w(self.ch + CTRL_TRIG, 0)
        self._w(self.ch + READ_ADDR, FIFO_DATA)
        self._w(self.ch + WRITE_ADDR, self.buffer)
        self._w(self.ch + TRANS_COUNT, COUNT0)
        self._w(self.ch + CTRL_TRIG, self.ctrl)             # déclenche le canal

    def setup(self) -> list[str]:
        """Programme la chaîne et arme le canal (cible arrêtée) ; l'ETM est programmé à part
        (EtmConfig, port « tmc »), la capture commence à la reprise. Retourne le journal."""
        ctrl = self._r(self.ch + CTRL_TRIG)
        if ctrl & (CTRL_EN | CTRL_BUSY) and ctrl & CTRL_CONFIG != self.ctrl:   # pas le nôtre
            raise RuntimeError(f"canal DMA {self.channel} occupé par le firmware "
                               f"(CTRL_TRIG = {ctrl:#010x})")
        log = self._program()
        self._prime()
        log.append(f"FIFO de capture → DMA canal {self.channel} → anneau de {self.size >> 10} Ko "
                   f"à {self.buffer:#010x}")
        return log

    def restart(self) -> None:
        """Avant une reprise : canal réarmé, FIFO relâchée, ETM rallumé. Programmation refaite
        après un reset système (ACCESSCTRL sans le bit DMA)."""
        if not self._r(ACCESSCTRL_TRACE) & ACCESSCTRL_DMA or not self._r(RESETS_DONE) & RESETS_DMA:
            self._program()
        self._arm()
        self._route_cores()
        self._flush_tpiu()                                  # FIFO tenue vide : trame entamée jetée
        self._w(FIFO_CTRL, 0)
        if self.etm:
            self._w(TRCPRGCTLR, 1)
        self._cores_etm(True)

    def _prime(self) -> None:
        """Cycle à vide, cœur arrêté : FIFO relâchée et ETM allumé le temps que sorte ce qui
        restait dans la chaîne, puis vidage ; rien n'est lu. La FIFO reste tenue vide."""
        self._arm()
        self._flush_tpiu()
        self._w(FIFO_CTRL, 0)
        if self.etm:
            self._w(TRCPRGCTLR, 1)
        time.sleep(PRIME_TIME)
        if self.etm:
            self._w(TRCPRGCTLR, 0)
            self._wait(TRCSTATR, 1, True)
        self._flush_tpiu()
        self._arm()

    # ------------------------------------------------------------------ lecture
    def _read_stopped(self, addr: int, n: int) -> bytes:
        """Lecture par gdb en blocs ; entre deux, `pause` laisse les vues se rafraîchir."""
        out, end = [], time.monotonic() + PAUSE_MAX
        for i in range(0, n, GDB_CHUNK):
            if time.monotonic() < end:
                self.pause()
            out.append(self.s.read_memory(addr + i, min(GDB_CHUNK, n - i)))
        return b"".join(out)

    def _drained_count(self) -> int:
        """TRANS_COUNT une fois les mots en vol écrits (deux lectures égales)."""
        last = self._r(self.ch + TRANS_COUNT)
        for _ in range(20):
            now = self._r(self.ch + TRANS_COUNT)
            if now == last:
                break
            last = now
        return last & 0x0FFFFFFF

    def collect(self) -> bytes:
        """Cible arrêtée : ETM coupé, TPIU vidé, anneau lu ; octets ETM (ID de flux
        `trace_id`) de la dernière exécution, les autres flux dans `last_streams`.
        `last_wrapped` : l'anneau a tourné (début de l'exécution perdu)."""
        self._etm_off()
        self._cores_etm(False)
        self._flush_tpiu()
        left = self._drained_count()
        status = self._r(FIFO_CTRL)
        self._w(FIFO_CTRL, FIFO_FLUSH | FIFO_OVERFLOW)
        ctrl = self._r(self.ch + CTRL_TRIG)
        self._w(DMA_ABORT, 1 << self.channel)
        self.runs += 1
        if ctrl & CTRL_CONFIG != self.ctrl or not self._r(ACCESSCTRL_TRACE) & ACCESSCTRL_DMA:
            # canal ou accès remis à zéro pendant l'exécution (reset, runtime du Pico SDK) :
            # l'anneau est celui d'avant, rien de cette exécution
            self.last_words = 0
            return self._lose_run()
        if status & FIFO_OVERFLOW:
            self.overflows += 1
        if ctrl & CTRL_ERRORS:
            self.dma_errors += 1
        words = COUNT0 - left
        n = words * 4
        self.last_words = words
        wrapped = n > self.size
        if wrapped:
            start = self.buffer + n % self.size
            end = self.buffer + self.size
            raw = self._read_stopped(start, end - start) + self._read_stopped(self.buffer, start - self.buffer)
        else:
            raw = self._read_stopped(self.buffer, n) if n else b""
        self.wraps += wrapped
        self.last_raw, self.last_wrapped = raw, wrapped
        # début d'une exécution : trames alignées dès le premier mot (le TPIU était au repos) ;
        # anneau qui a tourné : alignement par la première synchro. Les synchros de trame
        # (FSCR : toutes les 64 trames) sont dans le flux, entre deux trames : retirées.
        return self._split(raw, synced=not wrapped)

    def describe(self) -> str:
        plural = "s" if self.wraps > 1 else ""
        wraps = f", {self.wraps} tampon{plural} plein{plural} (début perdu)" if self.wraps else ""
        err = f", FIFO débordée {self.overflows} fois (trace perdue)" if self.overflows else ""
        if self.dma_errors:
            err += f", {self.dma_errors} erreurs du DMA"
        if self.lost:
            err += (f", {self.lost} exécution{'s' if self.lost > 1 else ''} sans trace (DMA remis à "
                    "zéro par un reset ou le démarrage du firmware)")
        notes = "".join(f" ; {n}" for n in self.notes + self._left_out_note())
        return (f"FIFO de capture ({self.chip.name}, DMA canal {self.channel}, {self.size >> 10} Ko "
                f"à {self.buffer:#010x}) : {self.runs} exécution{'s' if self.runs > 1 else ''}, "
                f"{self.bytes} octets ETM{wraps}{err}{notes}")


def _left_out_text(names: list[str]) -> str:
    return (f"{', '.join(names)} en marche sans arrêt croisé : hors du funnel pendant cette exécution "
            "(sa trace aurait recouvert celle de ce cœur ; Break de tous les cœurs, ou "
            "gdbtrace.cti_sync(), pour tracer les deux)")


class FifoItmSource(SwoSource):
    """ITM lu par la FIFO de capture : aucun fil, les octets de l'ID `stream_id` sont versés à
    chaque arrêt (`push`), après un trou si l'anneau a tourné."""

    description = "FIFO de capture de la RP2350 (ITM)"
    #: ne garde que la fin de chaque exécution : le journal des tâches en RAM reste la source du
    #: temps des tâches (`TraceManager.task_log_active`)
    partial = True

    def __init__(self, stream_id: int = 1):
        super().__init__()
        self.stream_id = stream_id

    def start(self, session) -> None:
        self.session = session
        self.connected = True

    def stop(self) -> None:
        self.connected = False

    @property
    def running(self) -> bool:
        return self.connected

    def push(self, data: bytes, gap: bool = False) -> None:
        """Flux ITM d'une exécution. Chacune est une capture à part : ce que l'ITM émet cœur
        arrêté (la fin d'un paquet coupé à l'arrêt) est jeté par la FIFO en vidage, le paquet
        entamé à la fin de la précédente est donc oublié. `gap` (anneau qui a tourné) : le
        début de l'exécution manque aussi ; l'ETM a déjà son trou (collect)."""
        if self.session is None or not self.connected:
            return
        self.session.discontinuity(notify=False)
        if data:
            self.session.feed(data)


def buffer_from_symbols(symbols) -> tuple[int, int] | None:
    """(adresse, taille) du tampon de la capture réservé par le firmware."""
    objects = getattr(symbols, "objects", {}) or {}
    for name in SYMBOLS:
        if name in objects and objects[name][1]:
            return objects[name]
    return None
