// The filter sets (docs/filter-sets.md): the card with the list, which set plays and which one waits in the
// FPGA's other slot; and the page of one set (/set?id=...): its FIR, its bands and the curves of both. Used by
// app.js, which has $(), send(), updateButtons(), goTo() and the latest status, `current`.
// A set is known by its number: 0 is "Default", the others have the number of their place on the XIAO. The name is
// only shown, so renaming a set changes nothing else.
"use strict";

const SETS_MS = 15000;
let sets = null, setsAt = 0;        // GET /api/sets, and when it came
let viewed = null;                  // the number of the set whose page is open
let viewedSet = null;               // GET /api/sets/<number>; null: not here (yet)
let viewedCurve = false;            // its curves are there too
const rows = new Map();             // number -> its row in the list, kept as long as the set is there

function findSet(id) {
  return sets && sets.sets.find((s) => s.id === id);
}

function setName(id) {
  const s = findSet(id);
  return s ? s.name : `set ${id}`;      // the list is not here yet
}

// el("td", "text", "class"); children instead of text: an array.
function el(tag, content, cls) {
  const e = document.createElement(tag);
  if (Array.isArray(content)) e.append(...content);
  else if (content !== undefined) e.textContent = content;
  if (cls) e.className = cls;
  return e;
}

function setButton(text, click, label) {
  const b = el("button", text);
  b.type = "button";
  if (label) b.setAttribute("aria-label", label);
  b.addEventListener("click", () => click(b));
  return b;
}

function bandsText(s) {
  const [l, r] = s.bands;
  if (!l && !r) return "no bands";
  return l === r ? `${count(l, "band", "bands")} per channel` : `${count(l, "band", "bands")} left, ${r} right`;
}

function signed(v, digits = 1) {
  const t = Math.abs(v).toFixed(digits);
  return `${Number(t) === 0 ? "" : v < 0 ? "−" : "+"}${t}`;
}

function newRow(id) {
  const play = setButton("", () => send("POST", `/api/sets/${id}/play`, undefined, play));
  play.dataset.set = id;
  const now = el("span", "", "note");
  const view = el("a", "View", "button");
  view.href = `/set?id=${id}`;
  return { li: el("li", [el("div", [now, play, view], "row")]), play, now, view };
}

// Bring the list up to date. What is there already stays the same element, so nothing changes under a
// finger and the focus stays where it is.
function renderSets() {
  const ids = sets.sets.map((s) => s.id), before = document.activeElement;
  $("sets-none").hidden = true;
  if (ids.join() !== [...rows.keys()].join()) {
    const old = new Map(rows);
    rows.clear();
    for (const id of ids) rows.set(id, old.get(id) || newRow(id));
    $("set-list").replaceChildren(...[...rows.values()].map((r) => r.li));
    if (before.isConnected) before.focus({ preventScroll: true });
  }
  for (const s of sets.sets) {
    const r = rows.get(s.id);
    if (r.play.textContent === s.name) continue;
    r.play.textContent = s.name;
    r.view.setAttribute("aria-label", `View ${s.name}`);
  }
  markSets();
  renderSetPage();
  updateButtons();
}

// The FPGA's slot with this set, by its latest record; -1: none, or not known.
function slotOf(id) {
  const f = current && !current.link.stale ? current.fpga : null;
  return f && f.slots ? f.slots.findIndex((x) => x.set === id) : -1;
}

// The set that is on its way into the FPGA; null: none, or it is there already and only has to be switched to.
function loadingSet() {
  const id = busy && busy.dataset.set !== undefined ? Number(busy.dataset.set) : null;
  return id !== null && slotOf(id) < 0 ? id : null;
}

// What a set does now, from the latest status: "Active" and "Ready" are what the FPGA's records say, the
// button's colour is what was chosen.
function markSet(id, button, label) {
  const n = current && current.settings, chosen = n !== null && n.set === id, slot = slotOf(id);
  button.classList.toggle("on", chosen && !n.bypass);
  button.classList.toggle("chosen", chosen && n.bypass);
  button.setAttribute("aria-pressed", String(chosen));
  // on its own page also while Disable loads "Default"
  const wait = loadingSet(), text = wait !== null && (wait === id || (busy === $("set-disable") && id === viewed)) ? "Loading…" : chosen && n.bypass ? "Bypass on"
    : slot < 0 ? "" : slot === current.fpga.slot ? "Active" : "Ready";
  if (label.textContent !== text) label.textContent = text;
  label.classList.toggle("ok", text === "Active");
}

function markSets() {
  for (const [id, r] of rows) markSet(id, r.play, r.now);
  if (viewed === null) return;
  markSet(viewed, $("set-apply"), $("set-state"));
  // Disable is for this set alone: off while another one is chosen, and after it has done its work
  const off = $("set-disable"), idle = !current || current.settings.set !== viewed;
  if (idle === ("off" in off.dataset)) return;
  if (!idle) delete off.dataset.off;
  else {
    off.dataset.off = "";
    if (document.activeElement === off) $("set-apply").focus();     // to go back and forth with the keyboard
  }
  updateButtons();
}

async function getJson(path) {
  const r = await fetch(path, { cache: "no-store", signal: AbortSignal.timeout(POLL_TIMEOUT_MS) });
  const answer = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(answer.error || `HTTP ${r.status}`);
  return answer;
}

// The list: at the start, after each change here, and now and then, as the PC may change it.
async function updateSets(now) {
  if (now) setsAt = 0;              // until it has come
  if (sets && Date.now() - setsAt < SETS_MS) return;
  try {
    const next = await getJson("/api/sets");
    const was = viewed !== null && findSet(viewed);
    sets = next;
    setsAt = Date.now();
    const is = viewed !== null && findSet(viewed);
    renderSets();
    if (current) {              // the names are in the list
      renderSettings(current);
      renderSlots(current.fpga);
    }
    if (is && (!viewedSet || !viewedCurve || (was && is.crc !== was.crc))) await loadSet();   // or its contents have changed
  } catch (err) {                   // tried again at the next poll; a list from before stays
    if (sets) return;
    $("sets-none").textContent = `The list could not be loaded (${err.message}).`;
    $("sets-none").hidden = false;
  }
}

// --- the page of one set -----------------------------------------------------------------------

const TYPES = { peak: "peak", low_shelf: "low shelf", high_shelf: "high shelf", low_pass: "low pass",
                high_pass: "high pass", notch: "notch", all_pass: "all-pass", biquad: "biquad" };

function hertz(f) {
  return f < 1000 ? `${f < 100 ? f.toFixed(1) : f.toFixed(0)} Hz` : `${(f / 1000).toFixed(2)} kHz`;
}

// Called by showPage(). id: from the address, or null on the other pages.
function viewSet(id) {
  viewed = id;
  viewedSet = null;
  viewedCurve = false;
  if (id === null) return;
  $("set-apply").dataset.set = id;
  $("set-disable").hidden = id === 0;
  $("set-new-name").value = "";
  $("set-note").textContent = "Loading…";
  markSets();
  renderSetPage();
  loadSet();
}

async function loadSet() {
  const id = viewed;
  try {
    const s = await getJson(`/api/sets/${id}`);
    if (viewed !== id) return;    // another page has been opened meanwhile
    viewedSet = s;
    setText("view-fir", s.fir);
    setText("view-eq", bandsText(s));
    setText("view-preamp", `${signed(s.preamp_db)} dB`);
    const ms = s.delay.map((d) => (d / 48).toFixed(1));     // the FIR's alone, at 48 kHz
    setText("view-delay", ms[0] === ms[1] ? `${ms[0]} ms` : `${ms[0]} ms left, ${ms[1]} ms right`);
    $("set-bands").replaceChildren(...bandTables(s));
    if (!viewedCurve) $("set-curve").replaceChildren(el("p", "The curves are loading…", "note"));
    renderSetPage();
    const r = await fetch(`/api/sets/${id}/fir`, { cache: "no-store", signal: AbortSignal.timeout(POLL_TIMEOUT_MS) });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const fir = new Uint8Array(await r.arrayBuffer());
    if (viewed !== id) return;
    $("set-curve").replaceChildren(...curves(s, fir));
    viewedCurve = true;
  } catch (err) {                   // what is there already stays; tried again when the list comes
    if (viewed === id && !viewedCurve) {
      const text = `Could not be loaded (${err.message}).`;
      if (viewedSet) $("set-curve").replaceChildren(el("p", `The curves: ${text}`, "note"));
      else $("set-note").textContent = text;
    }
  }
  renderSetPage();
  updateButtons();
}

function renderSetPage() {
  if (viewed === null) return;
  const s = findSet(viewed), gone = sets !== null && !s;
  $("set-title").textContent = s ? s.name : gone ? "No set" : "";
  document.title = s ? `FPGA EQ: ${s.name}` : "FPGA EQ";
  if (gone) {
    viewedSet = null;
    $("set-note").textContent = "There is no such filter set on the box.";
  }
  $("set-view").hidden = !viewedSet;
  $("set-note").hidden = viewedSet !== null;
  $("set-change").hidden = !s || s.builtin;
  for (const [id, off] of [["set-apply", gone], ["set-delete", !s || s.in_use]]) {
    if (off) $(id).dataset.off = "";
    else delete $(id).dataset.off;
  }
  $("set-in-use").hidden = !s || !s.in_use;
}

// One table for each channel, in every set.
function bandTables(s) {
  const table = (title, bands) => {
    const body = el("tbody");
    if (!bands.length) body.append(el("tr", [el("td", "no bands")], "off"));
    for (const b of bands) {
      const raw = b.type === "biquad";
      body.append(el("tr", [el("td", (TYPES[b.type] || b.type) + (b.on ? "" : " (off)")),
                            el("td", raw ? "–" : hertz(b.f)),
                            el("td", b.gain_db === undefined ? "–" : `${signed(b.gain_db)} dB`),
                            el("td", raw ? "–" : b.q.toFixed(2))], b.on ? "" : "off"));
    }
    const head = el("tr", ["Band", "Frequency", "Gain", "Q"].map((t) => {
      const th = el("th", t);
      th.scope = "col";
      return th;
    }));
    return el("table", [el("caption", title), el("thead", [head]), body]);
  };
  return [table("Left", s.list[0]), table("Right", s.list[1])];
}

// A whole set at the frequencies fs: its level in dB, without the preamp, and its delay (group delay) in
// samples. From FIR, EQ and gain as the FPGA gets them. eq: the 1,024 words as hex digits, little-endian (model/eq_iir.py, bank_image()): 32 stages a channel of 8
// places, b0, b1, b2, -a1, -a2 in Q4.44; the first stage's place 5 is the gain, which also undoes the FIR's scale.
// fir: the 9,216 words as bytes (model/fir_coef.py, fir_image()): 8,192 taps a channel, 18 bits each, 2^17 = 1.
const TAPS = 8192;

function setResponse(eq, fir, preamp, channel, fs) {
  const coef = (stage, k) => {
    const at = 16 * (256 * channel + 8 * stage + k);
    let v = 0;
    for (let i = 5; i >= 0; i--) v = v * 256 + parseInt(eq.slice(at + 2 * i, at + 2 * i + 2), 16);
    return (v >= 2 ** 47 ? v - 2 ** 48 : v) / 2 ** 44;
  };
  const stages = [];
  for (let n = 0; n < 32; n++) {
    const [b0, b1, b2, a1, a2] = [0, 1, 2, 3, 4].map((k) => coef(n, k));
    if (b0 !== 1 || b1 || b2 || a1 || a2) stages.push([b0, b1, b2, -a1, -a2]);
  }
  const h = new Float64Array(TAPS);
  let first = TAPS, last = -1;              // the taps that are not 0
  for (let n = 0; n < TAPS; n++) {
    const bit = 18 * (TAPS * channel + n), at = bit >> 3;
    const v = (fir[at] | (fir[at + 1] << 8) | (fir[at + 2] << 16)) >> (bit & 7) & 0x3ffff;  // 18 + 6 bits: 3 bytes
    if (!v) continue;
    h[n] = (v & 0x20000 ? v - 0x40000 : v) / 2 ** 17;
    first = Math.min(first, n);
    last = n;
  }
  const gain = 20 * Math.log10(Math.abs(coef(0, 5))) - preamp;
  const dBof = (power) => 10 * Math.log10(Math.max(power, 1e-20));
  const level = [], delay = [];
  for (const f of fs) {
    const w = (2 * Math.PI * f) / 48000, c1 = Math.cos(w), s1 = -Math.sin(w), c2 = Math.cos(2 * w), s2 = -Math.sin(2 * w);
    // Of a polynomial in z^-1: |P|^2 and its delay, Re(sum of n p[n] z^-n / P). First the FIR, by Horner's rule.
    const later = (re, im, dr, di) => (dr * re + di * im) / Math.max(re * re + im * im, 1e-20);
    let re = 0, im = 0, dr = 0, di = 0;
    for (let n = last; n >= first; n--) {
      let t = re * c1 - im * s1 + h[n];
      im = im * c1 + re * s1;
      re = t;
      t = dr * c1 - di * s1 + n * h[n];
      di = di * c1 + dr * s1;
      dr = t;
    }
    let sum = gain + dBof(re * re + im * im), d = later(re, im, dr, di);
    for (const [b0, b1, b2, a1, a2] of stages) {
      for (const [p0, p1, p2, sign] of [[b0, b1, b2, 1], [1, a1, a2, -1]]) {
        const pr = p0 + p1 * c1 + p2 * c2, pi = p1 * s1 + p2 * s2;
        sum += sign * dBof(pr * pr + pi * pi);
        d += sign * later(pr, pi, p1 * c1 + 2 * p2 * c2, p1 * s1 + 2 * p2 * s2);
      }
    }
    level.push(sum);
    delay.push(d);
  }
  return { level, delay };
}

const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attrs, text) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  return e;
}

const FREQS = Array.from({ length: 1201 }, (_, i) => 20 * 1000 ** (i / 1200));   // 20 Hz to 20 kHz, 120 an octave

// The set's two graphs, level and delay, with one crosshair: pointer, or the arrow keys.
function curves(s, fir) {
  const r = [0, 1].map((c) => setResponse(s.eq, fir, s.preamp_db, c, FREQS));
  const zero = Math.min(...s.delay);        // 0 is the set's own delay, of the channel that is not held back
  const all = [];
  const show = (i) => all.forEach((p) => p.show(i));
  const note = "The EQ's bands are in the tables below.";
  all.push(
    plotView({ id: `level-${s.id}`, title: "Level", unit: "dB", digits: 1, data: r.map((x) => x.level), least: 6, most: 30,
               steps: [3, 6, 12], label: `The level of FIR and EQ together, without the preamp. ${note}` }, show),
    plotView({ id: `delay-${s.id}`, title: "Delay", unit: "ms", digits: 2, data: r.map((x) => x.delay.map((d) => (d - zero) / 48)),
               least: 5, most: 50, steps: [2, 5, 10, 20],
               label: `The delay of FIR and EQ together, against the set's filter delay. ${note}` }, show));
  return all.map((p) => p.box);
}

// One graph. least, most: how far its scale goes at least and at most, either way; what is beyond is cut off.
// showAll(i): the crosshair of all graphs at the point i, -1: none.
function plotView({ id, title, unit, digits, data: [left, right], least, most, steps, label }, showAll) {
  const same = left.every((v, i) => Math.abs(v - right[i]) < 0.005);
  const lines = same ? [["Left and right", "var(--left)", left]]
                     : [["Left", "var(--left)", left], ["Right", "var(--right)", right]];
  const values = lines.flatMap((x) => x[2]);
  const lo0 = Math.max(Math.min(...values, -least), -most), hi0 = Math.min(Math.max(...values, least), most);
  const step = steps.find((x) => hi0 - lo0 <= 5.4 * x) || steps.at(-1);
  const lo = Math.floor(lo0 / step) * step, hi = Math.ceil(hi0 / step) * step;
  const M = { l: 30, r: 8, t: 8, b: 20 };

  const box = el("div", undefined, "curve");
  const plot = svg("svg", { tabindex: 0, role: "img",
                            "aria-label": label });
  const tip = el("div", undefined, "tip");
  tip.hidden = true;
  box.append(el("h3", `${title}, ${unit}`), plot, tip);
  let width = 0, H = 0, at = -1, cross = null;
  const x = (i) => M.l + (i / (FREQS.length - 1)) * (width - M.l - M.r);
  const y = (v) => M.t + ((hi - v) / (hi - lo)) * (H - M.t - M.b);

  function draw() {
    if (!box.clientWidth || box.clientWidth === width) return;
    width = box.clientWidth;
    H = Math.round(Math.min(340, Math.max(190, width * 0.35)));
    plot.setAttribute("height", H);
    plot.setAttribute("viewBox", `0 0 ${width} ${H}`);
    plot.replaceChildren();
    for (let v = lo; v <= hi; v += step) {
      plot.append(svg("line", { class: v === 0 ? "zero" : "grid", x1: M.l, x2: width - M.r, y1: y(v), y2: y(v) }),
                  svg("text", { x: M.l - 6, y: y(v) + 4, "text-anchor": "end" }, signed(v, 0)));
    }
    const wide = width > 600, ticks = wide ? [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000] : [20, 100, 1000, 10000];
    for (const f of ticks) {
      const i = 400 * Math.log10(f / 20), text = f < 1000 ? f : `${f / 1000}k`;
      plot.append(svg("line", { class: "grid", x1: x(i), x2: x(i), y1: M.t, y2: H - M.b }),
                  svg("text", { x: f === 20000 ? width : x(i), y: H - 5, "text-anchor": f === 20000 ? "end" : "middle" },
                      f === 20 ? "20 Hz" : text));
    }
    const clip = `clip-${id}`, r = svg("clipPath", { id: clip });
    r.append(svg("rect", { x: M.l, y: M.t - 2, width: width - M.l - M.r, height: H - M.t - M.b + 4 }));
    plot.append(r);
    for (const [, color, v] of lines) {
      const d = v.map((a, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(a).toFixed(1)}`).join("");
      plot.append(svg("path", { d, style: `stroke: ${color}`, "clip-path": `url(#${clip})` }));
    }
    cross = svg("g", {});
    plot.append(cross);
    show(at);
  }

  function show(i) {
    at = i;
    tip.hidden = i < 0;
    cross.replaceChildren();
    if (i < 0) return;
    cross.append(svg("line", { class: "cross", x1: x(i), x2: x(i), y1: M.t, y2: H - M.b }));
    for (const [, color, v] of lines) {
      if (v[i] >= lo && v[i] <= hi) cross.append(svg("circle", { cx: x(i), cy: y(v[i]), r: 4, style: `fill: ${color}` }));
    }
    tip.replaceChildren(el("div", hertz(FREQS[i]), "note"), ...lines.map(([name, color, v]) => {
      const key = el("span", undefined, "key");
      key.style.borderColor = color;
      return el("div", [key, el("strong", `${signed(v[i], digits)} ${unit}`), ` ${name.toLowerCase()}`]);
    }));
    // beside the crosshair, on the side with more room
    const right = x(i) > width / 2;
    tip.style.left = right ? "" : `${x(i) + 10}px`;
    tip.style.right = right ? `${width - x(i) + 10}px` : "";
  }

  const last = FREQS.length - 1;
  const point = (ev) => {
    const px = ev.clientX - plot.getBoundingClientRect().left;
    showAll(Math.min(last, Math.max(0, Math.round(((px - M.l) / (width - M.l - M.r)) * last))));
  };
  plot.addEventListener("pointermove", point);
  plot.addEventListener("pointerdown", point);
  plot.addEventListener("pointerleave", () => showAll(-1));
  plot.addEventListener("blur", () => showAll(-1));
  plot.addEventListener("keydown", (ev) => {
    const by = { ArrowLeft: -20, ArrowRight: 20 }[ev.key];
    if (ev.key === "Escape") showAll(-1);
    if (!by) return;
    ev.preventDefault();
    showAll(Math.min(last, Math.max(0, at < 0 ? 680 : at + by)));      // starts at 1 kHz
  });
  new ResizeObserver(draw).observe(box);

  box.append(el("div", lines.map(([name, color]) => {
    const key = el("span", undefined, "key");
    key.style.borderColor = color;
    return el("span", [key, name]);
  }), "legend"));
  return { box, show };
}
