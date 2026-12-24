"""Gestion de la capture SWO d'une session (indépendant de l'interface graphique).

Possède la source SWO, la session de trace et les consommateurs permanents (texte ITM,
statistiques d'exceptions). Un profil peut s'y brancher pour recevoir les échantillons de
PC du DWT. `post(fn, *args)` sert à rappeler les abonnés dans le bon thread (GUI).
"""
from __future__ import annotations

import collections
import os
import sys
import threading
import time
from typing import Callable

from .config import SwoConfig, openocd_tpiu_commands, openocd_tpiu_name
from .itm import ItmTextSink
from .profile import Profile
from .swo import (ExceptionStats, FileSwoSource, RecordingSource, SwoSource, TcpSwoSource, TraceSession,
                  profile_sink)

ETM_NOTIFY_PERIOD = 0.5               # s : rafraîchissement des vues pendant une capture
CPUID = 0xE000ED00
CORTEX_M7 = 0xC27                      # CPUID.PARTNO
#: cœurs Cortex-M, par CPUID.PARTNO
CORE_NAMES = {0xC20: "Cortex-M0", 0xC60: "Cortex-M0+", 0xC23: "Cortex-M3", 0xC24: "Cortex-M4",
              0xC27: "Cortex-M7", 0xD20: "Cortex-M23", 0xD21: "Cortex-M33", 0xD22: "Cortex-M55",
              0xD23: "Cortex-M85"}
#: ARMv6-M : ni ITM, ni TPIU (pas de SWO), ni ETM dans l'architecture ; le M0+ peut avoir une MTB
ARMV6M = {0xC20, 0xC60}
#: trace ETM reçue pas encore décodée, au plus (au-delà, la plus ancienne est perdue)
ETM_MAX_BACKLOG = 256 << 20
ETM_CHUNK = 4096                        # décodage par morceaux : le retard baisse au fil de l'eau
ETM_YIELD_MAX = 0.5                     # attente maximale du décodage derrière le GUI, par morceau
#: arrêts après lesquels le journal des tâches en RAM est celui de l'exécution précédente
STALE_STOPS = ("programmed", "reset")
ETR_POLL = 0.05                         # lecture de l'ETR en continu : période (s)


class _Gap(bytes):
    """Marqueur de la file ETM (vide, reconnu par son identité) : des octets SWO ont été
    perdus à cet endroit du flux."""


_ETM_GAP = _Gap()

LineListener = Callable[[int, str, int], None]


def _quietly(fn) -> None:
    """Calcul d'avance dont l'échec sera de toute façon revu à l'usage : rien à signaler ici."""
    try:
        fn()
    except Exception:  # noqa: BLE001
        pass


class _CoreStream:
    """Flux ETM d'un autre cœur sur une capture TPIU : décodé dans son propre fil, comme celui
    de la session (le fil SWO ne décode que l'ITM, qui reste en direct). `stop()` : fin d'une
    exécution, le dernier élément est validé une fois la file décodée."""

    def __init__(self, trace, on_change, on_error):
        self.trace, self.on_change, self.on_error = trace, on_change, on_error
        self.queue: collections.deque[bytes] = collections.deque()
        self.cv = threading.Condition()
        self.busy = self.flush_pending = False
        self.thread: threading.Thread | None = None

    def feed(self, data) -> None:
        """Octets ETM du cœur, ou `_ETM_GAP` : un trou (son flux a été coupé)."""
        with self.cv:
            self.queue.append(data if data is _ETM_GAP else bytes(data))
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, name="etm-core", daemon=True)
                self.thread.start()
            self.cv.notify()

    def stop(self) -> None:
        with self.cv:
            if self.queue or self.busy:
                self.flush_pending = True
                return
        self._flush()

    def pending(self) -> bool:
        with self.cv:
            return bool(self.queue) or self.busy

    def _flush(self) -> None:
        try:
            if self.trace.flush():
                self.on_change()
        except Exception as exc:  # noqa: BLE001
            self.on_error(f"décodage ETM : {type(exc).__name__}: {exc}")

    def _loop(self) -> None:
        while True:
            with self.cv:
                while not self.queue:
                    self.cv.wait()
                lost = self.queue[0] is _ETM_GAP     # jusqu'au prochain trou, qui ouvre le lot suivant
                if lost:
                    self.queue.popleft()
                parts = []
                while self.queue and self.queue[0] is not _ETM_GAP:
                    parts.append(self.queue.popleft())
                data = b"".join(parts)
                self.busy = True
            try:
                if lost:
                    self.trace.discontinuity()
                for i in range(0, len(data), ETM_CHUNK):
                    self.trace.feed(data[i:i + ETM_CHUNK])
                self.on_change()
            except Exception as exc:  # noqa: BLE001 - le fil de décodage ne doit pas mourir
                self.on_error(f"décodage ETM : {type(exc).__name__}: {exc}")
            finally:
                with self.cv:
                    self.busy = False
                    flush = self.flush_pending and not self.queue
                    if flush:
                        self.flush_pending = False
                if flush:
                    self._flush()


class TraceManager:
    def __init__(self, post: Callable[..., None] | None = None,
                 on_error: Callable[[str], None] | None = None):
        self.post = post or (lambda fn, *a: fn(*a))
        self.on_error = on_error or (lambda msg: None)
        self.session: TraceSession | None = None
        self.source: SwoSource | None = None
        self.text = ItmTextSink(text_ports={0}, on_line=self._line)
        self.exceptions = ExceptionStats()
        from ..core.counters import EventCounterTally
        self.counter_tally = EventCounterTally()   # débordements des compteurs du DWT (ITM)
        from .datatrace import DataTraceSink
        from .tasktrace import TaskTraceSink
        self.datatrace = DataTraceSink()     # trace de données du DWT (Var.TRACE)
        #: canal mémoire en direct (posé par l'App et le mode batch) ; SNOOPer
        self.live = None
        self.snooper = None
        self.tasktrace = TaskTraceSink()     # temps par tâche (changements de tâche par l'ITM)
        self.line_listeners: list[LineListener] = []
        self._profile: Profile | None = None
        self._profile_sink = None
        # trace d'instructions ETM (flux TPIU id 2, ou simulée sous QEMU)
        self.etm = None                     # EtmTrace
        #: autres cœurs (--core) derrière le même funnel : nom → EtmTrace, nom → ID de trace
        #: (3, 4… ; 2 : le cœur de la session) ; le cœur montré par les vues et l'API
        self.core_traces: dict[str, object] = {}
        self.core_ids: dict[str, int] = {}
        self.core_streams: dict[str, _CoreStream] = {}   # leur décodage (capture TPIU)
        self.shown_core: str | None = None
        self.etm_sim = None                 # QemuEtmSim
        #: trace sur disque (trace/record.py) : fichier demandé (--trace-record), enregistreur
        #: ouvert, capture relue (--trace-file d'un enregistrement : pages de Trace.List)
        self.record_path: str | None = None
        self.record_elf: str | None = None
        self.recorder = None
        self.itm_recorder = None            # compagnon FICHIER.itm : l'ITM du SWO (ETM par l'ETR)
        self._etm_recorder = None           # flux ETM de l'ETR enregistré tel quel
        self.recorded = None
        # trace MTB des Cortex-M0+ (sonde réelle, ou simulée sous QEMU), même EtmTrace
        self.mtb = None                     # MtbCapture
        self.mtb_sim = None                 # QemuMtbSim
        # ETM écrit en RAM par l'ETR de la puce (STM32N6), lu à chaque arrêt
        self.tmc = None                     # EtrCapture (STM32N6) ou rpfifo.FifoCapture (RP2350)
        self._etr_live = None               # canal mémoire en marche : ETR lu en continu
        self._etr_thread: threading.Thread | None = None
        self._etr_halt = threading.Event()
        self.etm_listeners: list[Callable[[], None]] = []
        self._notify_lock = threading.Lock()
        self._notify_pending = False
        self._notify_last = 0.0
        self.etm_busy = False
        # décodage de l'ETM reçu par SWO/TPIU : son propre fil. Le Python décode moins vite
        # qu'un SWO saturé : dans le fil SWO, l'ITM (texte, profil, tâches) prendrait le
        # même retard ; ici seul l'ETM attend (`etm_backlog`, montré par trace_status)
        self._etm_q: collections.deque[bytes] = collections.deque()
        self._etm_cv = threading.Condition()
        self._etm_thread: threading.Thread | None = None
        self._etm_decoding = False
        self._etm_lost_pending = False
        self._etm_flush_pending = False      # arrêt pendant le décodage : flush() à la fin
        self.etm_backlog = 0                 # octets ETM reçus, pas encore décodés
        #: le thread GUI est occupé (rafraîchissement des vues à l'arrêt…) : le décodage, qui
        #: lui prendrait le GIL, attend (ETM_YIELD_MAX au plus). Fourni par l'interface.
        self.gui_busy: Callable[[], bool] = lambda: False
        self.etm_dropped = 0                 # octets ETM perdus (retard > ETM_MAX_BACKLOG)
        # lignes ITM : livrées par lots au thread GUI (une par paquet le submergerait)
        self._lines: list[tuple[int, str, int]] = []
        self._lines_lock = threading.Lock()
        #: ETM par SWO configuré (le formateur TPIU doit rester actif) ; journal et cause du
        #: dernier échec de sa mise en route, montrés par les vues (`trace_status`)
        self.etm_swo = False
        #: session dont l'ETMv4 a été coupé à l'arrêt pour vider la fin de sa trace
        #: (`_drain_etm_swo`) : rallumé à la reprise
        self._etm_off = None
        self._drain_cut = threading.Event()     # reprise demandée : l'attente est écourtée
        self.core: int | None = None        # CPUID.PARTNO de la cible (detect_core)
        #: architecture de l'ELF (core/arch.py, posée par setup_etm) : RISC-V → ni ITM, ni SWO,
        #: ni ETM ; trace simulée depuis le journal de QEMU (trace/riscv_trace.py)
        self.arch: str | None = None
        #: composants CoreSight des tables ROM (discover) ; vide : pas de table (QEMU)
        self.components: list = []
        self.discover_log: list[str] = []   # discover : CTI laissés armés, désarmés
        self.setup_log: list[str] = []
        self.setup_error: str | None = None
        #: filtre de la trace ETM : effectif (tel que le matériel l'applique), spécifications
        #: d'origine (re-résolues sur un autre ELF), configuration matérielle programmée
        self.etm_filter = None
        self.etm_filter_specs: tuple[list[str], list[str], list[str]] | None = None
        self.etm_cfg = None
        #: journal des changements de tâche en RAM (`gdbtrace_task_log`), si le firmware en a un
        self.task_log = None
        self._task_log_lock = threading.Lock()
        self._task_from_log = False         # la mesure en cours vient du journal en RAM
        self._task_log_stale = False        # reset ou programmation : journal en RAM périmé
        #: suite des changements de tâche lus dans le journal : (numéro d'entrée, bloc de
        #: contrôle), gardée même pendant une capture SWO (trace par tâche)
        self.task_switches: collections.deque[tuple[int, int]] = collections.deque(maxlen=65_536)
        #: fonction du firmware qui écrit le journal (`--task-hook`, sinon TASK_LOG_WRITER) et
        #: sa plage d'adresses dans l'ELF : chacun de ses appels tracés est un changement
        self.task_hook: str | None = None
        self.task_writer: tuple[int, int] | None = None
        self._segments_cache = None

    # ------------------------------------------------------------------ temps des tâches en RAM
    def setup_task_log(self, symbols) -> None:
        """Anneau `gdbtrace_task_log` du firmware (temps des tâches sans ITM) et fonction qui
        l'écrit (trace par tâche), d'après l'ELF."""
        from .tasktrace import TASK_LOG_HZ_SYMBOL, TASK_LOG_SYMBOL, TaskLogReader
        objects = getattr(symbols, "objects", None) or {}
        obj, hz = objects.get(TASK_LOG_SYMBOL), objects.get(TASK_LOG_HZ_SYMBOL)
        with self._task_log_lock:
            self._task_symbols = symbols
            self.task_log = TaskLogReader(obj[0], hz[0] if hz else None) if obj else None
            self.task_switches.clear()
            self._segments_cache = None
        self._resolve_task_writer()

    def _resolve_task_writer(self) -> None:
        from .tasktrace import TASK_LOG_WRITER
        find = getattr(getattr(self, "_task_symbols", None), "function", None)
        writer = find(self.task_hook or TASK_LOG_WRITER) if find is not None else None
        with self._task_log_lock:
            self.task_writer = (writer.start, writer.start + max(writer.size, 2)) if writer else None
            self._segments_cache = None

    def set_task_hook(self, name: str | None) -> str:
        """Fonction du firmware qui écrit le journal des tâches (`--task-hook`) : chacun de
        ses appels vus dans la trace d'instructions est un changement de tâche. Rend un
        message (trouvée ou non dans l'ELF)."""
        self.task_hook = name or None
        self._resolve_task_writer()
        from .tasktrace import TASK_LOG_WRITER
        shown = self.task_hook or TASK_LOG_WRITER
        if self.task_writer is None:
            return f"--task-hook : fonction {shown} absente de l'ELF (pas de trace par tâche)"
        lo, hi = self.task_writer
        return f"trace par tâche : changements de tâche aux appels de {shown} ({lo:#x}-{hi:#x})"

    def task_clock_hz(self, cpu_hz: int | None) -> int | None:
        """Fréquence des horodatages du temps des tâches : celle que déclare le firmware pour son
        journal en RAM (`gdbtrace_task_log_hz`, démo RIOT : µs), celle du cœur (ITM, SysTick), ou
        celle de mtime pour le journal en RAM d'un RISC-V (QEMU virt : 10 MHz)."""
        if self.task_log_active and self.task_log.hz:
            return self.task_log.hz
        if self.riscv and self.task_log_active:
            from ..core.chrono import MTIME_HZ
            return MTIME_HZ
        return cpu_hz

    def task_clock_label(self) -> str:
        """Horloge des horodatages du journal en RAM, en clair."""
        log = self.task_log
        if log is not None and log.hz:
            return "horloge du firmware, " + f"{log.hz:,}".replace(",", " ") + " Hz"
        return "mtime" if self.riscv else "SysTick"

    @property
    def task_log_active(self) -> bool:
        """Le journal en RAM fait foi : il existe et aucune capture SWO ne tourne (sinon c'est
        l'ITM, jamais les deux). Une source qui ne garde que la fin de chaque exécution (FIFO
        de capture de la RP2350 : `partial`) ne le remplace pas."""
        return self.task_log is not None and (self.source is None
                                               or getattr(self.source, "partial", False))

    def poll_task_log(self, read) -> int:
        """Nouvelles entrées du journal en RAM (cible en marche par le canal live, à l'arrêt
        par gdb) : gardées pour la trace par tâche (`task_switches`), et versées au temps des
        tâches sauf pendant une capture SWO (c'est alors l'ITM). Rend le nombre d'entrées
        versées au temps des tâches."""
        with self._task_log_lock:
            log = self.task_log
            if log is None:
                return 0
            feed = self.source is None or getattr(self.source, "partial", False)
            if self._task_log_stale:        # avant que la cible ne reparte : rien n'en est gardé
                self._task_log_stale = False
                log.forget(read)
                self.task_switches.clear()
                self._segments_cache = None
                if feed:
                    self.tasktrace.reset()
                return 0
            entries = log.poll(read)
            if log.restarted:
                self.task_switches.clear()
                if feed:
                    self.tasktrace.reset()
            first = log.first_seq
            self.task_switches.extend((first + i, tcb) for i, (_ts, tcb) in enumerate(entries))
            if not feed:
                return 0
            self.tasktrace.feed(entries, first)
            self._task_from_log = self._task_from_log or bool(entries)
            return len(entries)

    # ------------------------------------------------------------------ trace par tâche
    def task_trace_reason(self) -> str | None:
        """Pourquoi la trace d'instructions ne peut pas être découpée par tâche (None : elle
        le peut)."""
        from .tasktrace import TASK_LOG_SYMBOL, TASK_LOG_WRITER
        if self.etm is None:
            return "pas de trace d'instructions"
        if self.shown_core is not None:
            return "trace par tâche : cœur de la session seulement (journal des tâches)"
        if self.task_log is None:
            return f"pas de journal des tâches ({TASK_LOG_SYMBOL}) dans l'ELF"
        if self.task_writer is None:
            return (f"écrivain du journal des tâches ({self.task_hook or TASK_LOG_WRITER}) "
                    "absent de l'ELF (--task-hook)")
        return None

    def task_segments(self, read=None, current: int | None = None, name_of=None):
        """Segments de tâche de l'historique de la trace du cœur de la session
        (trace/tasksegments.py), ou None (`task_trace_reason`). `read` : lecture de la mémoire,
        cible arrêtée (le journal est relu d'abord) ; `current` : bloc de contrôle de la tâche
        courante à l'arrêt ; `name_of` : nom d'un bloc de contrôle. Gardés tant que la trace et
        le journal ne changent pas. Rend (segments, événements, position du premier)."""
        if self.task_trace_reason() is not None:
            return None
        if read is not None:
            try:
                self.poll_task_log(read)
            except Exception as exc:  # noqa: BLE001 - journal illisible : déjà lu suffit
                self.on_error(f"journal des tâches illisible : {exc}")
        from .tasksegments import segment
        etm = self.etm
        log = self.task_log
        with self._task_log_lock:
            switches = list(self.task_switches)
            head = log.head if log is not None and log.read_entries + log.lost else None
            if head is None and switches:
                head = switches[-1][0] + 1
            writer = self.task_writer
        key = (etm.generation, etm.resets, etm.events_total, head, current, writer, id(name_of) if
               name_of is not None else None)
        cached = self._segments_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        events = etm.last(etm.history.maxlen or len(etm.history))
        base = etm.events_total - len(events)
        segs = segment(events, base, writer, switches, head if head is not None else 0,
                       current, name_of)
        result = (segs, events, base)
        self._segments_cache = (key, result)
        return result

    # ------------------------------------------------------------------ ETM
    def setup_etm(self, elf: str, symbols, cycle_accurate: bool = False,
                  version: int = 3) -> str | None:
        """Prépare le décodage ETM pour cet ELF. `cycle_accurate` doit refléter la
        configuration de l'ETM (ETMCR bit 12) ; `version` : 3 (M3/M4) ou 4 (M7), voir
        `detect_etm`. Retourne un message si impossible."""
        self.symbols = symbols              # aussi sans décodeur (tampon de la FIFO de capture)
        self.setup_task_log(symbols)
        from ..core.arch import CORTEX_M, elf_arch
        try:
            self.arch = elf_arch(elf)
        except Exception:  # noqa: BLE001 - ELF illisible : l'image le dira
            self.arch = CORTEX_M
        try:
            from .etm.image import CodeImage
            from .etm.trace import EtmTrace
            if self.riscv:                       # trace simulée seulement : RV32 + compressé
                from .riscv_trace import RiscvImage
                image = RiscvImage(elf, getattr(symbols, "extra", ()))
            else:
                image = CodeImage(elf, getattr(symbols, "extra", ()))
            self.etm = EtmTrace(image, symbols, cycle_accurate=cycle_accurate,
                                version=version)
        except Exception as exc:  # noqa: BLE001 - capstone absent, ELF illisible
            self.etm = None
            return f"trace ETM indisponible : {exc}"
        # code mesurable du programme (désassemblage de tout l'ELF, ~1 s) : calculé d'avance,
        # pas au premier affichage de la couverture dans le thread GUI
        cov = self.etm.cov
        threading.Thread(target=lambda: _quietly(cov.universe), name="coverage-universe",
                         daemon=True).start()
        return None

    def retarget(self, elf: str, symbols, cycle_accurate: bool = False) -> str | None:
        """Le programme de la cible a changé : décodage ETM (et simulation QEMU, si elle était
        active) sur le nouveau code. La trace de l'ancien programme est abandonnée."""
        sim = self.etm_sim
        if sim is not None:
            try:
                sim.close()
            except Exception:  # noqa: BLE001
                pass
            self.etm_sim = None
        mtb_sim, mtb = self.mtb_sim, self.mtb
        if mtb_sim is not None:
            try:
                mtb_sim.close()
            except Exception:  # noqa: BLE001
                pass
            self.mtb_sim = None
        version = self.etm.version if self.etm is not None else 3
        msg = self.setup_etm(elf, symbols, cycle_accurate, version)
        if sim is not None and self.etm is not None:
            self.enable_qemu_sim(sim.qmp)
        if self.etm_filter_specs and self.etm is not None:   # mêmes noms, nouvelles adresses
            try:
                self.set_etm_filter(*self.etm_filter_specs, session=getattr(self, "_attached", None))
            except Exception as exc:  # noqa: BLE001 - fonction disparue, cible en marche...
                self.etm_filter = self.etm_filter_specs = None
                self.setup_error = f"filtre ETM abandonné : {exc}"
        if mtb_sim is not None and self.etm is not None:
            self.enable_mtb_sim(mtb_sim.qmp, mtb_sim.size, getattr(self, "_attached", None),
                                autohalt=mtb_sim.autohalt)
        if mtb is not None and self.etm is not None:
            mtb.retarget(self.etm.image)
        self._apply_cycle_model()
        for fn in list(self.etm_listeners):
            fn()
        return msg

    @property
    def riscv(self) -> bool:
        from ..core.arch import is_riscv
        return is_riscv(self.arch)

    def detect_core(self, session) -> int | None:
        """Cœur de la cible arrêtée (CPUID.PARTNO), retenu pour dire ce que sa trace permet
        (`no_trace_reason`). None : illisible, ou cœur RISC-V (pas de CPUID)."""
        if getattr(session, "riscv", False):
            self.arch = session.arch
            self.core = None
            return None
        try:
            self.core = (session.read_u32(CPUID) >> 4) & 0xFFF
        except Exception:  # noqa: BLE001 - cible qui ne répond pas : cœur inconnu
            self.core = None
        self._apply_cycle_model()
        return self.core

    def _apply_cycle_model(self) -> None:
        """Modèle de cycles des durées estimées, d'après le cœur détecté : Cortex-M0 / M0+
        pour un ARMv6-M (QEMU microbit : Cortex-M0), Cortex-M3/M4 sinon. Une vraie MTB est
        celle d'un Cortex-M0+. Le libellé de la vue Timing nomme le modèle."""
        from .etm.cycles import CORTEX_M0P, model_for
        if self.riscv:
            if self.etm is not None and self.etm_sim is not None:
                self.etm.timing_label = "estimé (modèle simple RISC-V, trace simulée)"
            return
        if self.mtb is not None:
            self.mtb.model = model_for(self.core, CORTEX_M0P)
        for sim in (self.etm_sim, self.mtb_sim):
            if sim is not None:
                sim.model = model_for(self.core)
        if self.etm is None:
            return
        if self.mtb is not None:
            self.etm.timing_label = f"estimé (modèle {self.mtb.model.name}, MTB)"
        elif self.mtb_sim is not None:
            self.etm.timing_label = f"estimé (modèle {self.mtb_sim.model.name}, MTB simulée)"
        elif self.etm_sim is not None and self.etm_sim.model.name != "Cortex-M3/M4":
            self.etm.timing_label = f"estimé (modèle {self.etm_sim.model.name}, ETM simulé)"

    @property
    def core_name(self) -> str | None:
        if self.core is None:
            return None
        return CORE_NAMES.get(self.core, f"cœur {self.core:#05x}")

    def no_trace_reason(self) -> str | None:
        """Pourquoi ce cœur n'a ni ITM, ni SWO, ni ETM (ARMv6-M : Cortex-M0, M0+ ; RISC-V), ou
        None."""
        if self.riscv:
            return ("RISC-V : ni ITM, ni SWO, ni ETM ; trace d'instructions simulée sous QEMU "
                    "(--etm-sim) ; temps par tâche : journal gdbtrace_task_log en RAM ; entre "
                    "deux arrêts : chrono de la barre d'état (mtime)")
        if self.core not in ARMV6M:
            return None
        mtb = (" ; trace d'instructions par la MTB si la puce en a une (--mtb-probe, --mtb)"
               if self.core == 0xC60 else "")
        return (f"{self.core_name} (ARMv6-M) : ni ITM, ni SWO, ni ETM{mtb}. Temps passé par "
                "fonction : vue Profil (PC lu en marche, DWT_PCSR) ; par tâche : vue Temps des "
                "tâches (journal gdbtrace_task_log en RAM) ou % CPU de la vue RTOS ; entre deux "
                "arrêts : chrono de la barre d'état (SysTick)")

    def discover(self, session) -> list:
        """Composants CoreSight de la cible arrêtée, par ses tables ROM (trace/coresight.py) :
        ETM présent ou non, sa version, TPIU, CTI, MTB, PMU. Liste vide sans table lisible
        (QEMU) : rien n'en dépend alors."""
        from .coresight import walk
        if getattr(session, "riscv", False):     # pas de CoreSight
            self.components = []
            return self.components
        try:
            self.components = walk(session.read_memory)
        except Exception:  # noqa: BLE001 - cible qui ne répond pas : pas de table
            self.components = []
        from ..core.cti import disarm_stale
        self.discover_log = disarm_stale(session, self.components)
        return self.components

    def has_component(self, kind: str) -> bool | None:
        """La table ROM liste-t-elle un composant de ce type ? None : pas de table lue."""
        if not self.components:
            return None
        return any(c.kind == kind for c in self.components)

    def no_etm_reason(self) -> str | None:
        """Pourquoi la cible n'a pas d'ETM (ARMv6-M, ou table ROM sans ETM), ou None."""
        reason = self.no_trace_reason()
        if reason:
            return reason
        if self.has_component("ETM") is False:
            name = self.core_name or "ce cœur"
            return (f"la table ROM CoreSight de cette puce ({name}) n'a pas d'ETM : pas de trace "
                    "d'instructions ; ITM, profil et trace de données restent possibles")
        return None

    def _require_etm(self) -> None:
        """Refuse clairement une trace ETM sur une puce qui n'en a pas."""
        reason = self.no_etm_reason()
        if reason:
            self.setup_error = reason
            raise RuntimeError(reason)

    def _require_itm(self) -> None:
        """Refuse clairement une trace ITM, SWO ou ETM sur un cœur qui n'en a pas : sinon les
        écritures dans des registres absents échouent sans dire pourquoi."""
        reason = self.no_trace_reason()
        if reason:
            self.setup_error = reason
            raise RuntimeError(reason)

    def detect_etm(self, session) -> int:
        """Architecture de l'ETM de la cible arrêtée : TRCIDR1/ETMIDR si un ETM répond, sinon
        d'après le cœur (CPUID : Cortex-M7 → ETMv4, pour l'ETM simulé de QEMU). Le décodeur
        suit ; retourne 3 ou 4. Retient aussi le cœur (`core`)."""
        from .etm.config import etm_version
        part = self.detect_core(session)
        if self.riscv:                           # pas d'ETM : la trace simulée n'a pas de version
            return self.etm.version if self.etm is not None else 3
        if part in ARMV6M:                       # pas d'ETM : le décodeur garde sa version
            return self.etm.version if self.etm is not None else 3
        from .coresight import find
        listed = find(self.components, "ETM")
        v = listed.etm_version if listed is not None else None
        if v is None:
            v = etm_version(session.read_u32)
        if v not in (2, 3, 4):                   # pas d'ETM lisible (QEMU)
            v = 4 if part == CORTEX_M7 else 3
        v = 4 if v == 4 else 3
        self.set_etm_version(v)
        if v == 4 and self.etm is not None:
            from .etm.config import TRCIDR0, TRCIDR8
            try:                                 # profondeur de spéculation (M7 : 1, M55 : 0)
                spec = session.read_u32(TRCIDR8)
                idr0 = session.read_u32(TRCIDR0)
                commopt = bool(idr0 >> 29 & 1)                        # M55 : 1
                bf = (idr0 >> 18 & 3) == 1                            # M55 de la N6 : 0
            except Exception:  # noqa: BLE001 - ETM simulé (QEMU) : celle du M7
                spec = None
            if spec is not None and spec < 32:
                self.etm.set_max_spec(spec, commopt, bf)
        return v

    def set_etm_version(self, version: int) -> None:
        """Décodeur ETMv3 ou ETMv4 ; la trace déjà décodée est abandonnée en cas de changement."""
        if self.etm is None or self.etm.version == version:
            return
        from .etm.trace import EtmTrace
        old = self.etm
        self.etm = EtmTrace(old.image, old.symbols, cycle_accurate=old.cycle_accurate,
                            version=version, max_spec=old.max_spec, commit_opt1=old.commit_opt1,
                            branch_future=old.branch_future)
        self.etm.simulated, self.etm.timing_label = old.simulated, old.timing_label
        if self.etm_sim is not None:
            self.etm_sim.etm = self.etm
        self._etm_changed()

    # ------------------------------------------------------------------ plusieurs cœurs
    @property
    def shown_etm(self):
        """Trace d'instructions du cœur montré (vues, API) : celle d'un autre cœur choisi, sinon
        celle de la session."""
        return self.core_traces.get(self.shown_core, self.etm) if self.shown_core else self.etm

    def show_core(self, name: str | None) -> bool:
        """Les vues et l'API montrent la trace du cœur `name` (None, ou un cœur sans trace à
        lui : celle de la session). Rend vrai si ce cœur a sa trace."""
        self.shown_core = name if name in self.core_traces else None
        self._etm_changed()
        return self.shown_core is not None

    def add_core_trace(self, name: str, elf: str, symbols, trace_id: int, cpu: int | None = None):
        """Trace d'un autre cœur, flux `trace_id` du même funnel : décodeur sur son ELF ; sous
        QEMU (`cpu` : indice du CPU), son journal est encodé et routé avec celui du CPU 0 ; sur
        une capture TPIU, son flux part vers lui."""
        from .etm.image import CodeImage
        from .etm.trace import EtmTrace
        version = self.etm.version if self.etm is not None else 3
        simulated = self.etm_sim is not None
        et = EtmTrace(CodeImage(elf, getattr(symbols, "extra", ())), symbols,
                      cycle_accurate=simulated or (self.etm is not None and self.etm.cycle_accurate),
                      version=version)
        et.simulated = simulated
        self.core_traces[name] = et
        self.core_ids[name] = trace_id
        self.core_streams[name] = _CoreStream(et, self._etm_changed, self.on_error)
        if simulated and cpu is not None:
            self.etm_sim.extra[cpu] = (trace_id, et.image, et)
        if self.session is not None:
            self.session.add_etm_stream(trace_id, self.core_streams[name].feed)
        return et

    def configure_core_etm(self, name: str, session, cfg=None) -> list[str]:
        """Programme l'ETM d'un autre cœur (par sa session, cible arrêtée) : son ID de trace,
        sans toucher au TPIU (déjà programmé avec le premier cœur)."""
        import copy

        from .etm.config import EtmConfig
        if name not in self.core_ids:
            raise RuntimeError(f"cœur {name} : pas de trace déclarée (add_core_trace)")
        c = copy.copy(cfg or self.etm_cfg or EtmConfig())
        c.trace_id = self.core_ids[name]
        c.tpiu = False
        c.version = self.core_traces[name].version
        c.filter = None
        log = [f"{name} : {reg} = {val:#010x}" for reg, val in c.apply(session)]
        if self.tmc is not None and hasattr(self.tmc, "add_core"):   # FIFO de la RP2350
            log += self.tmc.add_core(name, session)
        return log

    def enable_qemu_sim(self, qmp) -> None:
        from .etm.qemu_sim import QemuEtmSim
        from .etm.trace import EtmTrace
        if self.etm is not None and self.riscv:  # journal de QEMU versé tel quel, sans encodeur
            from .riscv_trace import QemuRiscvSim
            self.etm.simulated = True
            self.etm_sim = QemuRiscvSim(qmp, self.etm.image, self.etm)
            self._apply_cycle_model()
            return
        if self.etm is not None:
            if self.etm.version == 3 and not self.etm.cycle_accurate:
                # la simulation ETMv3 encode en cycle-accurate
                self.etm = EtmTrace(self.etm.image, self.etm.symbols, cycle_accurate=True)
            self.etm.simulated = True            # cycles du modèle : durées estimées
            self.etm_sim = QemuEtmSim(qmp, self.etm.image, self.etm)
            self.etm_sim.filter = self.etm_filter
            self._apply_cycle_model()

    # ------------------------------------------------------------------ MTB (Cortex-M0+)
    def enable_mtb_sim(self, qmp, size: int = 1024, session=None, autohalt: bool = False) -> None:
        """MTB simulée sous QEMU : tampon de `size` octets (les `size / 8` derniers branchements
        de chaque exécution ; 0 : illimité) ; `autohalt` : arrêts internes simulés, trace
        complète."""
        from .mtb_capture import QemuMtbSim
        if self.etm is not None:
            self.mtb_sim = QemuMtbSim(qmp, self.etm.image, self.etm, size, autohalt=autohalt)
            self._apply_cycle_model()
            if session is not None:
                self.mtb_sim.last_pc = session.register("pc")
                if autohalt:
                    self.mtb_sim.start_halter(session)
                    session.set_stop_interceptor(self._intercept)

    def setup_mtb(self, session, base: int, buffer: int, size: int, autohalt: bool = False):
        """MTB d'une vraie cible (arrêtée) : programmation, puis lecture à chaque arrêt ; en
        AUTOHALT, la MTB arrête le cœur à chaque tampon plein : arrêts internes, invisibles."""
        from .mtb_capture import MtbCapture
        if self.etm is None:
            raise RuntimeError("trace d'instructions indisponible (capstone requis)")
        self.mtb = MtbCapture(session, self.etm.image, base, buffer, size, autohalt=autohalt)
        self._apply_cycle_model()
        self.attach_session(session)
        if autohalt:
            session.set_stop_interceptor(self._intercept)
        return self.mtb.state

    # ------------------------------------------------------------------ AUTOHALT : arrêts internes
    def _autohalt_source(self):
        for src in (self.mtb, self.mtb_sim):
            if src is not None and src.autohalt:
                return src
        return None

    def _intercept(self, reason: dict) -> bool:
        """Thread lecteur de gdb : un arrêt non demandé, MTB en AUTOHALT → arrêt interne,
        traité en tâche de fond (jamais d'appel gdb ici)."""
        if self._autohalt_source() is None or getattr(self, "_attached", None) is None:
            return False
        import threading
        self.etm_busy = True
        threading.Thread(target=self._internal_stop, name="mtb-autohalt-stop", daemon=True).start()
        return True

    def _internal_stop(self) -> None:
        """Vide la MTB ; relance la cible si c'est elle qui l'a arrêtée, sinon livre l'arrêt."""
        session = self._attached
        halted = False
        try:
            pc = session.register("pc")
            if self.mtb_sim is not None and self.mtb_sim.path is not None:
                halted = self.mtb_sim.take_halt()
                if halted:                          # tronçon mis de côté, converti à l'arrêt
                    self.mtb_sim.stash_run(pc)      # visible ; journal du suivant (pas de hook)
                    self.mtb_sim.start_run()
            if self.mtb is not None:
                errors = self.mtb.decoder.stats.errors
                self.etm.feed_events(self.mtb.collect(), errors=self.mtb.decoder.stats.errors - errors)
                halted = halted or self.mtb.halted
        except Exception as exc:  # noqa: BLE001
            self.post(self.on_error, f"MTB (AUTOHALT) : {exc}")
            halted = False
        finally:
            self.etm_busy = False
        # pas de rafraîchissement des vues à chaque tampon : rendre une longue trace prend du
        # temps et figerait l'interface ; elles se mettent à jour à l'arrêt visible
        if not halted:
            self._etm_changed()
        try:
            if halted:
                session.resume_internal()
            else:
                session.deliver_stop()
        except Exception as exc:  # noqa: BLE001
            self.post(self.on_error, f"MTB (AUTOHALT) : reprise impossible : {exc}")
            session.deliver_stop(force=True)

    def source_label(self) -> str:
        """D'où vient la trace d'instructions (libellé des vues), et son filtre."""
        label = self._source_label()
        return f"{label} — {self.etm_filter.describe()}" if self.etm_filter is not None else label

    def _source_label(self) -> str:
        if self.mtb_sim is not None:
            if self.mtb_sim.autohalt:
                return f"MTB simulée (QEMU, AUTOHALT, {self.mtb_sim.autohalts} arrêts)"
            return "MTB simulée (QEMU" + (f", {self.mtb_sim.size} octets)" if self.mtb_sim.size
                                          else ", tampon illimité)")
        if self.mtb is not None:
            return f"MTB (AUTOHALT, {self.mtb.autohalts} arrêts)" if self.mtb.autohalt else "MTB"
        if self.tmc is not None:
            full = ", tampon plein : début de l'exécution perdu" if self.tmc.last_wrapped else ""
            where = getattr(self.tmc, "where", "en RAM")
            return f"ETM par {self.tmc.label} ({self.tmc.size >> 10} Ko {where}{full})"
        if self.etm_sim is not None:
            return "trace simulée (QEMU, RISC-V)" if self.riscv else "ETM simulé (QEMU)"
        return "capture ETM" if self.active else "trace ETM"

    # ------------------------------------------------------------------ cycle des exécutions
    def _etm_feed(self, data: bytes, flush: bool = False) -> None:
        """Octets ETM du déformateur TPIU (fil SWO) : mis en file pour le fil de décodage.
        `flush` : fin d'une exécution (ETR lu à l'arrêt), valider ses derniers éléments."""
        rec = self._etm_recorder
        if rec is not None:                     # ETR : le flux ETM est le flux brut
            rec.gap() if data is _ETM_GAP else rec.write(data)
        with self._etm_cv:
            self._etm_q.append(data)
            if flush:
                self._etm_flush_pending = True
            self.etm_backlog += len(data)
            while self.etm_backlog > ETM_MAX_BACKLOG and len(self._etm_q) > 1:
                old = self._etm_q.popleft()
                self.etm_backlog -= len(old)
                self.etm_dropped += len(old)
                self._etm_lost_pending = True
            if self._etm_thread is None or not self._etm_thread.is_alive():
                self._etm_thread = threading.Thread(target=self._etm_loop, name="etm-decoder",
                                                    daemon=True)
                self._etm_thread.start()
            self._etm_cv.notify()

    def _etm_loop(self) -> None:
        while True:
            with self._etm_cv:
                while not self._etm_q:
                    self._etm_cv.wait()
                # jusqu'au prochain trou du SWO (marqueur), qui ouvre le lot suivant
                lost = self._etm_q[0] is _ETM_GAP
                if lost:
                    self._etm_q.popleft()
                parts = []
                while self._etm_q and self._etm_q[0] is not _ETM_GAP:
                    parts.append(self._etm_q.popleft())
                data = b"".join(parts)
                lost = lost or self._etm_lost_pending
                self._etm_lost_pending = False
                self._etm_decoding = True
            etm = self.etm
            try:
                if etm is not None and lost:
                    etm.discontinuity()
                for i in range(0, len(data), ETM_CHUNK):
                    self._yield_to_gui()
                    if etm is not None and etm is self.etm:
                        etm.feed(data[i:i + ETM_CHUNK])
                    with self._etm_cv:
                        self.etm_backlog -= min(ETM_CHUNK, len(data) - i)
                    self._etm_changed()
            except Exception as exc:  # noqa: BLE001 - le fil de décodage ne doit pas mourir
                self.on_error(f"décodage ETM : {type(exc).__name__}: {exc}")
                with self._etm_cv:
                    self.etm_backlog = sum(len(d) for d in self._etm_q)
            finally:
                with self._etm_cv:
                    flush = self._etm_flush_pending and not self._etm_q
                    if flush:
                        self._etm_flush_pending = False
                if flush and etm is not None and etm is self.etm:
                    try:
                        if etm.flush():
                            self._etm_changed()
                    except Exception as exc:  # noqa: BLE001
                        self.on_error(f"décodage ETM : {type(exc).__name__}: {exc}")
                with self._etm_cv:
                    self._etm_decoding = False
                    drained = not self._etm_q
                    self._etm_cv.notify_all()
                if drained:                         # les vues en attente du décodage redessinent
                    self._etm_changed()

    def etm_pending(self) -> bool:
        """Trace ETM reçue pas encore décodée (cœur de la session ou autres cœurs)."""
        with self._etm_cv:
            if self._etm_q or self._etm_decoding:
                return True
        return any(c.pending() for c in self.core_streams.values())

    def _etm_changed(self) -> None:
        """Prévient les vues que la trace a changé. Pendant une capture continue, la trace
        change à chaque paquet reçu : une seule notification en attente à la fois, et au plus
        une par ETM_NOTIFY_PERIOD ; la dernière part toujours (fin de flux). Sinon le thread
        GUI ne fait plus que redessiner les vues, et la fenêtre gèle."""
        with self._notify_lock:
            if self._notify_pending:
                return
            self._notify_pending = True
            delay = self._notify_last + ETM_NOTIFY_PERIOD - time.monotonic()
        if delay <= 0:
            self.post(self._fire_etm_changed)
        else:
            t = threading.Timer(delay, self.post, args=(self._fire_etm_changed,))
            t.daemon = True
            t.start()

    def _fire_etm_changed(self) -> None:
        with self._notify_lock:
            self._notify_pending = False
            self._notify_last = time.monotonic()
        for fn in list(self.etm_listeners):
            fn()

    def _sims(self) -> list:
        return [s for s in (self.etm_sim, self.mtb_sim) if s is not None]

    def attach_session(self, session) -> None:
        """Branche la trace sur la session : simulation activée avant chaque reprise,
        conversion (ou lecture de la MTB) à chaque arrêt. Une seule fois par session."""
        if getattr(self, "_attached", None) is session:
            return
        self._attached = session
        session.add_resume_hook(self.on_target_running)
        session.on_event(self._session_event)
        if getattr(session, "state", None) == "stopped" \
                and (getattr(session, "stop_reason", None) or {}).get("reason") in STALE_STOPS:
            self._task_log_stale = True     # programmée à la connexion, pas encore repartie

    def _session_event(self, kind: str, data: dict) -> None:
        """Thread lecteur : rien de bloquant. Un reset ou une programmation rend le journal des
        tâches en RAM périmé : oublié à sa lecture suivante, au plus tard à la reprise."""
        if kind != "stopped":
            return
        if (data or {}).get("reason") in STALE_STOPS:
            self._task_log_stale = True
        self.on_target_stopped()

    def _yield_to_gui(self) -> None:
        """Un fil de travail laisse passer les rappels du GUI (GIL, commandes gdb), un moment au
        plus."""
        end = time.monotonic() + ETM_YIELD_MAX
        while self.gui_busy() and time.monotonic() < end:
            time.sleep(0.005)

    def etm_settled(self) -> bool:
        """Trace de la dernière exécution entièrement convertie et décodée."""
        return (not self.etm_busy and all(s.path is None for s in self._sims())
                and not self.etm_pending())

    def wait_etm(self, timeout: float = 30.0) -> bool:
        """Attend la fin de la conversion de la trace de la dernière exécution."""
        import time
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.etm_settled():
                return True
            time.sleep(0.02)
        return False

    def on_target_running(self) -> None:
        """Avant chaque reprise : journal QEMU de la nouvelle exécution. Si la trace de la
        précédente est encore en conversion (ou la MTB en lecture), on l'attend : sinon cette
        exécution serait perdue (ou la MTB remise à zéro pendant qu'elle trace)."""
        self._drain_cut.set()
        attached = getattr(self, "_attached", None)
        if self._task_log_stale and (self.task_log is None or attached is None):
            self._task_log_stale = False    # pas de journal : la cible repart, rien à oublier
        elif self._task_log_stale:
            try:
                self.poll_task_log(attached.read_memory)    # oublié avant que le firmware n'écrive
            except Exception:  # noqa: BLE001 - illisible : oublié à la lecture suivante
                pass
        if self.etm_busy:
            self.wait_etm()
        if self.etm is not None:
            self.etm.resumed()                  # la resynchronisation qui suit n'est pas un trou
        if self._etm_off is not None:           # ETMv4 coupé à l'arrêt : rallumé
            from .etm.config import TRCPRGCTLR
            session, self._etm_off = self._etm_off, None
            try:
                session.write_u32(TRCPRGCTLR, 1)
            except Exception as exc:  # noqa: BLE001
                self.on_error(f"ETM : remise en marche impossible : {exc}")
        if self.tmc is not None:                # tampon vidé, ETM rallumé
            for name in getattr(self.tmc, "cores", {}):   # autres cœurs : nouvelle exécution
                if name in self.core_traces:
                    self.core_traces[name].resumed()
            try:
                self.tmc.restart()
            except Exception as exc:  # noqa: BLE001
                self.on_error(f"relance de la capture par {getattr(self.tmc, 'label', 'l\'ETR')} "
                              f"impossible : {exc}")
            else:
                self._start_etr_stream()
        for sim in self._sims():
            if sim.path is None:
                try:
                    sim.start_run()
                except Exception as exc:  # noqa: BLE001
                    self.on_error(f"trace simulée : {exc}")

    def on_target_stopped(self) -> None:
        """Fin d'une exécution, en tâche de fond : sous QEMU, conversion du journal en trace ;
        sur une cible avec MTB, lecture et remise à zéro du tampon. ETM capturé : le dernier
        élément (spéculatif en ETMv4 ; en ETMv3, retenu au cas où une exception l'annulerait)
        est validé ; ETMv4 par SWO, après que la fin de sa trace est arrivée (`_drain_etm_swo`)."""
        if self.mtb_sim is not None and self.mtb_sim.autohalt:
            self.mtb_sim.clear_halt()
        jobs = [s for s in self._sims() if s.path is not None]
        mtb, tmc = self.mtb, self.tmc
        session = getattr(self, "_attached", None)
        if not jobs and mtb is None and tmc is None:
            for stream in self.core_streams.values():   # autres cœurs (capture TPIU)
                stream.stop()
            if self._drains_etm_swo(session):
                def drain():
                    try:
                        self._drain_etm_swo(session)
                    except Exception as exc:  # noqa: BLE001
                        self.post(self.on_error, f"ETM : fin de la trace : {exc}")
                    finally:
                        self._flush_etm()
                        self.etm_busy = False
                    self._etm_changed()
                self._drain_cut.clear()
                self.etm_busy = True          # avant le thread : wait_etm() ne peut pas le manquer
                threading.Thread(target=drain, name="etm-drain", daemon=True).start()
                return
            self._flush_etm()
            return

        def work():
            try:
                pc = session.register("pc") if session is not None and self.mtb_sim is not None else None
                for sim in jobs:
                    sim.end_run(pc)
                if mtb is not None:
                    errors = mtb.decoder.stats.errors
                    self.etm.feed_events(mtb.collect(), errors=mtb.decoder.stats.errors - errors)
                if tmc is not None and session is not None:
                    self._stop_etr_stream()         # avant la lecture du reste, par gdb
                    # décodé par le fil ETM, par tranches qui laissent la main au GUI (d'un
                    # bloc, le verrou de la trace serait tenu des secondes : vues figées)
                    data = tmc.collect()
                    if self.etm is not None and getattr(tmc, "etm", True):
                        if tmc.last_wrapped:     # tampon plein : son début est perdu
                            self._etm_feed(_ETM_GAP)
                        if data:
                            self._etm_feed(data, flush=True)
                        elif self.etm.flush():
                            self._etm_changed()
                    self._feed_core_streams(tmc)
            except Exception as exc:  # noqa: BLE001
                self.post(self.on_error, f"trace d'instructions : {exc}")
            finally:
                self.etm_busy = False
            self._etm_changed()
        self.etm_busy = True          # avant le thread : wait_etm() ne peut pas le manquer
        threading.Thread(target=work, name="trace-run", daemon=True).start()

    def _feed_core_streams(self, tmc) -> None:
        """Flux des autres cœurs lus avec celui de la session (FIFO de la RP2350) : chacun vers
        son décodeur, après un trou si l'anneau a tourné ou si le cœur tournait pendant la
        lecture ; puis validé (fin d'une exécution)."""
        streams = getattr(tmc, "last_streams", None)
        if streams is None:
            return
        from .rpfifo import FifoItmSource
        if isinstance(self.source, FifoItmSource):      # ITM du cœur de la session
            try:
                self.source.push(streams.get(self.source.stream_id, b""), gap=tmc.last_wrapped)
            except Exception as exc:  # noqa: BLE001
                self.post(self.on_error, f"ITM : {exc}")
        for name, sid in self.core_ids.items():
            stream = self.core_streams.get(name)
            if stream is None:
                continue
            if tmc.last_wrapped or getattr(tmc, "core_cut", {}).get(name):
                stream.feed(_ETM_GAP)
            if streams.get(sid):
                stream.feed(streams[sid])
            stream.stop()

    def _flush_etm(self) -> None:
        """Fin d'une exécution : le dernier élément de la trace ETM capturée est validé, après
        le décodage de ce qui est encore en file."""
        if self.etm is None:
            return
        with self._etm_cv:                  # trace encore en file : validé après son décodage
            if self._etm_q or self._etm_decoding:
                self._etm_flush_pending = True
                return
        if self.etm.flush():
            self._etm_changed()

    def _drains_etm_swo(self, session) -> bool:
        """ETMv4 réel par SWO, capture en direct : la fin de sa trace est à vider à l'arrêt."""
        return (session is not None and self.etm_swo and self.etm is not None
                and not self.etm.simulated and self.etm.version == 4
                and isinstance(self.source, TcpSwoSource) and self.session is not None)

    def _drain_etm_swo(self, session, words: int = 8, quiet: float = 0.1,
                       timeout: float = 1.5) -> None:
        """ETMv4 par SWO, cible arrêtée : la fin de la trace de l'exécution reste dans l'ETM
        (sa FIFO garde ses derniers paquets tant que le cœur est arrêté) et dans la dernière
        trame du TPIU, émise seulement quand la suivante se remplit (FFCR.FOnMan est sans effet
        sur le TPIU d'un Cortex-M7). L'ETM est coupé (TRCPRGCTLR = 0 : il vide sa FIFO puis se
        met au repos ; rallumé à la reprise, sa resynchronisation n'est pas un trou), puis
        `words` mots ITM écrits par le débogueur poussent la dernière trame (`swo.ITM_PUSH`,
        retirés du flux). On attend ensuite que les octets cessent d'arriver (`quiet` s sans
        rien, `timeout` au plus) ; une reprise n'attend pas (`_drain_cut` : pas à pas). Mesuré
        sur la F746 : sans cela, aucune trace n'atteint le breakpoint ; avec, toutes celles qui
        ne débordent pas au moment de l'arrêt (`EtmTrace.flush` marque les autres d'un trou)."""
        from .config import ITM_TCR, ITM_TER
        from .etm.config import TRCPRGCTLR, TRCSTATR, TRCSTATR_IDLE
        from .swo import ITM_PUSH
        session.write_u32(TRCPRGCTLR, 0)
        self._etm_off = session
        for _ in range(50):
            if session.read_u32(TRCSTATR) & TRCSTATR_IDLE:
                break
        ter = session.read_u32(ITM_TER)
        if session.read_u32(ITM_TCR) & 1 and ter:     # ITM actif : un port ouvert pousse
            stim = 0xE0000000 + 4 * (ter.bit_length() - 1)
            for _ in range(words):                     # bien plus lent que la FIFO de l'ITM
                if self._drain_cut.is_set():
                    return
                session.write_u32(stim, ITM_PUSH)
        trace = self.session
        seen, calm = trace.bytes, time.monotonic()
        end = calm + timeout
        while time.monotonic() < end and not self._drain_cut.wait(0.02):
            if trace.bytes != seen:
                seen, calm = trace.bytes, time.monotonic()
            elif time.monotonic() - calm >= quiet:
                break

    def configure_etm(self, cfg, session) -> list[str]:
        """Programme l'ETM et le TPIU (cible arrêtée) ; le décodeur suit l'architecture de
        l'ETM détectée (v3 ou v4)."""
        self._require_etm()
        if self.etm is not None:                # ETM illisible (QEMU) : version déjà détectée
            cfg.version = self.etm.version
        cfg.dwt_reserved = tuple(self.datatrace.vars)   # comparateurs de la trace de données
        if cfg.filter is None and self.etm_filter_specs and self.etm is not None:
            from .etm.filter import build_filter   # filtre demandé avant la programmation
            cfg.filter = build_filter(*self.etm_filter_specs, symbols=self.etm.symbols)
        log = [f"{name} = {val:#010x}" for name, val in cfg.apply(session)]
        self.etm_cfg = cfg
        self.etm_filter = cfg.effective_filter()
        log.append(cfg.summary())
        self.set_etm_version(cfg.version)
        if self.etm is not None and self.etm.version == 3 and not self.etm.simulated:
            if self.etm.cycle_accurate != cfg.cycle_accurate:   # option refusée par l'ETM
                self._rebuild_etm(cfg.cycle_accurate)
            eff = cfg.effective_filter()        # blocs du DWT : trous de latence comblés
            self.etm.set_heal_ranges(eff.ranges if eff is not None else None)
        self.attach_session(session)            # ETMv4 : validation à chaque arrêt
        return log

    def _rebuild_etm(self, cycle_accurate: bool) -> None:
        """Décodeur refait pour le mode réel de l'ETM (la trace déjà décodée est abandonnée)."""
        from .etm.trace import EtmTrace
        old = self.etm
        self.etm = EtmTrace(old.image, old.symbols, cycle_accurate=cycle_accurate,
                            version=old.version, max_spec=old.max_spec, commit_opt1=old.commit_opt1,
                            branch_future=old.branch_future)
        self.etm.simulated, self.etm.timing_label = old.simulated, old.timing_label
        if self.etm_sim is not None:
            self.etm_sim.etm = self.etm
        self._etm_changed()

    def set_etm_filter(self, ranges=(), start=(), stop=(), session=None) -> list[str]:
        """Filtre de la trace ETM : plages (`fib`, `main.c`, `0x100-0x200`), adresses de
        démarrage et d'arrêt (`fib`, `main.c:59`, `0x1f4`) ; tout vide : tout le code.
        ETM réel déjà programmé : reprogrammé (cible arrêtée) ; ETM simulé : appliqué au chemin
        de QEMU, avec les limites du matériel (blocs alignés du DWT en ETMv3). La couverture se
        limite aux plages demandées. Retourne le journal."""
        from .etm.config import EtmConfig
        from .etm.filter import build_filter
        if self.etm is None:
            raise RuntimeError("trace ETM indisponible (capstone requis, ou pas d'ELF)")
        flt = build_filter(ranges, start, stop, self.etm.symbols)
        log: list[str] = []
        if self.etm_cfg is not None:            # ETM matériel : reprogrammé avec ce filtre
            if session is None or session.state != "stopped":
                raise RuntimeError("arrêter la cible pour reprogrammer l'ETM")
            self.etm_cfg.filter = flt if flt.active else None
            # configure_etm reprend les spécifications enregistrées quand le filtre est vide :
            # mises à jour d'abord, sinon un filtre retiré serait reprogrammé tel quel
            self.etm_filter_specs = (list(ranges), list(start), list(stop)) if flt.active else None
            log = self.configure_etm(self.etm_cfg, session)
            eff = self.etm_cfg.effective_filter()
        elif self.riscv:                        # trace simulée RISC-V : le filtre tel quel
            eff = flt if flt.active else None
        else:                                   # ETM simulé (ou ETM pas encore programmé)
            cfg = EtmConfig(version=self.etm.version, filter=flt if flt.active else None,
                            dwt_reserved=tuple(self.datatrace.vars))
            cfg._etm4_filter() if cfg.version == 4 else cfg._etm3_filter()   # limites du matériel
            eff = cfg.effective_filter()
        self.etm_filter = eff
        self.etm_filter_specs = (list(ranges), list(start), list(stop)) if flt.active else None
        if self.etm_sim is not None:
            self.etm_sim.filter = eff
        self.etm.cov.set_scope(flt.ranges or None)
        self._etm_changed()
        log.append(eff.describe() if eff is not None else "filtre ETM retiré : tout le code est tracé")
        return log

    # ------------------------------------------------------------------ trace de données (DWT)
    def trace_variable(self, session, expr: str, access: str = "write", pc: bool = False,
                       cpu_hz: int | None = None) -> list[str]:
        """Var.TRACE (cible arrêtée) : un comparateur du DWT émet la valeur de `expr` à chaque
        accès (`access` : write, read, rw ; `pc` : avec le PC de l'instruction). Les échantillons
        arrivent par la capture SWO ou de trace (ITM). Retourne le journal."""
        from .datatrace import DEMCR, DWT_CTRL, TracedVar, comparator_writes, dwt_is_v8m, variable_layout
        if access not in ("write", "read", "rw"):
            raise ValueError("accès : write, read ou rw")
        if session is None or session.state != "stopped":
            raise RuntimeError("arrêter la cible pour programmer le DWT")
        self._require_itm()                     # les échantillons sortent par l'ITM
        if cpu_hz:
            self.datatrace.cpu_hz = cpu_hz
        self.untrace_variable(session, expr, quiet=True)          # reprogrammée si déjà tracée
        addr, size, layout = variable_layout(session, expr)
        session.write_u32(DEMCR, session.read_u32(DEMCR) | 1 << 24)
        numcomp = min((session.read_u32(DWT_CTRL) >> 28) & 0xF, 4) or 4
        taken = set(self.datatrace.vars)
        if self.etm_cfg is not None:            # filtre ETMv3, ou ETMv4 par le DWT (M55)
            taken |= set(self.etm_cfg.dwt_used)
        free = [n for n in range(numcomp - 1, -1, -1) if n not in taken]
        if not free:
            raise RuntimeError(f"plus de comparateur du DWT libre ({numcomp} : variables tracées et "
                               "filtre de l'ETM) ; arrêter la trace d'une variable")
        var = TracedVar(expr, addr, size, free[0], access, pc, layout)
        log = []
        for name, reg, value in comparator_writes(var, v8m=dwt_is_v8m(session.read_u32)):
            session.write_u32(reg, value)
            log.append(f"{name} = {value:#010x}")
        self.datatrace.add(var)
        log.append(f"trace de {expr} ({size} octets à {addr:#010x}, {access}"
                   + (", avec le PC" if pc else "") + f") : comparateur {var.comparator}")
        if self.source is None:
            log.append("pas de capture SWO ou de trace en cours pour l'instant : les valeurs "
                       "arriveront avec elle (--swo-config, Trace › ETM par SWO…, vue ITM)")
        return log

    # ------------------------------------------------------------------ SNOOPer
    def _live_read(self, addr: int, n: int) -> bytes:
        live = self.live
        if live is None:
            raise RuntimeError("pas de canal mémoire en marche")
        return live.read(addr, n)

    def snoop(self, session, expr: str, period_ms: int = 10) -> list[str]:
        """Variable échantillonnée toutes les `period_ms` ms par le canal mémoire, cible en
        marche, sans trace (core/snooper.py). Cible arrêtée (disposition par gdb). La période
        est commune à toutes les variables échantillonnées."""
        from ..core.snooper import Snooper
        from .datatrace import variable_layout
        if session is None or session.state != "stopped":
            raise RuntimeError("arrêter la cible pour ajouter une variable échantillonnée")
        if self.live is None:
            raise RuntimeError("pas de canal mémoire en marche pour ce serveur (OpenOCD, ST-LINK "
                               "ou QEMU) : variable non échantillonnée")
        addr, size, layout = variable_layout(session, expr, sizes=(1, 2, 4, 8),
                                             why="échantillonnage de 1, 2, 4 ou 8 octets")
        if self.snooper is None:
            self.snooper = Snooper(self.datatrace, self._live_read,
                                   lambda: session.state == "running", period_ms)
        self.snooper.period_ms = max(1, int(period_ms))
        self.snooper.is_running = lambda: session.state == "running"     # session courante
        self.snooper.add(expr, addr, size, layout)
        return [f"{expr} échantillonnée toutes les {self.snooper.period_ms} ms ({size} octets à "
                f"{addr:#010x}, canal mémoire, horloge de l'hôte)"]

    def unsnoop(self, expr: str | None = None) -> list[str]:
        """Arrête l'échantillonnage de `expr` (de toutes sans argument)."""
        if self.snooper is None:
            return []
        return self.snooper.remove(expr)

    def untrace_variable(self, session, expr: str | None = None, quiet: bool = False) -> list[str]:
        """Arrête la trace de `expr` (toutes les variables si None) ; comparateur libéré."""
        from .datatrace import DWT_COMP0
        log = []
        for comp, var in list(self.datatrace.vars.items()):
            if expr is not None and var.expr != expr or comp < 0:   # < 0 : échantillonnée
                continue
            if session is not None and session.state == "stopped":
                session.write_u32(DWT_COMP0 + 16 * comp + 8, 0)
            self.datatrace.remove(comp)
            log.append(f"trace de {var.expr} arrêtée (comparateur {comp} libéré)")
        if not log and not quiet and expr is not None:
            raise KeyError(f"« {expr} » n'est pas tracée")
        return log

    def start_etm_swo(self, session, target=None, cpu_hz: int = 0, swo_hz: int = 2_000_000,
                      stall: bool = False, stm32: bool = False, port: int = 3443,
                      swo: str | None = None, swo_file: str | None = None,
                      cycle_accurate: bool = False, timestamps: bool = False) -> list[str]:
        """ETM par la broche SWO (cible arrêtée) : TPIU avec formateur (ETM ID 2, ITM ID 1),
        capture du SWO, puis programmation de l'ETM. La capture est servie par OpenOCD
        (`--openocd`, ou `--remote` avec `--tcl`) sur `port`, ou ailleurs : `swo` (HOST:PORT,
        Orbuculum, J-Link) ou `swo_file` (capture rejouée). Retourne le journal ; en cas
        d'échec, la cause reste dans `setup_error` (vues Couverture et Trace)."""
        from ..core.target import OpenOcdTarget, RemoteTarget
        from .etm.config import EtmConfig
        self.setup_error = None
        try:
            self._require_etm()
            served = isinstance(target, OpenOcdTarget) or (isinstance(target, RemoteTarget)
                                                           and bool(target.tcl_port))
            if not (served or swo or swo_file):
                raise RuntimeError("la sonde ne sert pas le SWO : --openocd, ou --remote … avec "
                                   "--tcl HOST:PORT (OpenOCD lancé à part), ou --swo HOST:PORT")
            if self.etm is None:
                raise RuntimeError("trace ETM indisponible (capstone requis, ou pas d'ELF)")
            if cpu_hz <= 0:
                raise ValueError("préciser la fréquence du cœur (--cpu-hz)")
            host = (target.tcl_host or target.host) if isinstance(target, RemoteTarget) else "127.0.0.1"
            cfg = SwoConfig(cpu_hz=cpu_hz, swo_hz=swo_hz, ports=0xFFFFFFFF, formatter=True)
            log = self.configure_target(cfg, session, target, port, host)
            if swo:
                h, _, p = swo.rpartition(":")
                self.start_tcp(h or "127.0.0.1", int(p), formatter=True)
                log.append(f"capture SWO TCP {h or '127.0.0.1'}:{p} démarrée")
            elif swo_file:
                self.start_file(swo_file, formatter=True)
                log.append(f"capture SWO rejouée : {swo_file}")
            etm = EtmConfig(port="swo", cpu_hz=cpu_hz, swo_hz=swo_hz, stall=stall, stm32=stm32,
                            cycle_accurate=cycle_accurate, timestamps=timestamps)
            if timestamps:
                from .chips import detect_chip
                chip = detect_chip(session.read_u32)
                line = chip.start_timestamps(session.read_u32, session.write_u32) if chip else None
                if line:
                    log.append(line)
            log += self.configure_etm(etm, session)
        except Exception as exc:
            self.setup_error = f"ETM par SWO : {exc}"
            raise
        self.etm_swo = True
        self.setup_log = log
        return log

    def start_itm_fifo(self, session, chip, stream_id: int = 1,
                       buffer: tuple[int, int] | None = None) -> list[str]:
        """ITM du cœur de la session lu par la FIFO de capture de la RP2350 (`rpfifo.py`), à
        chaque arrêt : avec l'ETM s'il est capturé (`start_etm_tmc`, avant ou après), sinon une
        capture de l'ITM seul. Retourne le journal."""
        from . import rpfifo
        log = []
        if self.tmc is None:
            symbols = getattr(self.etm, "symbols", None) or getattr(self, "symbols", None)
            buffer = buffer or rpfifo.buffer_from_symbols(symbols)
            if buffer is None:
                self.setup_error = ("ITM par la FIFO de capture : réserver un tableau "
                                    "`__trace_buffer__` (32 Ko au plus, aligné sur sa taille)")
                raise RuntimeError(self.setup_error)
            tmc = rpfifo.FifoCapture(session, chip, *buffer, etm=False)
            tmc.itm = True
            log += tmc.setup()
            tmc.pause = self._yield_to_gui
            self.tmc = tmc
            self.attach_session(session)
        else:
            log += self.tmc.set_itm(True)
        src = rpfifo.FifoItmSource(stream_id)
        self._start(src, formatter=False, etm_sink=False)
        log.append(f"ITM (ID {stream_id}) lu par la FIFO de capture, à chaque arrêt")
        return log

    def start_etm_tmc(self, session, buffer: tuple[int, int] | None = None, stall: bool = False,
                      chip=None, cycle_accurate: bool = False, timestamps: bool = False,
                      live=None, probe: str | None = None, width: int = 4) -> list[str]:
        """ETM écrit en RAM par la puce (cible arrêtée) : l'ETR d'un STM32N6 (funnel, ETF,
        ETR), la FIFO de capture et le DMA d'une RP2350 (funnel, TPIU, `rpfifo.py`) ; ETM
        programmé, tampon lu à chaque arrêt. `buffer` : (adresse, taille), sinon le tampon
        réservé par le firmware (`__etr_buffer__`, `__trace_buffer__`). Retourne le journal ;
        en cas d'échec, la cause reste dans `setup_error`. `live` : canal mémoire en marche
        (relais de ST-LINK_gdbserver) ; le tampon de l'ETR est alors lu en continu, pas
        seulement à l'arrêt. `probe` (RP2350) : le port de trace de 4 bits capturé par une sonde
        debugprobe (`rpprobe.py`), de ce numéro de série (vide : la seule branchée), au lieu de
        la FIFO de capture ; `width` : largeur du port (1, 2 ou 4 bits)."""
        from . import rpfifo
        from .chips import detect_chip
        from .etm.config import EtmConfig
        from .tmc import EtrCapture, buffer_from_symbols
        self.setup_error = None
        what = "la trace en RAM"
        try:
            self._require_etm()
            if self.etm is None:
                raise RuntimeError("trace ETM indisponible (capstone requis, ou pas d'ELF)")
            chip = chip or detect_chip(session.read_u32)
            if chip is None or not chip.ram_trace:
                raise RuntimeError("pas de trace en RAM connue sur cette puce (ETR du STM32N6, FIFO "
                                   "de capture de la RP2350) : --etm-port swo ou parallel")
            fifo = chip.capture == "rp2350-fifo"
            pins = probe is not None
            if pins and not fifo:
                raise RuntimeError("port de trace capturé par une sonde debugprobe : RP2350 seulement")
            what = "le port de trace" if pins else "la FIFO de capture" if fifo else "l'ETR"
            if buffer is None and not pins:
                buffer = (rpfifo.buffer_from_symbols if fifo else buffer_from_symbols)(self.etm.symbols)
                if buffer is None and fifo:
                    raise RuntimeError("tampon de la capture : réserver un tableau `__trace_buffer__` "
                                       "(32 Ko au plus, aligné sur sa taille) dans le firmware, ou "
                                       "--etr-buffer ADRESSE:TAILLE")
                if buffer is None:
                    raise RuntimeError("tampon de l'ETR : réserver un tableau `__etr_buffer__` "
                                       "(aligné sur 4 Ko) dans le firmware, ou --etr-buffer "
                                       "ADRESSE:TAILLE")
            if self.detect_etm(session) != 4:
                raise RuntimeError(f"{what} : ETMv4 seulement")
            note = None
            if fifo:
                live = None                   # lue à l'arrêt seulement (voir rpfifo.py)
            if live is not None and cycle_accurate:
                # ~3 fois plus de trace : plus que la sonde ne lit en marche (STLINK-V3 :
                # ~550 Ko/s, un M55 à 64 MHz en écrit ~700 Ko/s) ; des tours complets de
                # l'écriture entre deux lectures passeraient inaperçus
                live, note = None, ("ETR lu à l'arrêt : en cycle-accurate, la trace dépasse ce que "
                                    "la sonde lit en marche (fin de l'exécution, exacte)")
            if pins:                          # ITM seul par la FIFO : passe aussi par le port
                from . import rpprobe
                tmc = rpprobe.PinCapture(session, chip, rpprobe.UsbProbe.find(probe or None),
                                         timestamps=timestamps, width=width)
                tmc.itm = bool(getattr(self.tmc, "itm", False))
                if isinstance(self.source, rpfifo.FifoItmSource):
                    self.source.description = "port de trace de la RP2350, sonde debugprobe (ITM)"
            elif fifo:                        # remplace celle de l'ITM seul (start_itm_fifo)
                tmc = rpfifo.FifoCapture(session, chip, *buffer, timestamps=timestamps)
                tmc.itm = bool(getattr(self.tmc, "itm", False))
            else:
                tmc = EtrCapture(session, chip, *buffer, timestamps=timestamps, stream=live is not None)
            log = tmc.setup()
            if note:
                log.append(note)
            if live is not None:
                log.append(f"ETR lu en continu, cible en marche ({getattr(live, 'name', 'canal live')})")
            log += self.configure_etm(EtmConfig(port="tmc", sink=tmc.label, version=4, stall=stall,
                                                cycle_accurate=cycle_accurate,
                                                timestamps=timestamps), session)
        except Exception as exc:
            self.setup_error = f"ETM par {what} : {exc}"
            raise
        tmc.pause = self._yield_to_gui
        self.tmc = tmc
        self._etm_recorder = self._open_recorder("etm", False)
        self._etr_live = live
        if live is not None and sys.getswitchinterval() > 0.0005:
            # le fil de lecture attend la sonde ; derrière le décodage (calcul pur), il
            # attendrait aussi le GIL 5 ms à chaque paquet : la lecture ne suivrait plus
            sys.setswitchinterval(0.0005)
        self.etm.timing_label = None
        self.setup_log = log
        self.attach_session(session)
        return log

    # ------------------------------------------------------------------ ETR en continu
    def _start_etr_stream(self) -> None:
        if self._etr_live is None or self.tmc is None or not self.tmc.stream:
            return
        self._stop_etr_stream()
        self._etr_halt.clear()
        self._etr_thread = threading.Thread(target=self._etr_stream_loop, name="etr-stream",
                                            daemon=True)
        self._etr_thread.start()

    def _stop_etr_stream(self) -> None:
        self._etr_halt.set()
        t, self._etr_thread = self._etr_thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=5)

    def _etr_stream_loop(self) -> None:
        """Cible en marche : l'ETR lu toutes les 50 ms par le canal live, décodé au fil de
        l'eau par le fil ETM. Une erreur arrête la lecture en continu de cette exécution : son
        reste sera lu à l'arrêt."""
        tmc, live = self.tmc, self._etr_live
        while not self._etr_halt.wait(0 if tmc.lagging else ETR_POLL):   # en retard : aussitôt
            try:
                data, gap = tmc.poll(live.read)
            except Exception as exc:  # noqa: BLE001
                if not self._etr_halt.is_set():
                    self.post(self.on_error, f"ETR en continu : {exc}")
                return
            if self.etm is None:
                continue
            if gap:                             # écriture plus rapide que la lecture
                self._etm_feed(_ETM_GAP)
            if data:
                self._etm_feed(data)

    def trace_status(self) -> str:
        """Où en est la trace d'instructions, en une ligne (vues Couverture et Trace) : d'où
        elle vient, ou pourquoi rien n'arrive et quoi faire."""
        if self.etm is None:
            return self.no_trace_reason() or "trace ETM indisponible (capstone requis, ou pas d'ELF)"
        if self.etm_sim is not None or self.mtb_sim is not None or self.mtb is not None:
            return self.source_label()
        if self.tmc is not None:
            st = self.etm.stats
            return (f"{self.tmc.describe()} ; {st['instructions']} instructions, "
                    f"{st['erreurs']} erreurs")
        src, sess = self.source, self.session
        if src is None:
            if self.no_etm_reason():
                return self.setup_error or self.no_etm_reason()
            hint = ("aucune capture de trace d'instructions : Trace › ETM par SWO… (ou --etm-config "
                    "--etm-port swo), --etm-config --trace HOST:PORT (sonde parallèle), --mtb (M0+)")
            return f"{self.setup_error} — {hint}" if self.setup_error else hint
        if src.error and not src.connected:
            return f"{src.description} : {src.error}"
        if sess is None or sess.deformatter is None:
            return (f"{src.description} sans formateur TPIU : l'ETM n'y passe pas "
                    "(Trace › ETM par SWO…, ou Formateur TPIU dans la vue ITM)")
        if sess.etm_bytes == 0:
            if not sess.bytes:
                return f"{src.description} : rien reçu pour l'instant (cible arrêtée ?)"
            return (f"{src.description} : {sess.bytes} octets reçus, aucun octet ETM (ID 2) : "
                    "ETM programmé (--etm-config) ? débit SWO et --cpu-hz justes ?")
        st = self.etm.stats
        late = ""
        if self.etm_backlog:
            late = f" — décodage en retard de {self.etm_backlog >> 10} Ko"
        if self.etm_dropped:
            late += f" — {self.etm_dropped >> 10} Ko perdus (retard trop grand)"
        return (f"{src.description} : {sess.etm_bytes} octets ETM, {st['instructions']} instructions, "
                f"{st['débordements']} débordements, {st['erreurs']} erreurs{late}")

    def close(self) -> None:
        self.stop()
        if self.snooper is not None:
            self.snooper.close()
            self.snooper = None
        for name in ("etm_sim", "mtb_sim"):
            sim = getattr(self, name)
            if sim is not None:
                try:
                    sim.close()
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, name, None)
        self.mtb = None
        self._stop_etr_stream()
        self.tmc = None
        for rec in (self.recorder, self.itm_recorder):
            if rec is not None:
                rec.close()
        self.recorder = self.itm_recorder = self._etm_recorder = None

    # ------------------------------------------------------------------ sources
    @property
    def active(self) -> bool:
        return self.source is not None and self.source.running

    def start_tcp(self, host: str, port: int, formatter: bool = False) -> None:
        self._start(TcpSwoSource(host, port), formatter)

    def start_file(self, path: str, formatter: bool = False) -> FileSwoSource:
        src = FileSwoSource(path)
        self._start(src, formatter)
        return src

    # ------------------------------------------------------------------ trace sur disque
    def set_record(self, path: str | None, elf: str | None = None) -> None:
        """Enregistre la capture qui démarrera ensuite (SWO, TPIU, ETR) dans `path` (avec
        son index) ; couverture et timing de toute la trace calculés au fil du décodage."""
        self.record_path, self.record_elf = path, elf
        if path and self.etm is not None and self.etm.stream_timing is None:
            self.etm.stream_timing_on()

    def _open_recorder(self, source: str, formatter: bool):
        if not self.record_path:
            return None
        from .record import TraceRecorder, itm_path
        etm = self.etm

        def new():
            return TraceRecorder(self.record_path, source, formatter,
                                 etm=etm.version if etm is not None else None, elf=self.record_elf,
                                 cycle_accurate=bool(etm and etm.cycle_accurate))
        h = self.recorder.header if self.recorder is not None else None
        if self.recorder is None:
            self.recorder = new()
        elif source == "etm" and h["source"] == "swo" and not h["formateur"]:
            # l'ITM seul sur le SWO a démarré d'abord ; l'ETM arrive par l'ETR : l'ITM passe
            # dans le compagnon FICHIER.itm, le fichier lui-même enregistre l'ETM
            self.recorder.move(itm_path(self.record_path))
            self.itm_recorder, self.recorder = self.recorder, new()
        elif h["source"] != source:
            self.on_error(f"--trace-record : capture {source} non enregistrée (le fichier "
                          f"enregistre déjà une capture {self.recorder.header['source']})")
            return None
        return self.recorder

    def replay_recording(self, path: str):
        """Relit une capture enregistrée par GdbTrace (son index dit la source) : ITM vers
        les vues, ETM décodé au fil de la lecture, couverture et timing de toute la trace,
        points de reprise écrits (pages de Trace.List). Rend la `RecordedTrace`."""
        from .record import RecordedTrace, index_path, itm_path
        etm = self.etm
        itm = (RecordedTrace(itm_path(path), None) if os.path.exists(index_path(itm_path(path)))
               else None)
        rec = RecordedTrace(path, etm.image if etm else None, etm.symbols if etm else None,
                            version=etm.version if etm else None,
                            cycle_accurate=etm.cycle_accurate if etm else None,
                            max_spec=etm.max_spec if etm else 1,
                            commit_opt1=etm.commit_opt1 if etm else False,
                            branch_future=etm.branch_future if etm else False,
                            heal_ranges=etm.heal_ranges if etm else None)
        want = rec.index["header"].get("etm")
        if etm is not None and want and want != etm.version:
            self.on_error(f"capture d'un ETMv{want}, décodeur ETMv{etm.version} : relue en ETMv{etm.version}")
        if etm is not None and etm.stream_timing is None:
            etm.stream_timing_on()

        def pause():                            # le GUI d'abord (comme le fil ETM)
            self._yield_to_gui()
            self._etm_changed()
        self._start(RecordingSource(rec, etm, pause=pause, on_done=self._etm_changed, itm=itm),
                    rec.formatter if rec.kind != "etm" else False, etm_sink=False)
        self.recorded = rec
        return rec

    def _start(self, source: SwoSource, formatter: bool, etm_sink=None) -> None:
        """`etm_sink` : None, la file du fil ETM ; False, aucun (la source décode l'ETM)."""
        self.stop()
        sink = (None if etm_sink is False else etm_sink or
                (self._etm_feed if self.etm is not None else None))
        self.session = TraceSession(formatter=formatter, etm_sink=sink, on_gap=self._swo_gap)
        for name, sid in self.core_ids.items():         # autres cœurs : leurs flux du funnel
            self.session.add_etm_stream(sid, self.core_streams[name].feed)
        if not isinstance(source, RecordingSource):
            rec = self._open_recorder("tpiu" if formatter else "swo", formatter)
            if rec is not None:
                self.session.raw_tap = rec.write
        self.session.add_sink(lambda pkts: [self.text.add(p) for p in pkts])
        self.session.add_sink(self.exceptions)
        self.session.add_sink(self.counter_tally)
        self.session.add_sink(self.datatrace)
        if getattr(source, "partial", False):
            pass                            # le journal en RAM garde le temps des tâches
        else:
            if self._task_from_log:         # l'ITM prend le relais : pas de mélange des sources
                self.tasktrace.reset()
                self._task_from_log = False
            self.session.add_sink(self.tasktrace)
        if self._profile is not None:
            self._attach_profile()
        self.source = source
        source.start(self.session)

    def stop(self) -> None:
        if self.source is not None:
            self.source.stop()
        if self.session is not None:            # un décodage en retard ne distribue plus rien
            self.session.close()
        self.source = None

    def _swo_gap(self) -> None:
        """Octets SWO perdus avant le décodage : la trace d'instructions qu'ils portaient a un
        trou. Un marqueur dans la file ETM le place exactement entre les octets d'avant et
        ceux d'après ; là, l'ETM attend sa prochaine synchronisation."""
        rec = self.itm_recorder or (self.recorder if self._etm_recorder is None else None)
        if rec is not None:
            rec.gap()
        if self.etm is not None:
            self._etm_feed(_ETM_GAP)

    def status(self) -> str:
        if self.source is None:
            reason = self.no_trace_reason()
            return f"pas de capture SWO — {reason}" if reason else "pas de capture SWO"
        s = self.session.stats if self.session else {}
        state = "connecté" if self.source.connected else ("erreur : " + self.source.error
                                                          if self.source.error else "en attente")
        late = ""
        backlog, lost = getattr(self.source, "backlog", 0), getattr(self.source, "lost", 0)
        if backlog > 64 << 10:                  # le décodage n'a pas suivi le flux
            late += f" — décodage en retard de {backlog >> 10} Ko"
        if lost:
            late += f" — {lost >> 10} Ko perdus (retard trop grand)"
        return (f"{self.source.description} — {state} — {s.get('octets', 0)} octets, "
                f"{s.get('paquets', 0)} paquets, {s.get('erreurs', 0)} erreurs, "
                f"{s.get('overflows', 0)} overflows{late}")

    # ------------------------------------------------------------------ texte ITM
    def _line(self, port: int, text: str, ts: int) -> None:
        with self._lines_lock:
            self._lines.append((port, text, ts))
            first = len(self._lines) == 1
        if first:                           # un seul envoi en attente : les lignes s'y ajoutent
            self.post(self._fire_lines)

    def _fire_lines(self) -> None:
        with self._lines_lock:
            lines, self._lines = self._lines, []
        for fn in list(self.line_listeners):
            for line in lines:
                fn(*line)

    def set_text_ports(self, ports: set[int]) -> None:
        self.text.text_ports = set(ports)

    # ------------------------------------------------------------------ profil par SWO
    def set_profile(self, profile: Profile | None) -> None:
        """Branche (ou débranche) un profil sur les échantillons de PC du DWT."""
        if self.session is not None and self._profile_sink is not None:
            self.session.remove_sink(self._profile_sink)
        self._profile, self._profile_sink = profile, None
        if profile is not None and self.session is not None:
            self._attach_profile()

    def _attach_profile(self) -> None:
        self._profile_sink = profile_sink(self._profile)
        self.session.add_sink(self._profile_sink)

    # ------------------------------------------------------------------ cible
    def configure_target(self, cfg: SwoConfig, session, target=None, port: int = 3443,
                         host: str = "127.0.0.1") -> list[str]:
        """Programme ITM/DWT/TPIU (cible arrêtée). Avec OpenOCD, configure aussi son TPIU
        pour servir le SWO en TCP sur `port`, et démarre la capture. Retourne un journal."""
        self._require_itm()
        if cfg.chip is None:
            from .chips import detect_chip
            cfg.chip = detect_chip(session.read_u32)
        log = [f"{name} = {val:#010x} (relu {back:#010x})" for name, val, back in cfg.apply(session)]
        from ..core.target import OpenOcdTarget, RemoteTarget, StLinkTarget
        if getattr(cfg.chip, "capture", None):          # RP2350 : pas de broche SWO
            return log + self.start_itm_fifo(session, cfg.chip, cfg.trace_bus_id)
        if isinstance(target, StLinkTarget):
            if not target.swo_port:
                raise RuntimeError("ST-LINK_gdbserver lancé sans SWO : relancer avec --swo-config "
                                   "(ou --cpu-hz) pour qu'il serve la broche SWO")
            if target.swo_baud != round(cfg.actual_swo_hz):
                log.append(f"attention : la sonde attend {target.swo_baud} bit/s, la cible émet à "
                           f"{cfg.actual_swo_hz:.0f} bit/s")
            self.start_tcp("127.0.0.1", target.swo_port, formatter=cfg.formatter)
            log.append(f"capture SWO de ST-LINK_gdbserver (port {target.swo_port}) démarrée")
        elif isinstance(target, OpenOcdTarget) or (isinstance(target, RemoteTarget) and target.tcl_port):
            tpiu = openocd_tpiu_name(session)
            for cmd in openocd_tpiu_commands(cfg, tpiu, port):
                out = session.monitor(cmd).strip()
                log.append(f"monitor {cmd}" + (f" → {out}" if out else ""))
            self.start_tcp(host if isinstance(target, RemoteTarget) else "127.0.0.1", port,
                           formatter=cfg.formatter)
            log.append(f"capture SWO TCP {port} démarrée")
        log.append(cfg.summary())
        return log
