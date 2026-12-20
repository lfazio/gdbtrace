"""Analyse temporelle : scénarios synthétiques calculés à la main, puis chemins QEMU réels."""
import pytest
from conftest import needs_qemu

from gdbtrace.core.symbols import Function
from gdbtrace.trace.etm.image import DIRECT, INDIRECT, NORMAL, Instr
from gdbtrace.trace.etm.qemu_log import ExcEntry, ExcReturn, Step
from gdbtrace.trace.timing import EXCEPTION, TimingAnalyzer, to_us


# ====================================================================== programme factice
def I(addr, kind=NORMAL, size=2, target=None, call=False, ret=False, cond=False):
    return Instr(addr, size, kind, target, cond, call, ret, "x")


class FakeImage:
    def __init__(self, instrs):
        self.m = {i.addr: i for i in instrs}

    def instr(self, a):
        return self.m.get(a & ~1)


class FakeSymbols:
    def __init__(self, funcs):
        self.functions = sorted(funcs, key=lambda f: f.start)

    def function_at(self, a):
        for f in reversed(self.functions):
            if f.start <= a < f.end:
                return f
        return None


FUNCS = [Function("main", 0x100, 0x20), Function("f", 0x200, 0x20), Function("t", 0x240, 0x20),
         Function("g", 0x300, 0x10), Function("h", 0x400, 0x10), Function("handler", 0x500, 0x10),
         Function("handler2", 0x520, 0x10), Function("s", 0x600, 0x10), Function("u", 0x610, 0x20)]
CODE = [
    I(0x100), I(0x102, DIRECT, 4, 0x200, call=True), I(0x106),
    I(0x108, DIRECT, 4, 0x240, call=True), I(0x10C), I(0x110, DIRECT, 4, 0x600, call=True), I(0x114),
    I(0x200), I(0x202, DIRECT, 4, 0x300, call=True), I(0x206), I(0x208, INDIRECT, ret=True),
    I(0x240), I(0x242, DIRECT, 2, 0x400),                       # t : appel terminal vers h
    I(0x300), I(0x302, INDIRECT, ret=True),
    I(0x400), I(0x402, INDIRECT, ret=True),
    I(0x500), I(0x502, INDIRECT, ret=True), I(0x520), I(0x522, INDIRECT, ret=True),
    I(0x600, DIRECT, 2, 0x614),                                 # s saute au milieu de u
    I(0x614), I(0x616, INDIRECT, ret=True, cond=True), I(0x618), I(0x61A, INDIRECT, ret=True),
]


def run(events):
    return TimingAnalyzer(FakeImage(CODE), FakeSymbols(FUNCS)).analyze(events)


def S(a, c):
    return Step(a, cycles=c)


def test_nesting_and_interrupt_exclusion():
    r = run([S(0x100, 1), S(0x102, 3), S(0x200, 2), S(0x202, 3), S(0x300, 1),
             ExcEntry(15, 0x500, cycles=12), S(0x500, 4), S(0x502, 3), ExcReturn(cycles=10),
             S(0x302, 3), S(0x206, 1), S(0x208, 3), S(0x106, 1)])
    s = r.stats
    assert r.total == 47 and sum(x.net for x in s.values()) == 47      # chaque cycle une fois
    assert (s["g"].calls, s["g"].gross, s["g"].net) == (1, 4, 4)      # 29 cycles d'IT déduits
    assert (s["f"].calls, s["f"].gross, s["f"].net) == (1, 13, 9)     # 13 = 9 + g
    assert (s["main"].calls, s["main"].partial, s["main"].net) == (0, 1, 5)
    exc = s["[SysTick]"]
    assert exc.kind == EXCEPTION and (exc.calls, exc.gross, exc.net) == (1, 29, 22)  # 12 + 10
    assert (s["handler"].gross, s["handler"].net) == (7, 7)          # sans la latence de sortie
    iv = {i.name: i for i in r.intervals}
    assert iv["g"].depth == 2 and iv["[SysTick]"].depth == 3 and iv["handler"].depth == 4
    assert (iv["[SysTick]"].start, iv["[SysTick]"].end) == (10, 39)


def test_tail_call():
    r = run([S(0x108, 3), S(0x240, 1), S(0x242, 3), S(0x400, 1), S(0x402, 3), S(0x10C, 1)])
    s = r.stats
    assert (s["t"].calls, s["t"].gross) == (1, 4)       # fermé par l'appel terminal
    assert (s["h"].calls, s["h"].gross) == (1, 4)       # hérite de l'adresse de retour de t


def test_shared_code_and_conditional_return():
    # s saute au milieu de u, y croise un `bx lr` conditionnel NON exécuté, puis retourne
    r = run([S(0x110, 3), S(0x600, 3), S(0x614, 1), S(0x616, 1), S(0x618, 1), S(0x61A, 3), S(0x114, 1)])
    s = r.stats
    assert (s["s"].calls, s["s"].partial, s["s"].gross) == (1, 0, 9)
    assert "u" not in s                                 # pas de cadre fantôme


def test_context_switch_closes_frames_as_partial():
    r = run([S(0x100, 1), S(0x102, 3), S(0x200, 2),
             ExcEntry(14, 0x500, cycles=12), S(0x500, 4), S(0x502, 3), ExcReturn(cycles=10),
             S(0x300, 1), S(0x302, 3), S(0x206, 1)])   # reprise ailleurs : autre tâche
    s = r.stats
    assert r.context_switches == 1
    assert (s["f"].calls, s["f"].partial) == (0, 2)     # mis de côté, jamais repris ; puis racine
    assert s["g"].partial == 1 and s["g"].min is None
    assert sum(x.net for x in s.values()) == r.total


def test_preempted_task_resumes_its_call_stack():
    """Tâche A dans f, préemptée (PendSV) par B, puis reprise : f reste un seul appel complet,
    le temps de B et des deux PendSV est déduit de son brut."""
    pendsv = [ExcEntry(14, 0x500, cycles=12), S(0x500, 4), S(0x502, 3), ExcReturn(cycles=10)]
    r = run([S(0x100, 1), S(0x102, 3), S(0x200, 2)] + pendsv            # A : main → f
            + [S(0x614, 1), S(0x616, 1), S(0x618, 1)] + pendsv          # B : dans u
            + [S(0x202, 3), S(0x300, 1), S(0x302, 3), S(0x206, 1), S(0x208, 3), S(0x106, 1)])
    s = r.stats
    assert r.context_switches == 2 and sum(x.net for x in s.values()) == r.total == 79
    assert (s["f"].calls, s["f"].partial, s["f"].gross, s["f"].net) == (1, 0, 13, 9)
    assert (s["g"].calls, s["g"].gross) == (1, 4)
    assert (s["u"].calls, s["u"].partial, s["u"].gross) == (0, 1, 3)   # jamais reprise
    assert (s["[PendSV]"].calls, s["[PendSV]"].gross) == (2, 58)
    # chronogramme : f en deux morceaux, coupé au changement de tâche puis repris
    pieces = [(i.start, i.end, i.suspended, i.resumed) for i in r.intervals if i.name == "f"]
    assert sorted(pieces) == [(4, 35, True, False), (67, 78, False, True)]


def test_tail_chained_exceptions():
    r = run([S(0x100, 1), ExcEntry(15, 0x500, cycles=12), S(0x500, 4), S(0x502, 3),
             ExcEntry(14, 0x520, tailchain=True, cycles=6), S(0x520, 2), S(0x522, 3),
             ExcReturn(cycles=10), S(0x102, 3)])
    s = r.stats
    assert (s["[SysTick]"].calls, s["[SysTick]"].gross) == (1, 19)    # 12 + 7, sans dépilement
    assert (s["[PendSV]"].calls, s["[PendSV]"].gross) == (1, 21)      # 6 + 5 + 10
    assert r.context_switches == 0 and sum(x.net for x in s.values()) == r.total


def test_units():
    assert to_us(25_000, 25_000_000) == pytest.approx(1000.0)


# ====================================================================== chemins réels
def _analyze(name, qemu_paths, elf_path):
    from gdbtrace.core.symbols import SymbolTable
    from gdbtrace.trace.etm.cycles import annotate
    img, events = qemu_paths[name]
    timed = annotate(events, img)
    sym = SymbolTable(elf_path)
    return img, sym, timed, TimingAnalyzer(img, sym).analyze(timed)


@needs_qemu
def test_bare_metal_identities(qemu_paths, elf):
    img, sym, timed, r = _analyze("bare", qemu_paths, elf)
    s = r.stats
    assert sum(x.net for x in s.values()) == r.total == sum(e.cycles for e in timed)
    assert r.context_switches == 0
    # delay() et le handler SysTick ont une durée constante une fois les interruptions déduites
    assert s["delay"].calls > 10 and s["delay"].min == s["delay"].max
    assert s["SysTick_Handler"].min == s["SysTick_Handler"].max
    # brut = net + brut des appelés
    assert s["update_sensor"].gross == s["update_sensor"].net + s["fib"].gross
    assert s["[SysTick]"].gross == s["[SysTick]"].net + s["SysTick_Handler"].gross
    # update_sensor ouvert à la fin de la trace (partiel) a pu appeler fib : un appel de plus
    assert s["update_sensor"].calls <= s["fib"].calls <= s["update_sensor"].calls + s["update_sensor"].partial
    # seuls les cadres sans fin (Reset_Handler, main) ou encore ouverts à la fin de la trace sont
    # partiels ; le point de coupure varie d'un enregistrement à l'autre (SysTick suit l'horloge
    # de l'hôte) : la trace peut finir dans delay, animate, fib, la soft-float...
    open_at_end = {iv.name for iv in r.intervals if iv.partial_end}
    assert all(iv.end == r.total for iv in r.intervals if iv.partial_end)
    assert {n for n, x in s.items() if x.partial} <= {"Reset_Handler", "main"} | open_at_end
    assert all(x.partial <= 1 for x in s.values())


@needs_qemu
def test_freertos_identities(qemu_paths, rtos_elf):
    img, sym, timed, r = _analyze("rtos", qemu_paths, rtos_elf)
    s = r.stats
    assert sum(x.net for x in s.values()) == r.total
    assert r.context_switches > 10
    assert s["[PendSV]"].calls > 10 and s["[SysTick]"].calls > 10
    # un par PendSV ; la trace peut finir dans un PendSV (partiel) qui l'a déjà appelé : le point
    # de coupure suit l'horloge de l'hôte (SysTick), comme update_sensor / fib en bare-metal
    pend, switch = s["[PendSV]"], s["vTaskSwitchContext"]
    assert pend.calls <= switch.calls <= pend.calls + pend.partial, (switch, pend)
    # piles par tâche : la boucle de prvTaskCheckFreeStackSpace, préemptée par SysTick, est
    # reprise avec la pile de sa tâche et compte des appels complets ; ses appels complets
    # durent plus qu'une période d'ordonnancement (le temps des autres tâches est déduit). Leur
    # nombre suit l'horloge de l'hôte : 10 à 13 d'ordinaire
    st = s["prvTaskCheckFreeStackSpace"]
    assert st.calls >= 5 and st.max > 0 and st.gross >= st.gross_complete


@needs_qemu
def test_decoded_trace_gives_same_timing(qemu_paths, elf):
    """Statistiques tirées de la trace ETM cycle-accurate décodée == vérité terrain."""
    from gdbtrace.trace.etm.encoder import encode
    from gdbtrace.trace.etm.flow import decode
    img, sym, timed, ref = _analyze("bare", qemu_paths, elf)
    decoded, pk, _ = decode(encode(timed, img, cycle_accurate=True), img, cycle_accurate=True)
    got = TimingAnalyzer(img, sym).analyze(decoded)
    key = lambda r: {n: (x.calls, x.partial, x.gross, x.net, x.min, x.max) for n, x in r.stats.items()}
    assert pk.errors == 0 and key(got) == key(ref) and got.total == ref.total


# ====================================================================== distribution
def test_durations_with_their_trace_position():
    """Brut de chaque appel complet gardé, avec la position de l'appel dans la trace (index
    du listing, marques de cycles comptées) : centiles exacts, appel le plus long retrouvé."""
    from gdbtrace.trace.etm.qemu_log import CycleMark
    ev = [S(0x100, 1)]
    for c in (1, 5, 2):                            # trois appels de g, bruts 1+3, 5+3, 2+3
        ev += [S(0x102, 3), S(0x200, 2), S(0x202, 3), S(0x300, c), S(0x302, 3), S(0x206, 1),
               S(0x208, 3), S(0x106, 1)]
    ev.insert(1, CycleMark(0))                     # une marque : les positions la comptent
    r = run(ev)
    d = r.distribution("g", bins=3, log=False)
    assert (d.count, d.min, d.max) == (3, 4, 8) and d.percentiles[50] == 5
    (longest, pos), *_ = d.longest
    assert longest == 8 and isinstance(ev[pos], Step) and ev[pos].addr == 0x300
    assert ev[pos - 1].addr == 0x202                # l'appel qui précède : le 2ᵉ tour
    assert len(ev) + pos == 2 + 8 + 3            # g du 2ᵉ tour : après main, la marque, un tour
    assert r.distribution("f").count == 3 and r.find("main") == "main"
    with pytest.raises(KeyError):
        r.distribution("absente")


def test_exception_durations_by_short_name():
    r = run([S(0x100, 1), ExcEntry(15, 0x500, cycles=12), S(0x500, 4), S(0x502, 3),
             ExcReturn(cycles=10), S(0x102, 1)])
    d = r.distribution("SysTick", scale=0.5, unit="µs")
    assert d.name == "[SysTick]" and d.count == 1 and d.max == 14.5 and d.unit == "µs"
