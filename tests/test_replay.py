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
    for var in ("counter", "ticks"):
        addr = s.address_of(var)
        got = r.read(addr, 4)
        assert None not in got, var
        assert int.from_bytes(bytes(got), "little") == int(s.evaluate(var)), var
    assert r.read(s.address_of("timer_seen"), 4) == [None] * 4   # lu dans TIMER0 : inconnu


def test_without_unicorn_position_only(elf):
    from gdbtrace.core.symbols import SymbolTable
    snap = rp.Snapshot({"pc": 0x100}, [], 0)
    events = [Step(0x100), Step(0x102)]
    r = rp.Replayer(snap, events, rp.ElfLayout(), use_unicorn=False)
    st = r.goto(1)
    assert st.pc == 0x102 and st.regs == {} and "Unicorn absent" in st.notes[0]
    assert rp.call_stack(events, 2, None, SymbolTable(elf))
    assert os.path.exists(elf)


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
