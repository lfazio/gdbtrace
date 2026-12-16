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
    """Vue Trace sous FreeRTOS (ETM simulé) : colonne Tâche, filtre, changements marqués dans
    l'onglet Appels, état gardé."""
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump, trace_drawn

    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    from gdbtrace.gui.app import App
    from gdbtrace.views.trace import ALL_TASKS, TraceView
    a = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(rtos_elf, QemuTarget(elf=rtos_elf, gdb_port=free_port(), etm_sim=True))
        a.attach(s)
        tv = a.views.show(TraceView)
        s.break_("worker_step")
        for _ in range(2):
            a.go()
            assert pump(a, lambda: s.state == "stopped" and a.current_frame is not None
                        and a.current_frame.func == "worker_step")
        assert pump(a, lambda: a.trace.etm_settled())
        tv.render(force=True)
        assert pump(a, lambda: trace_drawn(tv))
        assert tv.segments is not None, a.trace.task_trace_reason()
        assert "task" in tv.listing["displaycolumns"]
        values = tv.task_box.cget("values")
        assert ALL_TASKS in values and "worker" in values and "producer" in values
        last = tv.listing.item(tv.listing.get_children()[-1], "values")
        assert last[-1] == "worker"                     # tâche : dernière des valeurs
        marks = [tv.flow.item(i, "values")[0] for i in tv.flow.get_children()
                 if "task" in tv.flow.item(i, "tags")]
        assert marks and all(m.startswith("⇄ tâche ") for m in marks)
        assert marks[-1].startswith("⇄ tâche worker")
        tv.task_var.set("producer")
        tv._task_changed()
        rows = [tv.listing.item(i, "values")[-1] for i in tv.listing.get_children()]
        assert rows and set(rows) == {"producer"}
        assert tv.get_state()["task"] == "producer"
        # aller à un index (temps des tâches, distribution) : le filtre est levé
        assert tv.goto_index(-1) and tv.task_var.get() == ALL_TASKS
        tv.set_state({"count": "2000", "tab": 0, "task": "consumer"})
        assert {tv.listing.item(i, "values")[-1] for i in tv.listing.get_children()} == {"consumer"}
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
        c("go")
        text = c("trace_tasks", segments=3)
        assert "trace par tâche" in text and "worker" in text and "producer" in text
        text = c("trace_list", n=5, task="producer")
        assert text.count("producer") >= 5
        assert "occurrence(s)" in c("trace_find", query="exception", task="consumer")
        assert "tâche absente" in c("trace_list", ok=False, n=5, task="personne")
    finally:
        c.close()
