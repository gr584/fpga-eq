"""From measurements (host/measure.py) to filters for the box (docs/filter-design.md).

    uv run python host/design.py measurements/main_*.wav measurements/p?_*.wav --name room-1 --port 37
    uv run python host/design.py --demo --name demo          # a synthetic room, to see what comes out

The first file is the main seat; it counts twice, and the speakers' arrival times are taken there. Each
file must hold sweeps on A and on B, measured with the bypass on (--path dry).

It writes a folder, measurements/designs/<name>/:

    report.html         what was measured, what the correction does, all checks
    min, B, A, align    .npy: the FIR (channels A and B); .json: its EQ for fir_load.py
    design.json         the numbers

The variants (model/fir_design.py) have the same magnitude: "min" is minimum phase, "B" also corrects the
crossover's phase, "A" also the low end's (needs --port). "align" only sets level and time: the
comparison by ear. Their preamps make all of them equally loud. At the end it prints how to load them.

Exit status: 0 all checks passed, 1 a check failed (the files are there), 2 no design.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from model import fdw, meas  # noqa: E402
from model import fir_design as fd  # noqa: E402
from model import fir_verify as fv  # noqa: E402
from model.fir_design import GRID  # noqa: E402

FOLDER = HERE.parent / "measurements" / "designs"
WHAT = {"min": "minimum phase", "B": "crossover corrected", "A": "crossover and low end corrected",
        "align": "level and time only"}


def demo(positions: int = 9) -> list[fd.Position]:
    """The synthetic room of model/sim_room.py."""
    from model import sim_room  # noqa: PLC0415
    room, speakers, mics = sim_room.listening_room(positions)
    out = []
    for i, m in enumerate(mics):
        irs = [room.ir(s, m) for s in speakers]
        out.append(fd.Position(irs, [meas.arrival(x) for x in irs], f"seat {i}" if i else "main seat", 1.0 if i else 2.0))
    return out


def read(paths: list[Path], found: list) -> list[fd.Position]:
    """The positions; what the recordings' own checks say against them goes into `found`, as failed
    checks. Recordings with lost samples, clipping or a wrong clock are refused."""
    out = []
    for i, p in enumerate(paths):
        m = meas.load(p)
        for g in m.gates():
            if not g.ok and g.name in ("sum", "level", "clock"):
                raise fd.DesignError(f"{p.name} can't be used: {g.text}")
            if not g.ok:
                found.append(fv.Gate("measurement", False, f"{p.stem}: {g.name}: {g.text}"))
        if m.cal is None:
            found.append(fv.Gate("measurement", False, f"{p.stem}: made without the microphone's calibration"))
        box = m.meta.get("box") or {}
        if box.get("path") not in (None, "dry"):
            raise fd.DesignError(f"{p.name} was measured through a filter ({box['path']}), not with the bypass on")
        if len(set(box.get("delay") or [0])) > 1:
            raise fd.DesignError(f"{p.name}: the bypass delayed the speakers differently then ({box['delay']} samples)")
        ten = out[0] if out else None
        out.append(fd.Position.of(m, p.stem, 1.0 if i else 2.0))
        if ten and abs((out[-1].at[1] - out[-1].at[0]) - (ten.at[1] - ten.at[0])) > 0.003 * fd.FS:
            raise fd.DesignError(f"{p.name}: the speakers' distance is quite another one than in {paths[0].name}")
    return out


def preamps(v: fv.Verify) -> dict:
    """dB per variant: the corrections share the lowest that any of them needs, and "align" is turned
    down to their loudness."""
    full = [n for n in v.d.variants if n != "align"]
    low = min(v.preamp_db(n) for n in full)
    loud = lambda n: np.mean([v.loudness_db(n, c) for c in (0, 1)])              # noqa: E731
    return {n: low for n in full} | {"align": round(float(min(v.preamp_db("align"), low + loud(full[0]) - loud("align"))), 1)}


def write(folder: Path, d: fd.Design, v: fv.Verify, ps: list, pre: dict, gates: dict, loo: list, source: str) -> None:
    folder.mkdir(parents=True, exist_ok=False)
    for n, x in d.variants.items():
        np.save(folder / f"{n}.npy", x.taps)
        (folder / f"{n}.json").write_text(json.dumps(
            {"preamp_db": pre[n], "link": False, "channels": {"L": x.bands[0], "R": x.bands[1]}}, indent=1) + "\n",
            "utf-8", newline="\n")
    t = d.target
    (folder / "design.json").write_text(json.dumps({
        "format": 1, "made": time.strftime("%Y-%m-%d %H:%M:%S"), "positions": [p.name for p in ps], "source": source,
        "delay": list(d.delays), "delay_exact": [float(x) for x in d.delay],
        "target": {"level_db": t.level, "slope_db_per_octave": t.slope, "f_s": t.f_s, "f_ext": t.f_ext, "gain_db": t.gain},
        "f_lo": d.f_lo, "high_pass_hz": d.high_pass_hz,
        "crossover": [{"hz": x.hz, "error_ms": x.error_ms, "spread_ms": x.spread_ms, "ok": x.ok} for x in d.crossover],
        "cuts": d.cuts, "preamp_db": pre, "leave_one_out": loo,
        "checks": {n: [[g.name, g.ok, g.text] for g in x] for n, x in gates.items()}}, indent=1) + "\n", "utf-8", newline="\n")
    (folder / "report.html").write_text(report(folder.name, d, v, ps, pre, gates, loo, source), "utf-8", newline="\n")


# --- the report ----------------------------------------------------------------------------------------

CSS = """
.viz{color-scheme:light;--s:#fff;--t:#191919;--t2:#666;--grid:#e6e6e6;--c1:#257de0;--c2:#f47230;font:15px/1.5 system-ui,sans-serif;
 color:var(--t);background:var(--s);margin:0;padding:24px;box-sizing:border-box}
@media(prefers-color-scheme:dark){.viz{color-scheme:dark;--s:#191919;--t:#efefef;--t2:#9c9c9c;--grid:#333;--c1:#338ced;--c2:#e76624}}
.viz>*{max-width:1100px;margin-left:auto;margin-right:auto}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:24px}
figure{margin:0;position:relative}figcaption{font-weight:600}svg{width:100%;height:auto;display:block}
svg text{fill:var(--t2);font-size:12px}.key{color:var(--t2);font-size:13px;display:flex;gap:16px;flex-wrap:wrap}
.key i{display:inline-block;width:18px;height:0;border-top:2px solid;vertical-align:middle;margin-right:6px}
.tip{position:absolute;pointer-events:none;background:var(--s);border:1px solid var(--grid);border-radius:6px;padding:6px 8px;
 font-size:12px;white-space:pre;display:none}
table{border-collapse:collapse;font-size:13px}td,th{padding:4px 10px 4px 0;text-align:left;vertical-align:top;border-top:1px solid var(--grid)}
.wide{overflow-x:auto}.bad{font-weight:700}
"""
JS = """
const NS="http://www.w3.org/2000/svg",W=520,H=280,L=44,R=12,T=10,B=28;
const el=(n,a,p)=>{const e=document.createElementNS(NS,n);for(const k in a)e.setAttribute(k,a[k]);p.appendChild(e);return e};
for(const c of DATA){
 const fig=document.getElementById(c.id),svg=el("svg",{viewBox:`0 0 ${W} ${H}`,role:"img","aria-label":c.title},fig);
 const lx=Math.log(c.x0),hx=Math.log(c.x1),X=c.log?f=>L+(Math.log(f)-lx)/(hx-lx)*(W-L-R):f=>L+(f-c.x0)/(c.x1-c.x0)*(W-L-R);
 const Y=v=>T+(c.y1-Math.min(c.y1,Math.max(c.y0,v)))/(c.y1-c.y0)*(H-T-B);
 for(let v=c.y0;v<=c.y1+1e-9;v+=c.dy){el("line",{x1:L,x2:W-R,y1:Y(v),y2:Y(v),stroke:"var(--grid)"},svg);
  el("text",{x:L-6,y:Y(v)+4,"text-anchor":"end"},svg).textContent=+v.toFixed(2)}
 for(const [v,s] of c.ticks)el("text",{x:X(v),y:H-8,"text-anchor":"middle"},svg).textContent=s;
 for(const s of c.series)el("polyline",{points:s.y.map((v,i)=>`${X(c.x[i]).toFixed(1)},${Y(v).toFixed(1)}`).join(" "),fill:"none",
  stroke:`var(${s.c})`,"stroke-width":2,"stroke-linejoin":"round","stroke-dasharray":s.dash||"none"},svg);
 const hair=el("line",{y1:T,y2:H-B,stroke:"var(--t2)",visibility:"hidden"},svg),tip=document.createElement("div");tip.className="tip";fig.appendChild(tip);
 svg.addEventListener("pointermove",e=>{const r=svg.getBoundingClientRect(),px=(e.clientX-r.left)/r.width*W;let b=0;
  c.x.forEach((f,i)=>{if(Math.abs(X(f)-px)<Math.abs(X(c.x[b])-px))b=i});const x=X(c.x[b]);
  hair.setAttribute("x1",x);hair.setAttribute("x2",x);hair.setAttribute("visibility","visible");
  tip.textContent=`${c.log?Math.round(c.x[b])+" Hz":c.x[b].toFixed(2)+" ms"}\\n`+c.series.map(s=>`${s.n}: ${s.y[b].toFixed(c.log?1:3)}${c.log?" dB":""}`).join("\\n");
  tip.style.display="block";tip.style.top="40px";tip.style.left=Math.min(x/W*r.width+10,r.width-190)+"px"});
 svg.addEventListener("pointerleave",()=>{tip.style.display="none";hair.setAttribute("visibility","hidden")});
}
"""


def report(name: str, d: fd.Design, v: fv.Verify, ps: list, pre: dict, gates: dict, loo: list, source: str) -> str:
    e = html.escape
    main = next(n for n in ("A", "B", "min") if n in d.variants)
    f = fdw.log_grid(20.0, 20000.0, 24)
    at = lambda y: [round(float(x), 2) for x in np.interp(f, GRID, y)]          # noqa: E731
    ticks = [[20, "20"], [50, "50"], [100, "100"], [200, "200"], [500, "500"], [1000, "1k"], [2000, "2k"], [5000, "5k"],
             [10000, "10k"], [20000, "20k"]]
    charts, figs = [], []

    def chart(id_: str, title: str, series: list, **kw) -> None:
        charts.append({"id": id_, "title": title, "series": series} | kw)
        key = "".join(f'<span><i style="border-color:var({s["c"]});border-top-style:{"dashed" if s.get("dash") else "solid"}"></i>'
                      f'{e(s["n"])}</span>' for s in series)
        figs.append(f'<figure id="{id_}"><figcaption>{e(title)}</figcaption><div class="key">{key if len(series) > 1 else ""}</div></figure>')
    freq = {"x": [round(float(x), 1) for x in f], "x0": 20, "x1": 20000, "log": True, "ticks": ticks}
    side = ("A (left)", "B (right)")
    for c in (0, 1):
        chart(f"r{c}", f"{side[c]}: average of the positions, dB from the target",
              [{"n": "before", "c": "--c1", "y": at(v.over(c))}, {"n": "corrected", "c": "--c2", "y": at(v.over(c, main))},
               {"n": "target", "c": "--t2", "dash": "4 4", "y": [0.0] * len(f)}], y0=-18, y1=12, dy=6, **freq)
    for c in (0, 1):
        peaks = [b for b in d.bands[c]]
        chart(f"c{c}", f"{side[c]}: what the correction does, dB",
              [{"n": "FIR", "c": "--c1", "y": at(d.level[c])}, {"n": "IIR", "c": "--c2", "y": at(fd.bands_db(peaks))}],
              y0=-18, y1=12, dy=6, **freq)
    for c in (0, 1):
        h = d.variants[main].taps[:, c]
        t = np.arange(len(h)) / fd.FS * 1e3
        k = (t >= d.delay[c] / 48 - 8) & (t <= d.delay[c] / 48 + 8)
        chart(f"h{c}", f"{side[c]}: the FIR's taps ({main}) around the main one",
              [{"n": "tap", "c": "--c1", "y": [round(float(x), 5) for x in h[k]]}], x=[round(float(x), 3) for x in t[k]],
              x0=float(t[k][0]), x1=float(t[k][-1]), log=False, y0=-0.5, y1=1.25, dy=0.25,
              ticks=[[float(x), f"{x:.0f}" + (" ms" if i == 2 else "")] for i, x in enumerate(np.linspace(np.ceil(t[k][0]), np.floor(t[k][-1]), 3))])
    rows = "".join(f'<tr><td>{n}</td><td class="{"" if g.ok else "bad"}">{"✓ passed" if g.ok else "✗ FAILED"}</td>'
                   f"<td>{e(g.name)}</td><td>{e(g.text)}</td></tr>" for n, x in gates.items() for g in x)
    thirds = "".join(f"<tr><td>{x:.0f}</td>" + "".join(f"<td>{y:+.1f}</td>" for y in ys) + "</tr>" for x, *ys in zip(
        v.thirds(v.over(0), 25, 16000)[0], *(v.thirds(v.over(c, m), 25, 16000)[1] for c in (0, 1) for m in (None, main))))
    t = d.target
    cross = ", ".join(f"{'AB'[i]} {x.hz:.0f} Hz ({'used' if x.ok else 'not clear enough: not used'})" for i, x in enumerate(d.crossover))
    facts = [f"{len(ps)} positions: {', '.join(p.name for p in ps)}. {source}",
             f"Frequencies in Hz. Target: flat up to {t.f_s:.0f} Hz, then {t.slope:.2f} dB per octave, as the room itself. The speakers reach down to {t.f_ext:.0f} Hz here; "
             f"the FIR does nothing below {d.f_lo:.0f} Hz.",
             "Room peaks cut: " + ("; ".join(f"{'AB'[c]}: " + (", ".join(f"{x:.1f} Hz {g:.1f} dB (Q {q:.1f})" for x, q, g in d.cuts[c]) or "none") for c in (0, 1))) + ".",
             f"Crossover: {cross}. High-pass: {f'{d.high_pass_hz:.1f} Hz' if d.high_pass_hz else 'none'}.",
             f"Delay: {d.delays[0]} and {d.delays[1]} samples. Preamps: " + ", ".join(f"{n} {x:.1f} dB" for n, x in pre.items()) + " (equally loud).",
             "A design that does not know a position, tried on it (rms from the target, dB, worst case): "
             + (lambda x: f"{x[2]:.1f} before, {x[3]:.1f} after." if x else "needs two positions.")(max(loo, key=lambda x: x[3] - x[2], default=None))]
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<title>{e(name)}</title><style>{CSS}</style></head><body class="viz"><h1>Filter design: {e(name)}</h1><ul>'
            + "".join(f"<li>{e(x)}</li>" for x in facts) + f'</ul><div class="charts">{"".join(figs)}</div><h2>Checks</h2><div class="wide"><table>'
            f'<tr><th>Variant</th><th>Result</th><th>Check</th><th></th></tr>{rows}</table></div><h2>Table: dB from the target, 1/3 octave</h2>'
            f'<div class="wide"><table><tr><th>Hz</th><th>A before</th><th>A corrected</th><th>B before</th><th>B corrected</th></tr>{thirds}</table></div>'
            f"<script>const DATA={json.dumps(charts).replace('</', '<\\/')};{JS}</script></body></html>\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", type=Path, nargs="*", help="recordings of measure.py, the main seat first")
    ap.add_argument("--name", required=True, help="of the new folder and, with the variant, of the filter in the box")
    ap.add_argument("--demo", action="store_true", help="a synthetic room instead of files")
    ap.add_argument("--port", type=float, metavar="HZ", help="tuning of the speakers' ports, from their data: no boost below it; variant A needs it")
    ap.add_argument("--crossover", type=float, metavar="HZ", help="the speakers' crossover (4th-order Linkwitz-Riley), instead of the one found")
    ap.add_argument("--room-below", type=float, default=200.0, metavar="HZ", help="where the room's own resonances end (default 200)")
    ap.add_argument("--max-boost", type=float, default=fd.MAX_BOOST, metavar="DB", help="0 to 6 (default 6): less boost costs less loudness")
    ap.add_argument("--delay", type=int, default=fd.DELAY, metavar="N", help="latency of the filter, samples (default 1024)")
    ap.add_argument("--out", type=Path, default=FOLDER)
    args = ap.parse_args(argv)
    if bool(args.files) == args.demo:
        ap.error("give recordings, or --demo")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,18}", args.name):
        ap.error("--name: 1 to 18 letters, digits, '-' or '_' (it becomes the filter's name in the box)")
    folder = args.out / args.name
    if folder.exists():
        ap.error(f"{folder} is there already: take another name")
    kw = dict(f_s=args.room_below, crossover_hz=args.crossover, port_hz=args.port, delay=args.delay, max_boost=args.max_boost)
    try:
        if not 128 <= args.delay <= 4096:
            raise fd.DesignError("the delay must be 128 to 4096 samples")
        found: list = []
        ps = demo() if args.demo else read(args.files, found)
        d = fd.design(ps, **kw)
        v = fv.Verify(d, ps)
        gates = {n: v.gates(n) for n in d.variants}
        loo = fv.leave_one_out(ps, **kw) if len(ps) > 1 else []
    except (fd.DesignError, meas.MeasError, OSError, KeyError) as e:
        print(f"no design: {e}")
        return 2
    if len(ps) < fd.FEW:
        found.append(fv.Gate("positions", False, f"only {len(ps)} measured: what is the speaker and what the room can't be told "
                             f"apart (nothing is corrected above 1 kHz; at least {fd.FEW}, better 9)"))
    for n in gates:
        gates[n] += found
    if loo:
        worse = [x for x in loo if x[3] >= x[2]]
        g = fv.Gate("leave one out", not worse, "a design without a position improves it, at all of them" if not worse else
                    f"without it the design makes {ps[worse[0][0]].name} worse ({'AB'[worse[0][1]]}: {worse[0][2]:.1f} -> {worse[0][3]:.1f} dB)")
        for n in gates:
            if n != "align":
                gates[n].append(g)
    pre = preamps(v)
    write(folder, d, v, ps, pre, gates, loo, "A SYNTHETIC ROOM, not a measurement." if args.demo else "")
    ok = True
    for n, x in gates.items():
        bad = [g for g in x if not g.ok]
        ok &= not bad
        print(f"{n:<6} {WHAT[n]}: " + ("all checks passed" if not bad else ""))
        for g in bad:
            print(f"       FAILED {g.name}: {g.text}")
    if not args.port:
        print(f"note: without --port (from the speakers' data) nothing is boosted below {fd.SAFE_PORT:.0f} Hz, and there is no variant A")
    print(f"{folder / 'report.html'}\nto load one of them, for example:")
    best = "B" if "B" in d.variants else "min"
    print(f"  uv run python host/fir_load.py \"{folder / best}.npy\" --eq \"{folder / best}.json\" --delay {d.delays[0]},{d.delays[1]} "
          f"--store {args.name}-{best}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
