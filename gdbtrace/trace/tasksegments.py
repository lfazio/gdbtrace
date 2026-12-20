"""Trace par tâche : chaque événement de la trace d'instructions rattaché à la tâche qui l'exécute.

La trace d'instructions (ETM, MTB, trace simulée sous QEMU) ne dit pas quelle tâche tourne ;
le journal des changements de tâche du firmware (`gdbtrace_task_log`, écrit par
`gdbtrace_task_log_write`, examples/common/gdbtrace_task_log.c) le dit, sans dire quel code
s'exécute. Chaque appel de l'écrivain du journal est visible dans la trace : la n-ième
écriture tracée est la n-ième entrée du journal. L'alignement part de l'arrêt :
- la dernière écriture tracée (finie : la trace sort ensuite de l'écrivain) est l'entrée
  `head - 1` du journal, la précédente `head - 2`… ; une écriture que l'arrêt a interrompue
  n'est pas encore au journal : son segment prend la tâche courante à l'arrêt ;
- la tâche de la dernière entrée doit être la tâche courante à l'arrêt (sauf 0, inactif, ou
  tâche courante inconnue) ; sinon l'alignement est refusé, et dit ;
- un trou de la trace (`TraceGap` : débordement, filtre) peut cacher des écritures : tout ce
  qui le précède est de tâche inconnue (« ? ») ;
- une entrée plus ancienne que celles lues dans l'anneau (dépassé) est inconnue aussi.

La tâche change à l'appel de l'écrivain, comme l'expression de la tâche courante du RTOS
(`current_expr`) : la fin du gestionnaire du changement de contexte appartient à la tâche
entrante. Dans une interruption, la tâche est celle qu'elle interrompt, comme pour le
breakpoint par tâche. Avant la première écriture tracée, la tâche est celle de l'entrée
précédente du journal, si elle a été lue ; avant la toute première entrée (démarrage, avant
l'ordonnanceur), « — ».

Le parcours se fait à l'arrêt, sur l'historique de la trace : rien ne s'ajoute au chemin du
décodage (qui ne parcourt pas les instructions une à une en Python).
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import Callable, Iterable

from .etm.qemu_log import ExcEntry, ExcReturn, Step, TraceGap
from .tasktrace import IDLE_NAME, IDLE_TCB
from .timing import measured_in_place

UNKNOWN = "?"           # tâche inconnue (avant un trou, anneau dépassé, alignement refusé)
BEFORE = "—"            # avant le premier changement de tâche du journal (démarrage)


@dataclass
class TaskSegment:
    start: int                  # position absolue du premier événement (appel de l'écrivain)
    end: int                    # position absolue qui suit le dernier
    tcb: int | None             # bloc de contrôle (0 : inactif) ; None : inconnue
    seq: int | None = None      # numéro de l'entrée du journal (None : inconnue, ou entrée non lue)
    name: str = UNKNOWN

    @property
    def known(self) -> bool:
        return self.tcb is not None


@dataclass
class TaskShare:
    """Bilan d'une tâche sur la trace : segments, instructions, cycles et part du total."""
    name: str
    tcb: int | None
    segments: int = 0
    instructions: int = 0
    cycles: int = 0
    percent: float = 0.0

    def as_dict(self) -> dict:
        return {"tâche": self.name, "bloc": self.tcb, "segments": self.segments,
                "instructions": self.instructions, "cycles": self.cycles,
                "part": round(self.percent, 2)}


@dataclass
class TaskSegments:
    """Segments de tâche d'une portion de trace (positions absolues, celles de
    `EtmTrace.events_total`)."""
    segments: list[TaskSegment]
    base: int                   # position absolue du premier événement analysé
    total: int                  # position absolue qui suit le dernier
    writes: int = 0             # appels de l'écrivain vus dans la trace
    unknown_before_gap: int = 0     # écritures avant le dernier trou (non alignées)
    unread: int = 0             # écritures alignées sur des entrées non lues (anneau dépassé)
    notes: list[str] = field(default_factory=list)
    _starts: list[int] = field(default_factory=list, repr=False)
    _measured: tuple | None = field(default=None, repr=False)

    def __post_init__(self):
        self._starts = [s.start for s in self.segments]

    # ------------------------------------------------------------------ consultation
    def task_at(self, pos: int) -> TaskSegment | None:
        """Segment qui contient la position absolue `pos`."""
        i = bisect.bisect_right(self._starts, pos) - 1
        if i < 0:
            return None
        seg = self.segments[i]
        return seg if pos < seg.end else None

    def label_at(self, pos: int) -> str:
        seg = self.task_at(pos)
        return seg.name if seg is not None else ""

    @property
    def labelled(self) -> bool:
        """Au moins un segment de tâche connue."""
        return any(s.known for s in self.segments)

    def names(self) -> list[str]:
        """Tâches connues, dans l'ordre de leur première apparition."""
        out: list[str] = []
        for s in self.segments:
            if s.known and s.name not in out:
                out.append(s.name)
        return out

    def matches(self, seg: TaskSegment, task) -> bool:
        """`task` : nom, bloc de contrôle (entier), ou « ? » (inconnue)."""
        if isinstance(task, int) and not isinstance(task, bool):
            return seg.tcb == task
        if task in (UNKNOWN, BEFORE):
            return not seg.known and seg.name == task
        return seg.known and seg.name == task

    def ranges(self, task) -> list[tuple[int, int]]:
        """Plages [début, fin) des segments de la tâche (nom, bloc, ou « ? »)."""
        return [(s.start, s.end) for s in self.segments if self.matches(s, task)]

    def find(self, task) -> list[TaskSegment]:
        return [s for s in self.segments if self.matches(s, task)]

    def measured(self, events: list) -> list:
        """`events` (toute la trace découpée) aux cycles mesurés par l'ETMv4 cycle-accurate, aux
        mêmes positions ; gardé. Sans mesure : `events`."""
        if self._measured is None or self._measured[0] is not events:
            self._measured = (events, measured_in_place(events))
        return self._measured[1]

    def parts(self, task, events: list, base: int) -> list[tuple[list, int]]:
        """[(événements, index de Trace.List du premier)] : les morceaux de la trace où `task`
        s'exécute, du plus ancien au dernier. `events` commence à la position `base`."""
        out = []
        for lo, hi in self.ranges(task):
            a, b = max(lo - base, 0), min(hi - base, len(events))
            if a < b:
                out.append((events[a:b], base + a - self.total))
        return out

    def events_of(self, task, events: list, base: int) -> tuple[list, list[int]]:
        """Événements de la tâche mis bout à bout (le temps des autres tâches retiré : un
        changement de contexte y devient une exception ordinaire, de son entrée à son
        retour), et la position absolue de chacun. `events` commence à la position `base`."""
        out: list = []
        pos: list[int] = []
        n = len(events)
        for lo, hi in self.ranges(task):
            a, b = max(lo - base, 0), min(hi - base, n)
            if a < b:
                out.extend(events[a:b])
                pos.extend(range(base + a, base + b))
        return out, pos

    def summary(self, events: list, base: int) -> list[TaskShare]:
        """Bilan par tâche (instructions et cycles des événements de ses segments), la plus
        gourmande d'abord ; « ? » regroupe les segments de tâche inconnue, « — » le démarrage.
        Cycles : ceux de la vue Timing (mesurés si l'ETM les compte, sinon estimés)."""
        events = self.measured(events)
        shares: dict[object, TaskShare] = {}
        n = len(events)
        total = 0
        for seg in self.segments:
            key = seg.name
            sh = shares.get(key)
            if sh is None:
                sh = shares[key] = TaskShare(key, seg.tcb if seg.known else None)
            sh.segments += 1
            a, b = max(seg.start - base, 0), min(seg.end - base, n)
            ins = cyc = 0
            for e in events[a:b] if a < b else ():
                if isinstance(e, Step):
                    cyc += e.cycles
                    if e.executed:
                        ins += 1
                elif isinstance(e, (ExcEntry, ExcReturn, TraceGap)):
                    cyc += e.cycles
            sh.instructions += ins
            sh.cycles += cyc
            total += cyc
        out = list(shares.values())
        for sh in out:
            sh.percent = 100.0 * sh.cycles / total if total else 0.0
        return sorted(out, key=lambda s: (-s.cycles, s.name))


def writer_entries(events: list, writer: tuple[int, int]) -> list[int]:
    """Index (dans `events`) des appels de l'écrivain : une `Step` au début de la fonction qui
    ne suit pas une `Step` de la fonction."""
    lo, hi = writer
    out = []
    prev_in = False
    for i, e in enumerate(events):
        if type(e) is Step:                     # noqa: E721 - le plus rapide (pas de sous-classe)
            a = e.addr
            if a == lo and not prev_in:
                out.append(i)
            prev_in = lo <= a < hi
    return out


def segment(events: list, base: int, writer: tuple[int, int] | None,
            switches: Iterable[tuple[int, int]], head: int | None,
            current: int | None = None,
            name_of: Callable[[int], str | None] | None = None) -> TaskSegments:
    """Segments de tâche de `events` (le premier à la position absolue `base`).

    - `writer` : plage d'adresses de l'écrivain du journal ;
    - `switches` : entrées lues du journal, (numéro, bloc de contrôle) ;
    - `head` : nombre d'entrées écrites (journal lu juste avant, cible arrêtée) ;
    - `current` : bloc de contrôle de la tâche courante à l'arrêt (None : inconnue) ;
    - `name_of` : nom d'un bloc de contrôle (sinon son adresse).
    Sans écrivain, sans journal ou alignement refusé : un seul segment de tâche inconnue, et
    la raison dans `notes`."""
    total = base + len(events)
    names: dict[int, str] = {}

    def name(tcb: int | None) -> str:
        if tcb is None:
            return UNKNOWN
        if tcb == IDLE_TCB:
            return IDLE_NAME
        if tcb not in names:
            n = None
            if name_of is not None:
                try:
                    n = name_of(tcb)
                except Exception:  # noqa: BLE001 - bloc illisible : son adresse
                    n = None
            names[tcb] = n or f"TCB {tcb:#010x}"
        return names[tcb]

    def unknown(note: str) -> TaskSegments:
        segs = [TaskSegment(base, total, None)] if total > base else []
        return TaskSegments(segs, base, total, notes=[note])

    if not events:
        return TaskSegments([], base, total)
    if writer is None:
        return unknown("écrivain du journal des tâches absent de l'ELF "
                       "(gdbtrace_task_log_write, ou --task-hook)")
    if head is None:
        return unknown("pas de journal des tâches (gdbtrace_task_log) dans l'ELF")
    by_seq = dict(switches)
    lo, hi = writer
    entries = writer_entries(events, writer)
    gaps = [i for i, e in enumerate(events) if type(e) is TraceGap]   # noqa: E721
    last_gap = gaps[-1] if gaps else -1
    aligned = [i for i in entries if i > last_gap]
    before_gap = len(entries) - len(aligned)

    # dernière écriture finie ? (la trace sort de l'écrivain après son entrée)
    finished = True
    if aligned:
        finished = any(type(e) is Step and not (lo <= e.addr < hi)       # noqa: E721
                       for e in events[aligned[-1] + 1:])
    # numéros d'entrée des écritures alignées, depuis la fin
    last_seq = head - 1 if finished else head
    seqs = [last_seq - (len(aligned) - 1 - k) for k in range(len(aligned))]

    def tcb_of(seq: int | None, k: int | None = None) -> int | None:
        if seq is None:
            return None
        if not finished and k is not None and k == len(aligned) - 1:
            return current                      # écriture inachevée : pas encore au journal
        return by_seq.get(seq)

    # vérification : la dernière entrée est la tâche courante
    check_seq = seqs[-1] if aligned and finished else (seqs[-2] if len(aligned) > 1 else None)
    if not aligned:
        check_seq = head - 1
    if aligned and not finished:
        check_seq = None                        # tâche courante = l'écriture inachevée
    expect = by_seq.get(check_seq) if check_seq is not None else None
    if (check_seq is not None and expect is not None and current is not None
            and expect != IDLE_TCB and expect != current):
        return unknown(f"alignement refusé : la dernière entrée du journal ({name(expect)}) "
                       f"n'est pas la tâche courante ({name(current)})")

    segs: list[TaskSegment] = []
    zone = base + last_gap + 1 if last_gap >= 0 else base     # début de la zone alignée
    if zone > base:
        segs.append(TaskSegment(base, zone, None))
    first = base + aligned[0] if aligned else total
    if first > zone:                            # avant la première écriture : l'entrée d'avant
        prev = (seqs[0] - 1) if aligned else head - 1
        tcb = by_seq.get(prev) if prev >= 0 else None
        if not aligned and tcb is None and current is not None:
            tcb = current                       # aucun changement tracé : la tâche courante
        segs.append(TaskSegment(zone, first, tcb, prev if prev >= 0 else None,
                                BEFORE if prev < 0 and tcb is None else UNKNOWN))
    unread = 0
    for k, i in enumerate(aligned):
        end = base + aligned[k + 1] if k + 1 < len(aligned) else total
        tcb = tcb_of(seqs[k], k)
        if tcb is None:
            unread += 1
        segs.append(TaskSegment(base + i, end, tcb, seqs[k]))
    for s in segs:
        if s.known:
            s.name = name(s.tcb)
    out = TaskSegments(segs, base, total, writes=len(entries), unknown_before_gap=before_gap,
                       unread=unread)
    if last_gap == len(events) - 1:
        out.notes.append("fin de la trace perdue (débordement de l'ETM à l'arrêt) : tâche "
                         "inconnue ; relancer, ou réduire la trace")
    if before_gap:
        out.notes.append(f"{before_gap} changement(s) de tâche avant un trou de la trace : "
                         "tâche inconnue")
    if unread:
        out.notes.append(f"{unread} changement(s) de tâche plus anciens que le journal lu "
                         "(anneau dépassé) : tâche inconnue")
    if not entries:
        out.notes.append("aucun appel de l'écrivain du journal dans la trace (hors du filtre "
                         "ETM ?) : une seule tâche")
    return out
