"""Trace par tâche (jalon 31) : alignement des appels de l'écrivain du journal sur ses
entrées, sur des événements synthétiques."""
import types

from gdbtrace.trace.etm.qemu_log import ExcEntry, ExcReturn, Step, TraceGap
from gdbtrace.trace.etm.trace import EtmTrace
from gdbtrace.trace.mtb_capture import with_gap
from gdbtrace.trace.tasksegments import BEFORE, UNKNOWN, segment, writer_entries
from gdbtrace.trace.tasktrace import IDLE_NAME

WRITER = (0x100, 0x108)                  # gdbtrace_task_log_write : 4 instructions
CODE = {"A": 0x200, "B": 0x300, "C": 0x400, "pendsv": 0x500}
TCB = {"A": 0x2000_0100, "B": 0x2000_0200, "C": 0x2000_0300}
NAMES = {v: k for k, v in TCB.items()}


def run(task: str, n: int = 3) -> list:
    """`n` instructions dans le code propre à `task`, de 2 cycles chacune."""
    return [Step(CODE[task] + 2 * k, cycles=2) for k in range(n)]


def write(finished: bool = True) -> list:
    """Un appel de l'écrivain (dans PendSV), terminé ou interrompu par l'arrêt."""
    body = [Step(a, cycles=1) for a in range(WRITER[0], WRITER[1], 2)]
    return body + [Step(CODE["pendsv"] + 0x10, cycles=1)] if finished else body[:2]


def switch(to: str) -> list:
    """Changement de contexte : PendSV, écriture du journal, retour dans `to`."""
    return [ExcEntry(14, CODE["pendsv"]), Step(CODE["pendsv"]), *write(), ExcReturn(), *run(to)]


def labels(segs, events, base, task_of) -> set:
    """Étiquettes portées par les instructions du code de chaque tâche."""
    out = set()
    for i, e in enumerate(events):
        if type(e) is Step:
            for t, a in CODE.items():
                if t in TCB and a <= e.addr < a + 0x100:
                    out.add((t, segs.label_at(base + i)))
    return out


def seg(events, switches, head, current=None, base=1000):
    return segment(events, base, WRITER, switches, head, current, NAMES.get)


def test_measured_cycles_are_spread_before_the_cut():
    """ETMv4 cycle-accurate : une mesure qui chevauche un changement de tâche se répartit entre
    les deux tâches, aux mêmes positions ; le bilan par tâche et l'analyse temporelle d'une
    tâche donnent les mêmes cycles, et leur somme est la mesure."""
    from gdbtrace.trace.etm.qemu_log import CycleMark
    from gdbtrace.trace.timing import TimingAnalyzer
    a, b = run("A", 4), switch("B")
    events = [CycleMark(0), *a, *b, CycleMark(500), *run("B", 2), CycleMark(40)]
    s = seg(events, [(0, TCB["A"]), (1, TCB["B"])], 2, TCB["B"])
    got = s.measured(events)
    assert len(got) == len(events) and s.measured(events) is got
    assert [getattr(e, "addr", None) for e in got] == [getattr(e, "addr", None) for e in events]
    shares = {sh.name: sh.cycles for sh in s.summary(events, 1000)}
    assert set(shares) == {"A", "B"} and sum(shares.values()) == 540 and min(shares.values()) > 40
    for name, cycles in shares.items():
        an = TimingAnalyzer(types.SimpleNamespace(instr=lambda _a: None), None)
        an.start()
        for part, index in s.parts(name, got, 1000):
            an.feed(part, base=index)
        assert an.finish().total == cycles, name
    assert s.measured(a) is a                       # sans mesure : rien ne change


def test_trace_lost_at_the_stop_is_unknown():
    """L'ETM débordait à l'arrêt (trou en fin de trace, `EtmTrace.flush`) : des changements ont
    pu y passer, l'alignement depuis l'arrêt serait décalé. Tout est inconnu, et dit."""
    events = [*run("A"), *switch("B")]
    entries = [(0, TCB["A"]), (1, TCB["B"]), (2, TCB["C"])]
    s = seg([*events, TraceGap()], entries, 3, TCB["C"])
    assert {g.known for g in s.segments} == {False}
    assert any("fin de la trace perdue" in n for n in s.notes)
    # la même trace entière, deux entrées au journal : B est bien la dernière
    assert seg(events, entries[:2], 2, TCB["B"]).segments[-1].name == "B"


def test_writer_entries_counts_calls_not_instructions():
    ev = [*run("A"), *write(), *run("B"), Step(WRITER[0]), Step(WRITER[0] + 2), Step(WRITER[0]),
          *run("C")]
    # un branchement vers le début de l'écrivain depuis l'écrivain lui-même n'est pas un appel
    assert writer_entries(ev, WRITER) == [3, 11]


def test_alignment_from_the_stop():
    ev = [*run("A"), *switch("B"), *switch("C"), *switch("A")]
    switches = [(4, TCB["A"]), (5, TCB["B"]), (6, TCB["C"]), (7, TCB["A"])]
    segs = seg(ev, switches, head=8, current=TCB["A"])
    assert [s.name for s in segs.segments] == ["A", "B", "C", "A"]
    assert [s.seq for s in segs.segments] == [4, 5, 6, 7]
    assert segs.writes == 3 and not segs.notes
    assert labels(segs, ev, 1000, None) == {("A", "A"), ("B", "B"), ("C", "C")}
    # la tâche change à l'appel de l'écrivain : la fin de PendSV appartient à l'entrante
    first_write = 1000 + writer_entries(ev, WRITER)[0]
    assert segs.label_at(first_write - 1) == "A" and segs.label_at(first_write) == "B"
    # contiguïté : les segments couvrent toute la trace
    assert segs.segments[0].start == 1000 and segs.segments[-1].end == 1000 + len(ev)
    assert all(a.end == b.start for a, b in zip(segs.segments, segs.segments[1:]))


def test_startup_before_the_first_entry():
    ev = [*run("A"), *switch("B")]
    segs = seg(ev, [(0, TCB["B"])], head=1, current=TCB["B"])
    assert [s.name for s in segs.segments] == [BEFORE, "B"]
    assert not segs.segments[0].known


def test_interrupted_write_takes_the_current_task():
    ev = [*run("A"), *switch("B"), ExcEntry(14, CODE["pendsv"]), *write(finished=False)]
    # l'entrée de C n'est pas encore au journal (head non incrémenté)
    segs = seg(ev, [(1, TCB["A"]), (2, TCB["B"])], head=3, current=TCB["C"])
    assert [s.name for s in segs.segments] == ["A", "B", "C"]
    assert [s.seq for s in segs.segments] == [1, 2, 3]


def test_alignment_refused_when_the_last_entry_is_not_current():
    ev = [*run("A"), *switch("B")]
    segs = seg(ev, [(0, TCB["A"]), (1, TCB["B"])], head=2, current=TCB["C"])
    assert not segs.labelled and len(segs.segments) == 1
    assert "alignement refusé" in segs.notes[0] and "B" in segs.notes[0]
    # inactif (0) à la dernière entrée ou tâche courante inconnue : pas de vérification
    assert seg(ev, [(0, TCB["A"]), (1, TCB["B"])], head=2, current=None).labelled
    segs = seg(ev, [(0, TCB["A"]), (1, 0)], head=2, current=TCB["C"])
    assert [s.name for s in segs.segments] == ["A", IDLE_NAME]


def test_ring_overrun_and_gap_are_unknown():
    ev = [*run("A"), *switch("B"), TraceGap(), *run("B"), *switch("C"), *switch("A"),
          *switch("B")]
    # anneau dépassé : seules les entrées 9 et 10 sont lues (head = 11)
    segs = seg(ev, [(9, TCB["A"]), (10, TCB["B"])], head=11, current=TCB["B"])
    names = [s.name for s in segs.segments]
    assert names == [UNKNOWN, UNKNOWN, UNKNOWN, "A", "B"]
    assert segs.unknown_before_gap == 1 and segs.unread == 1 and segs.writes == 4
    assert any("trou" in n for n in segs.notes) and any("anneau" in n for n in segs.notes)
    # entre le trou et la première écriture qui le suit : la tâche de l'entrée précédente
    segs = seg(ev, [(k, TCB[t]) for k, t in zip(range(7, 11), "BCAB")], head=11,
               current=TCB["B"])
    assert [s.name for s in segs.segments] == [UNKNOWN, "B", "C", "A", "B"]
    assert labels(segs, ev, 1000, None) >= {("B", "B"), ("C", "C"), ("A", "A")}
    assert ("A", UNKNOWN) in labels(segs, ev, 1000, None)       # avant le trou


def test_wrapped_mtb_window_starts_with_a_gap():
    """Un tampon MTB qui a débordé ne garde que la fin : les écritures de la fenêtre
    précédente ne s'alignent plus (jalon 31 : trou en tête de fenêtre)."""
    assert with_gap([Step(1)], False) == [Step(1)]
    assert with_gap([Step(1)], True) == [TraceGap(), Step(1)]
    t = EtmTrace(None)                   # feed_events : ni image ni décodeur
    t.feed_events(with_gap(run("A"), True))
    assert t.gaps == 1 and t.fed_instructions == 3


def test_no_writer_no_journal_no_call():
    ev = [*run("A"), *run("B")]
    s = segment(ev, 0, None, [], 3, TCB["A"])
    assert not s.labelled and "écrivain" in s.notes[0]
    s = segment(ev, 0, WRITER, [], None, TCB["A"])
    assert not s.labelled and "journal" in s.notes[0]
    # aucun appel tracé (filtre) : une seule tâche, celle de la dernière entrée
    s = seg(ev, [(2, TCB["A"])], head=3, current=TCB["A"])
    assert [x.name for x in s.segments] == ["A"] and "aucun appel" in s.notes[0]


def test_events_of_and_summary():
    ev = [*run("A", 5), *switch("B"), *switch("A"), *switch("C")]
    segs = seg(ev, [(0, TCB["A"]), (1, TCB["B"]), (2, TCB["A"]), (3, TCB["C"])], head=4,
               current=TCB["C"], base=500)
    sub, pos = segs.events_of("A", ev, 500)
    assert len(sub) == len(pos) and pos[0] == 500
    assert [p - 500 for p in pos] == [i for i in range(len(ev)) if segs.label_at(500 + i) == "A"]
    assert segs.events_of(TCB["B"], ev, 500)[0] == segs.events_of("B", ev, 500)[0]
    shares = segs.summary(ev, 500)
    total = sum(e.cycles for e in ev)
    assert sum(s.cycles for s in shares) == total
    assert abs(sum(s.percent for s in shares) - 100) < 1e-6
    a = next(s for s in shares if s.name == "A")
    assert a.segments == 2 and a.as_dict()["tâche"] == "A"
    assert segs.names() == ["A", "B", "C"]
    assert segs.ranges("B") == [(segs.segments[1].start, segs.segments[1].end)]


def test_find_rows_by_task():
    from gdbtrace.trace.etm.listing import TraceRow, export_csv, find_rows
    spec = ["A", "A", "Tmr Svc", "Tmr Svc", "A", "B", "B", "A"]
    rows = [TraceRow(i - len(spec), "instruction", 0x100 + 2 * i, "f" if t != "B" else "g",
                     "nop", task=t) for i, t in enumerate(spec)]
    rows[3] = TraceRow(rows[3].index, "exception", 0x500, "", "exception SysTick (15)",
                       number=15, task="Tmr Svc")
    assert find_rows(rows, "tâche A") == [0, 4, 7]               # chaque reprise de la tâche
    assert find_rows(rows, "task a") == [0, 4, 7]                # casse, mot anglais
    assert find_rows(rows, "tâche Tmr Svc") == [2]               # nom avec une espace
    assert find_rows(rows, "tâche Tmr Svc exception") == [3]     # combinée
    assert find_rows(rows, "tâche B g") == [5]                   # entrée dans g pendant B
    assert find_rows(rows, "tâche personne") == []
    assert rows[0].as_dict()["tâche"] == "A"
    assert "tâche" not in TraceRow(-1, "instruction", 0, "f", "nop").as_dict()


def test_listing_rows_carry_their_task():
    from gdbtrace.trace.etm.listing import listing_rows
    ev = [*run("A"), *switch("B")]
    segs = seg(ev, [(0, TCB["A"]), (1, TCB["B"])], head=2, current=TCB["B"])
    rows = listing_rows(ev, None, None, segments=segs)
    assert [r.task for r in rows][:3] == ["A"] * 3 and rows[-1].task == "B"
    # indexes donnés (événements d'une tâche, qui ne se suivent pas)
    sub, pos = segs.events_of("B", ev, 1000)
    rows = listing_rows(sub, None, None, segments=segs, indexes=[p - segs.total for p in pos])
    assert {r.task for r in rows} == {"B"} and rows[-1].index == -1
