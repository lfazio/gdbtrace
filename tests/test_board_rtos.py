"""Démos RTOS sur carte (jalon 30) : RIOT, ThreadX et Zephyr sur la Nucleo-F446RE (Cortex-M4F,
thread « fpu » en plus), RIOT sur la Nucleo-F072RB (Cortex-M0). Une démo par paramètre :

- `-k riot-f446`, `-k riot-f072`, `-k threadx-f446` ;
- `-k zephyr-f446` (sources de hal_stm32 : tools/fetch_zephyr.sh --stm32, sinon ignoré).

La session de configs/<carte>-<rtos>.yaml (OpenOCD, `rtos: auto`, démo construite ici puis
flashée par la session) tourne par le vrai GUI (`boards.run_gui`) : vues RTOS et Temps des
tâches relevées à l'arrêt, en marche (journal des tâches en RAM lu par OpenOCD) et après. Puis
(`extra`, cible arrêtée sur worker_step) : tâches, états, marques de pile, aucun débordement ;
threads qu'OpenOCD montre à gdb comparés aux nôtres ; tâche suivie ; contexte FPU (F446) ;
reprise d'une tâche (go_task) ; breakpoint limité à une tâche. Relevé :
tests/artifacts/board-<démo>.json. À la fin, la carte reçoit de nouveau son firmware de test
habituel (examples/nucleo-f446, examples/nucleo-f072) : les autres tests la trouvent comme avant.

OpenOCD 0.12 (`-rtos auto`) relit les registres d'un thread suspendu d'après une disposition de
pile figée (src/rtos/*_stackings.c) qui ne suit plus toutes ces versions :

- RIOT 2026.10 range r4-r11 puis EXC_RETURN (`stmdb {r4-r11, lr}`) ; OpenOCD attend un mot sous
  r4 (EXC_RETURN des anciennes versions) : r4-r11 décalés d'un mot, cadre matériel et sp justes
  sans contexte FPU, faux avec ;
- ThreadX v6 (port cortex_m) range EXC_RETURN en bas de pile, absent de la disposition
  d'OpenOCD : tout est décalé d'un mot, pc compris ;
- Zephyr (CONFIG_DEBUG_THREAD_INFO) : r4-r11 et psp lus dans le k_thread, justes ; avec la FPU
  partagée, OpenOCD compte un cadre matériel étendu pour chaque thread : sp trop haut de 72
  octets pour un thread qui n'en a pas.

Le test exige l'égalité de ce qu'OpenOCD lit juste (`OPENOCD_EXACT`) et relève le reste ;
GdbTrace garde sa propre lecture, même avec `rtos: auto` (core/rtos/focus.py).
"""
import os
import re
import subprocess
from dataclasses import dataclass

import pytest
from conftest import ROOT, board_serial, check_fpu_task

import boards

ZEPHYR_HAL = os.path.join(ROOT, ".cache", "zephyr", "modules", "hal", "stm32")
CORE = ["r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12",
        "sp", "lr", "pc"]
FRAME = {"r0", "r1", "r2", "r3", "r12", "lr", "pc"}            # cadre matériel (sans xpsr)
CALLEE = {"r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11"}

#: registres qu'OpenOCD 0.12 relit justes pour un thread suspendu : (sans contexte FPU, avec)
OPENOCD_EXACT = {
    "riot": (FRAME | {"sp"}, set()),
    "threadx": (set(), set()),
    "zephyr": (FRAME | CALLEE, FRAME | CALLEE | {"sp"}),
}


@dataclass(frozen=True)
class RtosDemo:
    name: str                       # id du test et du relevé : riot-f446 → board-riot-f446.json
    spec: boards.BoardSpec
    os: str                         # riot, threadx, zephyr
    make: tuple[str, ...]           # construction de la démo (arguments de make)
    config: str                     # configuration de la session (configs/)
    tasks: frozenset[str]           # tâches attendues (au moins)
    entry: str                      # fonction d'entrée d'une tâche : « consumer » → entry % nom
    blocking: str                   # appel bloquant de producer et de worker
    usual: str                      # firmware de test habituel de la carte (examples/)
    fpu: bool = False               # thread « fpu » (Cortex-M4F)


_COMMON = {"consumer", "producer", "worker", "sleeper", "hog"}
DEMOS = [
    RtosDemo("riot-f446", boards.NUCLEO_F446, "riot", ("-C", "examples/riot", "BOARD=nucleo-f446re"),
             "nucleo-f446re-riot.yaml", frozenset(_COMMON | {"main", "fpu"}), "%s", "ztimer_sleep",
             "nucleo-f446", fpu=True),
    RtosDemo("riot-f072", boards.NUCLEO_F072, "riot", ("-C", "examples/riot", "BOARD=nucleo-f072rb"),
             "nucleo-f072rb-riot.yaml", frozenset(_COMMON | {"main"}), "%s", "ztimer_sleep",
             "nucleo-f072"),
    RtosDemo("threadx-f446", boards.NUCLEO_F446, "threadx",
             ("-C", "examples/threadx", "threadx-nucleo-f446.elf"), "nucleo-f446re-threadx.yaml",
             frozenset(_COMMON | {"waiter", "fpu"}), "%s_entry", "_tx_thread_sleep", "nucleo-f446",
             fpu=True),
    RtosDemo("zephyr-f446", boards.NUCLEO_F446, "zephyr", ("-C", "examples/zephyr", "nucleo"),
             "nucleo-f446re-zephyr.yaml", frozenset(_COMMON | {"main", "idle", "fpu"}), "%s_entry",
             "k_msleep", "nucleo-f446", fpu=True),
]

pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="pas de DISPLAY (xvfb-run)")


# ====================================================================== threads d'OpenOCD
def _register_values(s, thread: str, names: list[str]) -> dict[str, int]:
    known = s.register_names()
    nums = {known.index(n): n for n in names if n in known}
    res = s.gdb.command(f"-data-list-register-values --thread {thread} --frame 0 x "
                        + " ".join(map(str, nums)))
    return {nums[int(v["number"])]: int(v["value"], 16) for v in res.get("register-values", [])
            if int(v["number"]) in nums}


def openocd_threads(s) -> dict[str, dict]:
    """Threads qu'OpenOCD montre à gdb (`-rtos`), par nom (« Name: worker, … ») : id, registres de
    la frame 0, fonctions de la pile d'appels ; et le thread de l'arrêt (clé « arret »)."""
    res = s.gdb.command("-thread-info")
    out: dict[str, dict] = {}
    for t in res.get("threads", []):
        text = " ".join(str(t.get(k, "")) for k in ("details", "name", "target-id"))
        m = re.search(r"Name: ([^,]+)", text)
        name = m.group(1).strip() if m else text
        tid = t["id"]
        try:
            frames = s.gdb.command(f"-stack-list-frames --thread {tid} 0 12").get("stack", [])
            funcs = [f.get("func", "??") for f in (x.get("frame", x) for x in frames)]
        except Exception as exc:  # noqa: BLE001 - pile illisible : relevée telle quelle
            funcs = [f"erreur : {exc}"]
        out[name] = {"id": tid, "regs": _register_values(s, tid, CORE), "funcs": funcs,
                     "texte": text}
    stop = str((s.stop_reason or {}).get("thread-id", ""))
    out_stop = next((n for n, t in out.items() if t["id"] == stop), None)
    return {"threads": out, "arret": out_stop}


def compare_with_openocd(kind: str, ours: dict[str, dict], current: str,
                         theirs: dict[str, dict], stop: str | None) -> dict:
    """Nos tâches (`ours` : nom → {"regs", "funcs", "fpu"}) et les threads d'OpenOCD (`theirs` :
    nom → {"regs", "funcs"}). Rend {"fautes": [...], "ecarts": {...}} : fautes = ce qu'OpenOCD
    lit juste (OPENOCD_EXACT, tâche courante : registres du cœur) et qui diffère ; écarts =
    registres connus faux chez OpenOCD 0.12, relevés seulement."""
    faults, gaps = [], {}
    named = {n for n in theirs if n != "Current Execution"}
    if named != set(ours):
        faults.append(f"tâches : OpenOCD {sorted(named)}, GdbTrace {sorted(ours)}")
    if stop != current:
        faults.append(f"thread de l'arrêt : {stop!r} chez OpenOCD, tâche courante {current!r}")
    for name, t in sorted(ours.items()):
        o = theirs.get(name)
        if o is None:
            continue
        if name == current:
            exact = set(CORE)
        else:
            exact = OPENOCD_EXACT[kind][1 if t["fpu"] else 0]
        for reg in CORE:
            a, b = t["regs"].get(reg), o["regs"].get(reg)
            if a == b:
                continue
            line = f"{name}.{reg} : OpenOCD {b if b is None else hex(b)}, GdbTrace " \
                   f"{a if a is None else hex(a)}"
            if reg in exact:
                faults.append(line)
            else:
                gaps.setdefault(name, []).append(line)
        if "pc" in exact and t["funcs"][:1] != o["funcs"][:1]:
            faults.append(f"{name} : frame 0 {o['funcs'][:1]} chez OpenOCD, {t['funcs'][:1]} ici")
    return {"fautes": faults, "ecarts": gaps}


def test_comparison_knows_what_openocd_reads_right():
    """Hors carte : la comparaison exige ce qu'OpenOCD lit juste et ne fait que relever le
    reste (dispositions d'OpenOCD 0.12 appliquées à des registres connus)."""
    real = {r: 0x1000 + i for i, r in enumerate(CORE)}
    shifted = {**real, **{f"r{k}": real[f"r{k + 1}"] for k in range(4, 11)}, "r11": 0xFFFFFFFD}
    ours = {"worker": {"regs": real, "funcs": ["worker_step"], "fpu": False},
            "consumer": {"regs": real, "funcs": ["_mutex_lock"], "fpu": False},
            "fpu": {"regs": real, "funcs": ["thread_yield_higher"], "fpu": True}}
    theirs = {"worker": {"regs": real, "funcs": ["worker_step"]},
              "consumer": {"regs": shifted, "funcs": ["_mutex_lock"]},
              "fpu": {"regs": {r: 0 for r in CORE}, "funcs": ["??"]}}
    res = compare_with_openocd("riot", ours, "worker", theirs, "worker")
    assert res["fautes"] == [] and len(res["ecarts"]["consumer"]) == 8 and "fpu" in res["ecarts"]
    # ThreadX : rien n'est exigé d'un thread suspendu ; la tâche courante, si
    res = compare_with_openocd("threadx", ours, "worker", theirs, "worker")
    assert res["fautes"] == []
    bad = {**theirs, "worker": {"regs": {**real, "pc": 0}, "funcs": ["??"]}}
    assert any("worker.pc" in f for f in compare_with_openocd("threadx", ours, "worker", bad,
                                                               "worker")["fautes"])
    # Zephyr à FPU partagée : sp faux sans cadre FPU (relevé), r4-r11 exigés
    zs = {**theirs, "consumer": {"regs": {**real, "sp": real["sp"] + 72}, "funcs": ["_mutex_lock"]},
          "fpu": {"regs": real, "funcs": ["thread_yield_higher"]}}
    res = compare_with_openocd("zephyr", ours, "worker", zs, "worker")
    assert res["fautes"] == [] and list(res["ecarts"]) == ["consumer"]
    res = compare_with_openocd("zephyr", ours, "worker", theirs, "worker")
    assert any(f.startswith("consumer.r4") for f in res["fautes"])
    # liste des tâches et thread de l'arrêt
    res = compare_with_openocd("riot", ours, "worker", {"worker": theirs["worker"]}, "consumer")
    assert len(res["fautes"]) == 2


# ====================================================================== session sur la carte
def rtos_checks(demo: RtosDemo):
    """Relevé propre aux démos RTOS (`extra` de boards.run_gui), cible arrêtée au départ."""
    def extra(app) -> dict:
        from gdbtrace.core import rtos
        s, api = app.session, app.api
        out: dict = {}

        def attempt(name, fn):
            try:
                out[name] = fn()
            except Exception as exc:  # noqa: BLE001 - un essai en échec n'empêche pas les suivants
                out[name] = {"erreur": f"{type(exc).__name__}: {exc}"}
                if s.state == "running":
                    s.halt()
                    s.wait_stopped(10)

        def stop_at_worker_step():
            bp = s.break_("worker_step")
            s.go()
            s.wait_stopped(10)
            s.delete_break(bp.number)
            return s.frame().func

        def tasks():
            snap = api.rtos()
            return {t.name: {"etat": t.state, "courante": t.current, "pile": t.stack_used,
                             "taille": t.stack_size, "libre_min": t.stack_free_min,
                             "debordement": t.stack_overflow} for t in snap.tasks}

        def openocd():
            layout = api._rtos_layout()
            snap = api.rtos()
            ours = {}
            for t in snap.tasks:
                regs, frames = rtos.task_context(s, layout, t)
                ours[t.name] = {"regs": {r: regs.get(r) for r in CORE},
                                "funcs": [f.func for f in frames], "fpu": "s16" in regs}
            seen = openocd_threads(s)
            res = compare_with_openocd(demo.os, ours, snap.current.name, seen["threads"],
                                       seen["arret"])
            res["openocd"] = {n: {"funcs": t["funcs"], "texte": t["texte"]}
                              for n, t in seen["threads"].items()}
            res["gdbtrace"] = {n: t["funcs"] for n, t in ours.items()}
            return res

        def follow():
            layout = api._rtos_layout()
            _regs, frames = rtos.task_context(s, layout, api._find_task("consumer"))
            real = s.read_registers_raw(["pc", "sp"])
            api.follow_task("consumer")
            try:
                followed = [f.func for f in api.focus.frames()]
                pc = s.read_registers_raw(["pc"])["pc"]
            finally:
                api.follow_task(None)
            return {"pile": followed, "contexte": [f.func for f in frames],
                    "pc_tache": pc, "pc_reel": real["pc"],
                    "rendus": s.read_registers_raw(["pc", "sp"]) == real}

        def fpu():
            check_fpu_task(s, api)
            return "ok"

        def go_task():
            api.go_task("producer")
            s.wait_stopped(10)
            return api.rtos().current.name

        def task_break():
            bp = api.break_(demo.blocking, task="producer")
            seen = []
            try:
                for _ in range(3):
                    s.go()
                    s.wait_stopped(10)
                    seen.append(api.rtos().current.name)
            finally:
                api.delete(bp.number)
            return seen

        attempt("arret", stop_at_worker_step)
        attempt("taches", tasks)
        attempt("openocd", openocd)
        attempt("suivi", follow)
        if demo.fpu:
            attempt("fpu", fpu)
        attempt("go_task", go_task)
        attempt("break_tache", task_break)
        return out
    return extra


@pytest.fixture(scope="module", params=DEMOS, ids=[d.name for d in DEMOS])
def run(request, tmp_path_factory):
    """La session GUI complète d'une démo ; retourne le relevé de boards.run_gui et la démo."""
    demo: RtosDemo = request.param
    if demo.os == "zephyr" and not os.path.isdir(ZEPHYR_HAL):
        pytest.skip("hal_stm32 absent : tools/fetch_zephyr.sh --stm32")
    serial = board_serial(request, demo.spec)
    subprocess.run(["make", "-s", *demo.make], check=True, cwd=ROOT)
    argv = ["--config", os.path.join(ROOT, "configs", demo.config),
            "--layout", str(tmp_path_factory.mktemp("layout") / "layout.json")]
    old = os.environ.get("STLINK_SERIAL")
    os.environ["STLINK_SERIAL"] = serial
    try:
        result = boards.run_gui(argv, demo.name, ready=lambda app: True, extra=rtos_checks(demo))
        result["demo"] = demo
        return result
    finally:
        if old is None:
            os.environ.pop("STLINK_SERIAL", None)
        else:
            os.environ["STLINK_SERIAL"] = old
        boards.reflash(demo.spec, demo.usual, serial)


def view(run, phase, kind):
    return run["phases"][phase][kind]


def extra(run, name):
    value = run["extra"][name]
    assert not (isinstance(value, dict) and "erreur" in value), value
    return value


# ====================================================================== session et vues
def test_session_and_no_error(run):
    assert run["events"] == {"connecté": True, "mise en route": True, "arrêt": True,
                             "arrêt final": True, "trace décodée": True}
    assert run["errors"] == []


def test_views_follow_the_os(run):
    """Configuration RTOS : vues RTOS et Temps des tâches, pas de vue Threads."""
    kinds = set(run["phases"]["arret"])
    assert {"rtos", "tasktime"} <= kinds and "threads" not in kinds


def test_rtos_view_at_the_breakpoint(run):
    rows = {r["text"]: r["values"] for r in view(run, "arret", "rtos")["tasks"]}
    assert run["demo"].tasks <= set(rows), rows.keys()
    assert rows["worker"][0] == "Running"
    for name, v in rows.items():                                        # « utilisée/taille »
        used, size = (int(x.lstrip("~")) for x in v[2].split("/"))
        assert 0 < used <= size, (name, v)


def test_rtos_view_live(run):
    """En marche, la vue RTOS relit le noyau par OpenOCD (canal mémoire), les mêmes tâches."""
    rows = {r["text"] for r in view(run, "marche", "rtos")["tasks"]}
    assert run["demo"].tasks <= rows


def test_task_time_by_ram_log(run):
    """Sans capture SWO, le temps des tâches vient du journal en RAM (gdbtrace_task_log), lu en
    marche par OpenOCD puis à l'arrêt."""
    tt = view(run, "apres", "tasktime")
    assert "journal en RAM" in tt["info"], tt["info"]
    assert {"worker", "consumer"} <= {r["text"] for r in tt["tree"]}


# ====================================================================== noyau relu
def test_tasks_states_and_stacks(run):
    assert extra(run, "arret") == "worker_step"
    tasks = extra(run, "taches")
    assert run["demo"].tasks <= set(tasks)
    assert tasks["worker"]["courante"] and tasks["worker"]["etat"] == "Running"
    for name, t in tasks.items():
        assert t["debordement"] is None, (name, t)
        assert t["pile"] and t["taille"] and 0 < t["pile"] <= t["taille"], (name, t)
        assert t["libre_min"] is not None and t["libre_min"] < t["taille"], (name, t)


def test_openocd_threads_match_ours(run):
    """Threads d'OpenOCD (`-rtos auto`) : mêmes tâches, thread de l'arrêt = tâche courante, et
    ce qu'OpenOCD 0.12 relit juste égal à notre lecture (voir l'en-tête)."""
    res = extra(run, "openocd")
    assert res["fautes"] == [], res


# ====================================================================== tâche suivie, reprise
def test_follow_a_suspended_task(run):
    f = extra(run, "suivi")
    assert f["pile"] == f["contexte"] and run["demo"].entry % "consumer" in f["pile"], f
    assert f["pc_tache"] != f["pc_reel"] and f["rendus"], f


def test_fpu_context_of_a_suspended_task(run):
    if not run["demo"].fpu:
        pytest.skip("Cortex-M0 : pas de FPU")
    assert extra(run, "fpu") == "ok"


def test_go_task(run):
    assert extra(run, "go_task") == "producer"


def test_breakpoint_limited_to_a_task(run):
    """producer et worker passent par le même appel bloquant : arrêt dans producer seulement."""
    assert extra(run, "break_tache") == ["producer"] * 3
