"""Trace de plusieurs cœurs par un même funnel (jalon 28) : flux ETM de chaque cœur sous son ID
dans les trames TPIU (`tpiu.frame_streams`, changements d'ID au milieu des trames), séparés
par le déformateur (`TraceSession.add_etm_stream`) vers la trace de chaque cœur ; ETM d'un
autre cœur programmé sans le TPIU. Sous QEMU (mps2-an521, deux CPU) : tests/test_multicore.py."""
from __future__ import annotations

import random

import pytest
from conftest import needs_qemu

import opencsd
from gdbtrace.trace.etm.config import EtmConfig
from gdbtrace.trace.swo import TraceSession
from gdbtrace.trace.tpiu import TpiuDeformatter, frame_bytes, frame_streams


def _split(data: bytes) -> dict[int, bytes]:
    out: dict[int, bytearray] = {}
    for sid, d in TpiuDeformatter().feed(data):
        out.setdefault(sid, bytearray()).extend(d)
    return {k: bytes(v) for k, v in out.items()}


def test_frame_streams_roundtrip():
    rng = random.Random(28)
    for _ in range(500):
        chunks = [(rng.choice([1, 2, 3, 4]), bytes(rng.randrange(256) for _ in range(rng.randint(1, 20))))
                  for _ in range(rng.randint(1, 15))]
        want: dict[int, bytearray] = {}
        for sid, d in chunks:
            want.setdefault(sid, bytearray()).extend(d)
        assert _split(frame_streams(chunks)) == {k: bytes(v) for k, v in want.items()}
    # un seul flux : même contenu que frame_bytes
    assert _split(frame_streams([(2, b"\x01\x02\x03")])) == _split(frame_bytes(2, b"\x01\x02\x03"))


def test_trace_session_routes_each_core():
    got = {2: bytearray(), 3: bytearray()}
    ses = TraceSession(formatter=True, etm_sink=got[2].extend)
    ses.add_etm_stream(3, got[3].extend)
    itm = bytes([0x01, 0x41])                    # un octet sur le port ITM 0
    data = frame_streams([(1, itm), (2, b"core0-" * 20), (3, b"core1-" * 13), (2, b"fin0"), (3, b"fin1")])
    for i in range(0, len(data), 7):             # morceaux quelconques, comme une sonde
        ses.feed(data[i:i + 7])
    assert bytes(got[2]) == b"core0-" * 20 + b"fin0" and bytes(got[3]) == b"core1-" * 13 + b"fin1"
    assert ses.stats["octets ETM"] == len(got[2]) + len(got[3]) and ses.decoder.packets == 1


def test_second_core_etm_without_tpiu():
    cfg = EtmConfig(port="swo", cpu_hz=16_000_000, trace_id=3, tpiu=False)
    names = [w.name for w in cfg.register_writes()]
    assert not any(n.startswith(("TPIU", "DBGMCU")) for n in names), names
    assert "ETMTRACEIDR" in names and ("ETMTRACEIDR", 3) in [(w.name, w.value) for w in cfg.register_writes()]
    v4 = EtmConfig(port="swo", cpu_hz=16_000_000, trace_id=4, tpiu=False, version=4)
    assert ("TRCTRACEIDR", 4) in [(w.name, w.value) for w in v4.register_writes()]


@needs_qemu
def test_two_etm_streams_through_one_funnel(qemu_paths, tmp_path):
    """Deux ETMv3 (ID 2 et 3) entrelacés par morceaux dans les mêmes trames : chaque trace
    redonne exactement le chemin de son cœur (notre déformateur, un décodeur par ID), et
    OpenCSD, deux sources sur un même tampon, sépare et décode les mêmes chemins."""
    from test_etm import as_tuples

    from gdbtrace.trace.etm.encoder import encode
    from gdbtrace.trace.etm.trace import EtmTrace
    img, events = qemu_paths["bare"]
    paths = {2: events[:40_000], 3: events[60_000:100_000]}     # deux cœurs, même code
    streams = {sid: encode(ev, img) for sid, ev in paths.items()}
    chunks, pos = [], {2: 0, 3: 0}
    rng = random.Random(3)
    while any(pos[s] < len(streams[s]) for s in streams):     # funnel : tour à tour
        for sid in (2, 3):
            n = rng.randint(1, 96)
            if pos[sid] < len(streams[sid]):
                chunks.append((sid, streams[sid][pos[sid]:pos[sid] + n]))
                pos[sid] += n
    data = frame_streams(chunks)

    traces = {sid: EtmTrace(img, history=len(ev) + 10) for sid, ev in paths.items()}
    ses = TraceSession(formatter=True, etm_sink=traces[2].feed)
    ses.add_etm_stream(3, traces[3].feed)
    for i in range(0, len(data), 4096):
        ses.feed(data[i:i + 4096])
    for sid, tr in traces.items():
        tr.flush()
        assert as_tuples(list(tr.history)) == as_tuples(paths[sid]), sid

    if opencsd.lister() is None:
        pytest.skip("OpenCSD absent : tools/build_opencsd.sh")
    opencsd.make_snapshot_cores(str(tmp_path / "snap"), img, data, [2, 3])
    for sid in (2, 3):
        ref = as_tuples(paths[sid])
        got, errors = opencsd.decode(str(tmp_path / "snap"), img, trace_id=sid)
        assert errors == [], (sid, errors[:3])
        # OpenCSD ne sort la dernière instruction qu'une fois confirmée : préfixe
        assert got == ref[:len(got)] and len(got) >= len(ref) - 2, sid


def test_manager_decodes_other_cores_in_their_thread(qemu_paths, tmp_path):
    """Capture TPIU (un SWO formaté rejoué d'un fichier) : le flux du cœur 1 est décodé dans
    son fil, sa trace est montrée par `show_core`, et l'arrêt valide son dernier élément."""
    from test_etm import as_tuples

    from gdbtrace.core.symbols import SymbolTable
    from gdbtrace.trace.etm.encoder import encode
    from gdbtrace.trace.manager import TraceManager
    from gdbtrace.trace.swo import FileSwoSource
    img, events = qemu_paths["bare"]
    paths = {2: events[:20_000], 3: events[30_000:50_000]}
    streams = {sid: encode(ev, img) for sid, ev in paths.items()}
    chunks = []
    for i in range(0, max(len(v) for v in streams.values()), 50):
        chunks += [(sid, streams[sid][i:i + 50]) for sid in (2, 3) if i < len(streams[sid])]
    capture = tmp_path / "tpiu.bin"
    capture.write_bytes(frame_streams(chunks))

    m = TraceManager(post=lambda fn, *a: fn(*a))
    assert m.setup_etm(img.path, SymbolTable(img.path)) is None
    m.add_core_trace("cpu1", img.path, SymbolTable(img.path), 3)
    src = FileSwoSource(str(capture))
    m._start(src, True)
    assert src.done.wait(30) and m.wait_etm(30)
    m.on_target_stopped()                       # fin d'exécution : derniers éléments validés
    assert m.wait_etm(30)
    assert as_tuples(list(m.etm.history)) == as_tuples(paths[2])
    assert m.show_core("cpu1") and m.shown_etm is m.core_traces["cpu1"]
    assert as_tuples(list(m.shown_etm.history)) == as_tuples(paths[3])
    assert not m.show_core("cpu9") and m.shown_etm is m.etm
    m.stop()
