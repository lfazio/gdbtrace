"""Port de trace parallèle d'une RP2350 capturé par une sonde debugprobe (RP2350-Zero).

Le TPIU de la RP2350 sort un port de 4 bits en DDR sur GPIO 1 (TRACECLK, clk_sys / 2) et
GPIO 2 à 5 (TRACEDATA 0 à 3), sans broche TRACECTL ; sur 1 ou 2 bits (`--etm-width`), seules
les premières broches de données portent la trace. Une seconde RP2350-Zero, sonde CMSIS-DAP
(fork de debugprobe, branche `feature/tpiu-capture`), échantillonne ces broches (GPIO 7 :
TRACECLK, GPIO 8 à 11 : TRACEDATA) par une machine d'état PIO à chaque front de l'horloge, dans
un anneau de 256 Ko en RAM, et le sert par sa propre interface USB (« Trace capture », classe
vendeur, sous-classe 0x54) : OpenOCD garde l'interface CMSIS-DAP, GdbTrace lit celle-ci par
pyusb (dépendance optionnelle).

- Sans TRACECTL, le TPIU est en mode continu (FFCR.EnFCont) : au repos, cible arrêtée comprise,
  il remplit le port de demi-synchros FF 7F (mesuré ; synchros complètes FF FF FF 7F entre les
  trames, toutes les FSCR trames). En mode normal, les broches de données restent
  figées au repos (TRACEDATA0 à 1, les autres à 0) : rien ne sépare le repos des trames. Le TPIU
  de la RP2350 n'accepte EnFCont que formateur arrêté (FFCR.StopFl, vidage, FFSR.FtStopped) ;
  écrit en marche, le bit est ignoré (FFCR relu à 0x11). À 12 Mo/s (cible à 24 MHz), l'anneau ne
  garderait que les 20 dernières ms, et une seconde d'arrêt avant la lecture n'y laisserait que
  du repos. La sonde travaille donc « en compressé » : sa machine d'état attend d'abord le mot de
  repos (tel que le calibrage l'a trouvé) pour que ses mots tombent sur ceux du TPIU, puis
  échantillonne sans rien d'autre ; une seconde machine d'état jette les mots de repos, qui ne
  portent rien. Un mot de trace n'est jamais égal au mot de repos (il aurait un octet pair 0xFF :
  ID de trace 0x7F, réservé). L'anneau garde ainsi les 256 derniers Ko de trace, quelle que soit
  la durée de l'arrêt.
- Le mode continu glisse aussi des demi-synchros entre deux demi-mots quelconques, au milieu
  d'une trame (mesuré : un millier en 20 ms) : retirées sur la grille de 16 bits
  (`strip_half_syncs`) avant le déformateur, qui ne les attend qu'entre les trames ; les
  synchros complètes restent, elles alignent les trames d'un anneau qui a tourné.
- Calibrage (`calibrate`, à la mise en place, cible arrêtée, ETM coupé : le port ne porte que
  des synchros) : en mode brut, chaque délai d'échantillonnage après les fronts est essayé ; un
  délai est bon si les échantillons, rangés en octets à partir de l'un d'eux (8 / largeur
  possibilités ; le premier d'un octet suit un front montant, ou un descendant), ne sont que des
  synchros. Le milieu de la plus longue suite de bons délais est pris, avec le front de début
  d'octet et le mot de repos (synchros complètes, ou demi-synchros FF 7F seules).
- La sonde est à 150 MHz. Sa boucle d'alignement, au début de chaque exécution, place jusqu'à
  deux instructions entre deux échantillons : TRACECLK jusqu'à ~21 MHz (cible jusqu'à ~42 MHz,
  `make -C examples/rp2350 CLK_KHZ=…`) ; au-delà, l'exécution est dite sans repos vu.
  L'échantillonnage qui suit n'a que les deux attentes de fronts et leurs lectures.
- Cycle des exécutions, comme la FIFO de capture (`rpfifo.py`) : à la reprise, capture relancée
  (anneau vide) puis ETM rallumé ; à l'arrêt, ETM coupé, TPIU vidé (la dernière trame sort sur
  les broches), capture figée, anneau lu (USB Full Speed, ~1 Mo/s), flux séparés par ID de
  trace. Un reset système remet les broches et le TPIU à zéro : refaits avant la reprise
  suivante, l'exécution en cours est perdue (`lost`, dit).
- Les broches de trace ne sont menées que pendant une capture : de la reprise à la fin de la
  lecture, et le temps d'un calibrage ; rendues (fonction nulle) sinon, et à la déconnexion. En
  mode continu, TRACECLK bascule sans arrêt : sur la RP2350-Zero câblée à la sonde, cible à
  36 MHz, plus aucune connexion SWD ne passait tant qu'il battait (mémoire du cœur illisible,
  relectures fausses) ; à 24 MHz, une connexion échouait de temps en temps. Cible arrêtée, là où
  le débogueur travaille, le port se tait donc. Un reset se reconnaît au TPIU (CSPSR, EnFCont)
  et au pad de TRACECLK : le démarrage du firmware remet les pads, pas le TPIU.
- Après un reset (programmation comprise), la cible s'arrête dans sa ROM de démarrage : le
  firmware n'a encore fixé ni son horloge ni ses broches (le Pico SDK remet IO_BANK0 et les pads
  à zéro au démarrage). Le calibrage attend donc qu'elle soit sortie de la ROM : à la mise en
  place, sinon à la première reprise qui suit ; une exécution partie de la ROM est perdue, sans
  capture. Chaque reprogrammation des broches (reset) refait le calibrage : l'horloge a pu
  changer.
"""
from __future__ import annotations

import struct
import sys
import time
from array import array
from dataclasses import dataclass

from .chips import TraceChip
from .rpfifo import (CSPSR, FFCR, FFCR_ENFCONT, FFCR_ENFTC, FFCR_FONFLIN, FFCR_FONMAN,
                     FFCR_STOPFL, FFSR, FFSR_FTSTOPPED, LAR, SPPR, TRCPRGCTLR, TRCSTATR,
                     RpCapture)
from .tpiu import FULL_SYNC, HALF_SYNC

VID, PID = 0x2E8A, 0x000C            # debugprobe
SUBCLASS, PROTOCOL = 0x54, 0x01      # interface « Trace capture »
REQ_INFO, REQ_START, REQ_STOP, REQ_STATUS, REQ_READ = 1, 2, 3, 4, 5
IN_REQ, OUT_REQ = 0xA1, 0x21         # requêtes de classe vers l'interface
MAGIC = 0x50435254                   # « TRCP »
MODE_RAW, MODE_SQUASH = 0, 1
IDLE_FULL = 0x7FFFFFFF               # FF FF FF 7F, premier échantillon dans les bits 3:0
IDLE_HALF = 0x7FFF7FFF               # FF 7F FF 7F
BOOT_ROM_END = 0x8000                # ROM de démarrage de la RP2350 (32 Ko en 0)
HALF_WORD, FULL_WORD = 0x7FFF, 0xFFFF   # demi-mots d'une synchro, sur la grille de 16 bits
USB_TIMEOUT = 5000                   # ms
READ_PIECE = 64 * 1024               # lecture de l'anneau, entre deux pauses du GUI

# broches de trace de la RP2350 (fonction 9 : CoreSight) et leurs pads
IO_BANK0, PADS_BANK0 = 0x40028000, 0x40038000
TRACE_PINS = range(1, 6)             # GPIO 1 : TRACECLK, 2 à 5 : TRACEDATA 0 à 3
FUNC_TRACE, FUNC_NULL = 9, 0x1F
#: 2 mA, front lent ; ni entrée, ni isolation. Le port qui bascule sans arrêt (mode continu)
#: perturbe la liaison SWD de la sonde : cible à 36 MHz, TRACECLK mené, 180 lectures justes sur
#: 200 à 4 mA, 200 sur 200 à 2 mA (à 12 mA en front rapide, connexions refusées dès 24 MHz)
PAD_TRACE = 0x00
# TPIU
UNLOCK = 0xC5ACCE55

# calibrage
DELAYS = range(0, 8)                 # cycles de la sonde après chaque front
SETTLE = 0.003                       # s de capture brute par délai
SAMPLE = 4096                        # octets lus par délai
GOOD = 0.95                          # part des octets qui sont des synchros


class ProbeError(RuntimeError):
    pass


@dataclass
class ProbeInfo:
    clk_pin: int
    data_pin: int
    width: int
    ring_bytes: int
    sys_hz: int


@dataclass
class ProbeStatus:
    state: int                       # 0 arrêt, 1 en marche, 2 figée
    overflow: bool                   # la FIFO de la machine d'état a débordé : trace perdue
    toggling: bool                   # TRACECLK bouge (au moment de la lecture)
    delay: int
    pins: int
    total: int                       # octets écrits depuis le départ, tours compris
    ring: int
    oldest: int
    valid: int
    mode: int
    aligned: bool                    # compressé : mot de repos trouvé, mots alignés
    first_edge: int
    width: int

    @property
    def wrapped(self) -> bool:
        return self.total > self.ring


def _usb():
    try:
        import usb.core
        import usb.util
    except ImportError as exc:
        raise ProbeError("pyusb manquant : pip install pyusb (dépendance optionnelle « probe » "
                         "de GdbTrace) ; il lui faut libusb-1.0") from exc
    return usb


class UsbProbe:
    """Interface « Trace capture » d'une sonde debugprobe, par pyusb. La configuration USB n'est
    jamais changée (OpenOCD tient l'interface CMSIS-DAP) ; seule l'interface de trace est
    réclamée."""

    def __init__(self, dev, itf: int, ep: int, serial: str = ""):
        self.dev, self.itf, self.ep, self.serial = dev, itf, ep, serial

    @classmethod
    def find(cls, serial: str | None = None) -> "UsbProbe":
        usb = _usb()
        found, refused = [], []
        for dev in usb.core.find(find_all=True, idVendor=VID, idProduct=PID):
            try:
                cfg = dev.get_active_configuration()
                sn = usb.util.get_string(dev, dev.iSerialNumber) or ""
            except (usb.core.USBError, ValueError, NotImplementedError) as exc:
                refused.append(f"bus {dev.bus} adresse {dev.address} : {exc}")
                continue
            itf = next((i for i in cfg if i.bInterfaceClass == 0xFF
                        and i.bInterfaceSubClass == SUBCLASS
                        and i.bInterfaceProtocol == PROTOCOL), None)
            if itf is not None and (not serial or sn == serial):
                found.append((sn, dev, itf))
        if not found:
            what = f"de numéro {serial} " if serial else ""
            why = f" ; illisibles (droits : règle udev) : {', '.join(refused)}" if refused else ""
            raise ProbeError(f"aucune sonde debugprobe {what}avec l'interface « Trace capture » "
                             f"(firmware de la branche feature/tpiu-capture){why}")
        if len(found) > 1:
            raise ProbeError("plusieurs sondes avec l'interface « Trace capture » : choisir par "
                             "--trace-probe SÉRIE (" + ", ".join(sn for sn, _, _ in found) + ")")
        sn, dev, itf = found[0]
        try:
            usb.util.claim_interface(dev, itf.bInterfaceNumber)
        except usb.core.USBError as exc:
            raise ProbeError(f"sonde {sn} : interface de trace occupée ({exc})") from exc
        return cls(dev, itf.bInterfaceNumber, itf[0].bEndpointAddress, sn)

    def close(self) -> None:
        usb = _usb()
        try:
            usb.util.release_interface(self.dev, self.itf)
        finally:
            usb.util.dispose_resources(self.dev)

    def _in(self, req: int, n: int) -> bytes:
        return bytes(self.dev.ctrl_transfer(IN_REQ, req, 0, self.itf, n, timeout=USB_TIMEOUT))

    def _out(self, req: int, data: bytes | None = None) -> None:
        self.dev.ctrl_transfer(OUT_REQ, req, 0, self.itf, data, timeout=USB_TIMEOUT)

    def info(self) -> ProbeInfo:
        d = self._in(REQ_INFO, 32)
        magic, _version, clk, data, width, ring, hz = struct.unpack_from("<IHBBB3xII", d)
        if magic != MAGIC:
            raise ProbeError(f"sonde {self.serial} : réponse inattendue de l'interface de trace")
        return ProbeInfo(clk, data, width, ring, hz)

    def status(self) -> ProbeStatus:
        d = self._in(REQ_STATUS, 32)
        (st, ovf, tog, dly, pins, total, ring, oldest, valid, mode, al, edge,
         width) = struct.unpack("<BBBBIQIIIBBBB", d)
        return ProbeStatus(st, bool(ovf), bool(tog), dly, pins, total, ring, oldest, valid, mode,
                           bool(al), edge, width)

    def start(self, mode: int, delay: int, first_edge: int = 1, idle: int = IDLE_FULL,
              width: int = 4) -> None:
        self._out(REQ_START, struct.pack("<BBBBI", mode, delay, first_edge, width, idle))

    def stop(self) -> None:
        self._out(REQ_STOP)

    def read(self, offset: int, length: int) -> bytes:
        """`length` octets de l'anneau figé, depuis `offset` (compté depuis le plus ancien)."""
        if length <= 0:
            return b""
        self._out(REQ_READ, struct.pack("<II", offset, length))
        out = bytearray()
        while len(out) < length:        # longueur exacte : pas de paquet court à la fin
            out += self.dev.read(self.ep, length - len(out), timeout=USB_TIMEOUT)
        return bytes(out)


# ---------------------------------------------------------------------- échantillons → octets
def strip_half_syncs(data: bytes) -> bytes:
    """Octets du TPIU en mode continu, sur la grille de 16 bits du port → sans demi-synchros
    FF 7F, où qu'elles soient (au milieu d'une trame aussi). Les synchros complètes FF FF FF 7F
    restent pour le déformateur : un demi-mot FF FF est toujours le début de l'une d'elles (un
    octet pair 0xFF n'appartient qu'à une synchro : une trame l'y lirait comme l'ID de trace
    0x7F, réservé), complétée ici, car sa seconde moitié a pu partir avec un mot de repos jeté
    par la sonde (synchro à cheval sur deux mots, suivie d'une demi-synchro)."""
    words = array("H")
    words.frombytes(data[:len(data) & ~1])
    if sys.byteorder != "little":
        words.byteswap()
    out = array("H")
    for h in words:
        if h == FULL_WORD:
            out.append(FULL_WORD)
            out.append(HALF_WORD)
        elif h != HALF_WORD:
            out.append(h)
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def tpiu_bytes(raw: bytes, phase: int, width: int = 4) -> bytes:
    """Échantillons de la sonde (de `width` bits, rangés à partir des bits de poids faible) →
    octets du TPIU. `phase` k : un octet du TPIU commence au k-ième échantillon (le dernier
    octet, incomplet, tombe)."""
    if not phase or not raw:
        return bytes(raw)
    return (int.from_bytes(raw, "little") >> phase * width).to_bytes(len(raw), "little")[:-1]


def idle_share(data: bytes) -> float:
    """Part des octets qui sont des synchros (complètes, puis demi-synchros)."""
    if not data:
        return 0.0
    rest = data.replace(FULL_SYNC, b"").replace(HALF_SYNC, b"")
    return 1 - len(rest) / len(data)


def best_phase(raw: bytes, width: int = 4) -> tuple[int, float]:
    """(phase, part de synchros) du rangement des échantillons en octets le plus vraisemblable."""
    return max(((p, idle_share(tpiu_bytes(raw, p, width))) for p in range(8 // width)),
               key=lambda t: t[1])


@dataclass
class Calibration:
    delay: int
    first_edge: int                  # 1 : un octet commence au front montant
    idle_word: int
    scores: dict                     # délai → (phase, part de synchros)

    def describe(self) -> str:
        edge = "montant" if self.first_edge else "descendant"
        good = [d for d, (_, sc) in self.scores.items() if sc >= GOOD]
        return (f"échantillonnage {self.delay} cycle{'s' if self.delay > 1 else ''} après chaque "
                f"front (bons : {_ranges(good)}), octets au front {edge}, repos "
                f"{'FF FF FF 7F' if self.idle_word == IDLE_FULL else 'FF 7F'}")


def _ranges(values) -> str:
    out, run = [], []
    for v in values:
        if run and v != run[-1] + 1:
            out.append(run)
            run = []
        run.append(v)
    if run:
        out.append(run)
    return ", ".join(f"{r[0]}" if len(r) == 1 else f"{r[0]}-{r[-1]}" for r in out) or "aucun"


def calibrate(probe: UsbProbe, delays=DELAYS, settle: float = SETTLE,
              sample: int = SAMPLE, width: int = 4) -> Calibration:
    """Cible arrêtée, TPIU au repos (le port ne porte que des synchros) : chaque délai essayé en
    mode brut. Rend le délai au milieu de la plus longue suite de bons délais de même front."""
    st = probe.status()
    if not st.toggling:
        raise ProbeError(f"TRACECLK immobile à l'entrée de la sonde : fil GPIO 1 de la cible → "
                         f"GPIO {probe.info().clk_pin} de la sonde, alimentation de la cible, "
                         "broches de trace programmées ?")
    scores, last_raw = {}, {}
    for d in delays:
        probe.start(MODE_RAW, d, 1, width=width)
        time.sleep(settle)
        probe.stop()
        st = probe.status()
        n = min(sample, st.valid)
        raw = probe.read(st.valid - n, n)
        scores[d] = best_phase(raw, width)
        last_raw[d] = raw
    runs, run = [], []
    for d in delays:
        phase, score = scores[d]
        # même front de début d'octet (la phase, elle, dépend de la période où la capture a
        # commencé quand un octet en couvre plusieurs : port de 1 ou 2 bits)
        if score >= GOOD and run and scores[run[-1]][0] % 2 == phase % 2 and d == run[-1] + 1:
            run.append(d)
        else:
            if run:
                runs.append(run)
            run = [d] if score >= GOOD else []
    if run:
        runs.append(run)
    if not runs:
        best = max(sc for _, sc in scores.values())
        raise ProbeError(f"aucun délai d'échantillonnage ne lit les synchros du port (au mieux "
                         f"{best:.0%}) : horloge de la cible trop rapide pour la sonde (TRACECLK = "
                         f"clk_sys / 2, ~37 MHz au plus pour la cible), ou fil de donnée coupé")
    best_run = max(runs, key=len)
    delay = best_run[len(best_run) // 2]
    phase = scores[delay][0]
    idle = tpiu_bytes(last_raw[delay], phase, width)
    idle_word = IDLE_FULL if FULL_SYNC in idle else IDLE_HALF
    # mode brut lancé au front montant : un échantillon pair suit un front montant
    return Calibration(delay, 1 if phase % 2 == 0 else 0, idle_word, scores)


# ---------------------------------------------------------------------- capture
class PinCapture(RpCapture):
    """Trace d'une RP2350 par son port de `width` bits (1, 2 ou 4), capturée par une sonde
    debugprobe (`probe`, `UsbProbe`). `calibration` : celle d'une capture précédente, sinon
    mesurée par `setup`."""

    label = "le port de trace (sonde debugprobe)"
    where = "dans la sonde"

    def __init__(self, session, chip: TraceChip, probe: UsbProbe, trace_id: int = 2,
                 timestamps: bool = False, etm: bool = True, width: int = 4):
        if width not in (1, 2, 4):
            raise ValueError("port de trace : 1, 2 ou 4 bits")
        if chip.capture != "rp2350-fifo":
            raise ValueError(f"{chip.name} : port de trace capturé par une sonde debugprobe : "
                             "RP2350 seulement")
        super().__init__(session, chip, trace_id, timestamps, etm)
        self.probe = probe
        self.info = probe.info()
        self.size = self.info.ring_bytes
        self.calibration: Calibration | None = None
        self.width = width
        self.unaligned = 0                  # exécutions où la sonde n'a pas vu le repos au départ
        self._started = False               # capture lancée pour l'exécution en cours
        self._hooked = False                # broches rendues à la déconnexion

    # ------------------------------------------------------------------ programmation
    def _program(self) -> list[str]:
        """Pads des broches de trace, TPIU (mode continu) et funnel : perdus à chaque reset. Les
        broches elles-mêmes ne sont menées que pendant une capture (`_pins`)."""
        c, log = self.chip, []
        for n in TRACE_PINS[:1 + self.width]:
            self._w(PADS_BANK0 + 4 + 4 * n, PAD_TRACE)
        self._w(c.tpiu + LAR, UNLOCK)
        self._w(c.tpiu + CSPSR, self._cspsr)
        self._w(c.tpiu + SPPR, 0)                           # port parallèle synchrone
        self._formatter(continuous=True)
        log.append(f"TPIU ({c.tpiu:#010x}) : port de {self.width} bit{'s' if self.width > 1 else ''} "
                   f"sur GPIO 1-{1 + self.width}, formateur en mode continu")
        if not self.etm and self._r(TRCPRGCTLR) & 1:
            self._w(TRCPRGCTLR, 0)                          # resté allumé par une autre session
        log += self._funnel(self.left_out)                  # sans rouvrir un cœur laissé dehors
        if self.timestamps:
            line = c.start_timestamps(self._r, self._w)
            if line:
                log.append(line)
        return log

    @property
    def _cspsr(self) -> int:
        return 1 << (self.width - 1)

    def _programmed(self) -> bool:
        """TPIU et pads toujours programmés : ni reset système, ni démarrage du firmware (le
        Pico SDK remet IO_BANK0 et les pads à zéro, pas le TPIU). Le pad suffit pour les
        broches : les rendre ne change que leur fonction."""
        return (self._r(self.chip.tpiu + CSPSR) == self._cspsr
                and bool(self._r(self.chip.tpiu + FFCR) & FFCR_ENFCONT)
                and self._r(PADS_BANK0 + 4 + 4 * TRACE_PINS[0]) == PAD_TRACE)

    def _pins(self, on: bool) -> None:
        """Broches de trace menées par le TPIU (fonction 9), ou rendues (fonction nulle) ;
        TRACECLK menée en dernier, rendue en premier (le moins d'accès SWD pendant qu'il bat)."""
        clk, *data = TRACE_PINS[:1 + self.width]
        for n in data + [clk] if on else [clk] + data:
            self._w(IO_BANK0 + 8 * n + 4, FUNC_TRACE if on else FUNC_NULL)

    def release(self) -> None:
        """Déconnexion, cible arrêtée : broches rendues (le port ne bat plus après la session),
        formateur remis en mode normal (un reset ne le fait pas ; la FIFO de capture d'une
        session suivante ne recevrait que des synchros)."""
        try:
            self._pins(False)
            self._formatter(continuous=False)
        except Exception:  # noqa: BLE001 - cible déjà inaccessible : rien à rendre
            pass

    def _calibrate(self) -> Calibration:
        """Calibrage, broches menées le temps de la mesure (ETM coupé, TPIU vidé)."""
        self._pins(True)
        try:
            return calibrate(self.probe, width=self.width)
        finally:
            self._pins(False)

    def setup(self) -> list[str]:
        """Programme la chaîne et calibre la sonde (cible arrêtée) ; l'ETM est programmé à part
        (EtmConfig, port « tmc »), la capture commence à la reprise. Retourne le journal."""
        log = self._program()
        if self._r(TRCPRGCTLR) & 1:                         # le port au repos pour le calibrage
            self._w(TRCPRGCTLR, 0)
            self._wait(TRCSTATR, 1, True)
        self._flush_tpiu()
        i = self.info
        pins = f"{i.data_pin}" if self.width == 1 else f"{i.data_pin}-{i.data_pin + self.width - 1}"
        where = (f"sonde {self.probe.serial} : TRACECLK sur GPIO {i.clk_pin}, données sur GPIO "
                 f"{pins}, anneau de {i.ring_bytes >> 10} Ko, ")
        if not self._hooked and hasattr(self.s, "add_disconnect_hook"):
            self.s.add_disconnect_hook(self.release)
            self._hooked = True
        if self._in_boot_rom():
            self.calibration = None
            log.append(where + "calibrage à la première reprise après le démarrage du firmware "
                       "(cible arrêtée dans sa ROM de démarrage : horloge et broches pas encore "
                       "les siennes)")
            return log
        self.calibration = self._calibrate()
        log.append(where + self.calibration.describe())
        return log

    def _in_boot_rom(self) -> bool:
        """Cœur arrêté dans la ROM de démarrage : sorti d'un reset, firmware pas encore
        démarré."""
        try:
            return int(self.s.register("pc")) < BOOT_ROM_END
        except Exception:  # noqa: BLE001 - pc illisible : supposé dans le firmware
            return False

    def restart(self) -> None:
        """Avant une reprise : capture relancée (anneau vide, compressé), ETM rallumé.
        Après un reset système, programmation et calibrage refaits ; une exécution qui part de
        la ROM de démarrage est perdue (le firmware remet les broches à zéro), sans capture."""
        self._started = False               # sans capture (ROM, échec) : exécution perdue
        fresh = not self._programmed()
        if fresh:
            self._program()
        if fresh or self.calibration is None:
            if self._in_boot_rom():
                return
            self.calibration = None             # l'horloge a pu changer
            self._etm_off()
            self._flush_tpiu()
            self.calibration = self._calibrate()
            self.notes = [n for n in self.notes if not n.startswith("calibré")]
            self.notes.append(f"calibré à nouveau après un reset : {self.calibration.describe()}")
        cal = self.calibration
        self._route_cores()                 # avant que le port ne batte (accès SWD)
        self._pins(True)                    # le repos sur le port avant que la sonde s'aligne
        self.probe.start(MODE_SQUASH, cal.delay, cal.first_edge, cal.idle_word, self.width)
        self._started = True
        if self.etm:
            self._w(TRCPRGCTLR, 1)
        self._cores_etm(True)

    # ------------------------------------------------------------------ lecture
    def _read_ring(self, n: int) -> bytes:
        """Anneau figé lu par morceaux ; entre deux, `pause` laisse les vues se rafraîchir."""
        out = []
        for i in range(0, n, READ_PIECE):
            self.pause()
            out.append(self.probe.read(i, min(READ_PIECE, n - i)))
        return b"".join(out)

    def collect(self) -> bytes:
        """Cible arrêtée : ETM coupé, TPIU vidé, capture figée et lue ; octets ETM (ID de flux
        `trace_id`) de la dernière exécution, les autres flux dans `last_streams`.
        `last_wrapped` : l'anneau a tourné (début de l'exécution perdu)."""
        self._etm_off()
        self._cores_etm(False)
        if not self._started:               # partie de la ROM, ou relance en échec
            self.runs += 1
            return self._lose_run()
        self._started = False
        self._flush_tpiu()                  # la dernière trame sort sur les broches
        programmed = self._programmed()
        self.probe.stop()
        self._pins(False)                   # cible arrêtée : le port se tait
        st = self.probe.status()
        self.runs += 1
        if not programmed:                  # broches remises à zéro en route (reset)
            return self._lose_run()
        if not st.aligned:                  # jamais vu le repos : horloge arrêtée, calibrage ?
            self.unaligned += 1
            return self._lose_run()
        if st.overflow:
            self.overflows += 1
        raw = self._read_ring(st.valid)
        self.wraps += st.wrapped
        self.last_raw, self.last_wrapped = raw, st.wrapped
        # la sonde s'est alignée sur le repos, port arrêté entre deux trames : la première trame
        # commence au premier octet ; anneau qui a tourné : alignement par la première synchro
        # complète (périodique, entre les trames)
        return self._split(strip_half_syncs(raw), synced=not st.wrapped)

    def describe(self) -> str:
        plural = "s" if self.wraps > 1 else ""
        wraps = f", {self.wraps} tampon{plural} plein{plural} (début perdu)" if self.wraps else ""
        err = ""
        if self.overflows:
            err += f", sonde débordée {self.overflows} fois (trace perdue)"
        if self.lost - self.unaligned:
            n = self.lost - self.unaligned
            err += (f", {n} exécution{'s' if n > 1 else ''} sans trace (broches remises à zéro "
                    "par un reset)")
        if self.unaligned:
            err += (f", {self.unaligned} exécution{'s' if self.unaligned > 1 else ''} sans repos "
                    "du port vu par la sonde (TRACECLK ?)")
        notes = "".join(f" ; {n}" for n in self.notes + self._left_out_note())
        return (f"port de trace ({self.chip.name}, sonde {self.probe.serial}, "
                f"{self.size >> 10} Ko) : {self.runs} exécution{'s' if self.runs > 1 else ''}, "
                f"{self.bytes} octets ETM{wraps}{err}{notes}")
