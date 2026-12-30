"""Reprise acceptée puis refusée : gdb répond ^running, pose les breakpoints, et le serveur en refuse
un (plus de comparateurs matériels). gdb envoie alors ^error avec le même jeton, et aucun *stopped :
la cible n'est pas repartie, la session doit le savoir et dire pourquoi. Lignes MI relevées sur une
Nucleo-L476RG (sept breakpoints matériels, six comparateurs). Sur carte : test_board_l476.py."""
import queue
from types import SimpleNamespace

from gdbtrace.core.gdb_backend import GdbMI
from gdbtrace.core.scripting import stop_summary
from gdbtrace.core.session import Session

RUN = ['7^running', '*running,thread-id="all"', '(gdb)']
REFUSED = ['&"Warning:\\n"', '&"Cannot insert hardware breakpoint 4:Remote failure reply: 0E.\\n"', '&"\\n"',
           '7^error,msg="Command aborted."', '(gdb)']


def replay(lines, pending=(7,)):
    """Session qui reçoit ces lignes de gdb ; rend (session, événements, réponses aux commandes)."""
    s = Session()
    gdb = GdbMI()
    gdb._proc = SimpleNamespace(stdout=iter(x + "\n" for x in lines))
    answers = {t: queue.Queue(maxsize=1) for t in pending}
    gdb._pending.update(answers)
    events = []
    s.on_event(lambda kind, data: events.append((kind, data)))
    gdb.add_listener(s._on_mi)
    gdb._read_loop()
    return s, [e for e in events if e[0] in ("running", "stopped")], answers


def test_refused_resume_is_a_stop_that_says_why():
    s, events, answers = replay(RUN + REFUSED)
    assert answers[7].get_nowait()["message"] == "running"      # la commande a eu sa réponse, une seule
    assert answers[7].empty()
    assert [k for k, _ in events] == ["running", "stopped"]
    assert s._stopped.is_set()
    assert events[1][1]["reason"] == "resume-refused"
    text = stop_summary(events[1][1])
    assert "n'est pas repartie" in text and "Cannot insert hardware breakpoint 4" in text


def test_error_without_a_word_keeps_its_message():
    _, events, _ = replay([*RUN, '7^error,msg="Command aborted."'])
    assert "Command aborted." in stop_summary(events[1][1])


def test_other_late_error_stops_nothing():
    """Réponse tardive d'une autre commande (délai dépassé) : la cible tourne toujours."""
    _, events, _ = replay([*RUN, '6^error,msg="Cannot access memory"', '&"Cannot access memory\\n"'])
    assert [k for k, _ in events] == ["running"]


def test_ordinary_error_reaches_its_command():
    _, events, answers = replay(['7^error,msg="No symbol table"'])
    assert events == [] and answers[7].get_nowait()["message"] == "error"
