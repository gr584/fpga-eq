// FPGA EQ status page: polls /api/status (and /api/events on the events page) and sends the input,
// bypass, mute, auto idle and settings commands. The filter sets are in sets.js.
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

// A date and time here; without the date if it is the same day as `after`.
function dateTime(ms, after = null) {
  const two = (n) => String(n).padStart(2, "0");
  const day = (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
  const d = new Date(ms), time = [d.getHours(), d.getMinutes(), d.getSeconds()].map(two).join(":");
  return after !== null && day(d) === day(new Date(after)) ? time : `${day(d)} ${time}`;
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

// A rail over the last second: average (lowest–highest), and its lowest since the start.
function rail(id, w, key, digits, low, note) {
  if (!w) return setText(id, "not available");
  const n = (v) => v.toFixed(digits);
  setText(id, `${n(w.avg)} V (${n(w.min)}–${n(w.max)})${note || ""}${low ? `, lowest ${n(low)}` : ""}`,
          inLimits(w.min, key) && inLimits(w.max, key) ? "" : "warn");
}

function renderXiao(x) {
  setText("xiao-status", "running", "ok");
  setText("xiao-uptime", `${uptime(x.uptime_s)}, last start: ${x.last_reset}`,
          ["power-on", "software"].includes(x.last_reset) ? "" : "warn");
  setText("xiao-temp", x.temperature_c === null ? "not available" : `${x.temperature_c.toFixed(1)} °C`,
          x.temperature_c > 80 ? "warn" : "");
  // good to about 0.1 V: two decimals
  rail("xiao-5v", x.rail_5v_v, "rail_5v_v", 2, x.rail_5v_lowest_v);
  rail("xiao-3v3", x.rail_3v3_v, "rail_3v3_v", 2, x.rail_3v3_lowest_v);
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
    const v = rails.filter((x) => (x[1] ?? null) !== null).map((x) => `${x[0]} rail read ${x[1].toFixed(2)} V`);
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

// Why the XIAO had no Wi-Fi.
const WIFI_CAUSES = {
  starting: "nothing had happened yet",
  no_start: "its Wi-Fi driver did not start",
  refused: "its Wi-Fi driver refused to connect",
  no_answer: "a try to connect never came to an end",
  not_joined: "it could not join the network, or lost it",
  no_address: "it joined the network, but got no address",
  stuck: "its Wi-Fi driver hung",
};

function outageText(e) {
  return [`Wi-Fi outage, lasted ${uptime(Math.round(e.lasted_s))} until ${dateTime(e.at, e.at - e.lasted_s * 1000)}`,
          ...(e.test ? ["test"] : []),
          WIFI_CAUSES[e.cause] || e.cause,
          ...(e.reason !== null ? [`reason ${e.reason}${e.reason_text ? ` (${e.reason_text})` : ""}`] : []),
          ...(e.error !== null ? [e.error] : []),
          ...(e.driver_restarts ? [count(e.driver_restarts, "restart of the Wi-Fi driver", "restarts of the Wi-Fi driver")] : [])];
}

function eventText(e) {
  if (e.kind === "wifi_outage") return outageText(e);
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

// When the XIAO started, by this device's clock. The XIAO has no date, only the time since its start, so the dates are
// made here: also those of events from before it had a network. Kept from one list to the next, so that they don't jump
// with the time an answer takes; a start later than that means that it has restarted, or that the clocks have drifted apart.
let started = null;

function dateEvents(a) {
  const t = Date.now() - a.uptime_s * 1000;
  if (!(t >= started && t <= started + POLL_TIMEOUT_MS)) started = t;      // (also if it is null or not a number)
  for (const e of [...a.events, ...a.losses]) e.at = started + (a.uptime_s - e.ago_s) * 1000;
}

// The FPGA's lock losses and the XIAO's own events in one list, by when they began. a: /api/events, with dates.
function renderEvents(a) {
  const list = [...a.events.map((e) => [e, eventText(e), e.kind === "wifi_outage" && !e.test]),
                ...a.losses.map((x) => [x, lossText(x), !x.lock_test])];
  const began = (e) => e.at - (e.lasted_s ?? 0) * 1000;
  list.sort((p, q) => began(q[0]) - began(p[0]));   // stable: the order of equal times stays
  $("event-list").replaceChildren(...list.map(([e, parts, bad]) => {
    const li = document.createElement("li");
    if ((e.wire_us ?? null) !== null) parts.push(`wire low ${duration(e.wire_us)}`);
    if ((e.gap_ms ?? null) !== null) parts.push(`${e.gap_ms} ms without records`);
    li.textContent = `${dateTime(began(e))}: ${[...parts, ...lowest(e)].join("; ")}`;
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
  $("events-note").textContent = `${losses} ${own} Newest first, in this device's time.`;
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
      const a = await r.json();
      dateEvents(a);
      events = a;
      eventsAt = Date.now();
      if (eventsSoon > 0) eventsSoon--;
    } catch (err) {         // tried again at the next poll; a list from before stays
      error = `The list could not be loaded (${err.message}). `;
    }
  }
  if (events) renderEvents(events);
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
  rail("sens-3v3", n.dip15_v, "dip15_v", 3, n.dip15_lowest_v, n.dip15_full_scale ? ", at the end of the range" : "");
  rail("sens-vccint", n.vccint_v, "vccint_v", 3, n.vccint_lowest_v);
  rail("sens-vccaux", n.vccaux_v, "vccaux_v", 3, n.vccaux_lowest_v);
  rail("sens-vccbram", n.vccbram_v, "vccbram_v", 3, n.vccbram_lowest_v);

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

// The settings: what was chosen last, whether it is saved, and whether the FPGA plays it. What the
// FPGA has is unknown while its records are old.
const DIFFERENCES = { input: "input", bypass: "bypass", auto_idle: "auto idle", set: "filter set" };

function renderSettings(s) {
  const n = s.settings, known = s.fpga !== null && !s.link.stale;
  setText("set-input", n.input === 2 ? "coax" : "optical");
  setText("set-auto-idle", n.auto_idle ? "on" : "off");
  setText("set-name", setName(n.set) + (n.bypass ? ", bypass on" : ""));
  const set = findSet(n.set);
  setText("set-fir", set ? set.fir : "–");
  setText("set-eq", set ? bandsText(set) : "–");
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
    setText("set-fpga", `as chosen${why}`, n.error ? "warn" : "ok");
  }
}

// What the FPGA holds in its two slots, by its records. A checksum only if no set has it.
function renderSlots(f) {
  for (const k of [0, 1]) {
    const slot = f && f.slots ? f.slots[k] : null;
    if (!slot) setText(`slot-${k}`, "unknown");
    else if (slot.crc === null) setText(`slot-${k}`, "empty");
    else if (slot.set !== null) setText(`slot-${k}`, setName(slot.set) + (k === f.slot ? ", active" : ", ready"));
    // it goes on running in the FPGA; only the USB port or the debug API could load one that never was on the box
    else setText(`slot-${k}`, `Deleted set (${slot.crc})` + (k === f.slot ? ", active" : ""), k === f.slot ? "warn" : "");
  }
}

// A button that switches something on and off: its colour shows which (null: unknown, as off).
function setSwitch(id, on) {
  const b = $(id);
  b.classList.toggle("on", on === true);
  b.setAttribute("aria-pressed", String(on === true));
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
  current = s;
  renderSettings(s);
  renderSlots(f);
  markSets();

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
    for (const id of ["rx", "toslink", "muted", "activity", "eq-commits", "commands", "errors"]) setText(id, "unknown");
    for (const id of ["bypass", "mute", "auto-idle"]) setSwitch(id, null);
    return;
  }
  if (old) {
    for (const id of ["rx", "toslink", "muted", "activity"]) setText(id, "unknown");
  } else {
    setText("rx", f.rx.locked ? `locked, ${rate(f.rx.rate_hz)}` : "no signal",
            f.rx.locked ? "ok" : "warn");
    setText("toslink", f.toslink.idle ? "idle" : "on", f.toslink.idle ? "warn" : "ok");
    // f.muted: by itself, for want of a valid input; f.mute: the button
    setText("muted", f.mute.by_reset ? "muted until the filter set is back" : f.muted ? "muted"
            : f.mute.on ? "muted by the Mute button" : "playing",
            f.muted || f.mute.on ? "warn" : "ok");
    setText("activity", `optical ${f.activity[0] ? "yes" : "no"}, coax ${f.activity[1] ? "yes" : "no"}`);
  }

  setSwitch("bypass", f.eq.bypass);
  setSwitch("mute", f.mute.on);
  setSwitch("auto-idle", f.toslink.auto_idle);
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
let current = null;             // the latest status

function updateButtons() {
  for (const b of document.querySelectorAll("button")) {
    b.disabled = !reachable || (!ready && !("noFpga" in b.dataset)) || "off" in b.dataset;
    b.setAttribute("aria-disabled", String(b === busy));    // not disabled: that would take its focus away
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
    if (!busy) await updateSets(false);
  } catch (err) {
    // It answers one request at a time, and loading a set takes a second or more.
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

// Send a change. body: an object (sent as JSON), a file, or nothing. fail: what to say before the reason if
// it did not work, or a function of the HTTP status (0: no answer) that gives it. Whether it worked. The
// answer is a status, or for a change of what is stored anything else. done: called once it has worked,
// before the list of sets is loaded again.
const SEND_TIMEOUT_MS = 20000, FILE_TIMEOUT_MS = 120000;

async function send(method, path, body, button, fail = "Not applied", done = null) {
  if (busy === button) return false;
  busy = button;
  updateButtons();
  markSets();
  let ok = false, code = 0;
  try {
    const file = body instanceof Blob;
    const r = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "Content-Type": file ? "application/octet-stream" : "application/json" },
      body: file || body === undefined ? body : JSON.stringify(body),
      signal: AbortSignal.timeout(file ? FILE_TIMEOUT_MS : SEND_TIMEOUT_MS),
    });
    code = r.status;
    const answer = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(answer.error || `HTTP ${r.status}`);
    if (answer.settings) render(answer);
    showMessage("");
    ok = true;
  } catch (err) {
    showMessage(`${typeof fail === "function" ? fail(code) : fail}: ${err.message}`);
    $("message").dataset.source = "command";
  } finally {
    if (busy === button) busy = null;
    updateButtons();
    markSets();
  }
  if (ok && done) done();
  await updateSets(true);       // which sets are in use may have changed, or the sets
  return ok;
}

for (const b of document.querySelectorAll("#inputs button")) {
  b.addEventListener("click", () => send("PUT", "/api/input", { input: Number(b.dataset.input) }, b));
}
$("bypass").addEventListener("click", (ev) => {
  send("PUT", "/api/bypass", { bypass: ev.currentTarget.dataset.state !== "1" }, ev.currentTarget);
});
for (const id of ["set-apply", "set-disable"]) {        // Disable applies "Default": no correction
  $(id).addEventListener("click", (ev) => {
    send("POST", `/api/sets/${ev.currentTarget.dataset.set}/play`, undefined, ev.currentTarget);
  });
}
$("set-rename").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const id = viewed;
  send("POST", `/api/sets/${id}/rename`, { name: $("set-new-name").value }, $("set-rename-button"), "Not renamed", () => {
    if (viewed === id) $("set-new-name").value = "";
  });
});
$("set-delete").addEventListener("click", (ev) => {
  const id = viewed;
  if (!confirm(`Delete the filter set "${setName(id)}"?`)) return;
  send("DELETE", `/api/sets/${id}`, undefined, ev.currentTarget, "Not deleted", () => {
    if (viewed === id) goTo("/", true);
  });
});
$("mute").addEventListener("click", (ev) => {
  send("PUT", "/api/mute", { mute: ev.currentTarget.dataset.state !== "1" }, ev.currentTarget);
});
$("auto-idle").addEventListener("click", (ev) => {
  send("PUT", "/api/auto_idle", { auto_idle: ev.currentTarget.dataset.state !== "1" }, ev.currentTarget);
});
$("save").addEventListener("click", (ev) => send("POST", "/api/settings/save", undefined, ev.currentTarget, "Not saved"));
$("restore").addEventListener("click", (ev) => send("POST", "/api/settings/restore", undefined, ev.currentTarget));
$("export").addEventListener("click", (ev) => {
  const n = current && current.settings;
  if (n && n.unsaved_changes && !confirm("The file will not have the changes that are not saved yet. Export it anyway?")) {
    ev.preventDefault();
  }
});
$("import").addEventListener("click", () => $("import-file").click());
$("import-file").addEventListener("change", async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";                 // the same file again is a change too
  if (file && confirm("Import replaces all settings on the box. Continue?")) {
    // The XIAO checks the file. Without its clear refusal the new contents may be in place already.
    await send("PUT", "/api/backup", file, $("import"), (code) =>
      code >= 400 && code < 500 ? "Nothing was changed" : "Not known whether the import worked, look at the sets");
  }
});

// The pages are all in index.html, which the firmware serves at each of their addresses
// (FILES in main/web.c): the status at /, one filter set at /set?id=..., the events at /events. Links between
// them switch without loading anything, so they work while the XIAO can't be reached too.
function showPage() {
  const id = location.pathname === "/set" ? new URLSearchParams(location.search).get("id") : null;
  const set = /^\d+$/.test(id ?? "") ? Number(id) : null;
  const page = location.pathname === "/events" ? "events-page" : set !== null ? "set-page" : "status-page";
  for (const p of ["status-page", "set-page", "events-page"]) $(p).hidden = p !== page;
  document.title = page === "events-page" ? "FPGA EQ: events" : "FPGA EQ";
  window.scrollTo(0, 0);
  viewSet(set);
  updateEvents(null);
}

// replace: instead of the present page, so that Back doesn't lead there.
function goTo(address, replace) {
  history[replace ? "replaceState" : "pushState"](null, "", address);
  showPage();
}
document.addEventListener("click", (ev) => {
  const a = ev.target.closest('a[href^="/"]:not([download])');
  if (!a || ev.ctrlKey || ev.shiftKey || ev.metaKey || ev.altKey) return;   // those: a new tab or window
  ev.preventDefault();
  goTo(a.href);
});
window.addEventListener("popstate", showPage);
showPage();

poll();
