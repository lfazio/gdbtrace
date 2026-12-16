"""Tâche suivie (core/rtos/focus.py) : le contexte d'une tâche suspendue chargé dans le cœur
arrêté — pile, locales, registres, expressions —, registres réels rendus avant toute reprise."""
import os
import subprocess
import types

import pytest
from conftest import ROOT, needs_qemu, source_line

from gdbtrace.core import rtos
from gdbtrace.core.rtos import focus as focusmod
from gdbtrace.core.scripting import ScriptAPI
from gdbtrace.core.session import Session


def test_failed_restore_refuses_the_resume():
    """Remise des registres réels en échec : la reprise n'a pas lieu (la cible tournerait dans
    le contexte d'une tâche)."""
    s = Session()
    calls = []

    def restorer():
        raise RuntimeError("registres réels non remis")

    s.add_resume_hook(lambda: calls.append("hook"))
    s.add_context_restorer(restorer)
    with pytest.raises(RuntimeError, match="non remis"):
        s._run_resume_hooks()
    assert calls == []


def test_register_write_refused_while_a_task_context_is_loaded():
    s = Session()
    s.register_owner = "tâche suivie « worker »"
    with pytest.raises(RuntimeError, match="lecture seule"):
        s.write_register("r0", 1)
    with pytest.raises(RuntimeError, match="lecture seule"):
        s.set_var("$pc", "0")


class _RtosServerGdb:
    """gdb devant un OpenOCD `-rtos` (0.12) : un thread par tâche ; seul celui de l'arrêt (1)
    porte les registres du cœur, les autres sont relus sur leur pile ; une écriture de registre
    va au cœur quel que soit le thread choisi (pas de set_reg pour ces RTOS)."""
    NAMES = ["r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12",
             "sp", "lr", "pc", "xpsr"]

    def __init__(self):
        self.core = {n: 0x100 + i for i, n in enumerate(self.NAMES)}
        self.stacked = {"2": {n: 0x200 + i for i, n in enumerate(self.NAMES)},
                        "3": {n: 0x300 + i for i, n in enumerate(self.NAMES)}}
        self.current = "3"                  # choisi par l'utilisateur (vue Threads)
        self.log = []

    def regs(self, thread):
        return self.core if thread == "1" else self.stacked[thread]

    def command(self, cmd, timeout=None):
        self.log.append(cmd)
        words = cmd.split()
        if words[0] == "-thread-info":
            return {"current-thread-id": self.current,
                    "threads": [{"id": t} for t in ("1", "2", "3")]}
        if words[0] == "-thread-select":
            self.current = words[1]
            return {}
        if words[0] == "-data-list-register-values":
            thread = words[words.index("--thread") + 1] if "--thread" in words else self.current
            nums = [int(w) for w in words[words.index("r") + 1:]]
            regs = self.regs(thread)
            return {"register-values": [{"number": str(k), "value": hex(regs[self.NAMES[k]])}
                                        for k in nums]}
        if words[0] == "-data-write-register-values":
            pairs = words[2:]
            for k, v in zip(pairs[::2], pairs[1::2]):
                self.core[self.NAMES[int(k)]] = int(v, 16)
            return {}
        raise AssertionError(cmd)

    def console(self, cmd):
        self.log.append(cmd)
        return ""


def _rtos_server_session():
    s = Session()
    s.gdb = _RtosServerGdb()
    s._reg_names = list(_RtosServerGdb.NAMES)
    s.state = "stopped"
    s.stop_reason = {"reason": "breakpoint-hit", "thread-id": "1"}
    return s


def test_context_written_in_the_thread_of_the_stop():
    """OpenOCD `--rtos` : le contexte d'une tâche est écrit dans le thread de l'arrêt (le seul
    dont les registres sont ceux du cœur), le thread choisi avant est remis avec les registres
    réels ; une seule tâche suivie, chargée puis relâchée."""
    s = _rtos_server_session()
    gdb = s.gdb
    real = dict(gdb.core)
    task = {n: 0x900 + i for i, n in enumerate(_RtosServerGdb.NAMES[:16])}   # sans xpsr
    with focusmod.registers_loaded(s, task):
        assert gdb.current == "1"
        assert s.read_registers_raw(["pc", "sp", "r4"]) == {
            "pc": task["pc"], "sp": task["sp"], "r4": task["r4"]}
    assert gdb.current == "3" and gdb.core == real

    f = focusmod.TaskFocus.of(s)
    f.task = types.SimpleNamespace(name="worker")
    f._load(task)
    assert gdb.current == "1" and gdb.core["pc"] == task["pc"] and f.loaded
    f.release()
    assert gdb.current == "3" and gdb.core == real and not f.loaded

    # un seul thread (QEMU, OpenOCD sans -rtos) : aucune sélection
    gdb.current = "1"
    gdb.log.clear()
    with focusmod.registers_loaded(s, task):
        pass
    assert not any(c.startswith("-thread-select") for c in gdb.log)


def _funcs(frames):
    return [f.func for f in frames]


# ====================================================================== FreeRTOS sous QEMU
@needs_qemu
def test_follow_a_suspended_task(rtos_session, capsys):
    s = rtos_session
    api = ScriptAPI(s)
    real = s.read_registers_raw(["pc", "sp", "r4", "lr"])
    worker_step = real["pc"]                         # arrêt dans worker_step (fixture)
    assert s.frame().func == "worker_step"
    t = api.follow_task("producer")
    assert "Tâche suivie : « producer » — registres relus sur sa pile" in capsys.readouterr().out
    focus = api.focus
    assert focus.loaded and t.name == "producer" and not t.current
    # même pile que task_context, frame choisie : producer_task (hors du noyau)
    frames = focus.frames()
    _regs, ctx = rtos.task_context(s, api._rtos, t)
    assert _funcs(frames) == _funcs(ctx) and "producer_task" in _funcs(frames)
    assert s.selected_frame_level() == _funcs(frames).index("producer_task")
    assert int(api.eval("cmd.arg")) == 3 * int(api.eval("cmd.seq"))
    assert api.reg("pc") != worker_step
    # registres en lecture seule
    with pytest.raises(RuntimeError, match="lecture seule"):
        api.set("$r0", 1)
    with pytest.raises(RuntimeError, match="lecture seule"):
        s.write_register("r0", 1)
    # contexte de la tâche courante : registres réels, le suivi reste
    _regs, cur = rtos.task_context(s, api._rtos, api.rtos().current)
    assert _funcs(cur)[:2] == ["worker_step", "worker_task"] and focus.loaded
    # in_task : une autre tâche le temps d'un bloc, puis producer de nouveau
    with api.in_task("consumer") as c:
        assert c.name == "consumer" and "consumer_task" in _funcs(focus.frames())
        assert "cmd" in {v["name"] for v in s.locals()}
    assert focus.task.name == "producer" and focus.loaded
    # retour au cœur : registres réels rendus
    api.follow_task(None)
    assert s.read_registers_raw(["pc", "sp", "r4", "lr"]) == real
    assert s.register_owner is None


@needs_qemu
def test_resume_restores_and_the_task_stays_followed(rtos_session):
    s = rtos_session
    api = ScriptAPI(s)
    worker_step = s.read_registers_raw(["pc"])["pc"]  # breakpoint de worker_step (fixture)
    api.follow_task("producer")
    bp = s.break_("worker_step")
    try:
        for _ in range(3):
            s.go()                                   # registres réels remis avant la reprise
            s.wait_stopped(5)
            assert s.register_owner is None and not api.focus.loaded
            assert s.register("pc") == worker_step   # la vraie position, pas celle de producer
            t = api.focus.ensure()                   # rechargé à la lecture suivante
            assert t.name == "producer"
            if not t.current:
                assert api.focus.loaded and api.reg("pc") != worker_step
                assert "producer_task" in _funcs(api.focus.frames())
    finally:
        s.delete_break(bp.number)
        api.follow_task(None)


@needs_qemu
def test_snapshot_uses_the_real_task_sp_while_following(rtos_session):
    """PSP écrit avec le contexte de la tâche suivie : l'instantané du noyau prend le PSP réel
    (sinon la tâche courante paraîtrait déborder)."""
    s = rtos_session
    api = ScriptAPI(s)
    before = {t.name: t.stack_used for t in api.rtos().tasks}
    api.follow_task("sleeper")
    after = api.rtos()
    assert {t.name: t.stack_used for t in after.tasks} == before
    assert after.overflows == []
    api.follow_task(None)


@needs_qemu
def test_follow_with_a_caller_frame_selected(rtos_session):
    """Registres réels gardés depuis la frame 0, même quand une appelante est choisie (gdb lit
    sinon les valeurs déroulées de la frame choisie, réécrites ensuite dans le cœur)."""
    s = rtos_session
    api = ScriptAPI(s)
    names = ["pc", "sp", "lr", "r4", "r7"]
    real = s.read_registers_raw(names)
    s.select_frame(1)                                # worker_task
    assert s.frame().func == "worker_task"
    assert s.read_registers_raw(names) == real
    api.follow_task("producer", quiet=True)
    api.follow_task(None)
    assert s.read_registers_raw(names) == real and s.backtrace()[0].func == "worker_step"


def _current(api):
    return api.rtos().current.name


def _suspended(api, names=("worker", "consumer", "hog")):
    """[(nom, frames)] des tâches suspendues (pas producer, dont la suite du test a besoin) :
    leur pile dépend du moment de l'arrêt (worker, de même priorité que producer, peut avoir
    été préemptée dans worker_task même)."""
    out = []
    for name in names:
        if name != _current(api):
            with api.in_task(name):
                out.append((name, api.focus.frames()))
    return out


def _with_caller(api):
    """Une tâche suspendue et la première frame k ≥ 1 de sa pile dont l'appelée n'y est pas
    développée en ligne : (nom, k, fonction de la frame k)."""
    for name, frames in _suspended(api):
        k = next((k for k in range(1, len(frames)) if not focusmod.inlined_into(frames, k)), None)
        if k is not None:
            return name, k, frames[k].func
    raise AssertionError("aucune tâche suspendue dans un appel")


@needs_qemu
def test_go_task_and_steps_of_a_suspended_task(rtos_session):
    """go_task : Go jusqu'à la reprise d'une tâche (breakpoint masqué, conditionné par la tâche
    courante) ; Next, Finish et Step.asm sur la tâche suivie suspendue la reprennent."""
    s = rtos_session
    api = ScriptAPI(s)
    said, events = [], []
    s.on_event(lambda kind, data: (said.append(data["text"]) if kind == "output"
                                   and data.get("stream") == "action" else None,
                                   events.append(kind) if kind in ("running", "stopped") else None))
    assert _current(api) == "worker"
    with pytest.raises(ValueError, match="tâche courante"):
        api.go_task("worker")                        # pas suspendue : frame ≥ 1 seulement
    # Go jusqu'à la reprise de producer, là où elle est suspendue
    api.go_task("producer")
    rec = api.wait(10)
    assert _current(api) == "producer" and rec["reason"] == "breakpoint-hit"
    assert s.breakpoints() == []                     # breakpoint masqué
    # Next sur consumer, suspendue dans xQueueReceive : la ligne qui suit, dans la tâche
    api.follow_task("consumer", quiet=True)
    del events[:]
    rec = api.over()
    assert (s.frame().func, s.frame().line) == (
        "consumer_task", source_line("consumed += cmd.arg;", "../freertos/main.c"))
    assert _current(api) == "consumer" and rec["what"] == "Next" and rec["task"] == "consumer"
    assert events == ["running", "stopped"]          # une seule reprise vue de l'extérieur
    assert "« consumer » est suspendue, Go jusqu'à sa reprise dans consumer_task" in said[-1]
    assert not api.focus.loaded and s.breakpoints() == []
    # Finish sur une tâche suspendue : retour dans l'appelante de la frame choisie
    name, k, caller = _with_caller(api)
    api.follow_task(name, quiet=True)
    s.select_frame(k - 1)
    rec = api.out()
    assert s.frame().func == caller and _current(api) == name
    assert rec["reason"] == "function-finished"
    # Finish depuis la frame de la tâche elle-même : pas d'appelante
    api.follow_task("producer", quiet=True)
    with pytest.raises(RuntimeError, match="dernière de la pile"):
        s.step_out()
    assert api.focus.loaded                          # rien n'a bougé
    # Step.asm : la prochaine instruction de producer, là où elle reprend
    pc = s.read_registers_raw(["pc"])["pc"]
    api.stepi()
    assert _current(api) == "producer" and s.read_registers_raw(["pc"])["pc"] == pc
    # suivie et courante : pas ordinaire de gdb
    rec = api.over()
    assert "what" not in rec and _current(api) == "producer"
    api.follow_task(None)
    # go_task(frame=k) d'une tâche suspendue : son retour dans la frame k de sa pile
    name, k, caller = _with_caller(api)
    api.go_task(name, frame=k)
    api.wait(10)
    assert s.frame().func == caller and _current(api) == name


@needs_qemu
def test_finish_out_of_an_inlined_frame(rtos_session):
    """Port ARM_CM3 : une tâche bloquée reprend dans vPortSetBASEPRI, développée en ligne dans
    vPortExitCritical (même pc). go_task(frame=1) est refusé (le retour n'a pas d'adresse fixe) ;
    Finish depuis la frame 0 va au pc commun, puis gdb finit la fonction en ligne."""
    s = rtos_session
    api = ScriptAPI(s)
    said = []
    s.on_event(lambda kind, data: said.append(data["text"]) if kind == "output"
               and data.get("stream") == "action" else None)
    # consumer (prio 3) vient de recevoir : producer a été préemptée dans xQueueGenericSend, à
    # la sortie de sa section critique (BASEPRI remis, PendSV pris là)
    bp = s.break_(f"main.c:{source_line('consumed += cmd.arg;', '../freertos/main.c')}")
    s.go()
    s.wait_stopped(10)
    s.delete_break(bp.number)
    name = "producer"
    with api.in_task(name):
        frames = api.focus.frames()
    assert frames[0].func == "vPortSetBASEPRI" and frames[1].func == "vPortExitCritical"
    with pytest.raises(ValueError, match="développée en ligne"):
        api.go_task(name, frame=1)
    api.follow_task(name, quiet=True)
    s.select_frame(0)
    rec = api.out()
    assert (s.frame().func, _current(api)) == ("vPortExitCritical", name)
    assert rec["reason"] == "function-finished" and rec["what"] == "Finish"
    assert "puis vPortSetBASEPRI (en ligne) finie" in said[-1]


# next de gdb sur un appel bloquant de la tâche courante : il revient dans la même tâche (gdb
# compare l'identifiant de frame, qui contient le sp), pour les quatre RTOS
def _demo(name):
    from test_riot import RIOT_ELF, needs_riot
    from test_zephyr import Z_ELF, needs_zephyr
    def line(text, demo):                            # lignes cherchées par leur texte
        return source_line(text, f"../{demo}/main.c" if demo != "zephyr" else "../zephyr/src/main.c")
    if name == "freertos":
        # ELF, machine, ligne de l'appel bloquant, nombre de next, fonction et ligne d'arrivée
        return (os.path.join(ROOT, "examples", "freertos", "freertos.elf"), None,
                f"main.c:{line('vTaskDelay(pdMS_TO_TICKS(5));', name)}", 1, "worker_task",
                line("xSemaphoreTake(data_mutex, portMAX_DELAY);", name), ())
    if name == "riot":                               # -O1 : arrivée sur le for (;;)
        return (RIOT_ELF, "microbit", f"main.c:{line('ztimer_sleep(ZTIMER_MSEC, 5);', name)}", 1,
                "worker", line("mutex_lock(&data_mutex);", name) - 1, (needs_riot,))
    if name == "threadx":
        return (os.path.join(TX_DIR, "threadx.elf"), None,
                f"main.c:{line('tx_thread_sleep(5);', name)}", 1, "worker_entry",
                line("tx_mutex_get(&data_mutex, TX_WAIT_FOREVER);", name), ())
    # Zephyr : k_msleep est en ligne : un next jusqu'à la ligne de l'appel, puis par-dessus
    return (Z_ELF, None, f"main.c:{line('record_stack(ID_WORKER);', name)}", 2, "worker_entry",
            line("k_mutex_lock(&data_mutex, K_FOREVER);", name) - 1, (needs_zephyr,))



@needs_qemu
@pytest.mark.parametrize("name", ["freertos", "riot", "threadx", "zephyr"])
def test_next_over_a_blocking_call_stays_in_the_task(name):
    from gdbtrace.core.target import QemuTarget, free_port
    elf, machine, line, n, func, after, marks = _demo(name)
    for m in marks:
        if m.args[0]:
            pytest.skip(m.kwargs["reason"])
    subprocess.run(["make", "-s", "-C", os.path.dirname(elf), "-j8"], check=True,
                   capture_output=True)
    s = Session()
    kw = {"machine": machine} if machine else {}
    s.connect(elf, QemuTarget(elf=elf, gdb_port=free_port(), **kw))
    try:
        api = ScriptAPI(s)
        bp = s.break_(line)
        s.go()
        s.wait_stopped(10)
        s.delete_break(bp.number)
        assert _current(api) == "worker"
        ticks = []
        for _ in range(n):
            api.over()
            ticks.append(s.frame().line)
            assert _current(api) == "worker"
        assert (s.frame().func, s.frame().line) == (func, after), ticks
    finally:
        s.disconnect()


# ====================================================================== ThreadX sous QEMU
TX_DIR = os.path.join(ROOT, "examples", "threadx")


@pytest.fixture(scope="module")
def tx_stopped():
    from gdbtrace.core.target import QemuTarget, free_port
    import time
    subprocess.run(["make", "-s", "-C", TX_DIR], check=True, capture_output=True)
    elf = os.path.join(TX_DIR, "threadx.elf")
    s = Session()
    s.connect(elf, QemuTarget(elf=elf, gdb_port=free_port()))
    s.go()
    time.sleep(0.3)
    s.halt()
    s.wait_stopped(5)
    s.break_("worker_step", temporary=True)
    s.go()
    s.wait_stopped(5)
    yield s
    s.disconnect()


@needs_qemu
def test_threadx_locals_of_suspended_threads(tx_stopped):
    s = tx_stopped
    api = ScriptAPI(s)
    real = s.read_registers_raw(["pc", "sp"])
    with api.in_task("producer"):
        assert _funcs(api.focus.frames())[-2:] == ["producer_entry", "_tx_thread_shell_entry"]
        assert s.frame().func == "producer_entry"       # frame choisie : hors du noyau
        assert api.eval("msg") == "1"
    with api.in_task("waiter"):
        assert s.frame().func == "waiter_entry"
        assert "actual" in {v["name"] for v in s.locals()}
    assert s.read_registers_raw(["pc", "sp"]) == real and not api.focus.following


@needs_qemu
def test_threadx_go_task_and_next(tx_stopped):
    s = tx_stopped
    api = ScriptAPI(s)
    api.go_task("producer")
    api.wait(10)
    assert _current(api) == "producer" and s.breakpoints() == []
    api.follow_task("worker", quiet=True)            # suspendue (tx_thread_sleep ou mutex)
    assert api.focus.loaded and s.frame().func == "worker_entry"
    rec = api.over()
    assert rec["what"] == "Next" and _current(api) == "worker"
    assert s.frame().func == "worker_entry" and not api.focus.loaded
    api.follow_task(None)
