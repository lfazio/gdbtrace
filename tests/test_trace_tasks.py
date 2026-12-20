"""Trace par tâche (jalon 31) sous QEMU : la trace d'instructions de chaque démo RTOS (ETM
simulé, MTB simulée, trace RISC-V simulée) découpée par le journal des tâches. Toute
instruction d'une fonction propre à une tâche doit porter cette tâche (ou « ? » / « — » quand
la tâche n'est pas connue), et le dernier segment est la tâche arrêtée."""
import os
import shutil
import subprocess
import sys

import pytest
from conftest import ROOT, needs_qemu

EX = os.path.join(ROOT, "examples")
FREERTOS_OWN = {"producer_task": "producer", "consumer_task": "consumer", "worker_task": "worker",
                "sleeper_task": "sleeper", "hog_task": "hog", "worker_step": "worker"}


def _zephyr_ready() -> bool:
    base = os.path.join(ROOT, ".cache", "zephyr", "zephyr", "VERSION")
    return bool(os.path.isfile(base) and shutil.which("dtc") and shutil.which("ninja")
                and shutil.which("cmake"))


#: démo → (répertoire, ELF, options, fonctions propres à une tâche, prérequis manquant)
DEMOS = {
    "freertos": ("freertos", "freertos.elf", ["--os", "freertos", "--etm-sim"], FREERTOS_OWN,
                 None),
    "freertos-m0": ("m0plus", "freertos.elf",
                    ["--machine", "microbit", "--os", "freertos", "--mtb-sim"], FREERTOS_OWN, None),
    "riscv": ("riscv", "freertos.elf", ["--os", "freertos", "--etm-sim"], FREERTOS_OWN,
              None if shutil.which("riscv64-unknown-elf-gcc") and shutil.which("qemu-system-riscv32")
              else "chaîne RISC-V ou qemu-system-riscv32 absente"),
    "riot": ("riot", "riot.elf", ["--machine", "microbit", "--os", "riot", "--mtb-sim"],
             {"producer": "producer", "consumer": "consumer", "worker": "worker",
              "sleeper": "sleeper", "hog": "hog", "worker_step": "worker"},
             None if os.path.isfile(os.path.join(ROOT, ".cache", "riot", "Makefile.include"))
             else "sources de RIOT absentes : tools/fetch_riot.sh"),
    "threadx": ("threadx", "threadx.elf", ["--os", "threadx", "--etm-sim"],
                {"producer_entry": "producer", "consumer_entry": "consumer",
                 "worker_entry": "worker", "sleeper_entry": "sleeper", "hog_entry": "hog",
                 "worker_step": "worker"}, None),
    "zephyr": ("zephyr", "zephyr.elf", ["--os", "zephyr", "--etm-sim"],
               {"producer_entry": "producer", "consumer_entry": "consumer",
                "worker_entry": "worker", "sleeper_entry": "sleeper", "hog_entry": "hog",
                "worker_step": "worker"},
               None if _zephyr_ready() else "sources de Zephyr absentes : tools/fetch_zephyr.sh"),
}

SCRIPT = """
OWN = {own!r}
gdbtrace.s.break_("worker_step")
for _ in range(3):
    gdbtrace.go(); gdbtrace.wait(20)
r = gdbtrace.trace_tasks(segments=4)
segs, events, base = gdbtrace._task_segments()
from gdbtrace.trace.etm.qemu_log import Step
from gdbtrace.trace.tasksegments import BEFORE, UNKNOWN, writer_entries
sym = gdbtrace._symbols()
seen, wrong = {{}}, []
for i, e in enumerate(events):
    if type(e) is Step:
        f = sym.function_at(e.addr)
        if f is not None and f.name in OWN:
            lab = segs.label_at(base + i)
            seen.setdefault(f.name, set()).add(lab)
            if lab not in (OWN[f.name], UNKNOWN, BEFORE):
                wrong.append((base + i - segs.total, f.name, lab))
assert not wrong, wrong[:10]
# worker_step peut être développée en ligne (RIOT, -Os) : une fonction propre à worker suffit
assert any("worker" in v for k, v in seen.items() if OWN[k] == "worker"), seen
last = segs.segments[-1]
assert last.name == "worker" and last.known, (last, segs.notes)
# un segment par écriture alignée (après le dernier trou), plus celui d'avant la première
known = [s for s in segs.segments if s.seq is not None and s.start in
         {{base + i for i in writer_entries(events, gdbtrace.trace.task_writer)}}]
assert len(known) == segs.writes - segs.unknown_before_gap, (len(known), segs.writes)
names = {{t["tâche"] for t in r["tâches"]}}
assert "worker" in names and abs(sum(t["part"] for t in r["tâches"]) - 100) < 0.1, r
# listing, recherche et export par tâche
assert gdbtrace.trace_list(8, task="worker")
hits = gdbtrace.trace_find("tâche worker", show=2)
assert hits and all(h["tâche"] == "worker" for h in hits)
# chaque reprise de la tâche commence à l'appel de l'écrivain (sauf au début de la fenêtre)
assert all(h["fonction"] == "gdbtrace_task_log_write" for h in hits[1:]), hits
fn = next(k for k, v in seen.items() if OWN[k] == "worker" and "worker" in v)
rows = gdbtrace.trace_find(fn, n=len(events), show=0, task="worker")
assert rows and all(h["tâche"] == "worker" for h in rows), (fn, rows)
# temps processeur, arbre d'appels, distribution et couverture de la tâche worker
share = next(t for t in r["tâches"] if t["tâche"] == "worker")
tr = gdbtrace.timing(5, task="worker")
assert tr.total == share["cycles"], (tr.total, share)
others = {{k for k, v in OWN.items() if v != "worker"}}
assert not {{st.name for st in tr.rows()}} & others, [st.name for st in tr.rows()]
tree = gdbtrace.call_tree(3, 0.0, task="worker")
assert tree and not {{n["nom"] for n in tree}} & others, [n["nom"] for n in tree]
# appels complets de l'écrivain : un par segment de worker sauf le premier (vu sans son appel) ;
# la fenêtre de la MTB (RIOT) n'en montre parfois qu'un : rien à mesurer
parts = gdbtrace._task_events("worker")[2]
if len(parts) > 1:
    d = gdbtrace.distribution("gdbtrace_task_log_write", task="worker", show=False)
    assert d.count >= len(parts) - 1 and all(-len(events) <= w < 0 for _v, w in d.longest), d.longest
covered = {{f.name for f in gdbtrace.cov.task_db("worker").functions() if f.covered}}
assert not covered & others and covered & set(OWN) - others, covered
print("OK", len(segs.segments), "segments", sorted(names))
"""


def _build(directory: str) -> None:
    args = ["make", "-s", "-C", os.path.join(EX, directory)]
    if directory == "riot":
        args.append("-j8")
    subprocess.run(args, check=True, capture_output=True)


@needs_qemu
@pytest.mark.parametrize("demo", list(DEMOS))
def test_trace_split_by_task(demo, tmp_path):
    directory, elf, opts, own, missing = DEMOS[demo]
    if missing:
        pytest.skip(missing)
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("arm-none-eabi-gcc absent")
    _build(directory)
    path = tmp_path / "s.py"
    path.write_text(SCRIPT.format(own=own))
    r = subprocess.run([sys.executable, "-m", "gdbtrace", os.path.join(EX, directory, elf), *opts,
                        "--batch", "--script", str(path)],
                       cwd=ROOT, capture_output=True, text=True, timeout=240)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout[-4000:] + r.stderr[-4000:]
    assert "trace par tâche :" in r.stdout and "derniers segments" in r.stdout


@needs_qemu
def test_task_hook_names_another_writer(rtos_elf, tmp_path):
    """--task-hook : un autre écrivain du journal (ici la fonction qui l'appelle, une fois par
    changement aussi) ; une fonction absente de l'ELF est dite."""
    script = """
gdbtrace.s.break_("worker_step")
gdbtrace.go(); gdbtrace.wait(20)
segs, events, base = gdbtrace._task_segments()
assert segs.segments[-1].name == "worker" and segs.writes > 2, segs.notes
print("OK")
"""
    path = tmp_path / "s.py"
    path.write_text(script)
    base = [sys.executable, "-m", "gdbtrace", rtos_elf, "--os", "freertos", "--etm-sim",
            "--batch", "--script", str(path)]
    r = subprocess.run([*base, "--task-hook", "gdbtrace_task_switched_in"], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout[-3000:] + r.stderr[-3000:]
    assert "gdbtrace_task_switched_in" in r.stdout
    path.write_text("""
try:
    gdbtrace.trace_tasks()
except RuntimeError as e:
    print("refus :", e)
""")
    r = subprocess.run([*base, "--task-hook", "fonction_absente"], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    assert "refus :" in r.stdout and "fonction_absente" in r.stdout, r.stdout + r.stderr


@needs_qemu
def test_trace_view_task_column_filter_and_switches(rtos_elf, tmp_path):
    """Vues sous FreeRTOS (ETM simulé) : Trace (colonne Tâche, filtre, changements marqués
    dans l'onglet Appels, état gardé), Timing et Couverture d'une tâche, et Temps des tâches →
    la tranche à sa place dans la trace."""
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump, trace_drawn

    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    from gdbtrace.gui.app import App
    from gdbtrace.views.coverage import CoverageView
    from gdbtrace.views.tasktime import TaskTimeView
    from gdbtrace.views.timing import TimingView
    from gdbtrace.views.trace import ALL_TASKS, TraceView
    a = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(rtos_elf, QemuTarget(elf=rtos_elf, gdb_port=free_port(), etm_sim=True))
        a.attach(s)
        tv = a.views.show(TraceView)
        s.break_("worker_step")
        for k in range(10):
            stops = s.stop_count            # un nouvel arrêt : l'ancien remplit déjà la suite
            a.go()
            assert pump(a, lambda: s.stop_count > stops and s.state == "stopped"
                        and a.current_frame is not None and a.current_frame.func == "worker_step")
            if k < 1:
                continue
            assert pump(a, lambda: a.trace.etm_settled(), timeout=40)   # conversion : machine chargée
            tv.render(force=True)
            assert pump(a, lambda: trace_drawn(tv))
            # consumer, filtrée plus bas, ne tourne pas toujours entre les deux premiers arrêts
            if {"producer", "consumer"} <= set(tv.task_box.cget("values")):
                break
        assert tv.segments is not None, a.trace.task_trace_reason()
        assert "task" in tv.listing["displaycolumns"]
        values = tv.task_box.cget("values")
        assert ALL_TASKS in values and {"worker", "producer", "consumer"} <= set(values)
        last = tv.listing.item(tv.listing.get_children()[-1], "values")
        assert last[-1] == "worker"                     # tâche : dernière des valeurs
        marks = [tv.flow.item(i, "values")[0] for i in tv.flow.get_children()
                 if "task" in tv.flow.item(i, "tags")]
        assert marks and all(m.startswith("⇄ tâche ") for m in marks)
        assert marks[-1].startswith("⇄ tâche worker")
        names = [m.split(" (entrée")[0] for m in marks]     # une ligne par changement, pas par appel
        assert all(x != y for x, y in zip(names, names[1:])), names
        tv.task_var.set("producer")
        tv._task_changed()
        rows = [tv.listing.item(i, "values")[-1] for i in tv.listing.get_children()]
        assert rows and set(rows) == {"producer"}
        assert tv.get_state()["task"] == "producer"
        # aller à un index (temps des tâches, distribution) : le filtre est levé
        assert tv.goto_index(-1) and tv.task_var.get() == ALL_TASKS
        tv.set_state({"count": "2000", "tab": 0, "task": "consumer"})
        assert {tv.listing.item(i, "values")[-1] for i in tv.listing.get_children()} == {"consumer"}
        # Timing d'une tâche : ses seules fonctions
        tm = a.views.show(TimingView)
        tm.task_var.set("producer")
        tm.analyze()
        assert pump(a, lambda: tm.result is not None and not tm._busy
                    and "tâche producer" in tm.timing, timeout=30)
        assert "producer" in tm.task_box.cget("values")
        names = set(tm.result.stats)
        assert "producer_task" in names and not names & {"consumer_task", "worker_task"}, names
        assert tm.get_state()["task"] == "producer"
        # Couverture d'une tâche : dérivée de celle de la trace
        cv = a.views.show(CoverageView)
        cv.refresh()
        assert "worker" in cv.task_box.cget("values")
        cv.task_var.set("worker")
        cv._task_changed()
        covered = {f.name for f in cv.db.functions() if f.covered}
        assert cv.db is not cv.base_db and covered & {"worker_task", "worker_step"}, covered
        assert not covered & {"producer_task", "consumer_task"}, covered
        assert cv.get_state()["task"] == "worker"
        # Temps des tâches → la tranche à sa place dans la trace
        tt = a.views.show(TaskTimeView)
        tt.refresh()
        sink = a.trace.tasktrace
        assert pump(a, lambda: any(sl.seq is not None for sl in sink.timeline()))
        prod = next(sl for sl in reversed(sink.timeline())
                    if sl.seq is not None and sink.name(sl.tcb) == "producer")
        assert tt.goto_slice(prod), a.status.get()
        row = tv.listing.item(tv.listing.focus(), "values")
        assert row[-1] == "producer" and "gdbtrace_task_log_write" in row, row
        old = next(sl for sl in sink.timeline() if sl.seq is not None)
        segs = tv.segments
        if all(g.seq != old.seq for g in segs.segments):     # tranche sortie de la trace gardée
            assert not tt.goto_slice(old) and "hors de la trace" in a.status.get()
    finally:
        close_app(a)


@needs_qemu
def test_mcp_trace_tasks_and_task_parameters(rtos_elf):
    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{os.path.relpath(rtos_elf, ROOT)} --os freertos --etm-sim")
        c("break", location="worker_step")
        c("go")
        for _ in range(12):             # consumer ne tourne pas toujours entre deux passages
            c("go")
            text = c("trace_tasks", segments=3)
            if "consumer" in text and "p50" in c("distribution", name="gdbtrace_task_log_write",
                                                 task="consumer"):
                break
        assert "trace par tâche" in text and "worker" in text and "producer" in text
        text = c("trace_list", n=5, task="producer")
        assert text.count("producer") >= 5
        assert "occurrence(s)" in c("trace_find", query="exception", task="consumer")
        assert "tâche absente" in c("trace_list", ok=False, n=5, task="personne")
        text = c("timing", top=50, task="producer")
        assert "tâche producer" in text and "producer_task" in text and "consumer_task" not in text
        text = c("call_tree", depth=2, min_pct=0, task="worker")
        assert "tâche worker" in text and "producer_task" not in text
        assert "p50" in c("distribution", name="gdbtrace_task_log_write", task="consumer")
        assert "ni fonction ni exception de la tâche" in c(
            "distribution", ok=False, name="producer_task", task="worker")
        text = c("coverage", top=500, task="worker")
        line = next(ln for ln in text.splitlines() if ln.endswith(" producer_task"))
        assert "tâche worker" in text and line.split()[0] == "jamais", line
    finally:
        c.close()
