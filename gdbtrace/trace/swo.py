"""Capture SWO : sources d'octets, session de trace et consommateurs de paquets.

    source (TCP / fichier) ─► TraceSession ─► [déformateur TPIU] ─► ItmDecoder ─► abonnés
                                                                     texte ITM, profil, exceptions

Sources TCP courantes (flux brut, formateur TPIU désactivé) :
- OpenOCD : `<cible>.tpiu configure -protocol uart -output :PORT ...` puis `enable` ;
- Orbuculum (orbuculum/ORBTrace), J-Link (port SWO du J-Link GDB Server).
"""
from __future__ import annotations

import collections
import socket
import threading
from typing import Callable

from .irqstats import IrqStats
from .itm import (ExceptionTrace, Instrumentation, ItmDecoder, Overflow, Packet, PcSample,
                  exception_name)
from .tpiu import TpiuDeformatter

PacketSink = Callable[[list[Packet]], None]

#: mot ITM de 32 bits que GdbTrace écrit lui-même, cible arrêtée, pour pousser hors du TPIU la
#: fin de la trace (`TraceManager._drain_etm_swo`) ; « PUSH », retiré du flux avant les abonnés
ITM_PUSH = 0x48535550


def _not_push(p: Packet) -> bool:
    return not (type(p) is Instrumentation and p.size == 4 and p.value == ITM_PUSH)  # noqa: E721


class TraceSession:
    """Décode les octets reçus et distribue les paquets aux abonnés (thread de la source)."""

    def __init__(self, formatter: bool = False, itm_stream: int = 1, etm_stream: int = 2,
                 etm_sink: Callable[[bytes], object] | None = None,
                 on_gap: Callable[[], object] | None = None):
        """Avec le formateur TPIU (port parallèle, ORBTrace…), les flux sont séparés par ID :
        ITM → décodeur ITM, ETM → `etm_sink(octets)` (trace d'instructions). `on_gap()` :
        des octets ont été perdus avant le décodage (voir discontinuity())."""
        self.deformatter = (TpiuDeformatter(ids={itm_stream, etm_stream}, scorer=self._itm_errors)
                            if formatter else None)
        self.itm_stream = itm_stream
        self.etm_stream = etm_stream
        self.etm_sink = etm_sink
        #: flux ETM d'autres cœurs (même funnel, autres ID) : ID → sink
        self.core_sinks: dict[int, Callable[[bytes], object]] = {}
        self.etm_bytes = 0
        self.decoder = ItmDecoder()
        self.sinks: list[PacketSink] = []
        self.bytes = 0
        self.overflows = 0
        self.gaps = 0
        self.on_gap = on_gap
        #: octets bruts reçus, avant tout décodage (`--trace-record` : record.TraceRecorder)
        self.raw_tap: Callable[[bytes], object] | None = None
        self.closed = False
        self._lock = threading.Lock()

    def _itm_errors(self, chunks) -> int:
        """Juge d'un alignement TPIU candidat (voir tpiu.py) : erreurs du décodage ITM de son
        flux ITM ; trop peu d'octets ITM pour juger : même note pour tous (on attend)."""
        itm = b"".join(c for sid, c in chunks if sid == self.itm_stream)
        if len(itm) < 64:
            return 0
        dec = ItmDecoder()
        dec.feed(itm)
        return dec.errors

    def add_etm_stream(self, sid: int, sink: Callable[[bytes], object]) -> None:
        """Flux ETM d'un autre cœur (ID `sid` des trames TPIU) → `sink(octets)`."""
        with self._lock:
            self.core_sinks[sid] = sink
            if self.deformatter is not None and self.deformatter.ids is not None:
                self.deformatter.ids.add(sid)

    def add_sink(self, sink: PacketSink) -> None:
        self.sinks.append(sink)

    def remove_sink(self, sink: PacketSink) -> None:
        if sink in self.sinks:
            self.sinks.remove(sink)

    def discontinuity(self, notify: bool = True) -> None:
        """Des octets ont été perdus entre la capture et le décodage : un morceau de taille
        quelconque manque. Le déformateur TPIU attend la synchronisation suivante (sinon chaque
        trame serait décalée pour toute la session), le décodeur ITM oublie le paquet entamé,
        et `on_gap()` prévient la trace d'instructions (l'ETM se resynchronise aussi) ;
        `notify` False : elle le sait déjà (FIFO de capture, rpfifo.py)."""
        with self._lock:
            self.gaps += 1
            if self.deformatter is not None:
                self.deformatter.synced = False
                self.deformatter.buf.clear()
                self.deformatter.stream = 0
            self.decoder.buf.clear()
        if notify and self.on_gap is not None:
            self.on_gap()

    def close(self) -> None:
        """Session remplacée : un fil de décodage encore en route ne distribue plus rien."""
        self.closed = True

    def feed(self, data: bytes) -> list[Packet]:
        with self._lock:
            if self.closed:
                return []
            self.bytes += len(data)
            if self.raw_tap is not None:
                self.raw_tap(data)
            if self.deformatter is not None:
                chunks = self.deformatter.feed(data)
                data = b"".join(c for sid, c in chunks if sid == self.itm_stream)
                etm = b"".join(c for sid, c in chunks if sid == self.etm_stream)
                if etm:
                    self.etm_bytes += len(etm)
                    if self.etm_sink is not None:
                        self.etm_sink(etm)
                for sid, sink in self.core_sinks.items():
                    core = b"".join(c for i, c in chunks if i == sid)
                    if core:
                        self.etm_bytes += len(core)
                        sink(core)
            pkts = self.decoder.feed(data)
            if pkts:
                pkts = list(filter(_not_push, pkts))
            self.overflows += sum(isinstance(p, Overflow) for p in pkts)
        if pkts and not self.closed:
            for sink in list(self.sinks):
                sink(pkts)
        return pkts

    @property
    def stats(self) -> dict[str, int]:
        return {"octets": self.bytes, "paquets": self.decoder.packets,
                "erreurs": self.decoder.errors, "overflows": self.overflows,
                "octets ETM": self.etm_bytes}


# ====================================================================== sources
class SwoSource:
    """Thread qui pousse des octets dans une TraceSession."""
    description = "SWO"

    def __init__(self):
        self.session: TraceSession | None = None
        self.error: str | None = None
        self.connected = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, session: TraceSession) -> None:
        self.session = session
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="swo-source", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        raise NotImplementedError

    def _close(self) -> None:
        pass


class TcpSwoSource(SwoSource):
    """Flux SWO servi en TCP (OpenOCD -output :port, Orbuculum, J-Link). Reconnexion auto.

    La lecture et le décodage sont deux threads. Décoder (l'ETM surtout) peut être plus lent
    que le flux : dans le thread de lecture, la socket se remplissait, OpenOCD (monothread) se
    bloquait en écrivant — lectures en direct en échec, données SWO perdues, ITM et ETM
    corrompus. Ici la socket est toujours vidée ; le décodage rattrape à son rythme
    (`backlog` : octets en attente ; au-delà de MAX_BACKLOG, les plus anciens sont perdus)."""

    MAX_BACKLOG = 128 << 20

    def __init__(self, host: str, port: int, retry: float = 1.0):
        super().__init__()
        self.host, self.port, self.retry = host, port, retry
        self.description = f"SWO TCP {host}:{port}"
        self._sock: socket.socket | None = None
        self._pending: collections.deque[bytes] = collections.deque()
        self._cv = threading.Condition()
        self.backlog = 0                 # octets reçus pas encore décodés
        self.lost = 0                    # octets abandonnés (retard au-delà de MAX_BACKLOG)
        self._gap = False                # des octets ont été abandonnés depuis le dernier décodage
        self._decoder: threading.Thread | None = None

    def start(self, session: TraceSession) -> None:
        with self._cv:                   # une relance repart d'une file vide
            self._pending.clear()
            self.backlog = self.lost = 0
            self._gap = False
        super().start(session)
        self._decoder = threading.Thread(target=self._decode_loop, name="swo-decoder", daemon=True)
        self._decoder.start()

    def stop(self) -> None:
        super().stop()
        with self._cv:
            self._cv.notify_all()
        if self._decoder is not None:
            self._decoder.join(timeout=2)
        self._decoder = None

    def _push(self, data: bytes) -> None:
        with self._cv:
            self._pending.append(data)
            self.backlog += len(data)
            while self.backlog > self.MAX_BACKLOG and len(self._pending) > 1:
                old = self._pending.popleft()
                self.backlog -= len(old)
                self.lost += len(old)
                self._gap = True
            self._cv.notify()

    def _decode_loop(self) -> None:
        while True:
            with self._cv:
                while not self._pending and not self._stop.is_set():
                    self._cv.wait(0.2)
                if self._stop.is_set():
                    return
            self._decode_pending()

    def _decode_pending(self) -> None:
        """Décode ce qui attend dans la file (fil de décodage)."""
        with self._cv:
            chunks = list(self._pending)
            self._pending.clear()
            gap, self._gap = self._gap, False
        if gap:                              # morceaux perdus avant ceux-ci : resynchroniser
            self.session.discontinuity()
        data = b"".join(chunks)
        for i in range(0, len(data), 65536):    # par morceaux : le retard baisse au fil de l'eau
            if self._stop.is_set():
                return
            piece = data[i:i + 65536]
            self.session.feed(piece)
            with self._cv:
                self.backlog -= len(piece)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._sock = socket.create_connection((self.host, self.port), timeout=2)
                self._sock.settimeout(0.2)
                self.connected, self.error = True, None
                while not self._stop.is_set():
                    try:
                        data = self._sock.recv(65536)
                    except socket.timeout:
                        continue
                    if not data:
                        raise ConnectionError("connexion fermée par le serveur SWO")
                    self._push(data)
            except ConnectionRefusedError:
                # OpenOCD n'ouvre ce port qu'à `tpiu enable` : connexion faite trop tôt
                self.error = (f"rien n'écoute sur {self.host}:{self.port} (OpenOCD : « Configurer "
                              f"la cible… » ou --swo-config ouvre ce port ; nouvel essai chaque "
                              f"{self.retry:g} s)")
            except OSError as exc:
                self.error = str(exc)
            finally:
                self.connected = False
                self._close()
            self._stop.wait(self.retry)

    def _close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None


class FileSwoSource(SwoSource):
    """Rejoue une capture SWO brute (fichier binaire) ; `done` quand tout est lu."""

    def __init__(self, path: str, chunk: int = 4096):
        super().__init__()
        self.path, self.chunk = path, chunk
        self.description = f"fichier {path}"
        self.done = threading.Event()

    def _run(self) -> None:
        try:
            with open(self.path, "rb") as fh:
                self.connected = True
                while not self._stop.is_set():
                    data = fh.read(self.chunk)
                    if not data:
                        break
                    self.session.feed(data)
        except OSError as exc:
            self.error = str(exc)
        finally:
            self.connected = False
            self.done.set()


class RecordingSource(SwoSource):
    """Relit une capture enregistrée (`record.RecordedTrace`) : ITM vers la session, ETM
    décodé dans le même fil (synchrone : points de reprise exacts) ; `done` à la fin."""

    def __init__(self, recorded, etm, pause=None, on_done=None, itm=None):
        super().__init__()
        self.recorded, self.etm, self.pause, self.on_done = recorded, etm, pause, on_done
        self.itm = itm                      # compagnon : l'ITM du SWO (ETM par l'ETR)
        self.description = f"capture enregistrée {recorded.path}"
        self.done = threading.Event()
        self.offset = 0

    def _progress(self, offset: int, _size: int) -> None:
        self.offset = offset

    def _run(self) -> None:
        self.connected = True
        try:
            if self.itm is not None:
                self.itm.replay(None, self.session, points=False, stop=self._stop)
            self.recorded.replay(self.etm, self.session, stop=self._stop, pause=self.pause,
                                 progress=self._progress)
        except Exception as exc:  # noqa: BLE001 - dit par status()
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.connected = False
            self.done.set()
            if self.on_done is not None:
                self.on_done()


# ====================================================================== consommateurs
def profile_sink(profile) -> PacketSink:
    """Échantillons de PC du DWT (SWO) → Profile ; None = sommeil."""
    def sink(pkts: list[Packet]) -> None:
        for p in pkts:
            if isinstance(p, PcSample):
                profile.add(p.pc)
    return sink


class ExceptionStats:
    """Trace des exceptions de l'ITM (paquets du DWT) : par exception, entrées, durée (avec
    l'horodatage ITM), période et gigue, préemptions (`trace/irqstats.py`). Durées et périodes
    en unités d'horodatage ITM (0 : horodatage désactivé)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.stats: dict[int, IrqStats] = {}
            self._stack: list[tuple[int, int, int]] = []   # (numéro, ts d'entrée, ts interrompu)

    def _get(self, num: int) -> IrqStats:
        st = self.stats.get(num)
        if st is None:
            st = self.stats[num] = IrqStats(exception_name(num), num)
        return st

    def __call__(self, pkts: list[Packet]) -> None:
        with self._lock:
            for p in pkts:
                if not isinstance(p, ExceptionTrace) or p.number == 0:
                    continue
                if p.event == "entry":
                    if self._stack:
                        self._get(self._stack[-1][0]).preempted += 1
                    self._get(p.number).on_entry(p.ts if p.ts else None, preempting=bool(self._stack))
                    self._stack.append((p.number, p.ts, 0))
                elif p.event == "exit":
                    # dépile jusqu'à l'exception qui sort (paquets perdus tolérés) ; le temps des
                    # exceptions imbriquées est retiré de la durée de celle qu'elles ont interrompue
                    while self._stack:
                        num, ts0, nested = self._stack.pop()
                        if num == p.number:
                            if p.ts:
                                dt = p.ts - ts0
                                self._get(num).on_duration(dt - nested)
                                if self._stack:
                                    n2, t2, nest2 = self._stack[-1]
                                    self._stack[-1] = (n2, t2, nest2 + dt)
                            break

    def rows(self) -> list[IrqStats]:
        with self._lock:
            return sorted(self.stats.values(), key=lambda r: (-r.count, r.name))
