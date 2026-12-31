// FPGA EQ status page: polls /api/status (and /api/events on the events page) and sends the input,
// bypass, mute and settings commands.
"use strict";

const POLL_MS = 1000;
const POLL_TIMEOUT_MS = 4000;   // a XIAO without power never answers
const $ = (id) => document.getElementById(id);

function setText(id, text, cls) {
  const el = $(id);
  el.textContent = text;
  el.className = cls || "";
}

function showMessage(text) {
  const el = $("message");
  el.textContent = text || "";
  el.hidden = !text;
}

function rate(hz) {
  return hz ? `${hz / 1000} kHz` : "–";
}

function count(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

function uptime(sec) {
  const d = Math.floor(sec / 86400), h = Math.floor(sec / 3600) % 24;
  const m = Math.floor(sec / 60) % 60, x = sec % 60;
  if (d) return `${d} d ${h} h ${m} min`;
  if (h) return `${h} h ${m} min`;
  if (m) return `${m} min ${x} s`;
  return `${x} s`;
}

// A time in microseconds, to three digits.
function duration(us) {
  if (us < 1000) return `${us.toPrecision(3)} µs`;
  if (us < 1e6) return `${(us / 1000).toPrecision(3)} ms`;
  return us < 1e8 ? `${(us / 1e6).toPrecision(3)} s` : uptime(Math.round(us / 1e6));
}

// Limits as selftest.py --sensors: AMD DS181 (speed grade -1), the 3.3 V rail +/-5 %. VU:
// 4.5 to 5.5 V, the note on the Cmod A7's schematic.
const LIMITS = { vccint_v: [0.95, 1.05], vccaux_v: [1.71, 1.89], vccbram_v: [0.95, 1.05],
                 dip15_v: [3.135, 3.465], temperature_c: [0, 85],
                 rail_5v_v: [4.5, 5.5], rail_3v3_v: [3.135, 3.465] };

function inLimits(v, key) {
  const [lo, hi] = LIMITS[key];
  return v >= lo && v <= hi;
}

// A rail over the last second: average (lowest–highest).
function rail(id, w, key, digits, note) {
  if (!w) return setText(id, "not available");
  const n = (v) => v.toFixed(digits);
  setText(id, `${n(w.avg)} V (${n(w.min)}–${n(w.max)})${note || ""}`,
          inLimits(w.min, key) && inLimits(w.max, key) ? "" : "warn");
}

function renderXiao(x) {
  setText("xiao-status", "running", "ok");
  setText("xiao-uptime", `${uptime(x.uptime_s)}, last start: ${x.last_reset}`,
          ["power-on", "software"].includes(x.last_reset) ? "" : "warn");
  setText("xiao-temp", x.temperature_c === null ? "not available" : `${x.temperature_c.toFixed(1)} °C`,
          x.temperature_c > 80 ? "warn" : "");
  // good to about 0.1 V: two decimals
  const low = (v) => (v === null ? "" : `, lowest ${v.toFixed(2)}`);
  rail("xiao-5v", x.rail_5v_v, "rail_5v_v", 2, low(x.rail_5v_lowest_v));
  rail("xiao-3v3", x.rail_3v3_v, "rail_3v3_v", 2, low(x.rail_3v3_lowest_v));
}

// Whether the FPGA runs, from its records, the lock wire and the 3.3 V rail.
const STATES = {
  running: ["running", "ok"],
  starting: ["starting: its PLL locked just now", "warn"],
  no_records: ["PLL locked, but no records arrive: check the UART wires", "bad"],
  unlocked: ["stopped: the PLL has no lock", "bad"],
  no_power: ["stopped: the 3.3 V rail is down", "bad"],
  silent: ["no records arrive: the FPGA is not configured, or its wires are off", "bad"],
  not_seen: ["no record since the XIAO started", "bad"],
  wrong_format: ["sends records of another format: update the FPGA or the XIAO", "bad"],
  wire_fault: ["running, but its lock wire is low or off: no commands are sent", "bad"],
};

function renderMonitor(s) {
  const m = s.monitor, w = m.lock_wire, n = s.fpga_sensors;
  const [text, cls] = STATES[m.state] || [m.state, "bad"];
  setText("fpga-status", (s.link.transport === "mock" ? "mock FPGA, " : "") + text, cls);
  // The XIAO sends commands only while the FPGA's lock has been steady for 100 ms.
  ready = m.uart_output_on;
  updateButtons();

  // The PLL's lock on its own wire. Nothing drives the wire if it is open or the FPGA is not
  // configured; without power the FPGA's pin reads low and means nothing either.
  if (!w.driven || m.state === "no_power") {
    setText("pll-lock", "no signal", "warn");
  } else {
    setText("pll-lock", w.high ? "locked" : "unlocked", w.high ? "ok" : "bad");
  }

  // Counted by the XIAO since its start. Not only lock losses: the wire also goes low while the
  // FPGA is reloaded or without power.
  setText("wire-dips", `${w.dips}` +
          (w.dips ? `, last ${duration(w.last_us)}, longest ${duration(w.longest_us)}` : "") +
          (w.cut_offs ? `; counting paused ${count(w.cut_offs, "time", "times")}: too many edges` : ""),
          w.cut_offs ? "warn" : "");

  if (n) {
    let pll = "no lock loss since configuration";
    if (n.pll_lock_losses) {
      pll = `${count(n.pll_lock_losses, "lock loss", "lock losses")} (${count(n.lock_tests, "test", "tests")}), ` +
            count(n.watchdog_resets, "watchdog reset", "watchdog resets") +
            (s.link.stale ? "" : `, last ${uptime(n.since_reset_s)} ago`);
      if (m.last_outage_us !== null) {
        pll += `; unlocked ${duration(m.last_outage_us)}, longest ${duration(m.longest_outage_us)}`;
      }
    }
    setText("sens-pll", pll, n.pll_lock_losses ? "warn" : "ok");
  }

  $("events-link").textContent = `View (${m.events_total + (n ? n.pll_lock_losses : 0)})`;
}

// The rails' lowest values around an event, by who measured them.
function lowest(e) {
  const by = (adc, rails) => {
    const v = rails.filter((x) => x[1] !== null).map((x) => `${x[0]} rail read ${x[1].toFixed(2)} V`);
    return v.length ? [`${adc} ${v.join(", ")}`] : [];
  };
  const low = [...by("XIAO ADC", [["5 V", e.rail_5v_min_v], ["3.3 V", e.rail_3v3_min_v]]),
               ...by("FPGA ADC", [["3.3 V", e.dip15_min_v]])];
  return low.length ? [`lowest: ${low.join("; ")}`] : [];
}

function wdResets(n) {
  return n ? [count(n, "watchdog reset", "watchdog resets")] : [];
}

function lossText(x) {
  return [`PLL lost its lock (no. ${x.id})`,
          ...(x.lock_test ? ["test"] : []),
          ...(x.outage_us !== null ? [`unlocked ${duration(x.outage_us)}`] : []),
          ...(x.after_previous_us !== null ? [`${duration(x.after_previous_us)} after the one before`] : []),
          ...wdResets(x.watchdog_resets)];
}

function eventText(e) {
  if (e.kind === "records_stopped") return ["records stopped", (STATES[e.state] || [e.state])[0]];
  if (e.kind === "records_back") return ["records back"];
  if (e.kind !== "configured") return [e.kind];
  const b = e.before;       // the counters that started again
  return ["FPGA configured again",
          `before: build ${b.build || "unknown"}, up ${uptime(b.uptime_s)}, ` +
          [`${count(b.pll_lock_losses, "lock loss", "lock losses")} (${count(b.lock_tests, "test", "tests")})`,
           ...wdResets(b.watchdog_resets),
           ...(b.longest_outage_us !== null ? [`longest ${duration(b.longest_outage_us)}`] : [])].join(", ")];
}

// The FPGA's lock losses and the XIAO's own events in one list. a: /api/events, received age
// seconds ago.
function renderEvents(a, age) {
  const list = [...a.events.map((e) => [e, eventText(e), false]),
                ...a.losses.map((x) => [x, lossText(x), !x.lock_test])];
  list.sort((p, q) => p[0].ago_s - q[0].ago_s);     // stable: the order within a second stays
  $("event-list").replaceChildren(...list.map(([e, parts, bad]) => {
    const li = document.createElement("li");
    if (e.wire_us !== null) parts.push(`wire low ${duration(e.wire_us)}`);
    if ((e.gap_ms ?? null) !== null) parts.push(`${e.gap_ms} ms without records`);
    li.textContent = `${uptime(e.ago_s + age)} ago: ${[...parts, ...lowest(e)].join("; ")}`;
    li.className = bad ? "bad" : "";
    return li;
  }));

  const total = a.losses_total, held = Math.min(total ?? 0, LOSSES_KEPT);
  const losses = total === null ? "No record from the FPGA yet."
    : `PLL lock losses since the FPGA was configured: ${total}` +
      (a.losses.length < held ? ` (${a.losses.length} of the last ${held} received so far).`
       : total > held ? ` (the last ${held} are listed).` : ".");
  const own = `Other events since the XIAO started: ${a.events_total}` +
    (a.events_total > a.events.length ? ` (the last ${a.events.length} are listed).` : ".");
  $("events-note").textContent = `${losses} ${own} Newest first.`;
}

// The list is loaded only while its page is open: at once, when its numbers change (and three
// times after that: the FPGA's stored losses and the rails' readings follow within a second),
// and now and then.
const LOSSES_KEPT = 32;
const EVENTS_MS = 15000;
let events = null, eventsAt = 0, eventsKey = "", eventsSoon = 0;

async function updateEvents(s) {
  if ($("events-page").hidden) return;
  const key = s ? `${s.monitor.events_total} ${s.fpga_sensors && s.fpga_sensors.pll_lock_losses}` : eventsKey;
  if (key !== eventsKey) {
    eventsKey = key;
    eventsSoon = 4;
  }
  let error = "";
  if (!events || eventsSoon > 0 || Date.now() - eventsAt > EVENTS_MS) {
    try {
      const r = await fetch("/api/events", {
        cache: "no-store",
        signal: AbortSignal.timeout(POLL_TIMEOUT_MS),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      events = await r.json();
      eventsAt = Date.now();
      if (eventsSoon > 0) eventsSoon--;
    } catch (err) {         // tried again at the next poll; a list from before stays
      error = `The list could not be loaded (${err.message}). `;
    }
  }
  if (events) renderEvents(events, Math.floor((Date.now() - eventsAt) / 1000));
  if (error) $("events-note").textContent = error + (events ? $("events-note").textContent : "");
}

function renderSensors(s) {
  const n = s.fpga_sensors;
  const none = $("sens-none");
  if (!n) {
    none.textContent = s.fpga ? "This FPGA build reports no sensors." : "No record from the FPGA yet.";
    none.hidden = false;
    $("sens-list").hidden = true;
    return;
  }
  none.hidden = true;
  $("sens-list").hidden = false;

  setText("fpga-build", n.build || "unknown");
  // Since configuration: a lock loss resets the design but not this counter.
  setText("fpga-uptime", uptime(n.uptime_s));
  if (n.temperature_c === null) {
    setText("sens-temp", "not read yet");
  } else {
    setText("sens-temp", `${n.temperature_c.toFixed(1)} °C`,
            inLimits(n.temperature_c, "temperature_c") ? "" : "warn");
  }
  rail("sens-3v3", n.dip15_v, "dip15_v", 3, n.dip15_full_scale ? ", at the end of the range" : "");
  rail("sens-vccint", n.vccint_v, "vccint_v", 3);
  rail("sens-vccaux", n.vccaux_v, "vccaux_v", 3);
  rail("sens-vccbram", n.vccbram_v, "vccbram_v", 3);

  // The board's 12 MHz (the USB chip's) measured with X501, the 50 MHz that clocks the FPGA.
  const ppm = n.ref_12mhz_ppm;
  if (n.ref_12mhz_hz === null) {
    setText("sens-ref", "not measured yet");
  } else if (ppm === null) {
    setText("sens-ref", "not running", "warn");
  } else {
    setText("sens-ref", `${(n.ref_12mhz_hz / 1e6).toFixed(3)} MHz`,
            Math.abs(ppm) <= 100 ? "" : "warn");
  }
  const wd = n.watchdog_clock_hz;
  setText("sens-wd", wd === null ? "not measured yet" : `${(wd / 1e6).toFixed(3)} MHz`,
          wd === null || (wd >= 32.5e6 && wd <= 97.5e6) ? "" : "bad");
}

// The settings: what was last applied, whether it is saved, and whether the FPGA plays it. What the
// FPGA has is unknown while its records are old.
const DIFFERENCES = { input: "input", bypass: "bypass", eq: "EQ", fir: "FIR" };

function renderSettings(s) {
  const n = s.settings, known = s.fpga !== null && !s.link.stale;
  setText("set-applied", `${n.input === 2 ? "coax" : "optical"}, ` +
          (n.fir === null ? "" : `FIR ${n.fir}, `) + (n.eq_crc === null ? "no EQ" : `EQ ${n.eq_crc}, bypass ${n.bypass ? "on" : "off"}`));
  if (n.load_error !== null) setText("set-saved", `can't be used, so the box started muted: ${n.load_error}`, "bad");
  else if (!n.saved) setText("set-saved", "nothing saved yet", "warn");
  else setText("set-saved", n.unsaved_changes ? "other settings: unsaved changes" : "yes", n.unsaved_changes ? "warn" : "ok");

  const why = n.error ? `: ${n.error}` : "";
  if (!known) {
    setText("set-fpga", "unknown");
  } else if (n.state !== "idle") {
    setText("set-fpga", (n.state === "paused" ? `not restored, paused for ${uptime(n.pause_s)}` : "being restored") + why,
            n.error ? "bad" : "warn");
  } else if (s.fpga.input === 3) {
    setText("set-fpga", "the test source plays", "warn");
  } else if (n.fpga_differs.length) {
    setText("set-fpga", `differs: ${n.fpga_differs.map((x) => DIFFERENCES[x] || x).join(", ")}${why}`, "warn");
  } else {
    setText("set-fpga", `as applied${why}`, n.error ? "warn" : "ok");
  }
}

// A button that switches something on and off (null: unknown).
function setSwitch(id, name, on) {
  const b = $(id);
  b.textContent = `${name}: ${on === null ? "unknown" : on ? "on" : "off"}`;
  b.classList.toggle("on", on === true);
  b.dataset.state = on ? "1" : "0";
}

function render(s) {
  const f = s.fpga;
  setText("firmware", s.firmware);
  setText("wifi", s.wifi.connected ? `${s.wifi.ip}, ${s.wifi.rssi_dbm} dBm` : "not connected",
          s.wifi.rssi_dbm < -80 ? "warn" : "");
  setText("records", `${s.link.records}, lost ${s.link.records_lost}, CRC errors ${s.link.crc_errors}` +
          (s.link.wrong_format ? `, ${s.link.wrong_format} of another format` : ""),
          s.link.records_lost || s.link.crc_errors || s.link.wrong_format ? "warn" : "");
  renderXiao(s.xiao);
  renderMonitor(s);
  renderSensors(s);
  renderSettings(s);

  // An old record says nothing about now: its values are greyed, under a note with their age,
  // and what the audio does at the moment is unknown. With no record at all (the XIAO has
  // restarted) an open page forgets what it showed.
  const old = f !== null && s.link.stale;
  for (const el of document.querySelectorAll(".fpga")) el.classList.toggle("stale", old);
  for (const el of document.querySelectorAll(".stale-note")) {
    el.hidden = !old;
    el.textContent = `Last known, ${duration(s.link.age_ms * 1000)} ago`;
  }

  for (const b of document.querySelectorAll("#inputs button")) {
    b.classList.toggle("on", f !== null && Number(b.dataset.input) === f.input);
  }
  if (!f) {
    for (const id of ["rx", "muted", "activity", "fir", "eq-kind", "eq-bank", "eq-crc", "eq-commits",
                      "frames", "commands", "errors"]) setText(id, "unknown");
    setSwitch("bypass", "Bypass", null);
    setSwitch("mute", "Mute", null);
    return;
  }
  if (old) {
    for (const id of ["rx", "muted", "activity"]) setText(id, "unknown");
  } else {
    setText("rx", f.rx.locked ? `locked, ${rate(f.rx.rate_hz)}` : "no signal",
            f.rx.locked ? "ok" : "warn");
    // f.muted: by itself, for want of a valid input; f.mute: the button
    setText("muted", f.mute.by_reset ? "muted until the settings are back" : f.muted ? "muted"
            : f.mute.on ? "muted by the Mute button" : "playing",
            f.muted || f.mute.on ? "warn" : "ok");
    setText("activity", `optical ${f.activity[0] ? "yes" : "no"}, coax ${f.activity[1] ? "yes" : "no"}`);
  }

  setSwitch("bypass", "Bypass", f.eq.bypass);
  setSwitch("mute", "Mute", f.mute.on);
  // the filter ahead of the EQ, whether or not the bypass is on; its name only if the settings know it
  const known = s.settings.fir !== null && !s.settings.fpga_differs.includes("fir");
  setText("fir", !f.fir.taps ? "this FPGA build has none" : f.path.source === "delay" ? "none"
          : known ? s.settings.fir : `not from the settings (bank ${f.path.source.toUpperCase()})`);
  setText("eq-kind", `${f.eq.biquads} biquads per channel` +
          (f.eq.change_running ? ", change running" : ""));
  setText("eq-bank", `${f.eq.bank}` + (f.eq.upload_open ? " (upload open)" : ""));
  setText("eq-crc", f.eq.crc === "00000000" ? "none since reset" : f.eq.crc);
  setText("eq-commits", String(f.eq.commits));

  // Counted by the FPGA since its last reset: the command frames that came in whole on each
  // port, and what became of the commands (a damaged frame counts as rejected).
  const c = f.commands;
  setText("frames", `USB ${c.frames_usb}, XIAO ${c.frames_xiao}`);
  setText("commands", `accepted ${c.accepted}, rejected ${c.rejected}`);
  const e = f.errors;
  setText("errors", `parity ${e.parity}, coding ${e.coding}, unlocks ${e.rx_unlocks}/${e.tracker_unlocks}`,
          e.parity || e.coding ? "warn" : "");
}

// While the XIAO can't be reached the page is greyed out and its buttons are off. They are also
// off while the XIAO sends the FPGA no commands, and a button whose command is still running.
let reachable = true;
let ready = true;
let busy = null;

function updateButtons() {
  for (const b of document.querySelectorAll("button")) {
    // saving needs no FPGA
    b.disabled = !reachable || (!ready && b.id !== "save") || b === busy;
  }
  $("export").classList.toggle("disabled", !reachable);
}

function setReachable(on) {
  reachable = on;
  document.body.classList.toggle("unreachable", !on);
  updateButtons();
}

async function poll() {
  try {
    const r = await fetch("/api/status", {
      cache: "no-store",
      signal: AbortSignal.timeout(POLL_TIMEOUT_MS),
    });
    if (!r.ok) throw new Error(`status: HTTP ${r.status}`);
    const s = await r.json();
    render(s);
    setReachable(true);
    if ($("message").dataset.source === "poll") showMessage("");
    await updateEvents(s);
  } catch (err) {
    // It answers one request at a time, and settings with an EQ take seconds.
    if (busy) return;
    setReachable(false);
    setText("xiao-status", "not reachable", "bad");
    setText("fpga-status", "unknown");
    setText("pll-lock", "unknown");
    showMessage(`Cannot reach the controller: ${err.message}`);
    $("message").dataset.source = "poll";
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

// body: an object, a string that is JSON already, or nothing.
async function send(method, path, body, button) {
  busy = button;
  updateButtons();
  try {
    const r = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json" },
      body: typeof body === "object" ? JSON.stringify(body) : body,
    });
    const answer = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(answer.error || `HTTP ${r.status}`);
    render(answer);
    showMessage("");
  } catch (err) {
    showMessage(`Not ${path.endsWith("/save") ? "saved" : "applied"}: ${err.message}`);
    $("message").dataset.source = "command";
  } finally {
    if (busy === button) busy = null;
    updateButtons();
  }
}

for (const b of document.querySelectorAll("#inputs button")) {
  b.addEventListener("click", () => send("PUT", "/api/input", { input: Number(b.dataset.input) }, b));
}
$("bypass").addEventListener("click", (ev) => {
  send("PUT", "/api/bypass", { bypass: ev.currentTarget.dataset.state !== "1" }, ev.currentTarget);
});
$("mute").addEventListener("click", (ev) => {
  send("PUT", "/api/mute", { mute: ev.currentTarget.dataset.state !== "1" }, ev.currentTarget);
});
$("save").addEventListener("click", (ev) => send("POST", "/api/settings/save", undefined, ev.currentTarget));
$("restore").addEventListener("click", (ev) => send("POST", "/api/settings/restore", undefined, ev.currentTarget));
$("import").addEventListener("click", () => $("import-file").click());
$("import-file").addEventListener("change", async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";                 // the same file again is a change too
  if (file) send("PUT", "/api/settings", await file.text(), $("import"));     // the XIAO checks it
});

// The pages are all in index.html, which the firmware serves at each of their addresses
// (FILES in main/web.c): the status at /, the events at /events. Links between them switch
// without loading anything, so they work while the XIAO can't be reached too.
function showPage() {
  const events = location.pathname === "/events";
  $("status-page").hidden = events;
  $("events-page").hidden = !events;
  document.title = events ? "FPGA EQ: events" : "FPGA EQ";
  window.scrollTo(0, 0);
  updateEvents(null);
}
for (const a of document.querySelectorAll('a[href^="/"]')) {
  a.addEventListener("click", (ev) => {
    if (ev.ctrlKey || ev.shiftKey || ev.metaKey || ev.altKey) return;   // a new tab or window
    ev.preventDefault();
    history.pushState(null, "", a.href);
    showPage();
  });
}
window.addEventListener("popstate", showPage);
showPage();

poll();
