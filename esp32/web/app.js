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

function render(s) {
  const badge = $("link-badge");
  const f = s.fpga;
  if (!f) {
    badge.textContent = `${s.link.transport}: no status from the FPGA`;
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
  if (!f) return;

  for (const b of document.querySelectorAll("#inputs button")) {
    b.classList.toggle("on", Number(b.dataset.input) === f.input);
  }
  setText("rx", f.rx.locked ? `locked, ${rate(f.rx.rate_hz)}` : "no signal",
          f.rx.locked ? "ok" : "warn");
  setText("muted", f.muted ? "muted" : "playing", f.muted ? "warn" : "ok");
  setText("activity", `row 1 ${f.activity[0] ? "yes" : "no"}, row 2 ${f.activity[1] ? "yes" : "no"}`);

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
