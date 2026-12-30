"""Cartes de test branchées : détection, session GUI pilotée, relevé du contenu des vues.

Une carte est reconnue à sa sonde (ST-LINK, ou CMSIS-DAP pour la RP2350 : numéro de série lu
dans /sys) puis à l'identité de sa puce (DBGMCU_IDCODE ; RP2350 : SYSINFO.CHIP_ID), lue par
OpenOCD sans reset, ou par ST-LINK_gdbserver pour une puce qu'OpenOCD ne connaît pas (STM32N6). `GDBTRACE_<CARTE>_SERIAL` impose la sonde. L'option
pytest `--boards` choisit : `auto` (tests ignorés sans la carte), `require` (absente =
échec : à utiliser pour une release), `skip`.
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: produits ST-LINK (USB 0483:xxxx)


@dataclass(frozen=True)
class BoardSpec:
    name: str                     # nucleo-f746zg
    env: str                      # variable imposant la sonde : GDBTRACE_F746_SERIAL
    openocd_cfg: str | None       # configs/… ; None : ST-LINK_gdbserver
    idcode_addr: int              # DBGMCU_IDCODE
    dev_id: int                   # DEV_ID attendu (bits 11:0)
    svd: str                      # nom du fichier SVD (STM32CubeIDE)
    apid: int = 0                 # port d'accès du cœur (ST-LINK_gdbserver -m)
    probe: str = "stlink"         # « cmsis-dap » : debugprobe (USB 2e8a:000c)
    openocd_bin: str | None = None  # OpenOCD propre à la puce (RP2350 : celui de Raspberry Pi)
    id_mask: int = 0xFFF          # bits de l'identité comparés à `dev_id`


NUCLEO_F746 = BoardSpec("nucleo-f746zg", "GDBTRACE_F746_SERIAL", "configs/nucleo-f746zg.cfg",
                        0xE0042000, 0x449, "STM32F746.svd")
NUCLEO_F446 = BoardSpec("nucleo-f446re", "GDBTRACE_F446_SERIAL", "configs/nucleo-f446re.cfg",
                        0xE0042000, 0x421, "STM32F446.svd")
NUCLEO_L476 = BoardSpec("nucleo-l476rg", "GDBTRACE_L476_SERIAL", "configs/nucleo-l476rg.cfg",
                        0xE0042000, 0x415, "STM32L476.svd")
NUCLEO_N6 = BoardSpec("nucleo-n657x0-q", "GDBTRACE_N6_SERIAL", None,
                      0x44001000, 0x486, "STM32N657.svd", apid=1)
NUCLEO_G070 = BoardSpec("nucleo-g070rb", "GDBTRACE_G070_SERIAL", "configs/nucleo-g070rb.cfg",
                        0x40015800, 0x460, "STM32G070.svd")
NUCLEO_F072 = BoardSpec("nucleo-f072rb", "GDBTRACE_F072_SERIAL", "configs/nucleo-f072rb.cfg",
                        0x40015800, 0x448, "STM32F0x2.svd")
NUCLEO_L031 = BoardSpec("nucleo-l031k6", "GDBTRACE_L031_SERIAL", "configs/nucleo-l031k6.cfg",
                        0x40015800, 0x425, "STM32L0x1.svd")
VLDISCOVERY = BoardSpec("vldiscovery-f100rb", "GDBTRACE_F100_SERIAL", "configs/vldiscovery-f100rb.cfg",
                        0xE0042000, 0x420, "STM32F100.svd")
RP2350_ZERO = BoardSpec("rp2350-zero", "GDBTRACE_RP2350_SERIAL", "configs/rp2350-zero.cfg",
                        0x40000000, 0x0004927, "RP2350.svd", probe="cmsis-dap",
                        openocd_bin=".cache/openocd-rp/bin/openocd", id_mask=0x0FFFFFFF)


def stlink_serials() -> list[tuple[str, str]]:
    """[(numéro de série, produit)] des sondes ST-LINK branchées."""
    sys.path.insert(0, ROOT)
    from gdbtrace.core.target import stlink_probes
    return stlink_probes()


def cmsis_dap_serials() -> list[str]:
    """Numéros de série des sondes debugprobe (CMSIS-DAP de Raspberry Pi, USB 2e8a:000c)."""
    out = []
    for dev in glob.glob("/sys/bus/usb/devices/*"):
        try:
            ids = [open(os.path.join(dev, f)).read().strip() for f in ("idVendor", "idProduct", "serial")]
        except OSError:
            continue
        if ids[:2] == ["2e8a", "000c"]:
            out.append(ids[2])
    return sorted(out)


def openocd_of(spec: BoardSpec) -> str | None:
    """Exécutable d'OpenOCD de la carte (le sien, sinon celui du PATH), ou None."""
    if spec.openocd_bin:
        path = os.path.join(ROOT, spec.openocd_bin)
        return path if os.access(path, os.X_OK) else None
    return shutil.which("openocd")


def read_idcode(spec: BoardSpec, serial: str) -> int | None:
    """DBGMCU_IDCODE de la puce derrière la sonde, lu par OpenOCD sans reset, ou None."""
    if spec.openocd_cfg is None:
        return read_idcode_stlink(spec, serial)
    openocd = openocd_of(spec)
    if openocd is None:
        return None
    env = dict(os.environ, STLINK_SERIAL=serial, CMSIS_DAP_SERIAL=serial, CONNECT_UNDER_RESET="0")
    try:
        r = subprocess.run([openocd, "-f", os.path.join(ROOT, spec.openocd_cfg),
                            "-c", "gdb_port disabled", "-c", "tcl_port disabled",
                            "-c", "telnet_port disabled", "-c", "init",
                            "-c", f"mdw {spec.idcode_addr:#x}", "-c", "shutdown"],
                           capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(rf"{spec.idcode_addr:#x}: ([0-9a-f]+)", r.stdout + r.stderr)
    return int(m.group(1), 16) if m else None


def read_idcode_stlink(spec: BoardSpec, serial: str) -> int | None:
    """DBGMCU_IDCODE lu par ST-LINK_gdbserver (paquets gdb-remote bruts : connexion, lecture,
    détachement ; le cœur est arrêté le temps de la lecture), ou None."""
    sys.path.insert(0, ROOT)
    from gdbtrace.core.rsp_relay import frame, payload_of, take_token
    from gdbtrace.core.target import StLinkTarget, find_stlink_gdbserver
    if find_stlink_gdbserver() is None:
        return None
    t = StLinkTarget(serial=serial, apid=spec.apid, gdb_port=0)
    try:
        t.start()
    except (OSError, RuntimeError):
        return None
    try:
        with socket.create_connection((t.host, t.server_port), timeout=5) as c:
            buf = bytearray()

            def ask(packet: str) -> bytes:
                c.sendall(frame(packet))
                while True:
                    while (tok := take_token(buf)) is not None:
                        if tok[:1] == b"$":
                            c.sendall(b"+")
                            p = payload_of(tok)
                            if p[:1] != b"O" or p == b"OK":
                                return p
                    data = c.recv(4096)
                    if not data:
                        raise OSError("connexion fermée")
                    buf.extend(data)
            ask("qSupported")
            ask("?")
            reply = ask(f"m{spec.idcode_addr:x},4")
            ask("D")
            return int.from_bytes(bytes.fromhex(reply.decode()), "little") if len(reply) == 8 else None
    except (OSError, ValueError):
        return None
    finally:
        t.stop()


_found: dict[str, str | None] = {}


def find_board(spec: BoardSpec) -> str | None:
    """Numéro de série de la sonde de la carte `spec`, ou None si elle n'est pas branchée."""
    if spec.name not in _found:
        if os.environ.get(spec.env):
            serials = [os.environ[spec.env]]
        elif spec.probe == "cmsis-dap":
            serials = cmsis_dap_serials()
        else:
            serials = [s for s, _p in stlink_serials()]
        _found[spec.name] = next((s for s in serials
                                  if (read_idcode(spec, s) or 0) & spec.id_mask == spec.dev_id), None)
    return _found[spec.name]


def find_svd(name: str) -> str | None:
    """SVD de ST livré avec STM32CubeIDE (`GDBTRACE_SVD_DIR` pour un autre dossier)."""
    sys.path.insert(0, ROOT)
    from gdbtrace.core.svd import find_svd as find
    return find(name)


# ====================================================================== relevé des vues
def dump_views(app) -> dict:
    """Contenu de toutes les vues ouvertes : lignes des tableaux (texte + colonnes, et les
    enfants des lignes dépliées), textes, libellés. Ce que l'utilisateur voit, en données."""
    import tkinter as tk
    from tkinter import ttk

    def rows(tv, parent="", depth=0):
        out = []
        for i in tv.get_children(parent):
            out.append({"text": tv.item(i, "text"), "values": [str(v) for v in tv.item(i, "values")],
                        "tags": list(tv.item(i, "tags"))})
            if depth < 1 and tv.item(i, "open"):
                out[-1]["children"] = rows(tv, i, depth + 1)
        return out
    views = {}
    for v in app.views.views:
        d = {}
        for name, w in vars(v).items():
            if isinstance(w, ttk.Treeview):
                d[name] = rows(w)
            elif isinstance(w, tk.Text):
                d[name] = w.get("1.0", "end-1c")[-20000:]
            elif isinstance(w, (ttk.Label, tk.Label)):
                d[name] = str(w.cget("text"))
        views[v.kind] = d
    return views


# ====================================================================== chrono
def chrono_passes(app) -> list[dict]:
    """Chrono sur la carte (cible arrêtée) : deux passages par worker_step (la tâche attend
    5 ms entre les deux), le second après une pause de 1 s du débogueur, qui ne doit pas
    compter (SysTick et DWT_CYCCNT ne décomptent pas, cœur arrêté)."""
    s, api = app.session, app.api
    bp = s.break_("worker_step")
    out = []
    try:
        s.go()
        s.wait_stopped(10)
        for pause in (0.0, 1.0):
            time.sleep(pause)
            t0 = int(s.evaluate("xTickCount"))
            s.go()
            s.wait_stopped(10)
            r = api.chrono() or {}
            out.append({**{k: r.get(k) for k in ("secondes", "cycles", "source", "note")},
                        "ticks": int(s.evaluate("xTickCount")) - t0})
    finally:
        s.delete_break(bp.number)
    return out


def chrono_checks(passes: list[dict], source: str) -> None:
    """Chaque passage de worker_step : la mesure du chrono (`source`) suit le compte des ticks
    du noyau (1 kHz), à un tick près. La durée elle-même dépend de la carte : 5 ms d'attente,
    plus l'ordonnancement et le relevé des piles (~3 ms de plus sur un Cortex-M0 à 8 MHz)."""
    assert isinstance(passes, list) and len(passes) == 2, passes
    for p in passes:
        assert p["source"] == source and not p["note"], p
        assert 0.004 < p["secondes"] < 0.02, p
        assert abs(p["secondes"] * 1000 - p["ticks"]) <= 1.0, p


# ====================================================================== trace par tâche
#: fonctions propres à une tâche de la démo FreeRTOS des cartes (examples/freertos/main.c)
FREERTOS_OWN = {"producer_task": "producer", "consumer_task": "consumer",
                "worker_task": "worker", "worker_step": "worker", "sleeper_task": "sleeper",
                "hog_task": "hog"}


def task_trace_passes(app, own: dict | None = None, stops: int = 10) -> dict:
    """Trace par tâche sur la carte (jalon 31) : des passages par worker_step, la trace
    d'instructions découpée à chaque arrêt par le journal des tâches (n-ième appel tracé de
    l'écrivain = n-ième entrée). Par SWO, l'ETM déborde souvent : un trou après le dernier
    changement de tâche, ou à l'arrêt même, laisse la tâche inconnue ; on s'arrête au premier
    passage dont la fin est entière et porte un changement aligné (`stops` au plus).
    Une étiquette fausse est relevée à tous les passages."""
    from gdbtrace.trace.etm.qemu_log import TraceGap
    s, tm = app.session, app.trace
    wrong, lost, info = [], 0, {}
    bp = s.break_("worker_step")
    try:
        for k in range(stops):
            s.go()
            s.wait_stopped(10)
            tm.wait_etm(60)
            if tm.etm is not None and tm.etm.history and type(tm.etm.last(1)[0]) is TraceGap:
                lost += 1                           # fin perdue : tout est « ? »
                if k + 1 < stops:
                    continue
            info = _task_trace(app, own or FREERTOS_OWN)
            if "raison" in info:
                return info
            wrong += info["mal_étiquetées"]
            info.update({"arrêts": k + 1, "fins_perdues": lost, "mal_étiquetées": wrong[:20]})
            if info["connus"] >= 2 and info["étiquetées"]:
                break
    finally:
        s.delete_break(bp.number)
    return info


def _task_trace(app, own: dict) -> dict:
    """Découpage par tâche de la trace à cet arrêt : étiquettes des fonctions propres à une
    tâche, trous, bilan par tâche, temps processeur de worker tiré de ses seuls segments."""
    from gdbtrace.trace.etm.qemu_log import Step, TraceGap
    from gdbtrace.trace.tasksegments import BEFORE, UNKNOWN
    api, tm = app.api, app.trace
    found = api._task_segments(required=False)
    if found is None:
        return {"raison": tm.task_trace_reason() or "trace par tâche indisponible (cible en marche)"}
    segs, events, base = found
    sym = api._symbols()
    wrong, labelled = [], 0
    for i, e in enumerate(events):
        if type(e) is not Step:
            continue
        f = sym.function_at(e.addr)
        if f is None or f.name not in own:
            continue
        lab = segs.label_at(base + i)
        if lab == own[f.name]:
            labelled += 1
        elif lab not in (UNKNOWN, BEFORE):
            wrong.append([base + i - segs.total, f.name, lab])
    shares = [sh.as_dict() for sh in segs.summary(events, base)]
    worker = next((sh for sh in shares if sh["tâche"] == "worker"), None)
    last = segs.segments[-1] if segs.segments else None
    return {"événements": len(events), "trous": sum(type(e) is TraceGap for e in events),
            "écritures": segs.writes, "avant_trou": segs.unknown_before_gap,
            "segments": len(segs.segments), "connus": sum(g.known for g in segs.segments),
            "dernier": None if last is None else [last.name, last.known],
            "étiquetées": labelled, "mal_étiquetées": wrong[:20], "tâches": shares,
            "cycles_worker": None if worker is None else worker["cycles"],
            "temps_worker": api._analyze(task="worker").total if worker else None,
            "notes": list(segs.notes)}


def task_trace_checks(info: dict) -> None:
    """La trace de la carte se découpe par tâche : aucune instruction d'une fonction propre à
    une tâche n'est donnée à une autre (à aucun arrêt, fins perdues comprises), la dernière est
    worker (arrêt sur worker_step), au moins un changement de tâche est aligné, et le temps
    processeur de worker (ses segments mis bout à bout) redonne ses cycles du bilan."""
    assert "raison" not in info, info
    assert not info["mal_étiquetées"], info
    assert info["étiquetées"] > 0 and info["dernier"] == ["worker", True], info
    assert info["connus"] >= 2, info                 # un changement aligné après le dernier trou
    assert abs(sum(t["part"] for t in info["tâches"]) - 100) < 0.1, info["tâches"]
    assert info["temps_worker"] == info["cycles_worker"], info


# ====================================================================== compteurs
def counters_passes(app) -> dict:
    """Compteurs de performance (DWT ou PMU) armés, puis deux passages par worker_step : la
    mesure de la seconde exécution (cible arrêtée au retour)."""
    s, api = app.session, app.api
    msg = api._counters.enable(True)
    bp = s.break_("worker_step")
    try:
        s.go()
        s.wait_stopped(10)
        s.go()
        s.wait_stopped(10)
        m = api._counters.stop()
    finally:
        s.delete_break(bp.number)
        api._counters.enable(False)
    return {"armement": msg, "mesure": m.as_dict() if m is not None else None}


def counters_checks(passed: dict, source: str) -> None:
    """Cycles mesurés, et des instructions plausibles (IPC entre 0 et 1,5) quand elles sont
    connues (compteurs exacts)."""
    m = passed["mesure"]
    assert m is not None and m["source"] == source, passed
    cyc = m["compteurs"]["CYC"]["valeur"]
    assert cyc and cyc > 1000, m
    if m["instructions"] is not None:
        assert 0 < m["ipc"] <= 1.5, m


# ====================================================================== RTT
def rtt_live(app, seconds: float = 2.0) -> dict:
    """RTT lu en marche par le canal mémoire (OpenOCD TCL, relais ST-LINK) : la tâche
    consumer écrit « consumer: commande N » toutes les 8 commandes (examples/freertos).
    Cible arrêtée au retour."""
    from gdbtrace.core.terminal import RTT_SYMBOL, RttChannel
    s, live = app.session, app.api.live
    found = app.symbols.objects.get(RTT_SYMBOL)
    if found is None or live is None:
        return {"erreur": "pas de bloc RTT ou pas de canal mémoire"}
    ch, text = RttChannel(found[0]), ""
    s.go()
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            text += ch.poll(live.read, live.write)
            time.sleep(0.1)
    finally:
        s.halt()
        s.wait_stopped(10)
    return {"texte": text[-600:], "octets": ch.received, "ecriture": live.can_write}


def rtt_checks(passed: dict) -> None:
    """Le RTT est passé : texte du consumer reçu, canal mémoire capable d'écrire RdOff."""
    assert "erreur" not in passed, passed
    assert passed["ecriture"] and "consumer: commande" in passed["texte"], passed


# ====================================================================== système : CoreSight, MPU
def system_passes(app) -> dict:
    """Tables ROM CoreSight relues et MPU décodée (cible arrêtée)."""
    import contextlib
    import io
    api = app.api
    with contextlib.redirect_stdout(io.StringIO()):
        comps = api.coresight()
    st = api.mpu(quiet=True)
    return {"coresight": [c.as_dict() | {"etm": c.etm_version} for c in comps],
            "mpu": {"arch": st.arch, "regions_mpu": st.dregion, "active": st.enabled, "note": st.note,
                    "lues": [r.as_dict() for r in st.regions]},
            "sans_etm": app.trace.no_etm_reason()}


def system_checks(passed: dict, kinds: set[str], etm: int | None, arch: str) -> None:
    """Les composants attendus de la puce sont dans ses tables ROM (ETM et sa version, ou son
    absence dite) ; la MPU est lue en entier (la sonde écrit MPU_RNR)."""
    found = {c["type"] for c in passed["coresight"]}
    assert kinds <= found, (kinds - found, passed["coresight"])
    etms = [c["etm"] for c in passed["coresight"] if c["type"] == "ETM"]
    if etm is None:
        # « pas d'ETM » (table ROM sans ETM) ; « ni ITM, ni SWO, ni ETM » (cœur ARMv6-M)
        why = passed["sans_etm"] or ""
        assert not etms and ("pas d'ETM" in why or "ni ETM" in why), passed
    else:
        assert etms == [etm], passed["coresight"]
    m = passed["mpu"]
    assert m["arch"] == arch, m
    if m["regions_mpu"]:
        assert len(m["lues"]) == m["regions_mpu"] and not m["note"], m


# ====================================================================== caches (M7, M55)
def cache_passes(app) -> dict:
    """Caches du cœur (géométrie, actifs) et lecture de la sonde sur `cache_probe` (firmwares
    F746 et N6 : une ligne en écriture différée, réécrite à chaque tick) : à l'arrêt (rien n'est
    nettoyé), la ligne lue par la sonde, son étiquette sur un M55, puis lue après nettoyage."""
    s, api = app.session, app.api
    st = api.caches(quiet=True)
    addr = s.address_of("cache_probe")
    out = {"etat": st.as_dict(), "lignes_lisibles": st.lines_readable, "probe": addr}
    bp = s.break_("worker_step")
    try:
        s.go()
        s.wait_stopped(10)
        out["avant"] = s.read_u32(addr)
        if st.lines_readable:
            lines = api.cache_lines("D", addr, data=True, quiet=True)
            out["ligne"] = ({"sale": lines[0].dirty, "mot0": lines[0].data[0] if lines[0].data else None}
                            if lines else None)
        out["operations"] = api.cache_clean()
        out["apres"] = s.read_u32(addr)
        out["encore"] = s.read_u32(addr)
    finally:
        s.delete_break(bp.number)
    s.go()
    time.sleep(0.2)
    s.halt()
    out["apres_reprise"] = s.read_u32(addr)        # valeur du cœur, comme avant
    out["magic"] = s.read_u32(addr) >> 16
    return out


def cache_checks(passed: dict, core: str, i_kb: int, d_kb: int) -> None:
    """Géométrie du TRM et de la puce, caches actifs (firmware). Les lectures du débogueur
    voient le D-cache (constaté sur le M7 de la F746 par OpenOCD et le M55 de la N6 par
    ST-LINK_gdbserver : une ligne sale jetée sans nettoyage laisse voir une autre valeur en
    RAM) : la sonde lit la valeur du cœur avant comme après le nettoyage, et sur le M55 le mot
    de la ligne sale."""
    e = passed["etat"]
    assert e["coeur"] == core and e["actifs"] == {"I": True, "D": True}, e
    assert e["caches"]["I"]["taille"] == i_kb * 1024 and e["caches"]["D"]["taille"] == d_kb * 1024, e
    assert e["caches"]["D"]["ligne"] == 32 and not e["note"], e
    assert passed["apres"] == passed["encore"] and passed["apres"] >> 16 == 0xCAC0, passed
    assert passed["avant"] == passed["apres"], passed
    assert passed["apres_reprise"] >> 16 == 0xCAC0, passed
    line = passed.get("ligne")                          # M55 : étiquette lue (si la ligne est
    if line is not None and line["sale"]:               # encore en cache : réécrite à chaque tick)
        assert line["mot0"] == passed["avant"], passed


# ====================================================================== option bytes (STM32)
#: champ inoffensif écrit puis remis (GDBTRACE_OB_WRITE=1) : octet libre du F0, sinon le reset
#: en Standby (les firmwares de test n'y entrent jamais)
OB_WRITE_FIELD = {"STM32F0": "DATA0", "STM32G0": "nRST_STDBY", "STM32F4": "nRST_STDBY",
                  "STM32F7": "nRST_STDBY"}


def option_bytes_passes(app) -> dict:
    """Option bytes lus et décodés ; avec GDBTRACE_OB_WRITE=1, un champ inoffensif écrit,
    rechargé (OBL_LAUNCH ou reset : la cible repart arrêtée), relu, puis remis, même si
    l'écriture ou la relecture échoue : la carte ne garde rien. À faire en dernier : la cible
    est remise à zéro."""
    import os
    api = app.api
    ob = api.option_bytes(quiet=True)
    out = {"lu": ob.as_dict(), "resume": ob.summary()}
    name = OB_WRITE_FIELD.get(ob.family or "")
    if os.environ.get("GDBTRACE_OB_WRITE") == "1" and name and ob.rdp_level == 0:
        old = ob.get(name)
        new = old ^ 0x5A if name == "DATA0" else 1 - old
        out["ecrit"] = {"champ": name, "avant": old, "voulu": new}
        try:
            api.option_bytes_set(confirm=True, **{name: new})
            out["ecrit"]["relu"] = api.option_bytes(quiet=True).get(name)
        finally:
            if api.option_bytes(quiet=True).get(name) != old:
                api.option_bytes_set(confirm=True, **{name: old})
            out["ecrit"]["remis"] = api.option_bytes(quiet=True).get(name)
    return out


def option_bytes_checks(passed: dict, family: str) -> None:
    lu = passed["lu"]
    assert lu["famille"] == family and lu["niveau"] == 0, passed
    w = passed.get("ecrit")
    if w is not None:                                    # GDBTRACE_OB_WRITE=1
        assert w["relu"] == w["voulu"] != w["avant"] and w["remis"] == w["avant"], w


def flash_by_algorithm(app, loader: str, ram: str | None, base: int, size: int = 0x10000) -> dict:
    """Un motif programmé par un algorithme de flash (FLM du pack, .stldr de CubeProgrammer)
    puis relu par lui, puis la mémoire effacée ; durée de la programmation. La cible est
    remise à zéro d'abord (l'algorithme prend sa RAM : le firmware repart au reset suivant)."""
    import os
    import time as _t
    api, s = app.api, app.session
    s.reset()                                    # cœur arrêté au reset : aucune interruption
    data = bytes((i * 31 + 7) & 0xFF for i in range(size))
    ld = api.flash_loader(loader, ram)
    s.flash_loaders = [ld]
    t0 = _t.monotonic()
    st = ld.program([(base, data)])
    bad = ld.verify([(base, data)])
    seconds = _t.monotonic() - t0
    ld.erase(base, base + size)
    s.flash_loaders = []
    return {"chargeur": os.path.basename(ld.algo.path), "programmé": st, "différences": bad,
            "secondes": seconds, "appels": ld.calls}


# ====================================================================== session GUI pilotée
def run_main(argv: list[str], scenario) -> None:
    """La session GUI par le vrai point d'entrée (`main(argv)`), `App.mainloop` remplacé par
    `scenario(app)`, qui fait tourner Tk par `update()` et finit par `app.quit()`."""
    sys.path.insert(0, ROOT)
    from gdbtrace.__main__ import main
    from gdbtrace.gui import app as appmod
    mainloop, appmod.App.mainloop = appmod.App.mainloop, scenario
    try:
        main(argv)
    finally:
        appmod.App.mainloop = mainloop
        # l'App détruite, ramassée ici (thread principal) : pas dans un fil de travail de la
        # session suivante (décodage SWO bloqué par les `__del__` de ses objets tkinter)
        import gc
        gc.collect()


def run_gui(argv: list[str], name: str, ready, cleanup=None, extra=None) -> dict:
    """La session GUI complète, par le vrai point d'entrée (`main(argv)`), `App.mainloop`
    remplacé par un scénario : connexion, mise en route (`ready(app)`), arrêt sur
    `worker_step`, marche (profil démarré), arrêt ; contenu de toutes les vues relevé à chaque
    phase. `extra(app)` : relevé propre à la carte (dans result["extra"], à la fin).
    `cleanup(app, session)` : remettre la carte en état (cible arrêtée). Le relevé est
    aussi écrit dans tests/artifacts/board-<name>.json. Retourne {"phases": {phase: {vue:
    contenu}}, "events", "errors", "max_update_s", "stalls", "etm_wait_s"}."""
    import json
    result: dict = {"phases": {}, "errors": [], "events": {}}

    def scenario(app):
        root = app.root
        report = app.report_error

        def on_error(msg):
            result["errors"].append(msg.strip())
            report(msg)
        app.report_error = on_error

        lag = result["max_update_s"] = {}       # plus longue itération de la boucle Tk, par phase
        stalls = result["stalls"] = []          # où le thread GUI était bloqué (> 1 s)
        phase = ["connexion"]
        busy = {"since": None, "seen": False}
        main_id = threading.get_ident()
        done = threading.Event()

        def watchdog():
            while not done.wait(0.1):
                since = busy["since"]
                if since is not None and not busy["seen"] and time.monotonic() - since > 1.0:
                    busy["seen"] = True
                    frame = sys._current_frames().get(main_id)
                    stalls.append({"phase": phase[0], "pile": [ln.strip() for ln in
                                   traceback.format_stack(frame)[-14:]] if frame else []})
        threading.Thread(target=watchdog, daemon=True).start()

        def pump(seconds=0.0, until=None, timeout=30.0):
            end = time.monotonic() + (timeout if until else seconds)
            while time.monotonic() < end:
                t = time.monotonic()
                busy["since"], busy["seen"] = t, False
                root.update()
                busy["since"] = None
                lag[phase[0]] = round(max(lag.get(phase[0], 0.0), time.monotonic() - t), 3)
                if until is not None and until():
                    return True
                time.sleep(0.02)
            return until is None

        def settled():
            """Plus de travail de fond : SVD en lecture, analyse d'une vue (Timing…)."""
            return getattr(app, "_svd_pending", None) is None and not any(
                getattr(v, "_busy", False) for v in app.views.views)

        def snapshot(phase):
            # chaque onglet affiché une fois : certaines vues ne se remplissent que visibles
            for nb in app.views.notebooks.values():
                for tab in nb.tabs():
                    nb.select(tab)
                    pump(0.3)
            # machine chargée (suite complète) : le relevé attend la fin des travaux de fond
            pump(until=settled, timeout=60)
            result["phases"][phase] = dump_views(app)

        def decoded():
            tm = app.trace
            return not tm.etm_busy and not tm.etm_pending() and tm.etm_backlog == 0

        from gdbtrace.views.data import WatchView
        from gdbtrace.views.profile import ProfileView
        s = None
        try:
            result["events"]["connecté"] = pump(
                until=lambda: app.session is not None and app.session.state == "stopped"
                and app.current_frame is not None, timeout=60)
            s = app.session
            # programmation puis mise en route de la trace (Go est refusé pendant la programmation)
            result["events"]["mise en route"] = pump(
                until=lambda: app.busy is None and ready(app) and s.state == "stopped", timeout=90)
            pump(1.0)
            wv = app.views.find(WatchView)
            for expr in ("produced", "consumed", "worked"):
                app.safe(wv.add, expr)
            bp = s.break_("worker_step")
            app.go()
            phase[0] = "arret"
            result["events"]["arrêt"] = pump(until=lambda: s.state == "stopped" and app.current_frame
                                             is not None and app.current_frame.func == "worker_step")
            pump(until=decoded, timeout=60)
            pump(1.0)
            snapshot("arret")
            s.delete_break(bp.number)
            app.breakpoints_changed()
            pv = app.views.find(ProfileView)
            phase[0] = "marche"
            app.go()
            pump(0.5)
            app.safe(pv.start)
            pump(4.0)
            snapshot("marche")
            app.safe(pv.stop)
            app.halt()
            phase[0] = "apres"
            result["events"]["arrêt final"] = pump(until=lambda: s.state == "stopped", timeout=10)
            # la trace ETM se décode (ou se lit) après l'arrêt : on attend la fin, GUI vivant
            t0 = time.monotonic()
            result["events"]["trace décodée"] = pump(until=decoded, timeout=300)
            result["etm_wait_s"] = round(time.monotonic() - t0, 1)
            pump(1.5)
            snapshot("apres")
            result["trace_status"] = app.trace.trace_status()
            if extra is not None:
                result["extra"] = extra(app)
        finally:
            if s is not None and s.state == "stopped" and cleanup is not None:
                app.safe(cleanup, app, s)
            done.set()
            app.quit()

    run_main(argv, scenario)
    artifacts = os.path.join(ROOT, "tests", "artifacts")
    os.makedirs(artifacts, exist_ok=True)
    with open(os.path.join(artifacts, f"board-{name}.json"), "w") as fh:
        json.dump(result, fh, indent=1, ensure_ascii=False)
    return result


def reflash(spec: BoardSpec, firmware: str, serial: str) -> None:
    """Remet sur la carte son firmware de test habituel (examples/<firmware>, ELF du même nom),
    après un test qui en a flashé un autre (démos RTOS) : session --batch, programmation et
    vérification seules, le programme laissé en marche."""
    folder = os.path.join(ROOT, "examples", firmware)
    subprocess.run(["make", "-s", "-C", folder], check=True)
    exe = ["--openocd-bin", os.path.join(ROOT, spec.openocd_bin)] if spec.openocd_bin else []
    r = subprocess.run([sys.executable, "-m", "gdbtrace", os.path.join(folder, f"{firmware}.elf"),
                        "--openocd", os.path.join(ROOT, spec.openocd_cfg), *exe, "--program", "--go",
                        "--batch"], capture_output=True, text=True, timeout=300, cwd=ROOT,
                       env={**os.environ, "STLINK_SERIAL": serial, "CMSIS_DAP_SERIAL": serial,
                            "PYTHONPATH": ROOT})
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]


# ====================================================================== trace sur disque
RECORD_SCRIPT = r'''
import json, time
g = gdbtrace
tm = g.trace
g.go(); time.sleep(SECONDS); g.halt(); g.wait(10)
time.sleep(1.0)                 # la fin du flux (tampons du serveur, de la sonde)
sess = tm.session
if tm.source is not None:
    tm.stop()                   # plus rien n'arrive : compteurs définitifs
tm.wait_etm(180)
etm = tm.etm
res = {"stats": etm.stats, "events": etm.events_total, "e": sorted(etm.cov.e),
       "heal": etm.heal_ranges, "version": etm.version, "max_spec": etm.max_spec,
       "commit_opt1": etm.commit_opt1, "branch_future": etm.branch_future,
       "cycle": etm.cycle_accurate,
       "raw": sess.stats["octets"] if sess is not None else None,
       "etm_bytes": etm.bytes, "dropped": tm.etm_dropped,
       "recorded": tm.recorder.offset if tm.recorder is not None else None,
       "status": tm.trace_status()}
CLEANUP
print("RESULT " + json.dumps(res))
'''


def record_on_board(argv: list[str], tmp_path, cleanup: str, seconds: float = 1.0,
                    env: dict | None = None) -> tuple[dict, str]:
    """Session --batch de la carte (`argv` : ELF ou --config, serveur) avec --trace-record :
    Go, `seconds`, Break, trace décodée, puis `cleanup` (code Python : carte sans ETM).
    Rend (relevé de la session en direct, chemin de l'enregistrement)."""
    import json
    path = str(tmp_path / "capture.bin")
    script = tmp_path / "enregistrer.py"
    script.write_text(RECORD_SCRIPT.replace("SECONDS", repr(seconds)).replace("CLEANUP", cleanup))
    r = subprocess.run([sys.executable, "-m", "gdbtrace", *argv, "--trace-record", path, "--batch",
                        "--script", str(script)], capture_output=True, text=True, timeout=300,
                       cwd=ROOT, env={**os.environ, **(env or {}), "PYTHONPATH": ROOT})
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line, r.stdout[-3000:] + r.stderr[-3000:]
    return json.loads(line[7:]), path


def replay_checks(live: dict, path: str, elf: str, source: str, formatter: bool) -> dict:
    """L'enregistrement d'une vraie capture : flux complet (octets reçus = octets écrits),
    index (source, horodatage, points de synchronisation, fin) ; relu, il redonne la trace
    vue en direct (instructions, code couvert) ; une page du milieu, décodée depuis un point de
    reprise, est celle du décodage depuis le début."""
    from gdbtrace.core.symbols import SymbolTable
    from gdbtrace.trace import record
    from gdbtrace.trace.etm.image import CodeImage
    size = os.path.getsize(path)
    assert size > 10_000 and live["recorded"] == size, (size, live)
    assert live["dropped"] == 0, live["status"]
    assert size == (live["raw"] if source != "etm" else live["etm_bytes"]), (size, live)
    if source == "etm" and live["raw"]:          # ITM du SWO : le compagnon FICHIER.itm
        assert os.path.getsize(record.itm_path(path)) == live["raw"], live["raw"]
    idx = record.read_index(path)
    h = idx["header"]
    assert (h["source"], h["formateur"], h["etm"]) == (source, formatter, live["version"]), h
    assert idx["end"] and idx["end"][0] == size and idx["times"] and idx["syncs"], idx["end"]
    img, sym = CodeImage(elf), SymbolTable(elf)

    def recorded():
        return record.RecordedTrace(path, img, sym, heal_ranges=live["heal"],
                                    max_spec=live["max_spec"], commit_opt1=live["commit_opt1"],
                                    branch_future=live["branch_future"], cycle_accurate=live["cycle"])
    r = recorded()
    t0 = time.monotonic()
    etm = r.scan(timing=True)
    seconds = time.monotonic() - t0
    live_i, rep_i = live["stats"]["instructions"], etm.stats["instructions"]
    # en direct, l'arrêt de la cible valide la dernière instruction en attente ; relue, la
    # suite du flux la valide : quelques instructions d'écart au plus
    assert live_i > 1000 and abs(rep_i - live_i) <= max(64, live_i // 10_000), (live_i, rep_i)
    diff = set(live["e"]) ^ set(etm.cov.e)
    assert len(diff) <= 16, sorted(diff)[:20]
    assert etm.stats["erreurs"] == live["stats"]["erreurs"]
    assert etm.timing_result().total > 0
    start = etm.events_total // 2
    page = r.events(start, 200)
    whole = recorded()
    whole._points = []                          # sans point de reprise : depuis le début
    ref = whole.events(start, 200)
    key = lambda evs: [(type(e).__name__, getattr(e, "addr", None)) for e in evs]  # noqa: E731
    assert len(page) == 200 and key(page) == key(ref)
    return {"octets": size, "instructions": rep_i, "événements": etm.events_total,
            "points": len(r.points()), "relu en (s)": round(seconds, 1),
            "durée (s)": r.duration()}
