#!/usr/bin/env python3
"""Flash and beep at the same moment, on a Linux laptop: the reference for a phone's own sound/picture offset.

    python3 host/lipsync_ref.py            # 30 events, about 40 s; Esc stops. Film it at 240 fps

A video player has an unknown offset of its own. This program puts each beep on the sample that the sound chip
plays when the flash's frame starts on the screen, and afterwards writes down when each really happened (the
compositor's presentation time and ALSA's hardware time, both on CLOCK_MONOTONIC), in
measurements/lipsync_ref_<time>.json. What neither clock knows: the screen's and the speakers' own few ms. The gaps
between the events vary, so that a recording can be matched to its log: `host/lipsync.py reference`, docs/lip-sync.md.

It needs the system's Python with GTK 4 (python3-gobject), Wayland, and the sound card for itself: PipeWire lets go
of an idle card after some seconds, so close everything that plays. Not part of the uv environment.
"""

import argparse
import array
import ctypes as C
import json
import math
import random
import threading
import time
from pathlib import Path

import gi

gi.require_version("Graphene", "1.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Graphene, Gtk  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "measurements"
FS, CHUNK, BUFFER = 48000, 256, 2400        # 50 ms of buffer
BEEP_S, TONE, FLASH_FRAMES = 0.08, 1000, 5
EBUSY = -16


def now() -> float:
    return time.clock_gettime(time.CLOCK_MONOTONIC)


class Timespec(C.Structure):
    _fields_ = [("s", C.c_long), ("ns", C.c_long)]


class Sound(threading.Thread):
    """Plays silence without a gap, and beeps at the times asked for."""

    def __init__(self, dev: str, amplitude: float):
        super().__init__(daemon=True)
        self.a = a = C.CDLL("libasound.so.2")
        a.snd_strerror.restype = C.c_char_p
        a.snd_pcm_avail.restype = a.snd_pcm_writei.restype = C.c_long
        a.snd_pcm_writei.argtypes = [C.c_void_p, C.c_void_p, C.c_ulong]
        a.snd_pcm_sw_params_set_start_threshold.argtypes = [C.c_void_p, C.c_void_p, C.c_ulong]
        h = C.c_void_p()
        for _ in range(40):
            r = a.snd_pcm_open(C.byref(h), dev.encode(), 0, 0)
            if r != EBUSY:
                break
            time.sleep(0.25)
        self.check(r, f"open {dev}")
        self.h = h
        hw, sw = C.c_void_p(), C.c_void_p()
        n, period, near = C.c_ulong(BUFFER), C.c_ulong(CHUNK), C.c_int(0)
        a.snd_pcm_hw_params_malloc(C.byref(hw))
        a.snd_pcm_hw_params_any(h, hw)
        self.check(a.snd_pcm_hw_params_set_access(h, hw, 3), "interleaved")
        self.check(a.snd_pcm_hw_params_set_format(h, hw, 2), "16 bit")
        self.check(a.snd_pcm_hw_params_set_channels(h, hw, 2), "stereo")
        self.check(a.snd_pcm_hw_params_set_rate(h, hw, C.c_uint(FS), 0), "48 kHz")
        a.snd_pcm_hw_params_set_period_size_near(h, hw, C.byref(period), C.byref(near))
        a.snd_pcm_hw_params_set_buffer_size_near(h, hw, C.byref(n))
        self.check(a.snd_pcm_hw_params(h, hw), "hardware parameters")
        self.size = n.value
        a.snd_pcm_sw_params_malloc(C.byref(sw))
        a.snd_pcm_sw_params_current(h, sw)
        self.check(a.snd_pcm_sw_params_set_tstamp_mode(h, sw, 1), "time stamps")
        self.check(a.snd_pcm_sw_params_set_tstamp_type(h, sw, 1), "monotonic time stamps")
        a.snd_pcm_sw_params_set_start_threshold(h, sw, self.size - CHUNK)
        self.check(a.snd_pcm_sw_params(h, sw), "software parameters")
        self.tone = [int(amplitude * 32767 * math.sin(2 * math.pi * TONE * k / FS)) for k in range(int(BEEP_S * FS))]
        self.lock = threading.Lock()
        self.asked: dict[int, float] = {}       # event -> when it shall sound
        self.first: dict[int, int] = {}         # event -> its first sample
        self.heard: dict[int, float] = {}       # event -> when that sample really played
        self.written, self.gaps, self.stop = 0, 0, False
        self.clock = None                       # (sample, when it plays)

    def check(self, r: int, what: str) -> None:
        if r < 0:
            raise SystemExit(f"sound: {what}: {self.a.snd_strerror(r).decode()}")

    def ask(self, event: int, at: float) -> None:
        with self.lock:
            self.asked[event] = at

    def run(self) -> None:
        a, h, avail, ts = self.a, self.h, C.c_ulong(), Timespec()
        while not self.stop:
            r = a.snd_pcm_avail(h)
            if r < 0:                           # a gap: the beeps under way are lost
                self.gaps += 1
                a.snd_pcm_recover(h, int(r), 1)
                self.written, self.clock = 0, None
                with self.lock:
                    for e in self.first:
                        self.asked.pop(e, None)
                    self.first.clear()
                continue
            if (self.written >= self.size - CHUNK
                    and a.snd_pcm_htimestamp(h, C.byref(avail), C.byref(ts)) == 0 and ts.s):
                self.clock = (self.written - self.size + avail.value, ts.s + ts.ns * 1e-9)
            if r < CHUNK:
                time.sleep(0.001)
                continue
            buf = self.chunk()
            w = a.snd_pcm_writei(h, buf.buffer_info()[0], CHUNK)
            if w > 0:
                self.written += w

    def chunk(self) -> array.array:
        buf = array.array("h", bytes(CHUNK * 4))
        with self.lock:
            asked = list(self.asked.items())
        for e, at in asked:
            if self.clock is None:
                break
            sample, when = self.clock
            if e not in self.first:
                s = round(sample + (at - when) * FS)
                if s >= self.written + CHUNK:
                    continue                    # later
                if s < self.written:            # too late
                    with self.lock:
                        del self.asked[e]
                    continue
                self.first[e] = s
            s = self.first[e]
            if e not in self.heard and sample > s:
                self.heard[e] = when + (s - sample) / FS
            for k in range(max(0, s - self.written), min(CHUNK, s + len(self.tone) - self.written)):
                buf[2 * k] = buf[2 * k + 1] = self.tone[self.written + k - s]
            if self.written > s + FS:
                with self.lock:
                    del self.asked[e]
        return buf


class View(Gtk.Widget):
    white, count = False, 0

    def do_snapshot(self, s):
        def fill(v, *rect):
            s.append_color(Gdk.RGBA(red=v, green=v, blue=v, alpha=1), Graphene.Rect().init(*rect))
        fill(1.0 if self.white else 0.0, 0, 0, self.get_width(), self.get_height())
        self.count += 1                         # a spot that always changes keeps the frames coming
        fill(0.02 * (self.count % 2), 0, self.get_height() - 4, 4, 4)


class App(Gtk.Application):
    def __init__(self, args):
        super().__init__(application_id="local.fpga_eq.lipsync_ref")
        self.args, self.events, self.rnd = args, [], random.Random()
        self.shown = None                       # (when the newest shown frame was shown, frame interval)
        self.lag = 0.0                          # from a frame's time to its showing

    def do_activate(self):
        self.sound = Sound(self.args.device, self.args.amplitude)
        self.sound.start()
        self.win = Gtk.ApplicationWindow(application=self)
        self.view = View()
        self.win.set_child(self.view)
        self.win.set_cursor(Gdk.Cursor.new_from_name("none"))
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key)
        self.win.add_controller(keys)
        self.win.connect("close-request", lambda *_: self.finish())
        self.win.fullscreen()
        self.win.present()
        self.next = now() + 3
        self.view.add_tick_callback(self.tick)

    def key(self, _ctl, value, *_):
        if value == Gdk.KEY_Escape:
            self.finish()
        return value == Gdk.KEY_Escape

    def tick(self, view, fc):
        count = fc.get_frame_counter()
        for k in range(count - 1, max(fc.get_history_start(), count - 12) - 1, -1):
            t = fc.get_timings(k)
            if t and t.get_complete() and t.get_presentation_time():
                self.shown = (t.get_presentation_time() * 1e-6, (t.get_refresh_interval() or 16670) * 1e-6)
                self.lag = (t.get_presentation_time() - t.get_frame_time()) * 1e-6
                break
        for e in self.events[-2:]:
            if e["frame"] is not None and e["flash"] is None:
                t = fc.get_timings(e["frame"])
                if t and t.get_complete() and t.get_presentation_time():
                    e["flash"] = t.get_presentation_time() * 1e-6
        if self.shown and self.sound.clock:
            when, frame = self.shown
            if len(self.events) == self.args.events and now() > self.events[-1]["target"] + 1.5:
                self.finish()
                return False
            if len(self.events) < self.args.events and now() > self.next - 0.3:
                at = when + math.ceil((self.next - when) / frame) * frame       # the start of a frame
                self.sound.ask(len(self.events), at)
                self.events.append({"target": at, "frame": None, "flash": None})
                self.next = at + 1 + 0.4 * self.rnd.random()
            if self.events:
                e = self.events[-1]
                here = fc.get_current_timings().get_frame_time() * 1e-6 + self.lag      # when this one will be shown
                view.white = -0.5 * frame < here - e["target"] < (FLASH_FRAMES - 0.5) * frame
                if view.white and e["frame"] is None:
                    e["frame"] = count
        view.queue_draw()
        return True

    def finish(self):
        if self.sound.stop:
            return
        self.sound.stop = True
        self.sound.join(1)
        rows = []
        for i, e in enumerate(self.events):
            f, b = e["flash"], self.sound.heard.get(i)
            rows.append({"event": i, "flash": f, "beep": b,
                         "beep_minus_flash_ms": round((b - f) * 1000, 3) if b and f else None})
        d = [r["beep_minus_flash_ms"] for r in rows if r["beep_minus_flash_ms"] is not None]
        OUT.mkdir(exist_ok=True)
        path = OUT / time.strftime("lipsync_ref_%Y%m%d_%H%M%S.json")
        path.write_text(json.dumps({"refresh_hz": 1 / self.shown[1] if self.shown else None,
                                    "sound_gaps": self.sound.gaps, "events": rows}, indent=1))
        print(f"{sum(abs(x) < 2 for x in d)} of {len(rows)} events within 2 ms; sound gaps: {self.sound.gaps}")
        if d:
            print(f"beep minus flash: {sum(d) / len(d):+.2f} ms on average, {min(d):+.2f} to {max(d):+.2f}")
        print(f"log: {path}")
        self.quit()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--events", type=int, default=30)
    ap.add_argument("--device", default="hw:PCH,0", help="ALSA device (default: the laptop's speakers)")
    ap.add_argument("--amplitude", type=float, default=0.5, help="the beeps' peak, 1 = full scale")
    App(ap.parse_args()).run([])
