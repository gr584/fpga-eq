"""Soak analysis: compare the FPGA's 48 kHz output as the UART stream delivered it with
the Juli@'s recording of the same output over S/PDIF, sample by sample, and measure each
schedule segment on the recording.

    uv run python max1000/host/soak_ana.py DIR

DIR holds uart.raw and commands.jsonl from soak_host.py, and juli.raw, mon.log and
arecord.err from soak_juli_rec.sh (copied from the test bed). Prints:
  * the UART stream: packets, CRC errors, PC-side holes (seq gaps), the FPGA's counters;
  * COMPARE: every received stereo sample against the recording (24-bit data in S32_LE),
    aligned once on a 64-sample match; any mismatch is listed;
  * SEGMENTS: each schedule segment, located by the FPGA's accepted-command counter in
    the status records; RMS / peak per channel, and for sine segments the frequency
    against the exact value from the NCO, level and THD+N (model.analysis);
  * RATE: the recording's frame rate against the test bed's clock, from the file size
    log, i.e. the MAX1000's output rate (the Juli@ on IEC958 In follows it);
  * the AK4114 error counters and arecord's messages.
"""
from __future__ import annotations

import binascii
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
import selftest_proto as pr  # noqa: E402
from model import analysis as an  # noqa: E402

FS = 48000


def parse(path: Path):
    """Parse a raw stream dump. Returns (payload byte offsets, seq, flags, A, B) of the
    stereo packets (A, B: packets x 16), the status records as (number of stereo
    packets before it, byte offset, Status), CRC errors and the file size."""
    data = path.read_bytes()
    n = len(data)
    aud_off, aud_seq, aud_flags = [], [], []
    stats = []                      # (index into audio list, byte offset, Status)
    crc_err = 0
    i = 0
    find = data.find
    while True:
        j = find(b"\xA5\x5A", i)
        if j < 0 or j + 5 > n:
            break
        kind, seq, ln = data[j + 2], data[j + 3], data[j + 4]
        if ln not in pr.LEN_OK.get(kind, ()):
            i = j + 1
            continue
        end = j + 5 + ln + 2
        if end > n:
            break
        if binascii.crc_hqx(data[j + 2:j + 5 + ln], 0xFFFF) != (data[end - 2] << 8 | data[end - 1]):
            crc_err += 1
            i = j + 1
            continue
        if kind == pr.T_STEREO:
            aud_off.append(j + 5)
            aud_seq.append(seq)
            aud_flags.append(data[end - 3])
        elif kind == pr.T_STATUS:
            stats.append((len(aud_off), j, pr.Status.parse(seq, data[j + 5:j + 5 + ln])))
        i = end
    off = np.array(aud_off, dtype=np.int64)
    buf = np.frombuffer(data, dtype=np.uint8)
    idx = off[:, None] + np.arange(96)[None, :]
    b = buf[idx].reshape(-1, 32, 3).astype(np.int32)
    v = b[..., 0] | (b[..., 1] << 8) | (b[..., 2] << 16)
    v = np.where(v & 0x800000, v - (1 << 24), v)
    a = v[:, 0::2]
    bb = v[:, 1::2]
    seq = np.array(aud_seq, dtype=np.int64)
    flags = np.array(aud_flags, dtype=np.uint8)
    return off, seq, flags, a, bb, stats, crc_err, n


def main() -> int:
    d = Path(sys.argv[1])
    off, seq, flags, ua, ub, stats, crc_err, nbytes = parse(d / "uart.raw")
    print(f"UART: {nbytes / 1e6:.1f} MB, {len(seq)} stereo packets, {len(stats)} status, CRC errors {crc_err}")
    # absolute packet number
    ds = np.diff(seq) & 0xFF
    if np.any(ds == 0):
        print(f"  WARNING: {np.sum(ds == 0)} repeated seq numbers")
    pn = np.concatenate([[0], np.cumsum(ds)])
    gaps = ds - 1
    print(f"  lost packets (PC side): {gaps.sum()} in {np.count_nonzero(gaps)} gaps "
          f"({gaps.sum() * 16 / FS:.2f} s of {pn[-1] * 16 / FS:.0f} s), largest gap {gaps.max()} packets")
    # cross-check against the status out_count: out_count - 16 * packets so far ~ constant
    rel = []
    for k, (ai, bo, st) in enumerate(stats):
        if 0 < ai < len(pn):
            rel.append(st.out_count - 16 * pn[ai - 1])
    rel = np.array(rel, dtype=np.int64)
    rel = (rel - rel[0]) % (1 << 32)
    rel = np.where(rel > (1 << 31), rel - (1 << 32), rel)
    print(f"  packet numbering vs FPGA out_count: spread {rel.min()}..{rel.max()} samples "
          f"(must stay within about +-16*few; a seq wrap would show as +-4096)")
    s0 = stats[0][2]
    s1 = stats[-1][2]
    print(f"  FPGA counters at end: parity {s1.parity_err} frame {s1.frame_err} rx unlocks {s1.rx_unlocks} "
          f"trk unlocks {s1.track_unlocks} audio drops {s1.audio_drops} status drops {s1.status_drops} "
          f"fifo ovf {s1.fifo_ovf} cmd {s1.cmd_ok}/{s1.cmd_bad}")
    muted = (flags & 1) != 0
    print(f"  muted packets: {muted.sum()} ({muted.sum() * 16 / FS:.2f} s)")

    # UART samples as one array with a 'have' mask
    N = int(pn[-1] + 1) * 16
    u = np.zeros((N, 2), dtype=np.int32)
    have = np.zeros(N, dtype=bool)
    sidx = (pn[:, None] * 16 + np.arange(16)[None, :]).ravel()
    u[sidx, 0] = ua.ravel()
    u[sidx, 1] = ub.ravel()
    have[sidx] = True

    # Juli@ recording
    jr = np.fromfile(d / "juli.raw", dtype=np.int32).reshape(-1, 2)
    print(f"Juli@: {len(jr)} frames ({len(jr) / FS:.1f} s); low byte nonzero: {np.count_nonzero(jr & 0xFF)}")
    j = jr >> 8

    # align on segment 0 (white noise): pick a received, non-muted sample run
    cand_base = None
    for base in range(int(sidx[len(sidx) // 400]), N - 64, 997):
        if not have[base:base + 64].all() or np.all(u[base:base + 64] == 0):
            continue
        cands = np.nonzero(j[:, 0] == u[base, 0])[0]
        for c in cands:
            if c + 64 <= len(j) and np.array_equal(j[c:c + 64], u[base:base + 64]):
                cand_base = (base, c)
                break
        if cand_base:
            break
    if not cand_base:
        print("ALIGNMENT FAILED")
        return 1
    shift = cand_base[1] - cand_base[0]          # juli index = uart index + shift
    print(f"  alignment: Juli@ index = UART index {shift:+d}")

    # sample-by-sample comparison over the overlap
    lo = max(0, -shift)
    hi = min(N, len(j) - shift)
    m = have[lo:hi]
    eq = np.all(j[lo + shift:hi + shift] == u[lo:hi], axis=1)
    cmp_n = int(m.sum())
    bad = np.nonzero(m & ~eq)[0] + lo
    print(f"COMPARE: {cmp_n} stereo samples compared ({cmp_n / FS / 60:.1f} min), "
          f"mismatching: {len(bad)}")
    if len(bad):
        grp = np.split(bad, np.nonzero(np.diff(bad) > 1)[0] + 1)
        print(f"  {len(grp)} mismatch runs; first ones:")
        for g in grp[:20]:
            print(f"    UART {g[0]}..{g[-1]} ({len(g)}), t = {g[0] / FS:.3f} s")
    # Juli@ recorded samples outside the UART's coverage (start/end) are not compared.

    # segments: located by the FPGA's accepted-command counter in the status records
    # (cmd_ok, mod 256), exact to one status period (4096 samples)
    cmds = [json.loads(l) for l in open(d / "commands.jsonl")]
    cmds = [c for c in cmds if "seg" in c]
    seg_first, seg_last, labels = {}, {}, {}
    for k, c in enumerate(cmds, 1):
        seg_first.setdefault(c["seg"], k)
        seg_last[c["seg"]] = k
        labels[c["seg"]] = c["label"]
    cum, c_prev, acc = [], None, 0
    for ai, bo, st in stats:
        if c_prev is not None:
            acc += (st.cmd_ok - c_prev) & 0xFF
        c_prev = st.cmd_ok
        cum.append(acc)
    cum = np.array(cum)
    st_pos = np.array([pn[min(max(ai - 1, 0), len(pn) - 1)] * 16 for ai, _, _ in stats])
    if cum[-1] != len(cmds):
        print(f"  WARNING: FPGA accepted {cum[-1]} commands, the log has {len(cmds)}")
    bounds = {}
    for si in sorted(seg_first):
        k_last = np.nonzero(cum >= seg_last[si])[0]
        if not len(k_last):
            continue
        a_ = int(st_pos[k_last[0]])
        b_ = N
        if si + 1 in seg_first:
            k_next = np.nonzero(cum >= seg_first[si + 1])[0]
            if len(k_next):
                b_ = int(st_pos[max(k_next[0] - 1, 0)])
        bounds[si] = (a_, b_)

    def st_at(pos):
        k = int(np.searchsorted(st_pos, pos))
        return stats[min(k, len(stats) - 1)][2]

    print("\nSEGMENTS (measured on the Juli@ recording, from 0.3 s after the change; "
          "FPGA counter changes per segment at the right)")
    print(f"{'#':>2} {'label':28} {'dur s':>6} {'RMS A dBFS':>10} {'RMS B':>7} {'peak A':>7} "
          f"{'tone Hz':>11} {'ppm':>7} {'lvl dBFS':>9} {'THD+N dB':>9} {'zero%':>6} {'mism':>5}")
    for si, (a_, b_) in sorted(bounds.items()):
        label = labels[si]
        s_a, s_b = a_ + int(0.3 * FS), b_
        if s_b - s_a < FS:
            continue
        e0, e1 = st_at(a_), st_at(b_)
        dcnt = (f"rxunl {(e1.rx_unlocks - e0.rx_unlocks) & 0xFFFF} "
                f"par {(e1.parity_err - e0.parity_err) & 0xFFFF} "
                f"frm {(e1.frame_err - e0.frame_err) & 0xFFFF} "
                f"trkunl {(e1.track_unlocks - e0.track_unlocks) & 0xFFFF}")
        mut = int(muted[(pn >= s_a // 16) & (pn < s_b // 16)].sum())
        x = j[s_a + shift:s_b + shift].astype(np.float64) / 2 ** 23
        mis = int(np.count_nonzero((bad >= s_a) & (bad < s_b))) if len(bad) else 0
        rms = 10 * np.log10(np.mean(x * x, axis=0) + 1e-30)
        pk = 20 * np.log10(np.max(np.abs(x[:, 0])) + 1e-30)
        zero = 100 * np.mean(np.all(x == 0, axis=1))
        tone = lvl = thd = dppm = float("nan")
        if label.startswith("sine") and (s_b - s_a) >= FS:
            ch = 1 if "B only" in label else 0
            y = x[: min(len(x), 20 * FS), ch]
            f_exact = e1.inc_cycles_per_output(e1.f_inc) * FS
            tone, amp, _, _, _ = an.sine_fit(y, FS, f0=f_exact)
            dppm = (tone / f_exact - 1) * 1e6
            lvl = 20 * np.log10(amp)
            thd = an.thdn_fit_db(y, FS, f0=f_exact)
        print(f"{si:2d} {label[:28]:28} {(s_b - s_a) / FS:6.0f} {rms[0]:10.2f} {rms[1]:7.2f} {pk:7.2f} "
              f"{tone:11.4f} {dppm:+7.3f} {lvl:9.3f} {thd:9.1f} {zero:6.1f} {mis:5d}  muted {mut}  {dcnt}")

    # Juli@ monitor log: rate of the recording vs the test bed clock (NTP)
    mon = d / "mon.log"
    if mon.exists():
        T, Sz, errs = [], [], []
        for l in open(mon).read().splitlines()[1:]:
            parts = l.split(" ", 2)
            T.append(float(parts[0]))
            Sz.append(int(parts[1]))
            if len(parts) > 2:
                errs.append(parts[2])
        T = np.array(T)
        F = np.array(Sz) / 8.0
        ok = F > 0
        T, F = T[ok], F[ok]
        # The file grows in whole ALSA periods (480 frames with soak_juli_rec.sh) and
        # writes can stall for a while, so take the end-to-end rate over the middle of
        # the run, not a fit (a fit over short windows reads exactly 48000): uncertainty
        # about one period over the span.
        t = T - T[0]
        i = int(np.argmin(np.abs(t - 0.1 * t[-1])))
        k = int(np.argmin(np.abs(t - 0.9 * t[-1])))
        rate = (F[k] - F[i]) / (T[k] - T[i])
        unc = 480 / (T[k] - T[i])
        nominal = 12e6 * 213 / 26 / 2048
        print(f"\nRATE: Juli@ recorded {rate:.3f} +- {unc:.3f} frames/s over {T[k] - T[i]:.0f} s "
              f"(test bed clock); design value {nominal:.3f} => MAX1000 12 MHz oscillator "
              f"{(rate / nominal - 1) * 1e6:+.1f} +- {unc / nominal * 1e6:.1f} ppm")
        # error counters: each read returns the count since the previous read
        tot = np.zeros(4, dtype=np.int64)
        rates, audio = set(), set()
        for e in errs:
            f = [x.strip() for x in e.split("|")]
            if "?" in f:
                continue
            tot += np.array([int(x) for x in f[:4]])
            rates.add(f[4])
            audio.add(f[5])
        print(f"AK4114 over {len(errs)} polls: parity {tot[0]} V-bit {tot[1]} C-CRC {tot[2]} Q-CRC {tot[3]}; "
              f"external rate readings {sorted(rates)}; IEC958 Audio {sorted(audio)}")
    err = d / "arecord.err"
    if err.exists():
        print("arecord stderr:", err.read_text().strip().replace("\n", " / "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
