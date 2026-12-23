"""TrustZone des Cortex-M (ARMv8-M, extension de sécurité) : état courant du cœur, SAU, pile
déroulée à travers les deux mondes (vue Registres, barre d'état, vue Pile, vue Système ;
`gdbtrace.security()`, `gdbtrace.sau()`, `gdbtrace.bt()`).

État courant : DSCSR.CDS (0xE000EE08, bit 16) dit si le cœur est sécurisé. Un serveur qui le
lit à 0 sans le tenir à jour (QEMU 8.2) : `sp` est le pointeur de pile bancaire du monde
courant, comparé à `msp_s`, `psp_s`, `msp_ns`, `psp_ns` (registres que gdb expose pour un cœur
à extension de sécurité). La comparaison passe d'abord ; DSCSR départage.

SAU (0xE000EDD0) : SAU_CTRL (ENABLE, ALLNS), SAU_TYPE.SREGION, SAU_RNR, SAU_RBAR, SAU_RLAR
(NSC, ENABLE). RAZ/WI pour un accès non sécurisé ; la sonde accède au SCS dans l'état courant
du cœur, sauf DSCSR.SBRSELEN = 1 : banc sécurisé choisi par SBRSEL, le SAU se lit alors cœur
arrêté dans le non sécurisé (N6 par ST-LINK_gdbserver) ; DSCSR non écrit (QEMU) : illisible
depuis le non sécurisé, dit. Chaque région se lit en écrivant RNR, remis à sa valeur à la fin ; une
écriture ignorée (QEMU 8.2) ne laisse lisible que la région choisie par le firmware, dit par la
note.

Registres bancaires du SCS (MPU, VTOR, CFSR…) vus par la sonde : le banc de l'état courant du
cœur, sauf DSCSR.SBRSELEN = 1, qui choisit le banc par SBRSEL (`banked_scs`). L'alias non
sécurisé 0xE002xxxx est réservé au logiciel sécurisé : lu à 0 par la sonde de la N6 dans les
deux états, il ne sert que là où DSCSR ne s'écrit pas (QEMU).

Pile : gdb s'arrête au changement de monde.
- Sécurisé appelé par le non sécurisé (SG) : gdb donne le premier cadre non sécurisé (son lr
  a le bit 0 à 0), puis « previous frame inner to this frame » (les deux piles ne sont pas
  ordonnées). La suite se déroule avec les registres de ce cadre et le sp non sécurisé.
- Non sécurisé appelé par le sécurisé (BLXNS) : gdb donne le pseudo-cadre FNC_RETURN
  (0xFEFFFFFF) et ne lit pas la pile sécurisée. Le cadre FNC_RETURN (adresse de retour, RETPSR
  partiel) est en haut de la pile sécurisée du moment de l'appel ; la suite se déroule depuis
  l'adresse de retour. Un ARMv8.1-M (M55, M85) appelle le non sécurisé par une séquence
  en ligne de GCC (`stmdb sp!, {r4-r11}`, `sub sp, #n`, `vlstm`, `clrm`, `blxns`) sans CFI :
  r4-r11 de l'appelant (r7 : pointeur de cadre à -O0) sont repris dans la pile sécurisée et sp
  y est remis comme après la séquence (`_inline_nscall`).
Pour dérouler l'autre côté, les registres du cadre (r0-r12, sp, lr, pc) sont écrits le temps de
demander la pile à gdb, puis remis (`_context`) : gdb n'a pas d'autre moyen de partir d'un
cadre arbitraire. Lecture de la pile sécurisée depuis l'état non sécurisé : refusée sous QEMU
(accès du débogueur dans l'état courant) ; `secure_read` (QEMU : `QemuQmp.read_physical`, le
moniteur lit l'espace physique) la remplace.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable

from .gdb_backend import GdbError

DSCSR = 0xE000EE08
SAU_CTRL = 0xE000EDD0
SAU_TYPE = 0xE000EDD4
SAU_RNR = 0xE000EDD8
SAU_RBAR = 0xE000EDDC
SAU_RLAR = 0xE000EDE0
#: alias non sécurisé du SCS (0xE002E000), pour le logiciel sécurisé : MPU_NS, CFSR_NS… (la
#: sonde de la N6 le lit à 0 : `banked_scs` passe d'abord par DSCSR.SBRSEL)
SCS_NS_OFFSET = 0x20000
DSCSR_SBRSELEN, DSCSR_SBRSEL, DSCSR_CDSKEY = 1, 2, 1 << 17

#: registres bancaires (suffixes _s et _ns), dans l'ordre de la vue Registres
BANKED = ("msp", "psp", "msplim", "psplim", "control", "primask", "basepri", "faultmask")
#: registres écrits le temps de dérouler depuis un autre cadre
CONTEXT = tuple(f"r{i}" for i in range(13)) + ("sp", "lr", "pc")
#: changements de monde suivis au plus dans une pile
MAX_SWITCHES = 8

SAU_NOTE_NS = ("SAU illisible depuis l'état non sécurisé (RAZ : le serveur accède dans l'état "
               "du cœur, DSCSR.SBRSEL non écrit) : arrêter le cœur dans le monde sécurisé")
SAU_NOTE_RNR = ("sélection de région ignorée par le serveur (le gdbstub de QEMU 8.2 n'écrit pas "
                "dans les registres du cœur) : seule la région choisie par le firmware (SAU_RNR) "
                "est décodée")


def is_fnc_return(value: int) -> bool:
    """FNC_RETURN : lr d'un appel non sécurisé fait par BLXNS."""
    return value & 0xFFFFFFFE == 0xFEFFFFFE


def has_security(session) -> bool:
    """Le cœur a l'extension de sécurité (gdb en expose les registres bancaires) ?"""
    try:
        names = {n.lower() for n in session.register_names()}
    except Exception:  # noqa: BLE001 - registres inconnus : pas de TrustZone
        return False
    return "msp_s" in names and "msp_ns" in names


# ====================================================================== état courant
@dataclass
class SecurityState:
    secure: bool | None              # None : indéterminé
    how: str                         # « DSCSR.CDS », « pile : sp = msp_s »…
    handler: bool = False            # IPSR ≠ 0
    sp_name: str = ""                # pointeur de pile en service : msp_s, psp_ns…
    banked: dict[str, int] = field(default_factory=dict)   # msp_s, msp_ns… → valeur

    @property
    def label(self) -> str:
        """« S », « NS » ou « ? » (barre d'état)."""
        return "?" if self.secure is None else ("S" if self.secure else "NS")

    @property
    def world(self) -> str:
        return {None: "indéterminé", True: "sécurisé", False: "non sécurisé"}[self.secure]

    def text(self) -> str:
        mode = "Handler" if self.handler else "Thread"
        sp = f", pile {self.sp_name.upper()}" if self.sp_name else ""
        return f"{self.world}, {mode}{sp} ({self.how})"

    def as_dict(self) -> dict:
        return {"état": self.label, "monde": self.world, "mode": "Handler" if self.handler else "Thread",
                "pile": self.sp_name, "d'après": self.how,
                "registres bancaires": {k: v for k, v in self.banked.items()}}


def stack_name(world: str, handler: bool, control: int) -> str:
    """Pointeur de pile en service dans un monde : MSP en Handler, sinon CONTROL.SPSEL."""
    return ("psp" if not handler and control & 2 else "msp") + ("_s" if world == "S" else "_ns")


def security_state(session, regs: dict[str, int] | None = None) -> SecurityState | None:
    """État de sécurité du cœur arrêté, ou None sans extension de sécurité."""
    if not has_security(session):
        return None
    if regs is None:
        regs = {n.lower(): v for n, v in session.registers()}
    sp = regs.get("sp")
    handler = bool(regs.get("xpsr", 0) & 0x1FF)
    banked = {f"{b}_{w}": regs[f"{b}_{w}"] for b in BANKED for w in ("s", "ns") if f"{b}_{w}" in regs}
    try:
        dscsr = session.read_u32(DSCSR)
    except Exception:  # noqa: BLE001 - DSCSR illisible : la pile seule
        dscsr = None
    s_hits = [n for n in ("msp_s", "psp_s") if regs.get(n) == sp]
    ns_hits = [n for n in ("msp_ns", "psp_ns") if regs.get(n) == sp]
    state = SecurityState(None, "indéterminé", handler, banked=banked)
    if s_hits and not ns_hits:
        state.secure, state.how = True, f"pile : sp = {s_hits[0]}"
    elif ns_hits and not s_hits:
        state.secure, state.how = False, f"pile : sp = {ns_hits[0]}"
    elif dscsr is not None:
        state.secure, state.how = bool(dscsr >> 16 & 1), "DSCSR.CDS"
    if state.secure is not None:
        world = "S" if state.secure else "NS"
        state.sp_name = stack_name(world, handler, regs.get(f"control_{world.lower()}", 0))
    return state


# ====================================================================== SAU
@dataclass
class SauRegion:
    number: int
    enabled: bool
    base: int
    limit: int                       # dernière adresse comprise
    nsc: bool

    @property
    def attribute(self) -> str:
        return "NSC" if self.nsc else "NS"

    def row(self) -> tuple:
        """Ligne de la vue : active, début, fin, taille, attribut."""
        from .mpu import _size_text
        size = _size_text(self.limit - self.base + 1) if self.limit >= self.base else "—"
        return ("oui" if self.enabled else "non", f"{self.base:#010x}", f"{self.limit:#010x}",
                size, self.attribute)

    def as_dict(self) -> dict:
        return {"région": self.number, "active": self.enabled, "début": self.base,
                "fin": self.limit, "attribut": self.attribute}


@dataclass
class SauState:
    ctrl: int
    sregion: int
    regions: list[SauRegion] = field(default_factory=list)
    note: str = ""
    readable: bool = True

    @property
    def enabled(self) -> bool:
        return bool(self.ctrl & 1)

    @property
    def allns(self) -> bool:
        return bool(self.ctrl & 2)

    def summary(self) -> str:
        if not self.readable:
            return f"SAU : {self.note}"
        if self.enabled:
            state = "activé (hors régions : sécurisé)"
        else:
            state = "désactivé : tout " + ("non sécurisé (ALLNS)" if self.allns else "sécurisé")
        text = f"SAU {self.sregion} régions, {state} ; {len(self.regions)} lue(s)"
        return text + (f" — {self.note}" if self.note else "")

    def attribution(self, addr: int) -> str | None:
        """« S », « NS » ou « NSC » d'après le SAU seul (l'IDAU de la puce peut rendre une
        adresse plus sécurisée) ; None si les régions lues ne suffisent pas."""
        if not self.readable:
            return None
        if not self.enabled:
            return "NS" if self.allns else "S"
        hits = [r for r in self.regions if r.enabled and r.base <= addr <= r.limit]
        if len(hits) > 1:
            return "S"                   # recouvrement : sécurisé (ARMv8-M)
        if hits:
            return hits[0].attribute
        return "S" if len(self.regions) >= self.sregion else None

    def as_dict(self) -> dict:
        return {"activé": self.enabled, "ALLNS": self.allns, "régions": self.sregion,
                "lues": [r.as_dict() for r in self.regions], "note": self.note}


def decode_sau(number: int, rbar: int, rlar: int) -> SauRegion:
    return SauRegion(number, bool(rlar & 1), rbar & 0xFFFFFFE0, rlar & 0xFFFFFFE0 | 0x1F,
                     bool(rlar >> 1 & 1))


def read_sau(read_u32: Callable[[int], int], write_u32: Callable[[int, int], None] | None,
             secure: bool | None = True) -> SauState:
    """SAU de la cible arrêtée. `secure` False : cœur dans l'état non sécurisé ; lu quand même
    (sonde à débogage sécurisé), illisible si tout vaut 0 (RAZ : accès dans l'état du cœur)."""
    stype, ctrl = read_u32(SAU_TYPE), read_u32(SAU_CTRL)
    if secure is False and not stype and not ctrl:
        return SauState(0, 0, note=SAU_NOTE_NS, readable=False)
    sregion = stype & 0xFF
    state = SauState(ctrl, sregion)
    if sregion == 0:
        if not ctrl:
            state.note = "pas de région (SAU_TYPE.SREGION = 0) : attribution par l'IDAU seule"
        return state
    rnr0 = read_u32(SAU_RNR) & 0xFF
    selectable = write_u32 is not None
    if selectable:
        probe = 1 if rnr0 != 1 and sregion > 1 else 0
        try:
            write_u32(SAU_RNR, probe)
            selectable = (read_u32(SAU_RNR) & 0xFF) == probe
        except Exception:  # noqa: BLE001 - écriture refusée
            selectable = False
    try:
        if selectable:
            for n in range(sregion):
                write_u32(SAU_RNR, n)
                state.regions.append(decode_sau(n, read_u32(SAU_RBAR), read_u32(SAU_RLAR)))
        else:
            if rnr0 < sregion:
                state.regions = [decode_sau(rnr0, read_u32(SAU_RBAR), read_u32(SAU_RLAR))]
            state.note = SAU_NOTE_RNR if write_u32 is not None else "sélection de région non demandée"
    finally:
        if selectable:
            try:
                write_u32(SAU_RNR, rnr0)
            except Exception:  # noqa: BLE001
                pass
    return state


def session_sau(session, state: SecurityState | None = None) -> SauState:
    """SAU vu par la sonde ; cœur arrêté dans le non sécurisé, par le banc sécurisé du SCS
    (DSCSR.SBRSEL) si le serveur l'écrit, sinon lu tel quel (RAZ : illisible, dit)."""
    state = state or security_state(session)
    secure = None if state is None else state.secure
    if secure is False:
        try:
            with banked_scs(session, "S", state):
                return read_sau(session.read_u32, session.write_u32, True)
        except ValueError:      # DSCSR non écrit : accès dans l'état du cœur
            pass
    return read_sau(session.read_u32, session.write_u32, secure)


# ====================================================================== registres bancaires du SCS
@contextmanager
def banked_scs(session, world: str, state: SecurityState | None = None):
    """Le temps du bloc, les registres bancaires du SCS (MPU, VTOR, CFSR…) de `world` (« S » ou
    « NS ») tels que la sonde les voit : rend le décalage à ajouter à leur adresse, 0 ou l'alias
    non sécurisé (`SCS_NS_OFFSET`). DSCSR.SBRSELEN / SBRSEL si le serveur l'écrit (relu), remis
    ensuite ; sinon le banc de l'état courant, ou l'alias depuis l'état sécurisé (QEMU). Lève
    ValueError si le banc demandé est inaccessible (cœur non sécurisé, banc sécurisé)."""
    state = state or security_state(session)
    current = None if state is None else ("S" if state.secure else "NS")
    try:
        dscsr = session.read_u32(DSCSR)
    except Exception:  # noqa: BLE001 - DSCSR illisible : alias ou banc courant
        dscsr = None
    chosen = False
    if dscsr is not None:
        want = DSCSR_SBRSELEN | (DSCSR_SBRSEL if world == "S" else 0)
        try:
            session.write_u32(DSCSR, DSCSR_CDSKEY | want)     # CDSKEY : CDS inchangé
            chosen = session.read_u32(DSCSR) & 3 == want
        except Exception:  # noqa: BLE001 - écriture refusée : alias ou banc courant
            chosen = False
    try:
        if chosen or world == current:
            yield 0
        elif world == "NS" and current == "S":
            yield SCS_NS_OFFSET
        else:
            raise ValueError("registres sécurisés du SCS : inaccessibles cœur arrêté dans le "
                             "monde non sécurisé (DSCSR.SBRSEL non écrit par le serveur)")
    finally:
        if chosen:
            try:
                session.write_u32(DSCSR, DSCSR_CDSKEY | (dscsr & 3))
            except Exception:  # noqa: BLE001 - laissé tel quel : dit par aucune vue
                pass


# ====================================================================== pile des deux mondes
@dataclass
class WorldFrame:
    """Cadre de pile et son monde : « S », « NS », ou None (inconnu)."""
    frame: object                    # session.Frame
    world: str | None
    note: str = ""                   # changement de monde, pile illisible…
    fnc_return: int | None = None    # appelant sécurisé d'un BLXNS : adresse du cadre FNC_RETURN

    def as_dict(self) -> dict:
        f = self.frame
        return {"pc": f.pc, "fonction": f.func, "fichier": f.file, "ligne": f.line,
                "monde": self.world, "note": self.note}


def _thread(session) -> str | None:
    try:
        return session.gdb.command("-thread-info").get("current-thread-id")
    except Exception:  # noqa: BLE001 - serveur sans threads
        return None


def _numbers(session) -> dict[str, int]:
    return {n.lower(): i for i, n in enumerate(session.register_names()) if n}


def _frame_regs(session, thread: str | None, level: int, names) -> dict[str, int]:
    """Registres déroulés par gdb pour le cadre `level`."""
    nums = _numbers(session)
    wanted = [nums[n] for n in names if n in nums]
    opts = f"--thread {thread} --frame {level} " if thread else ""
    res = session.gdb.command(f"-data-list-register-values {opts}x {' '.join(map(str, wanted))}")
    back = {i: n for n, i in nums.items()}
    out = {}
    for v in res.get("register-values", []):
        try:
            out[back[int(v["number"])]] = int(v["value"], 16)
        except (KeyError, ValueError):
            continue
    return out


@contextmanager
def _context(session, regs: dict[str, int]):
    """Registres du cœur remplacés le temps du bloc (pile demandée à gdb depuis un autre
    cadre), puis remis à leur valeur."""
    current = {n.lower(): v for n, v in session.registers()}
    written: dict[str, int] = {}
    try:
        for name in CONTEXT:
            if name in regs and regs[name] != current.get(name):
                written[name] = current[name]
                session.write_register(name, regs[name])
        yield
    finally:
        errors = []
        for name, value in written.items():
            try:
                session.write_register(name, value)
            except Exception as exc:  # noqa: BLE001 - dit plus bas, les autres sont remis
                errors.append(f"{name} : {exc}")
        if errors:
            raise RuntimeError("registres non remis après le déroulement : " + "; ".join(errors))


def _magic_exception(f) -> bool:
    return f.pc & 0xFF000000 == 0xFF000000 or (
        (f.func or "").startswith("<signal handler") and not is_fnc_return(f.pc))


def world_backtrace(session, state: SecurityState | None = None,
                    secure_read: Callable[[int, int], bytes] | None = None,
                    max_frames: int = 64) -> list[WorldFrame]:
    """Pile complète d'un cœur TrustZone, chaque cadre avec son monde ; la pile de gdb telle
    quelle (monde inconnu) sans extension de sécurité."""
    frames = session.backtrace()
    if state is None:
        state = security_state(session)
    if state is None or state.secure is None:
        return [WorldFrame(f, None) for f in frames]
    thread = _thread(session)
    cur = {n.lower(): v for n, v in session.registers()}
    out: list[WorldFrame] = []
    world = "S" if state.secure else "NS"
    pending_secure_sp: int | None = None      # haut de la pile sécurisée à l'appel non sécurisé
    handler_sp: int | None = None             # MSP_S à l'entrée d'un gestionnaire sécurisé pris du NS
    ctx: dict[str, int] | None = None         # None : registres réels
    skip_first = False
    first_note = ""
    first_at: int | None = None               # cadre FNC_RETURN du premier cadre du tour suivant
    only_first = False
    for _round in range(MAX_SWITCHES + 1):
        nxt = None
        if only_first and ctx is None:
            break
        cm = _context(session, ctx) if ctx is not None else _nullcontext()
        with cm:
            seg = frames
            if ctx is not None:
                try:
                    seg = session.backtrace()
                except Exception:  # noqa: BLE001 - pile de l'autre monde illisible : son 1er cadre
                    seg = [session.frame()]
                    if not skip_first:
                        first_note += " ; pile illisible au-delà"
            for i, f in enumerate(seg):
                if i == 0 and skip_first:
                    continue
                if i == 0 and first_note:
                    out.append(WorldFrame(f, world, first_note.lstrip(" ;"), first_at))
                    first_at = None
                    if only_first:
                        break
                    continue
                if len(out) >= max_frames:
                    break
                if is_fnc_return(f.pc):
                    out.append(WorldFrame(f, world, "retour vers le monde sécurisé (FNC_RETURN)"))
                    nxt, by_gdb, at = _secure_caller(session, thread, i, cur, pending_secure_sp,
                                                     secure_read, out, handler_sp)
                    pending_secure_sp = None
                    if nxt is not None:
                        world = "S"
                        first_note = f"appelant sécurisé (cadre FNC_RETURN à {at:#010x})"
                        first_at = at
                        if not by_gdb:          # gdb ne lit pas la pile sécurisée : ce cadre seul
                            only_first = True
                            first_note += (" ; pile sécurisée lue hors de gdb, non déroulée "
                                           "au-delà depuis l'état non sécurisé")
                    break
                if _magic_exception(f):
                    out.append(WorldFrame(f, world, "exception"))
                    try:
                        pseudo = _frame_regs(session, thread, i, ("pc", "sp"))
                    except Exception:  # noqa: BLE001 - EXC_RETURN illisible : monde inchangé
                        pseudo = {}
                    exc = pseudo.get("pc", f.pc)
                    if exc & 0xFF000000 == 0xFF000000:
                        if world == "S" and not exc >> 6 & 1 and "sp" in pseudo:
                            # gestionnaire sécurisé qui a interrompu le NS : son cadre est sur
                            # MSP_S ; le sp du pseudo-cadre est MSP_S à l'entrée, celui que le
                            # monde NS a laissé (cadre FNC_RETURN d'un appel BLXNS en Thread)
                            handler_sp = pseudo["sp"]
                        world = "S" if exc >> 6 & 1 else "NS"     # EXC_RETURN.S
                    continue
                if world == "S" and i >= 1:
                    try:
                        lr = _frame_regs(session, thread, i, ("lr",)).get("lr")
                    except Exception:  # noqa: BLE001
                        lr = None
                    if lr and not lr & 1 and lr & 0xFE000000 != 0xFE000000:
                        # appel reçu du monde non sécurisé : ce cadre et la suite sont NS
                        out.append(WorldFrame(f, "NS", "appel depuis le monde non sécurisé (SG)"))
                        regs = _frame_regs(session, thread, i, CONTEXT + ("xpsr",))
                        pending_secure_sp = regs.get("sp")
                        handler = bool(regs.get("xpsr", cur.get("xpsr", 0)) & 0x1FF)
                        regs["sp"] = cur.get(stack_name("NS", handler, cur.get("control_ns", 0)),
                                             cur.get("msp_ns"))
                        nxt = regs
                        world = "NS"
                        break
                out.append(WorldFrame(f, world))
        if nxt is None or len(out) >= max_frames or (only_first and ctx is not None):
            break
        ctx, skip_first = nxt, world == "NS"
        if skip_first:
            first_note = ""
    return out


class _nullcontext:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _secure_caller(session, thread, level, cur, pending_secure_sp, secure_read, out,
                   handler_sp=None):
    """Pseudo-cadre FNC_RETURN au niveau `level` : (registres du cadre sécurisé appelant, lus
    par gdb ?, adresse du cadre FNC_RETURN), ou (None, False, None) : pile sécurisée illisible ou cadre FNC_RETURN introuvable, dit
    par une note. `handler_sp` : MSP_S à l'entrée du gestionnaire sécurisé qui a interrompu le
    non sécurisé (le MSP_S courant porte en plus le cadre du gestionnaire)."""
    regs = _frame_regs(session, thread, level, CONTEXT + ("xpsr",))
    if pending_secure_sp is not None:
        sp = pending_secure_sp
    else:
        above = _frame_regs(session, thread, level - 1, ("xpsr",)) if level else {}
        handler = bool(above.get("xpsr", cur.get("xpsr", 0)) & 0x1FF)
        name = stack_name("S", handler, cur.get("control_s", 0))
        sp = handler_sp if name == "msp_s" and handler_sp is not None else \
            cur.get(name, cur.get("msp_s", 0))
    by_gdb = True
    try:
        data = session.read_memory(sp, 8)
    except Exception:  # noqa: BLE001 - mémoire sécurisée refusée dans l'état non sécurisé
        data = b""
    if len(data) < 8 and secure_read is not None:
        by_gdb = False
        try:
            data = secure_read(sp, 8)
        except Exception:  # noqa: BLE001
            data = b""
    if len(data) < 8:
        out[-1].note += f" ; pile sécurisée illisible depuis l'état non sécurisé ({sp:#010x})"
        return None, False, None
    ret = int.from_bytes(data[:4], "little")
    read = session.read_memory if by_gdb else secure_read
    call = None
    if in_code(session, (ret & ~1) - 2):
        try:
            call = int.from_bytes(read((ret & ~1) - 2, 2), "little")
        except Exception:  # noqa: BLE001 - code illisible : pas un retour d'appel
            call = None
    if call is None or call & 0xFF87 != 0x4784:
        # un retour FNC_RETURN suit toujours un BLXNS : sinon la pile sécurisée n'est pas celle
        # de l'appel, et gdb déroulerait n'importe quoi (lectures à des adresses quelconques,
        # qui ont bloqué le bus d'une STM32N6)
        out[-1].note += f" ; cadre FNC_RETURN introuvable à {sp:#010x} (pas de BLXNS avant {ret:#010x})"
        return None, False, None
    regs.update(pc=ret & ~1, sp=sp + 8)
    saved = _inline_nscall(read, ret & ~1, sp + 8)
    if saved:
        regs.update(saved)
    return regs, by_gdb, sp


#: sections exécutables des ELF d'une session : [(début, fin, octets, nom)], par fichiers
_CODE: dict[tuple, list[tuple[int, int, bytes, str]]] = {}


def _code_key(session) -> tuple | None:
    """Clé des ELF de la session (chemin, décalage, date), ou None sans ELF lisible."""
    import os
    elf = getattr(session, "elf", None)
    files = [(elf, 0)] + [tuple(e) for e in getattr(session, "extra_symbols", ())]
    files = [(p, o) for p, o in files if isinstance(p, str) and os.path.isfile(p)]
    return tuple((p, o, os.path.getmtime(p)) for p, o in files) or None


def _elf_code(session) -> list[tuple[int, int, bytes, str]] | None:
    """Sections exécutables des ELF de la session (programme et symboles ajoutés, à leur
    décalage), ou None sans ELF lisible."""
    key = _code_key(session)
    if key is None:
        return None
    sections = _CODE.get(key)
    if sections is None:
        from elftools.elf.elffile import ELFFile
        sections = []
        for p, o, _t in key:
            try:
                with open(p, "rb") as fh:
                    for sec in ELFFile(fh).iter_sections():
                        if sec["sh_flags"] & 0x4 and sec["sh_size"]:      # SHF_EXECINSTR
                            lo = sec["sh_addr"] + (o or 0)
                            data = sec.data() if sec["sh_type"] != "SHT_NOBITS" else b""
                            sections.append((lo, lo + sec["sh_size"], data, sec.name))
            except Exception:  # noqa: BLE001 - ELF illisible : ignoré
                continue
        _CODE[key] = sections
    return sections


def in_code(session, addr: int) -> bool:
    """`addr` est-elle dans une section exécutable des ELF de la session (programme et symboles
    ajoutés) ? Sans ELF lisible : oui (rien pour en juger). Une adresse de retour prise dans une
    pile mal située ne doit jamais être lue telle quelle : sur une STM32N6, la lecture d'une
    adresse sans mémoire par la sonde a bloqué le port d'accès du cœur jusqu'à une coupure."""
    sections = _elf_code(session)
    return not sections or any(lo <= addr < hi for lo, hi, _d, _n in sections)


def code_bytes(session, addr: int, n: int) -> bytes | None:
    """`n` octets de code à `addr`, lus dans les ELF (jamais sur la cible : le veneer d'une zone
    NSC est illisible depuis le non sécurisé sous QEMU), ou None hors de leur code."""
    for lo, hi, data, _name in _elf_code(session) or ():
        if lo <= addr and addr + n <= hi and addr + n - lo <= len(data):
            return data[addr - lo:addr - lo + n]
    return None


# ====================================================================== pas à travers les mondes
#: assistant de libgcc par lequel GCC appelle le non sécurisé en ARMv8.0-M (adresse dans r4)
NS_CALL_HELPER = "__gnu_cmse_nonsecure_call"
_BLXNS = re.compile(rb"[\x84\x8c\x94\x9c\xa4\xac\xb4\xbc\xc4\xcc\xd4\xdc\xe4\xec\xf4\xfc]\x47")
_CROSSES: dict[tuple, bool] = {}


def crosses_worlds(session) -> bool:
    """Le code des ELF de la session change-t-il de monde : veneers SG (`.gnu.sgstubs`) ou une
    instruction BLXNS ? Lu une fois par jeu de sections : sinon Step et Step.Over restent ceux de
    gdb, sans requête de plus. Sans ELF lisible : oui."""
    sections = _elf_code(session)
    if not sections:
        return True
    key = _code_key(session)
    if key not in _CROSSES:
        _CROSSES[key] = any(
            name == ".gnu.sgstubs" or any(m.start() % 2 == 0 for m in _BLXNS.finditer(data))
            for _lo, _hi, data, name in sections)
    return _CROSSES[key]


def _halfwords(data: bytes) -> list[int]:
    return [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data) - 1, 2)]


def branch_target(addr: int, hw1: int, hw2: int) -> int | None:
    """Destination de B.W (T4) à `addr`, ou None si ce n'en est pas un."""
    if hw1 & 0xF800 != 0xF000 or hw2 & 0xD000 != 0x9000:
        return None
    s = hw1 >> 10 & 1
    i1 = ~(hw2 >> 13 & 1 ^ s) & 1
    i2 = ~(hw2 >> 11 & 1 ^ s) & 1
    imm = s << 24 | i1 << 23 | i2 << 22 | (hw1 & 0x3FF) << 12 | (hw2 & 0x7FF) << 1
    if s:
        imm -= 1 << 25
    return (addr + 4 + imm) & 0xFFFFFFFF


def entry_behind(session, target: int) -> int | None:
    """Fonction d'entrée sécurisée qu'atteint un appel à `target` : à travers les stubs de
    l'éditeur de liens (`ldr.w pc, [pc, #n]` : appel lointain ; `b.w`), jusqu'au veneer (SG,
    puis B.W vers `__acle_se_…`) ; None si l'appel n'y mène pas. Code lu dans les ELF."""
    for _hop in range(4):
        target &= ~1
        code = code_bytes(session, target, 8)
        if code is None:
            return None
        hw1, hw2, hw3, hw4 = _halfwords(code)
        if hw1 == hw2 == 0xE97F:                             # SG
            return branch_target(target + 4, hw3, hw4)
        if hw1 in (0xF85F, 0xF8DF) and hw2 & 0xF000 == 0xF000:   # ldr.w pc, [pc, #±imm]
            base = (target + 4) & ~3
            lit = base + (hw2 & 0xFFF) if hw1 == 0xF8DF else base - (hw2 & 0xFFF)
            word = code_bytes(session, lit, 4)
            if word is None:
                return None
            target = int.from_bytes(word, "little")
            continue
        nxt = branch_target(target, hw1, hw2)
        if nxt is None:
            return None
        target = nxt
    return None


_LINE = re.compile(r"starts at address (0x[0-9a-fA-F]+).*?and ends at (0x[0-9a-fA-F]+)", re.S)
_CALL = re.compile(r"^(blx?)\s+(0x[0-9a-fA-F]+)")
_REG_CALL = re.compile(r"^blx\s+(r\d+|ip|fp|sl|sb|lr)\b")
_REG_ALIAS = {"ip": "r12", "fp": "r11", "sl": "r10", "sb": "r9"}


def line_range(session, pc: int) -> tuple[int, int] | None:
    """Adresses [début, fin) de la ligne source qui contient `pc` (gdb : `info line`)."""
    m = _LINE.search(session.cli(f"info line *{pc:#x}") or "")
    return (int(m.group(1), 16), int(m.group(2), 16)) if m else None


def _line_insns(session, pc: int) -> list[dict]:
    rng = line_range(session, pc)
    if rng is None or rng[1] <= pc:
        return []
    return session.disassemble(pc, rng[1])


def after_prologue(session, entry: int) -> int:
    """Première adresse après le prologue de la fonction qui commence à `entry` : fin de sa
    première ligne, là où gdb pose un breakpoint sur la fonction (gdb ne saute pas le prologue
    d'une fonction d'entrée sécurisée : son lieu est l'adresse du symbole)."""
    rng = line_range(session, entry)
    return rng[1] if rng and rng[0] == entry and rng[1] > entry else entry


def entry_calls(session, pc: int) -> list[int]:
    """Fonctions d'entrée sécurisées qu'appelle le reste de la ligne courante (bl / blx d'une
    adresse ; les appels par registre : `register_calls`), par leur adresse après le prologue."""
    out = []
    for ins in _line_insns(session, pc):
        m = _CALL.match(ins.get("inst", ""))
        if m:
            entry = entry_behind(session, int(m.group(2), 16))
            if entry is not None:
                post = after_prologue(session, entry)
                if post not in out:
                    out.append(post)
    return out


def register_calls(session, pc: int) -> dict[int, str]:
    """Appels par registre (`blx rN`) du reste de la ligne courante : {adresse : registre}."""
    out = {}
    for ins in _line_insns(session, pc):
        m = _REG_CALL.match(ins.get("inst", ""))
        if m:
            out[ins["address"]] = _REG_ALIAS.get(m.group(1), m.group(1))
    return out


def _entry_in(session, reg: str) -> int | None:
    """Fonction d'entrée sécurisée (adresse après le prologue) qu'appelle `blx reg`, ou None."""
    entry = entry_behind(session, session.register(reg))
    return after_prologue(session, entry) if entry is not None else None


def calls_nonsecure(session, pc: int) -> bool:
    """Le reste de la ligne courante appelle-t-il le non sécurisé (BLXNS, ou l'assistant de
    libgcc) ?"""
    for ins in _line_insns(session, pc):
        text = ins.get("inst", "")
        if text.startswith("blxns") or (text.startswith("bl") and f"<{NS_CALL_HELPER}" in text):
            return True
    return False


def nonsecure_return(session, state: SecurityState | None = None) -> tuple[int, int] | None:
    """Arrêté dans une fonction non sécurisée appelée par le sécurisé (pour gdb, son appelant
    est le pseudo-cadre FNC_RETURN : il ne la relie pas au sécurisé) : (adresse de retour dans
    l'appelant sécurisé, sp sécurisé à ce retour), lues dans le cadre FNC_RETURN ; None si
    l'appelant n'est pas le pseudo-cadre FNC_RETURN. LookupError s'il l'est mais que le cadre
    FNC_RETURN ne se lit pas (la note de la pile dit pourquoi)."""
    state = state or security_state(session)
    if state is None or state.secure is not False:
        return None
    frames = session.backtrace()
    if len(frames) < 2 or not is_fnc_return(frames[1].pc):
        return None
    reader = getattr(session, "secure_reader", None)
    wfs = world_backtrace(session, state, secure_read=reader() if callable(reader) else None,
                          max_frames=4)
    for w in wfs:
        if w.fnc_return is not None:
            return w.frame.pc, w.fnc_return + 8
    notes = "; ".join(w.note for w in wfs if w.note)
    raise LookupError(f"appelant sécurisé introuvable derrière FNC_RETURN ({notes})")


def world_step(session, kind: str) -> bool:
    """Pas qui traverse un changement de monde, là où gdb se trompe (`Session.step`,
    `step_over`, `step_out`) ; rend faux si le pas ordinaire de gdb convient.

    - Step depuis le non sécurisé sur l'appel d'une fonction d'entrée : gdb l'enjambe (stub
      et veneer sans ligne) ; breakpoints masqués après le prologue des fonctions d'entrée
      appelées par la ligne, un arrêt sur l'un d'eux finit le pas. Appel par registre
      (`blx rN`) : breakpoint masqué sur le blx, le registre y dit la fonction appelée.
    - Step depuis le sécurisé sur un appel du non sécurisé par l'assistant de libgcc
      (ARMv8.0-M) : gdb s'arrête dans l'assistant ; Go jusqu'après le prologue de la fonction
      non sécurisée (r4).
    - Step.Over depuis le sécurisé sur un appel BLXNS : gdb s'arrête dans la fonction non
      sécurisée (son appelant est le pseudo-cadre FNC_RETURN) ; Go jusqu'au retour dans le
      sécurisé (cadre FNC_RETURN, sp au retour), puis la fin de la ligne.
    - Finish depuis une fonction non sécurisée appelée par le sécurisé : gdb ne trouve pas son
      appelant (QEMU : refus ; la sonde : la cible repart sans fin) ; Go jusqu'au retour, puis,
      arrivé dans l'assistant de libgcc, Finish jusqu'à l'appelant. Cadre FNC_RETURN illisible :
      refus dit (GdbError), jamais le Finish de gdb."""
    try:
        if kind != "step_out" and not crosses_worlds(session):
            return False
        if kind == "step_out" and not _caller_is_fnc_return(session):
            return False                        # une seule requête : l'appelant de gdb
        state = security_state(session)
        if state is None or state.secure is None:
            return False
        pc = session.register("pc")
        if kind == "step" and state.secure is False:
            targets = entry_calls(session, pc)
            sites = register_calls(session, pc)
            if pc in sites:                     # registre déjà connu : arrêté sur le blx
                post = _entry_in(session, sites.pop(pc))
                if post is not None and post not in targets:
                    targets.append(post)
            if not targets and not sites:
                return False
            after = (lambda s_, rec, hit: _at_register_call(s_, sites, rec, hit)) if sites else None
            plan = ("-exec-step", after, [(t, None) for t in targets] + [(a, None) for a in sites])
        elif kind in ("step", "step_over") and state.secure:
            if not calls_nonsecure(session, pc):
                return False
            plan = ("-exec-step" if kind == "step" else "-exec-next",
                    _into_nonsecure if kind == "step" else _over_nonsecure, [])
        elif kind == "step_out" and state.secure is False:
            ret = nonsecure_return(session, state)
            if ret is None:
                return False
            plan = None
        else:
            return False
    except LookupError as e:
        # le Finish de gdb ne reviendrait pas (la sonde : la cible repart sans fin)
        raise GdbError(f"Finish impossible : {e}") from None
    except Exception:  # noqa: BLE001 - analyse impossible : le pas ordinaire de gdb
        return False
    if plan is None:
        addr, sp = ret
        session.run_to(addr, condition=f"$sp == {sp:#x}", then=lambda: _out_of_helper(session),
                       reason="function-finished")
        return True
    first, after, breaks = plan
    session.chain(first, after=(lambda rec, hit: after(session, rec, hit)) if after else None,
                  breaks=breaks)
    return True


def _caller_is_fnc_return(session) -> bool:
    """L'appelant que gdb donne à la frame courante est-il le pseudo-cadre FNC_RETURN ?"""
    stack = session.gdb.command("-stack-list-frames 1 1").get("stack", [])
    for item in stack:
        f = item.get("frame", item) if isinstance(item, dict) else {}
        try:
            return is_fnc_return(int(f.get("addr", "0"), 16))
        except ValueError:
            return False
    return False


def _in_helper(session) -> bool:
    try:
        return session.frame().func == NS_CALL_HELPER
    except Exception:  # noqa: BLE001
        return False


def _out_of_helper(session) -> str | None:
    """Arrivé au retour d'un appel non sécurisé : dans l'assistant de libgcc, Finish jusqu'à
    l'appelant sécurisé ; sinon (BLXNS en ligne) l'arrêt est là."""
    return "-exec-finish" if _in_helper(session) else None


def _function_start(session, pc: int) -> bool:
    """`pc` est-il la première adresse d'une fonction (gdb : `info symbol` sans décalage) ?"""
    out = session.cli(f"info symbol {pc:#x}") or ""
    return " in section " in out and " + " not in out.split(" in section ")[0]


def _at_register_call(session, sites: dict[int, str], rec: dict, hit: bool):
    """Step depuis le non sécurisé, arrêté sur un `blx rN` de la ligne : le registre dit si
    l'appel va à une fonction d'entrée (breakpoint masqué après son prologue) ; le Step
    continue. Arrêté sur une fonction d'entrée : le pas est fini."""
    if not hit:
        return None
    reg = sites.get(session.register("pc"))
    if reg is None:
        return None
    post = _entry_in(session, reg)
    return "-exec-step", ((post, None) if post is not None else None)


def _into_nonsecure(session, rec: dict, hit: bool):
    """Step depuis le sécurisé : arrêté dans l'assistant de libgcc (ARMv8.0-M), la fonction non
    sécurisée est dans r4 : Go jusqu'après son prologue ; arrêté à la première adresse de la
    fonction non sécurisée (BLXNS en ligne : gdb n'y voit pas un appel), de même."""
    if hit or rec.get("reason") != "end-stepping-range":
        return None
    if _in_helper(session):
        target = session.register("r4") & ~1
    else:
        pc = session.register("pc")
        state = security_state(session)
        if state is None or state.secure is not False or not _function_start(session, pc):
            return None
        target = pc
    post = after_prologue(session, target)
    return ("-exec-continue", (post, None)) if post != target or _in_helper(session) else None


def _over_nonsecure(session, rec: dict, hit: bool):
    """Step.Over depuis le sécurisé : arrivé au retour dans le sécurisé, finir la ligne ;
    arrêté dans la fonction non sécurisée appelée, Go jusqu'au retour."""
    if hit:
        return "-exec-next", None
    if rec.get("reason") != "end-stepping-range":
        return None                             # breakpoint, faute… : l'arrêt est là
    ret = nonsecure_return(session)
    if ret is None:
        return None
    addr, sp = ret
    return "-exec-continue", (addr, f"$sp == {sp:#x}")


def _inline_nscall(read, ret: int, sp: int) -> dict[str, int] | None:
    """Appel non sécurisé en ligne (GCC, ARMv8.1-M) qui revient à `ret`, pile sécurisée `sp`
    juste après le cadre FNC_RETURN : `stmdb sp!, {liste}`, `sub sp, #n` (facultatif), puis
    seulement `vlstm sp` / `clrm` avant `blxns`. Rend les registres de la liste repris dans la
    pile et sp comme après la séquence, ou None (autre code : `__gnu_cmse_nonsecure_call` de
    l'ARMv8.0-M a sa CFI, gdb le déroule)."""
    try:
        code = read(ret - 40, 40)
    except Exception:  # noqa: BLE001 - code illisible : pas de reprise
        return None
    if len(code) < 40:
        return None
    hw = [int.from_bytes(code[i:i + 2], "little") for i in range(0, 40, 2)]
    if hw[-1] & 0xFF87 != 0x4784:                       # blxns rN
        return None
    for start in range(len(hw) - 3, -1, -1):
        if hw[start] != 0xE92D or hw[start + 1] & 0xA000:   # stmdb sp!, {…} sans sp ni pc
            continue
        regs, i, sub = hw[start + 1], start + 2, 0
        while i < len(hw) - 1:
            h = hw[i]
            if h & 0xFF80 == 0xB080:                    # sub sp, #imm7*4
                sub += (h & 0x7F) * 4
                i += 1
            elif (h, hw[i + 1] if i + 1 < len(hw) else None) == (0xEC2D, 0x0A00):   # vlstm sp
                i += 2
            elif h == 0xE89F:                           # clrm {…}
                i += 2
            else:
                break
        if i != len(hw) - 1:
            continue
        names = [f"r{n}" for n in range(13) if regs >> n & 1]
        if not names:
            return None
        try:
            words = read(sp + sub, 4 * len(names))
        except Exception:  # noqa: BLE001
            return None
        if len(words) < 4 * len(names):
            return None
        out = {n: int.from_bytes(words[4 * k:4 * k + 4], "little") for k, n in enumerate(names)}
        out["sp"] = sp + sub + 4 * len(names)
        return out
    return None
