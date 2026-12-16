"""« ETM simulé » pour QEMU, qui n'émule pas d'ETM.

Pendant chaque exécution (Go → arrêt), QEMU journalise les instructions exécutées
(activé/désactivé par le moniteur : `logfile`, `log`). À l'arrêt, le journal est converti
en flux ETMv3 (ou ETMv4 si la trace est en v4 : Cortex-M7, `mps2-an500`) par l'encodeur — le
même flux qu'émettrait l'ETM d'un Cortex-M — puis décodé
comme une vraie capture. Toute la chaîne de décodage et les vues sont ainsi utilisables
sans matériel. QEMU doit être lancé avec `-accel tcg,one-insn-per-tb=on`
(`QemuTarget(etm_sim=True)`, option `--etm-sim`).
"""
from __future__ import annotations

import os
import shutil
import tempfile

from .cycles import CORTEX_M3, annotate
from .encoder import Etm3Encoder
from .qemu_log import LOG_ITEMS, parse

MAX_LOG_BYTES = 150 * 1024 * 1024      # au-delà, seule la fin du journal est décodée


class QemuEtmSim:
    def __init__(self, qmp, image, etm_trace):
        self.qmp = qmp
        self.image = image
        self.etm = etm_trace
        self.dir = tempfile.mkdtemp(prefix="gdbtrace-etm-")
        self.path: str | None = None
        self.runs = 0
        self.last_events = 0
        self.truncated = False
        #: filtre de l'ETM (EtmFilter effectif) appliqué au chemin de QEMU, comme le matériel
        self.filter = None
        #: modèle de cycles du cœur simulé (TraceManager le choisit d'après le CPUID)
        self.model = CORTEX_M3
        #: autres CPU de la machine (mps2-an521) : indice QEMU → (ID de trace, image, EtmTrace).
        #: Leurs flux et celui du CPU 0 (ID 2) passent en trames TPIU, comme par le funnel d'une
        #: puce à plusieurs cœurs, puis par le déformateur : le routage par ID est éprouvé
        self.extra: dict[int, tuple[int, object, object]] = {}

    def start_run(self) -> None:
        self.runs += 1
        self.path = os.path.join(self.dir, f"run{self.runs}.log")
        self.qmp.hmp(f"logfile {self.path}")
        self.qmp.hmp(f"log {LOG_ITEMS}")

    def end_run(self, end_pc: int | None = None) -> int:
        """Arrête la journalisation, encode puis décode la trace de l'exécution.
        Retourne le nombre d'octets de trace produits. `end_pc` : PC à l'arrêt (MTB)."""
        if self.extra:
            path = self._close_log()
            if path is None:
                return 0
            lines = self._read_lines(path)
            events = {0: list(parse(lines, cpu=0))}
            events.update({cpu: list(parse(lines, cpu=cpu)) for cpu in self.extra})
            self.last_events = len(events[0])
            return self._convert_cores(events)
        events = self._take_log()
        if events is None:
            return 0
        self.last_events = len(events)
        return self._convert(events, end_pc)

    def _take_log(self) -> list | None:
        """Événements réels (chemin QEMU) de l'exécution qui vient de s'arrêter."""
        path = self._close_log()
        return None if path is None else self._read_log(path)

    def _close_log(self) -> str | None:
        """Arrête la journalisation ; chemin du journal de l'exécution (None : aucune)."""
        if self.path is None:
            return None
        self.qmp.hmp("log none")
        self.qmp.hmp(f"logfile {os.path.join(self.dir, 'idle.log')}")   # ferme et vide le fichier
        path, self.path = self.path, None
        return path

    def _read_log(self, path: str) -> list:
        """Événements d'un journal (supprimé après lecture)."""
        return self._parse(self._read_lines(path))

    def _read_lines(self, path: str) -> list[str]:
        """Lignes d'un journal (supprimé après lecture)."""
        # absent : relancé mais jamais exécuté (arrêt aussitôt), ou session fermée pendant la
        # conversion (close() a vidé le répertoire) — rien à convertir
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as fh:
                self.truncated = size > MAX_LOG_BYTES
                if self.truncated:
                    fh.seek(size - MAX_LOG_BYTES)
                    fh.readline()                                   # ligne coupée
                text = fh.read().decode("latin-1")
        except FileNotFoundError:
            return []
        finally:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        return text.splitlines()

    def _parse(self, lines: list[str]) -> list:
        """Événements des lignes du journal (Cortex-M ; RISC-V : trace/riscv_trace.py)."""
        return list(parse(lines))

    def _convert(self, events: list, end_pc: int | None) -> int:
        events = annotate(events, self.image, self.model)   # cycles du modèle (QEMU n'en a pas)
        if self.filter is not None:                  # ce que l'ETM filtré aurait tracé
            events = self.filter.apply(events)
        if getattr(self.etm, "version", 3) == 4:
            from .encoder4 import Etm4Encoder
            data = Etm4Encoder(self.image).encode(events)
            self.etm.feed(data)
            self.etm.flush()                         # fin de l'exécution : rien n'est spéculatif
            return len(data)
        # ETMv3 : encodé en mode cycle-accurate
        data = Etm3Encoder(self.image, cycle_accurate=True).encode(events)
        self.etm.feed(data)
        self.etm.flush()                             # la dernière instruction, retenue
        return len(data)

    def _encode(self, events: list, image, etm, filt=None) -> bytes:
        events = annotate(events, image, self.model)
        if filt is not None:                         # filtre de l'ETM du cœur de la session
            events = filt.apply(events)
        if getattr(etm, "version", 3) == 4:
            from .encoder4 import Etm4Encoder
            return Etm4Encoder(image).encode(events)
        return Etm3Encoder(image, cycle_accurate=True).encode(events)

    def _convert_cores(self, events: dict[int, list]) -> int:
        """Un flux ETM par CPU, entrelacés par morceaux en trames TPIU (ID 2 : CPU 0), puis
        séparés par le déformateur vers la trace de chaque cœur."""
        from ..swo import TraceSession
        from ..tpiu import frame_streams
        streams = {2: self._encode(events[0], self.image, self.etm, self.filter)}
        sinks = {}
        for cpu, (sid, image, etm) in self.extra.items():
            streams[sid] = self._encode(events.get(cpu, []), image, etm)
            sinks[sid] = etm
        chunks, pos, step = [], {sid: 0 for sid in streams}, 64
        while any(pos[sid] < len(data) for sid, data in streams.items()):
            for sid, data in streams.items():
                if pos[sid] < len(data):
                    chunks.append((sid, data[pos[sid]:pos[sid] + step]))
                    pos[sid] += step
        session = TraceSession(formatter=True, etm_sink=self.etm.feed)
        for sid, etm in sinks.items():
            session.add_etm_stream(sid, etm.feed)
        session.feed(frame_streams(chunks))
        for etm in [self.etm, *sinks.values()]:
            etm.flush()
        return sum(len(d) for d in streams.values())

    def close(self) -> None:
        try:
            self.qmp.hmp("log none")
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(self.dir, ignore_errors=True)   # un journal peut être en lecture
