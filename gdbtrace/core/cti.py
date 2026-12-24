"""Arrêt synchrone des cœurs par leurs CTI (Cross Trigger Interface, CoreSight) :
`gdbtrace.cti_sync()`.

Sans CTI, gdb arrête les autres cœurs quand l'un s'arrête, mais par logiciel : ils exécutent
encore des milliers d'instructions. Avec les CTI, l'arrêt d'un cœur (entrée « halted » de son
CTI) passe par la matrice et devient une demande d'arrêt (EDBGRQ) pour les autres : ils
s'arrêtent à quelques cycles près.

Un canal par cœur (4 au plus, ceux de la matrice) : le cœur k envoie son arrêt sur le canal k
(CTIINEN[0], déclencheur d'entrée 0 : cœur arrêté) et reçoit ceux des autres canaux
(CTIOUTEN[0], déclencheur de sortie 0 : demande d'arrêt) ; CTIGATE laisse passer tous les
canaux vers la matrice, CTICONTROL.GLBEN. Déclencheurs 0 / 0 : ceux des Cortex-M7, M33 et M55
(manuels de référence ARM). Un canal commun renverrait au cœur sa propre demande d'arrêt : gdb
reprend ou fait des pas sans passer par les resume hooks (enjamber un breakpoint : un pas, puis
la reprise), le cœur s'arrêterait aussitôt.

La demande d'arrêt reçue reste levée tant qu'elle n'est pas acquittée (CTIINTACK bit 0, mesuré
sur la RP2350 : le déclencheur d'entrée est une impulsion, la sortie est mémorisée) : avant
chaque reprise (resume hook), sinon le cœur s'arrêterait aussitôt. Go de tous les cœurs : ils
sont relancés l'un après l'autre. Un cœur déjà reparti qui s'arrête avant qu'un autre soit
relancé (un breakpoint atteint en moins d'une milliseconde) lève chez l'autre une demande que
sa reprise ne doit pas effacer : toutes les demandes sont donc acquittées d'abord
(`acknowledge_all`), et ce cœur-là s'arrête dès sa reprise, comme il l'aurait fait en marche.
Le serveur ne doit pas acquitter lui-même (pas d'événement `resume-start` qui écrive
CTIINTACK dans le `.cfg` d'OpenOCD).

Go de tous les cœurs depuis un breakpoint : gdb l'enjamberait par un pas, après l'acquittement,
et ce pas arrêterait les cœurs encore à relancer. Le pas est donc fait d'abord, par le serveur
(`step_off_breakpoints` : sa demande acquittée, sinon le pas ne s'exécute pas ; `monitor step`
d'OpenOCD, registres de gdb relus), puis les demandes acquittées (celles que ces pas ont levées
chez les autres), puis les cœurs relancés : gdb n'a plus rien à enjamber.

Arrêts que gdb ne montre pas : pour enjamber un breakpoint (Go d'un seul cœur), évaluer une condition fausse,
finir un Step, gdb arrête le cœur un instant et le relance. Le CTI transmet cet arrêt aux
autres, et personne ne les relancerait. Un arrêt non demandé pendant un Go, sorti du CTI
(CTITRIGOUTSTATUS), est donc d'abord interne (`Session.set_stop_interceptor`) : si un autre
cœur du groupe est arrêté pour de bon dans les `SETTLE` secondes (sa session le dit), l'arrêt
est livré ; sinon la demande est acquittée et le cœur relancé (`resume_internal`). Il a perdu ce
temps-là, et le dit la console.

Les CTI sont dans le domaine de débogage : un reset système ne les remet pas à zéro (RP2350).
Laissés armés, la demande d'arrêt qu'aucune session n'acquitte arrête un cœur dès sa reprise
(et coupe les appels de la ROM faits par OpenOCD sur ce cœur). Ils sont donc désarmés à la
déconnexion (`Session.add_disconnect_hook`), et ceux qu'une session précédente aurait laissés
armés le sont à la connexion (`disarm_stale`).

Validé sur la RP2350 (deux Cortex-M33, un CTI par cœur relié par la matrice) : l'arrêt de
l'un arrête l'autre, dans les deux sens, breakpoint compris (tests/test_board_rp2350.py). QEMU n'a ni table ROM ni CTI : `cti_sync` le dit.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

CTICONTROL = 0x000
CTIINTACK = 0x010
CTIINEN0 = 0x020
CTIOUTEN0 = 0x0A0
CTITRIGINSTATUS = 0x130
CTITRIGOUTSTATUS = 0x134
CTIGATE = 0x140
CTILAR = 0xFB0
UNLOCK = 0xC5ACCE55
CHANNEL = 1 << 0                     # canal 0 de la matrice
CHANNELS = 4                         # canaux de la matrice (CTM)
SETTLE = 0.3                         # s : un autre cœur arrêté pour de bon ? (sondes à 100 ms)
HALT_WAIT = 1.0                      # s : Break de tous, l'arrêt des autres par leur CTI vu


@dataclass
class CtiSync:
    """CTI programmés par session de cœur : {nom du cœur : [adresses]}."""
    ctis: dict[str, list[int]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        done = {k: v for k, v in self.ctis.items() if v}
        if not done:
            return "arrêt synchrone : aucun CTI trouvé" + (f" ({'; '.join(self.notes)})" if self.notes else "")
        parts = [f"{name} : " + ", ".join(f"{a:#010x}" for a in addrs) for name, addrs in done.items()]
        text = "arrêt synchrone par CTI (un canal par cœur) — " + " ; ".join(parts)
        return text + (f" ({'; '.join(self.notes)})" if self.notes else "")


def program(write_u32, base: int, enable: bool = True, index: int = 0, count: int = 1) -> None:
    """Programme le CTI du cœur `index` sur `count` : son arrêt → canal `index` ; les autres
    canaux → sa demande d'arrêt ; `enable` False : coupé."""
    own = CHANNEL << index
    group = (1 << count) - 1
    write_u32(base + CTILAR, UNLOCK)
    write_u32(base + CTICONTROL, 0)
    write_u32(base + CTIINEN0, own if enable else 0)
    write_u32(base + CTIOUTEN0, group & ~own if enable else 0)
    write_u32(base + CTIGATE, group if enable else 0)
    write_u32(base + CTIINTACK, 1)
    if enable:
        write_u32(base + CTICONTROL, 1)


def acknowledge(write_u32, base: int) -> None:
    """Acquitte la demande d'arrêt (avant une reprise)."""
    write_u32(base + CTIINTACK, 1)


def setup(cores, enable: bool = True) -> CtiSync:
    """CTI de chaque session de cœur (`[(nom, session)]`, cibles arrêtées) : trouvés par les
    tables ROM, programmés ; un resume hook acquitte la demande d'arrêt avant chaque reprise."""
    from ..trace.coresight import walk
    out = CtiSync()
    seen = set()
    found = []                               # (nom, session, adresses)
    for name, session in cores:
        if id(session) in seen:              # cœurs d'une même session : mêmes tables ROM
            continue
        seen.add(id(session))
        try:
            comps = walk(session.read_memory)
        except Exception as exc:  # noqa: BLE001 - table illisible : dit
            out.notes.append(f"{name} : tables ROM illisibles ({exc})")
            continue
        addrs = [c.addr for c in comps if c.kind == "CTI"]
        if not comps:
            out.notes.append(f"{name} : pas de table ROM (QEMU n'a ni table ROM ni CTI)")
        elif not addrs:
            out.notes.append(f"{name} : pas de CTI dans les tables ROM")
        found.append((name, session, addrs))
    count = sum(len(a) for _n, _s, a in found)
    if count > CHANNELS:
        out.notes.append(f"{count} CTI : un canal par cœur, {CHANNELS} au plus ; "
                         f"les suivants ne sont pas programmés")
    index = 0
    for name, session, addrs in found:
        kept = []
        for a in addrs:
            if index < CHANNELS:
                program(session.write_u32, a, enable, index, min(count, CHANNELS))
                kept.append(a)
            index += 1
        addrs = kept
        out.ctis[name] = addrs
        hooks = getattr(session, "_cti_hooks", None)
        if hooks is None:
            hooks = session._cti_hooks = []
            session._cti_acked = False
            session.add_resume_hook(lambda s=session: _on_resume(s))
            session.add_disconnect_hook(lambda s=session: _disarm(s))
            if hasattr(session, "set_stop_interceptor"):
                prev = getattr(session, "_intercept", None)
                session.set_stop_interceptor(
                    lambda r, s=session, prev=prev: bool(prev is not None and prev(r))
                    or _intercept(s))
        hooks[:] = addrs if enable else []
    group = [s for _n, s in cores]
    for _n, s in cores:
        s._cti_group = group
    return out


def _intercept(session) -> bool:
    """Thread lecteur : arrêt non demandé pendant un Go ; jugé dans un fil."""
    if not getattr(session, "_cti_hooks", None):
        return False
    threading.Thread(target=_judge, args=(session,), name="cti-sync", daemon=True).start()
    return True


def _judge(session) -> None:
    """Arrêt par la demande du CTI : livré si un autre cœur s'est arrêté pour de bon, sinon
    acquitté et relancé (l'arrêt interne d'un autre cœur, que gdb a déjà relancé)."""
    try:
        by_cti = any(session.read_u32(b + CTITRIGOUTSTATUS) & 1 for b in session._cti_hooks)
    except Exception:  # noqa: BLE001 - illisible : arrêt ordinaire
        by_cti = False
    if not by_cti:
        session.deliver_stop()
        return
    others = [o for o in getattr(session, "_cti_group", ()) if o is not session]
    end = time.monotonic() + SETTLE
    while not any(o.state == "stopped" for o in others):
        if any(getattr(o, "_leaving", False) for o in others):
            break                           # arrêté pour sa déconnexion : pas un arrêt
        if time.monotonic() >= end:
            try:
                for b in session._cti_hooks:
                    acknowledge(session.write_u32, b)
                if hasattr(session, "say"):
                    session.say("arrêt croisé interne (un autre cœur, arrêté un instant par gdb) : "
                                "cœur relancé")
                session.resume_internal()
            except Exception:  # noqa: BLE001 - relance impossible : l'arrêt est montré
                session.deliver_stop()
            return
        time.sleep(0.01)
    if any(getattr(o, "_leaving", False) for o in others):
        try:                                # un cœur qui part ne doit arrêter personne
            for b in session._cti_hooks:
                acknowledge(session.write_u32, b)
            session.resume_internal()
        except Exception:  # noqa: BLE001 - relance impossible : l'arrêt est montré
            session.deliver_stop()
        return
    session.deliver_stop()


def _on_resume(session) -> None:
    """Resume hook : la demande d'arrêt acquittée, sauf si `acknowledge_all` vient de le faire
    (reprise de tous les cœurs)."""
    if session._cti_acked:
        session._cti_acked = False
        return
    for b in session._cti_hooks:
        acknowledge(session.write_u32, b)


def acknowledge_all(sessions) -> None:
    """Avant de relancer plusieurs cœurs l'un après l'autre (Go de tous) : toutes les demandes
    d'arrêt acquittées d'abord. Acquittées à la reprise de chacun, celle d'un cœur relancé plus
    tard effacerait l'arrêt d'un cœur déjà reparti qui s'est arrêté entre-temps (un breakpoint
    atteint en moins d'une milliseconde, mesuré sur la RP2350) : il repartirait seul. Restée
    levée, le cœur s'arrête dès sa reprise, comme il l'aurait fait en marche."""
    for s in sessions:
        bases = getattr(s, "_cti_hooks", None)
        if not bases or s.state != "stopped":
            continue
        for b in bases:
            acknowledge(s.write_u32, b)
        s._cti_acked = True


def step_off_breakpoints(sessions) -> None:
    """Avant un Go de tous les cœurs (puis `acknowledge_all`) : un cœur arrêté sur un de ses
    breakpoints fait son pas par le serveur, pas par gdb (OpenOCD seulement)."""
    from .target import OpenOcdTarget
    for s in sessions:
        if (not getattr(s, "_cti_hooks", None) or s.state != "stopped"
                or not isinstance(getattr(s, "target", None), OpenOcdTarget)):
            continue
        try:
            pc = s.register("pc")
            here = any(b.enabled and b.addr and b.addr.startswith("0x") and int(b.addr, 16) == pc
                       for b in s.breakpoints() if b.expr is None)
            if here:                # sa demande d'arrêt levée, le pas ne ferait rien
                for b in s._cti_hooks:
                    acknowledge(s.write_u32, b)
                s.monitor("step")
                s.cli("flushregs")
        except Exception:  # noqa: BLE001 - gdb l'enjambera lui-même
            pass


def release(core_set, resume: bool) -> None:
    """Fin d'une session à plusieurs cœurs (`CoreSet.close`), avant la déconnexion de chacun :
    tous les cœurs arrêtés (`halt_all` : le premier interrompu, les autres par leur CTI), leurs
    CTI désarmés, puis relancés si `resume` (`--go`) ceux qui tournaient, sans les resume hooks
    (la trace est déjà close). Sans cela, la déconnexion d'un cœur, qui l'arrête pour désarmer
    son CTI, arrête les autres ; la déconnexion de l'un d'eux l'interrompt alors qu'il est déjà
    arrêté, et le serveur applique cette interruption à sa reprise : il reste arrêté (OpenOCD de
    Raspberry Pi, mesuré sur la RP2350 avec `--go`)."""
    sessions = [s for s in core_set.sessions if getattr(s, "_cti_hooks", None)]
    if len(sessions) < 2:
        return
    running = [s for s in sessions if s.state == "running"]
    core_set.halt_all()
    for s in sessions:
        if s.state == "stopped":
            _disarm(s)
    if resume:
        for s in running:
            if s.state == "stopped":
                s.gdb.command("-exec-continue", timeout=10)
                s.state = "running"


def _disarm(session) -> None:
    for base in list(getattr(session, "_cti_hooks", [])):
        program(session.write_u32, base, False)
    session._cti_hooks[:] = []


def armed(read_u32, base: int) -> bool:
    """Le CTI demande-t-il l'arrêt du cœur (GLBEN et une sortie vers EDBGRQ) ?"""
    return bool(read_u32(base + CTICONTROL) & 1 and read_u32(base + CTIOUTEN0) & (1 << CHANNELS) - 1)


def disarm_stale(session, components) -> list[str]:
    """À la connexion : CTI du cœur (tables ROM) laissés armés par une session précédente,
    désarmés ; journal."""
    log = []
    if getattr(session, "_cti_hooks", None):
        return log                          # les nôtres
    for c in components:
        if c.kind != "CTI":
            continue
        try:
            if armed(session.read_u32, c.addr):
                program(session.write_u32, c.addr, False)
                log.append(f"CTI {c.addr:#010x} laissé armé par une session précédente (arrêt "
                           "croisé) : désarmé")
        except Exception:  # noqa: BLE001 - CTI illisible : rien à faire
            continue
    return log
