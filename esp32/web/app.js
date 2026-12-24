// FPGA EQ status page: polls /api/status and sends the input and bypass commands.
"use strict";

const POLL_MS = 1000;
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

function uptime(sec) {
  const d = Math.floor(sec / 86400), h = Math.floor(sec / 3600) % 24;
  const m = Math.floor(sec / 60) % 60, x = sec % 60;
  if (d) return `${d} d ${h} h ${m} min`;
  if (h) return `${h} h ${m} min`;
  if (m) return `${m} min ${x} s`;
  return `${x} s`;
}

// Limits as selftest.py --sensors: AMD DS181 (speed grade -1), the 3.3 V rail +/-5 %,
// the oscillator +/-100 ppm. VU: 4.5 to 5.5 V, the note on the Cmod A7's schematic.
const LIMITS = { vccint_v: [0.95, 1.05], vccaux_v: [1.71, 1.89], vccbram_v: [0.95, 1.05],
                 dip15_v: [3.135, 3.465], temperature_c: [0, 85],
                 rail_5v_v: [4.5, 5.5], rail_3v3_v: [3.135, 3.465] };

function inLimits(v, key) {
  const [lo, hi] = LIMITS[key];
  return v >= lo && v <= hi;
}

function volts(x, key) {
  const v = x[key];
  if (v === null) return setText(`sens-${key.replace("_v", "")}`, "–");
  setText(`sens-${key.replace("_v", "")}`, `${v.toFixed(3)} V`, inLimits(v, key) ? "" : "warn");
}

// A rail measured by the XIAO's ADC, good to about 0.1 V: two decimals.
function rail(id, v, key) {
  if (typeof v !== "number") return setText(id, "not available");
  setText(id, `${v.toFixed(2)} V`, inLimits(v, key) ? "" : "warn");
}

function renderSensors(s) {
  const x = s.xiao;
  if (x) {
    setText("xiao-uptime", uptime(x.uptime_s));
    setText("xiao-temp", x.temperature_c === null ? "not available" : `${x.temperature_c.toFixed(1)} °C`,
            x.temperature_c > 80 ? "warn" : "");
    rail("xiao-5v", x.rail_5v_v, "rail_5v_v");
    rail("xiao-3v3", x.rail_3v3_v, "rail_3v3_v");
  }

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
  if (n.xadc_valid) {
    setText("sens-temp", `${n.temperature_c.toFixed(1)} °C`,
            inLimits(n.temperature_c, "temperature_c") ? "" : "warn");
    if (n.dip15_full_scale) {
      setText("sens-3v3", "≥ 3.32 V (full scale)", "warn");
    } else {
      setText("sens-3v3", `${n.dip15_v.toFixed(3)} V`, inLimits(n.dip15_v, "dip15_v") ? "" : "warn");
    }
    volts(n, "vccint_v");
    volts(n, "vccaux_v");
    volts(n, "vccbram_v");
  } else {
    for (const id of ["sens-temp", "sens-3v3", "sens-vccint", "sens-vccaux", "sens-vccbram"]) {
      setText(id, "not read yet");
    }
  }

  if (n.oscillator_hz !== null) {
    const ppm = n.oscillator_ppm;
    setText("sens-osc", `${(n.oscillator_hz / 1e6).toFixed(6)} MHz (${ppm >= 0 ? "+" : ""}${ppm.toFixed(1)} ppm)`,
            Math.abs(ppm) <= 100 ? "" : "warn");
  } else {
    setText("sens-osc", n.count_valid ? "no count" : "not measured yet", "warn");
  }
  const trouble = n.pll_lock_losses || n.watchdog_resets;
  setText("sens-pll", `${n.pll_locked ? "locked" : "NOT locked"}, ` +
          `${n.pll_lock_losses} lock losses, ${n.watchdog_resets} watchdog resets` +
          (n.pll_lock_losses ? `, last loss ${uptime(n.since_reset_s)} ago` : ""),
          !n.pll_locked ? "bad" : trouble ? "warn" : "ok");
}

function render(s) {
  const badge = $("link-badge");
  const f = s.fpga;
  if (!f) {
    badge.textContent = s.link.wrong_format ? "FPGA and XIAO don't match: update one of them"
                                            : `${s.link.transport}: no status from the FPGA`;
    badge.className = "badge bad";
  } else if (s.link.age_ms > 500) {
    badge.textContent = `${s.link.transport}: status ${Math.round(s.link.age_ms / 1000)} s old`;
    badge.className = "badge bad";
  } else if (s.link.transport === "mock") {
    badge.textContent = "mock FPGA";
    badge.className = "badge warn";
  } else {
    badge.textContent = "FPGA connected";
    badge.className = "badge ok";
  }

  setText("firmware", s.firmware);
  setText("wifi", s.wifi.connected ? `${s.wifi.ip}, ${s.wifi.rssi_dbm} dBm` : "not connected",
          s.wifi.rssi_dbm < -80 ? "warn" : "");
  setText("records", `${s.link.records}, CRC errors ${s.link.crc_errors}` +
          (s.link.wrong_format ? `, ${s.link.wrong_format} of another format` : ""),
          s.link.crc_errors || s.link.wrong_format ? "warn" : "");
  renderSensors(s);
  if (!f) return;

  for (const b of document.querySelectorAll("#inputs button")) {
    b.classList.toggle("on", Number(b.dataset.input) === f.input);
  }
  setText("rx", f.rx.locked ? `locked, ${rate(f.rx.rate_hz)}` : "no signal",
          f.rx.locked ? "ok" : "warn");
  setText("muted", f.muted ? "muted" : "playing", f.muted ? "warn" : "ok");
  setText("activity", `optical ${f.activity[0] ? "yes" : "no"}, coax ${f.activity[1] ? "yes" : "no"}`);

  const bypass = $("bypass");
  bypass.textContent = f.eq.bypass ? "Bypass: on" : "Bypass: off";
  bypass.classList.toggle("on", f.eq.bypass);
  bypass.dataset.state = f.eq.bypass ? "1" : "0";
  setText("eq-kind", `${f.eq.kind}, ${f.eq.biquads} biquads per channel` +
          (f.eq.change_running ? ", change running" : ""));
  setText("eq-bank", `${f.eq.bank}` + (f.eq.upload_open ? " (upload open)" : ""));
  setText("eq-crc", f.eq.crc === "00000000" ? "none since reset" : f.eq.crc);
  setText("eq-commits", String(f.eq.commits));

  const c = f.commands;
  setText("commands", `accepted ${c.accepted}, rejected ${c.rejected} ` +
          `(frames: USB ${c.frames_usb}, XIAO ${c.frames_xiao}; mod 256)`);
  const e = f.errors;
  setText("errors", `parity ${e.parity}, coding ${e.coding}, unlocks ${e.rx_unlocks}/${e.tracker_unlocks}`,
          e.parity || e.coding ? "warn" : "");
}

async function poll() {
  try {
    const r = await fetch("/api/status", { cache: "no-store" });
    if (!r.ok) throw new Error(`status: HTTP ${r.status}`);
    render(await r.json());
    if ($("message").dataset.source === "poll") showMessage("");
  } catch (err) {
    $("link-badge").textContent = "XIAO not reachable";
    $("link-badge").className = "badge bad";
    showMessage(`Cannot reach the controller: ${err.message}`);
    $("message").dataset.source = "poll";
  } finally {
    setTimeout(poll, POLL_MS);
  }
}

async function put(path, body, button) {
  button.disabled = true;
  try {
    const r = await fetch(path, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const answer = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(answer.error || `HTTP ${r.status}`);
    render(answer);
    showMessage("");
  } catch (err) {
    showMessage(`Not applied: ${err.message}`);
    $("message").dataset.source = "command";
  } finally {
    button.disabled = false;
  }
}

for (const b of document.querySelectorAll("#inputs button")) {
  b.addEventListener("click", () => put("/api/input", { input: Number(b.dataset.input) }, b));
}
$("bypass").addEventListener("click", (ev) => {
  put("/api/bypass", { bypass: ev.currentTarget.dataset.state !== "1" }, ev.currentTarget);
});

poll();
