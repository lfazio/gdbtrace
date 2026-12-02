"""Retour arrière par la trace (trace/replay.py) : vérité terrain sous QEMU.

Depuis un même instantané, QEMU avance pas à pas (registres relevés à chaque pas) ; la trace
ETM simulée du même parcours est rejouée par Unicorn : chaque registre connu doit valoir ce que
QEMU a donné. Puis une exécution avec des interruptions SysTick (entrées et retours
d'exception faits par le rejeu), et la lecture d'un périphérique (TIMER0) qui rend la valeur
lue inconnue."""
import os

import pytest
from conftest import needs_qemu

from gdbtrace.trace import replay as rp
from gdbtrace.trace.etm.qemu_log import ExcEntry, Step

needs_unicorn = pytest.mark.skipif(not rp.HAVE_UNICORN, reason="unicorn absent (pip install unicorn)")
GPRS = [f"r{i}" for i in range(13)] + ["sp", "lr"]


@pytest.fixture
def traced(elf):
    from gdbtrace.core.session import Session
    from gdbtrace.core.symbols import SymbolTable
    from gdbtrace.core.target import QemuTarget, free_port
    from gdbtrace.trace.manager import TraceManager
    s = Session()
    tm = TraceManager()
    target = QemuTarget(elf=elf, gdb_port=free_port(), etm_sim=True)
    s.connect(elf, target)
    sym = SymbolTable(elf)
    tm.setup_etm(elf, sym)
    live = target.live_memory()
    tm.enable_qemu_sim(live)
    tm.attach_session(s)
    yield s, tm, sym, rp.ElfLayout.read(elf)
    tm.close()
    live.close()
    s.disconnect()


def segment(tm, start):
    """Événements de la trace depuis le numéro absolu `start`."""
    tm.wait_etm()
    etm = tm.etm
    hist = etm.last(etm.history.maxlen)
    first = etm.appended - len(hist)
    assert start >= first, "trace de l'exécution en partie perdue"
    return hist[start - first:]


def test_layout_of_the_demo(elf):
    lay = rp.ElfLayout.read(elf)
    assert lay.stack_top and 0x20000000 < lay.stack_top <= 0x20400000
    assert any(0x20000000 <= a < b for a, b in lay.writable)  # .data, .bss (la table des vecteurs
    # est inscriptible pour le compilateur : relevée aussi, sans inconvénient)
    assert any(a == 0 for a, _d in lay.segments)              # table des vecteurs, code


@needs_qemu
@needs_unicorn
def test_replay_matches_qemu_step_by_step(traced):
    s, tm, sym, lay = traced
    s.break_("update_sensor")
    s.go()
    s.wait_stopped(10)
    for b in s.breakpoints():
        s.delete_break(b.number)
    tm.wait_etm()
    snap = rp.take_snapshot(s, lay, tm.etm.appended)
    assert snap.regs["pc"] == s.register("pc") and snap.size > 0
    truth = []
    for _ in range(300):                          # update_sensor → fib → retour…
        s.step_asm()
        truth.append({n.lower(): v for n, v in s.registers()})
    events = segment(tm, snap.start)
    steps = [i for i, e in enumerate(events) if isinstance(e, Step)]
    assert len(steps) >= 250, len(steps)          # quelques pas de QEMU reviennent sans avancer
    r = rp.Replayer(snap, events, lay, core="M3")
    known = compared = 0
    t = 0
    for i in steps:
        st = r.goto(i + 1)                        # après la i-ème instruction
        while t < len(truth) and truth[t]["pc"] != (st.pc or -1):
            t += 1                                # pas de QEMU sans effet : sautés
        if t == len(truth):
            break
        expect = truth[t]
        for n in GPRS:
            v = st.regs[n]
            compared += 1
            if v is not None:
                known += 1
                assert v == expect[n], (hex(st.pc), n, hex(v), hex(expect[n]))
    # sans périphérique ni interruption : tout connu, sauf dans un bloc IT (Unicorn l'exécute d'un
    # tenant ; les registres qu'il écrit y sont dits inconnus)
    assert r.desyncs == 0 and known >= compared - 15 * 4, (known, compared)
    st = r.goto(steps[100])                       # retour en arrière : depuis un point de contrôle
    assert st.k == steps[100] and r.goto(len(events)).k == len(events)
    k = steps[150]
    path = rp.call_stack(events, k + 1, tm.etm.image, sym)
    assert path[-1][0] == sym.function_at(events[k].addr).name and len(path) >= 2, path
    assert path[0][1] is None                     # le cadre ouvert avant l'instantané


@needs_qemu
@needs_unicorn
def test_replay_through_systick_and_timer_read(traced):
    """Plusieurs tours de boucle avec des SysTick : l'état final du rejeu égale celui de la
    cible (registres connus, compteurs en RAM) ; la valeur de TIMER0 lue par le gestionnaire
    est inconnue."""
    s, tm, sym, lay = traced
    s.break_("update_sensor")
    s.go()
    s.wait_stopped(10)
    tm.wait_etm()
    snap = rp.take_snapshot(s, lay, tm.etm.appended)
    n = s.breakpoints()[0].number
    s.break_options(n, count=6)                   # six tours plus loin
    s.go()
    s.wait_stopped(20)
    events = segment(tm, snap.start)
    assert any(isinstance(e, ExcEntry) for e in events), "pas de SysTick dans le parcours"
    r = rp.Replayer(snap, events, lay, core="M3")
    st = r.goto(len(events))
    actual = {n.lower(): v for n, v in s.registers()}
    assert st.pc == actual["pc"] and r.desyncs == 0, (hex(st.pc or 0), r.notes)
    for name in GPRS:
        if st.regs[name] is not None:
            assert st.regs[name] == actual[name], name
    for var in ("counter", "ticks", "temperature"):   # temperature : soft-float de __addsf3
        addr = s.address_of(var)
        got = r.read(addr, 4)
        assert None not in got, var
        assert bytes(got) == s.read_memory(addr, 4), var
    assert r.read(s.address_of("timer_seen"), 4) == [None] * 4   # lu dans TIMER0 : inconnu


def _unicorn_path(layout, regs: dict, start: int, stop, ram=()):
    """Chemin d'exécution (adresses, comme les lignes « Trace » de QEMU) et état final, par un
    Unicorn à part, une instruction à la fois ; les instructions d'un bloc IT (exécuté d'un
    tenant par Unicorn) sont toutes dans le chemin, condition vraie ou fausse."""
    import unicorn
    from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs
    from unicorn import arm_const as A
    uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_THUMB | unicorn.UC_MODE_MCLASS)
    uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_M3)
    pages = set()
    for addr, data in list(layout.segments) + [(a, bytes(n)) for a, n in ram]:
        for page in range(addr & ~0xFFF, (addr + len(data) + 0xFFF) & ~0xFFF, 0x1000):
            if page not in pages:
                uc.mem_map(page, 0x1000)
                pages.add(page)
        uc.mem_write(addr, data)
    for name, v in regs.items():
        uc.reg_write(getattr(A, f"UC_ARM_REG_{name.upper()}"), v)
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    pc, path = start, []
    while not stop(pc) and len(path) < 5000:
        path.append(pc)
        ins = next(md.disasm(bytes(uc.mem_read(pc, 4)), pc, 1))
        if ins.mnemonic.startswith("it"):
            a = pc + ins.size
            for _ in range(len(ins.mnemonic) - 1):
                sub = next(md.disasm(bytes(uc.mem_read(a, 4)), a, 1))
                path.append(a)
                a += sub.size
        try:
            uc.emu_start(pc | 1, 0xFFFFFFFF, count=1)
        except unicorn.UcError:
            break                                 # retour d'exception (EXC_RETURN dans pc)
        pc = uc.reg_read(A.UC_ARM_REG_PC)
    return path, uc


@needs_unicorn
def test_interrupt_taken_inside_an_it_block(elf):
    """SysTick pris au milieu d'un bloc IT (`itttt gt` de `__addsf3`, appelé par animate) :
    Unicorn a déjà exécuté tout le bloc. Le rejeu ne doit ni rejouer la fin du bloc après le
    retour d'exception (le bloc échange les opérandes : r12 et le résultat seraient faux), ni
    taire l'écart. Chemin et vérité terrain par un Unicorn à part, sans QEMU."""
    from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs
    from unicorn import arm_const as A

    from gdbtrace.core.symbols import SymbolTable
    from gdbtrace.trace.etm.qemu_log import ExcReturn
    sym = SymbolTable(elf)
    lay = rp.ElfLayout.read(elf)
    add, handler, back = (sym.function(n).start for n in ("__addsf3", "SysTick_Handler", "main"))
    sp = 0x20004000
    ram = [(0x20000000, 0x5000), (0x40000000, 0x1000)]              # RAM, TIMER0 lu par SysTick
    regs = {"r0": 0x3FC00000, "r1": 0x41A00000, "sp": sp, "msp": sp, "lr": back | 1,
            "xpsr": 0x01000000}                                       # 1,5 f + 20,0 f
    path, ref = _unicorn_path(lay, regs, add, lambda pc: pc == back, ram)
    want = {n: ref.reg_read(getattr(A, f"UC_ARM_REG_{n.upper()}")) for n in ("r0", "r12")}
    assert want == {"r0": 0x41AC0000, "r12": 0xC0000}                # 21,5 f
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    code = dict(lay.segments)
    base = next(a for a in code if a <= add < a + len(code[a]))

    def mnemonic(addr):
        return next(md.disasm(code[base][addr - base:addr - base + 4], addr, 1)).mnemonic
    its = [i for i, a in enumerate(path) if mnemonic(a).startswith("it")]
    assert len(its) >= 2, "pas de bloc IT sur le chemin de __addsf3"
    hpath, _ = _unicorn_path(lay, {"sp": sp - 0x20, "msp": sp - 0x20, "lr": 0xFFFFFFF9,
                                   "xpsr": 0x0100000F}, handler, lambda pc: pc >= 0xFFFFFFF0, ram)
    snap = rp.Snapshot({**regs, "pc": add, "control": 0}, [(0x20000000, bytes(0x5000))], 0)
    cases = [j for i in its for j in range(i, i + len(mnemonic(path[i])) - 1)]
    for j in cases:                              # après l'IT, puis après chaque instruction du bloc
        events = ([Step(a) for a in path[:j + 1]] + [ExcEntry(15, handler)]
                  + [Step(a) for a in hpath] + [ExcReturn()] + [Step(a) for a in path[j + 1:]])
        r = rp.Replayer(snap, events, lay, core="M3")
        st = r.goto(len(events))
        where = f"SysTick après {path[j]:#x}"
        assert r.desyncs == 0, (where, r.notes)
        assert {n: st.regs[n] for n in want} == want, (where, {n: hex(st.regs[n] or 0) for n in want})
        st = r.goto(j + 2)                       # dans le gestionnaire : le bloc n'est pas fini
        assert st.pc == handler


def test_without_unicorn_position_only(elf):
    from gdbtrace.core.symbols import SymbolTable
    snap = rp.Snapshot({"pc": 0x100}, [], 0)
    events = [Step(0x100), Step(0x102)]
    r = rp.Replayer(snap, events, rp.ElfLayout(), use_unicorn=False)
    st = r.goto(1)
    assert st.pc == 0x102 and st.regs == {} and "Unicorn absent" in st.notes[0]
    assert rp.call_stack(events, 2, None, SymbolTable(elf))
    assert os.path.exists(elf)


def test_line_steps_skip_asynchronous_handlers():
    """Pas par ligne (avant, arrière) : un SysTick pris entre `bl update_sensor` et la première
    instruction appelée est enjambé ; depuis le gestionnaire, on en sort vers le code
    interrompu. Positions absolues (première : 1000), comme celles de ReplayManager."""
    from gdbtrace.trace.etm.qemu_log import ExcReturn
    lines = {0x10: 40, 0x12: 41, 0x14: 41, 0x80: 91, 0x82: 92, 0x40: 44, 0x42: 44, 0x44: 45}
    hist = [Step(0x10), Step(0x12), Step(0x14),                    # main ; 0x14 : bl
            ExcEntry(15, 0x80), Step(0x80), Step(0x82), ExcReturn(),
            Step(0x40), Step(0x42), Step(0x44)]                     # update_sensor
    first, last = 1000, 1000 + len(hist)
    assert rp.exception_depths(hist) == [0, 0, 0, 1, 1, 1, 0, 0, 0, 0]

    def line_of(p):
        e = hist[p - first] if first <= p < last else None
        return ("main.c", lines[e.addr]) if isinstance(e, Step) else None

    def move(pos, d, n=1):
        return rp.line_move(hist, first, last, pos, n, d, line_of)

    assert move(1007, -1) == 1001          # début de la ligne d'appel, pas le gestionnaire
    assert move(1008, -1) == 1001
    assert move(1009, -1) == 1007 and move(1009, -1, n=2) == 1001
    assert move(1001, +1) == 1007          # l'appel, sans entrer dans le SysTick
    assert move(1004, +1) == 1005          # dans le gestionnaire : ligne suivante
    assert move(1005, +1) == 1007          # sa fin : retour au code interrompu
    assert move(1004, -1) == 1001          # sa première ligne : la ligne interrompue
    assert move(1009, +1) == last          # plus rien : l'état réel
    assert move(1000, -1) == 1000          # début de la trace gardée


def test_tailchain_leaves_no_stale_frame():
    """SysTick puis PendSV enchaîné (sans retour entre les deux), puis retour : la pile
    reconstituée est revenue au code interrompu, sans [SysTick] périmé."""
    from gdbtrace.trace.etm.qemu_log import ExcReturn
    events = [Step(0x100), ExcEntry(15, 0x200), Step(0x200), ExcEntry(14, 0x300, tailchain=True),
              Step(0x300), ExcReturn(), Step(0x102)]
    assert [n for n, _i in rp.call_stack(events, 5, None, None)] == ["0x100", "[PendSV]"]
    assert [n for n, _i in rp.call_stack(events, 7, None, None)] == ["0x100"]


@needs_qemu
def test_batch_api_and_mcp_tools(elf, tmp_path):
    """--replay en batch : positions de Trace.List, pas en arrière et en avant (instruction,
    ligne), retour à l'appelant, breakpoint précédent, variable lue dans TIMER0 inconnue ;
    les mêmes par les outils MCP."""
    import subprocess
    import sys

    from conftest import ROOT
    script = tmp_path / "r.py"
    script.write_text(
        "g = gdbtrace\n"
        "g.break_('update_sensor')\n"
        "g.go(); g.wait(10)\n"
        "g.go(); g.wait(10)\n"
        "r = g.replay\n"
        "st = r.where()\n"
        "assert st['réel'] and st['fonction'] == 'update_sensor'\n"
        "b = r.back(3)\n"
        "assert b['index'] == -3 and not b['réel'] and b['registres']['sp'] is not None\n"
        "assert r.back(line=True)['fonction'] == 'main'\n"
        "into = r.step(line=True)\n"
        "assert into['fonction'] == 'update_sensor' and into['pile'] == ['main', 'update_sensor']\n"
        "call = r.out()\n"
        "assert call['fonction'] == 'main' and call['index'] == into['index'] - 1\n"
        "assert r.var('timer_seen') is None and r.var('counter') == 2\n"
        "assert r.back_to_break()['pc'] == st['pc']\n"
        "r.end()\n"
        "assert r.where()['réel']\n")
    out = subprocess.run([sys.executable, "-m", "gdbtrace", elf, "--etm-sim", "--replay", "--batch",
                          "--script", str(script)], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "retour arrière activé" in out.stdout

    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{elf} --etm-sim")
        assert "non activé" in c("replay_state", ok=False)
        c("replay_state", enable=True)
        c("break", location="update_sensor")
        c("go")
        c("go")
        text = c("replay_step", back=True, count=2)
        assert text.startswith("index -2 : ") and "pile :" in text
        assert "update_sensor" in c("replay_goto", index=-1)
        assert "(état réel)" in c("replay_goto", index=0)
        assert "index" in c("replay_step", to_break=True)
    finally:
        c.close()


@needs_qemu
def test_replay_view(elf, tmp_path):
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump

    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    from gdbtrace.gui.app import App
    from gdbtrace.views.replay import ReplayView
    from gdbtrace.views.trace import TraceView
    a = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(elf, QemuTarget(elf=elf, gdb_port=free_port(), etm_sim=True))
        a.attach(s)
        v = a.views.show(ReplayView)
        v.enabled_var.set(True)
        v._toggle()
        assert a.replay.enabled
        s.break_("update_sensor")
        for _ in range(2):
            n = s.stop_count
            a.go()
            assert pump(a, lambda: s.stop_count > n and s.state == "stopped")
        assert pump(a, lambda: not a.trace.etm_busy and a.trace.etm.stats["instructions"] > 100, timeout=20)
        tv = a.views.show(TraceView)
        tv.render(force=True)
        row = tv._row_iids[-10]
        tv.listing.focus(row)
        tv._replay_here()                               # Retour ici
        assert pump(a, lambda: v.last is not None and not v.last.get("réel"), timeout=20)
        assert v.last["index"] == int(tv.listing.item(row, "text"))
        assert v.banner.cget("text").startswith("RETOUR ARRIÈRE — index")
        regs = {v.regs.item(i, "text"): v.regs.item(i, "values")[0] for i in v.regs.get_children()}
        assert regs["sp"] != "?" and regs["pc"] == f"{v.last['pc']:08x}"
        v.var_entry.insert(0, "timer_seen")
        v._add_var()
        assert v.watch.item(v.watch.get_children()[0], "values")[0] == "?"
        v.to_real()
        assert v.banner.cget("text").startswith("État réel")
        assert v.get_state() == {"vars": ["timer_seen"]}
    finally:
        close_app(a)
