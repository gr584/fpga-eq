"""The XIAO without Wi-Fi: main/wifi.c and main/online.c against a driver that misbehaves (sim/wifi_shim.c), where time runs 50 times
faster: a try every 0.2 s (10 s on the XIAO), the driver's restart after 1.2 s (1 minute), an update's undoing after 6 s (5 minutes). The web
server of the simulator answers all the same."""

from __future__ import annotations

import time

import pytest

from test_sim import Sim, ca, put, sets, sim, sims  # noqa: F401  (fixtures)

RESTARTED = 42                          # the exit code of esp_restart() there


def say(s: Sim, mode: str) -> None:
    """How the Wi-Fi behaves; empty: well."""
    s.sims.sh(f"echo {mode} > {s.dir}/wifi.new && mv {s.dir}/wifi.new {s.dir}/wifi" if mode else f"rm -f {s.dir}/wifi")


def wait_exit(s: Sim, seconds: float) -> float:
    t0 = time.monotonic()
    assert s.p.wait(seconds) == RESTARTED, s.log()[-3000:]
    return time.monotonic() - t0


def up(st: dict) -> bool:
    return st["wifi"]["connected"]


def times(s: Sim, text: str) -> list[float]:
    """When the log has it, in seconds since the start."""
    return [float(x.split()[1]) for x in s.log().splitlines() if text in x and x[1] == " "]


def writes(s: Sim) -> int:
    return s.log().count("nvs write")


def test_all_is_well(sim):                                                              # noqa: F811
    sim.start()
    st = sim.until(up)
    assert st["wifi"]["restarts"] == 0 and st["wifi"]["last_outage"] is None and st["wifi"]["ip"] == "127.0.0.1"
    time.sleep(7)                       # longer than an update gets
    st = sim.status()
    assert up(st) and st["wifi"]["restarts"] == 0 and writes(sim) == 0


def test_a_short_loss(sim):                                                             # noqa: F811
    """After a long time with an address, the clocks start at the loss. The next try comes after 10 s, and nothing else happens."""
    sim.start()
    sim.until(up)
    time.sleep(7)
    for _ in range(3):
        sim.sims.sh(f"touch {sim.dir}/wifi-drop")
        sim.until(lambda st: not up(st), 2)
        sim.until(up, 2)
    st = sim.status()
    assert st["wifi"]["restarts"] == 0 and st["wifi"]["last_outage"] is None and writes(sim) == 0
    lost, back = times(sim, "not connected: reason"), times(sim, "address ")
    assert len(lost) == 3 and len(back) == 4 and all(0.2 <= b - a < 0.5 for a, b in zip(lost, back[1:])), (lost, back)


def test_tries_go_on(sim):                                                              # noqa: F811
    """A try every 10 s, and no restart if one works within the minute."""
    say(sim, "refused 99 4")
    sim.start(wait=False)
    sim.until(up, 2)
    assert sim.status()["wifi"]["restarts"] == 0 and sim.status()["wifi"]["last_outage"] is None
    lost = times(sim, "not connected: reason")
    assert len(lost) == 4 and all(0.2 <= b - a < 0.4 for a, b in zip(lost, lost[1:])), lost


@pytest.mark.parametrize("mode, cause, reason, error", [
    ("refused", "not_joined", 2, None), ("hidden", "not_joined", 201, None), ("address", "no_address", None, None),
    ("error", "refused", None, "error 0xffffffff"), ("silent", "no_answer", None, None), ("nostart", "no_start", None, "error 0x101")])
def test_a_restart_of_the_driver_helps(sim, mode, cause, reason, error):                # noqa: F811
    """Whatever keeps it off the network for a minute: the driver is restarted, the XIAO is not, and a note says why."""
    say(sim, f"{mode} 2" if mode != "nostart" else "nostart 99 2")     # (the first restart fails too)
    sim.start(wait=False)
    st = sim.until(up, 4)
    n = 2 if mode == "nostart" else 1
    assert st["wifi"]["restarts"] == n
    st = sim.until(lambda st: st["wifi"]["last_outage"]["ended"], 1)
    x = st["wifi"]["last_outage"]
    assert (x["cause"], x["reason"], x["error"]) == (cause, reason, error), x
    assert x["wifi_restarts"] == n and not x["xiao_restarted"] and not x["test"] and x["firmware"] == "sim", x
    assert bool(x["reason_text"]) == (reason is not None) and writes(sim) == 2
    at = times(sim, "restarting the driver")
    assert len(at) == n and 1.2 <= at[0] < 1.6, at
    time.sleep(6.5)
    assert up(sim.status()) and sim.status()["wifi"]["restarts"] == n
    sim.kill()
    say(sim, "")
    sim.start()                                         # the note outlives a power cut
    assert sim.status()["wifi"]["last_outage"] == x


@pytest.mark.parametrize("mode, cause", [("hidden", "not_joined"), ("address", "no_address"), ("nostart", "no_start"), ("stuck", "stuck")])
def test_an_update_is_undone(sim, mode, cause):                                         # noqa: F811
    """After 5 minutes, also if the driver never returns from a call. The app before then tells why."""
    say(sim, mode)
    sim.start("SIM_TRIAL=1", wait=False)
    assert sim.status()["app"]["on_trial"]
    wait_exit(sim, 9)
    at = times(sim, "restarting the XIAO")
    assert len(at) == 1 and 6.0 <= at[0] < 7.0, at
    assert writes(sim) == (3 if mode == "stuck" else 2)
    n = len(times(sim, "restarting the driver"))        # every minute; the fifth is due together with the XIAO's
    assert n == 1 if mode == "stuck" else 4 <= n <= 5, n
    say(sim, "")
    sim.start()                                         # as the bootloader does
    x = sim.until(lambda st: up(st) and st["wifi"]["last_outage"]["ended"], 2)["wifi"]["last_outage"]
    assert x["cause"] == cause and x["xiao_restarted"] and x["wifi_restarts"] == 0 and x["firmware"] == "new", x


@pytest.mark.parametrize("mode, cause", [("hidden", "not_joined"), ("address", "no_address"), ("nostart", "no_start")])
def test_no_restart_later(sim, mode, cause):                                            # noqa: F811
    """An app that is not on trial goes on, past the 5 minutes and the minute after them, and finds back. Few writes to the flash."""
    say(sim, mode)
    sim.start(wait=False)
    time.sleep(9)
    st = sim.status()                                   # (it still runs)
    assert not up(st) and st["wifi"]["restarts"] >= 6 and not times(sim, "restarting the XIAO") and writes(sim) == 1, st["wifi"]
    say(sim, "")
    x = sim.until(lambda st: up(st) and st["wifi"]["last_outage"]["ended"], 3)["wifi"]["last_outage"]
    assert x["cause"] == cause and not x["xiao_restarted"] and x["wifi_restarts"] >= 6 and x["firmware"] == "sim" and writes(sim) == 2, x


def test_an_update_that_was_on_the_network_stays(sim):                                  # noqa: F811
    """The trial ends with the first address: a later loss undoes nothing."""
    sim.start("SIM_TRIAL=1")
    assert not sim.until(up)["app"]["on_trial"]
    say(sim, "hidden")
    sim.sims.sh(f"touch {sim.dir}/wifi-drop")
    time.sleep(9)
    assert not up(sim.status()) and not times(sim, "restarting the XIAO")
    say(sim, "")
    assert not sim.until(lambda st: up(st) and st["wifi"]["last_outage"]["ended"], 3)["wifi"]["last_outage"]["xiao_restarted"]


@pytest.mark.parametrize("mode", ["deaf", "stuck"])
def test_a_driver_that_hangs(sim, mode):                                                # noqa: F811
    """While connected (no event tells of it: it shows when the driver is asked for the signal), or when it is restarted during
    an outage that began otherwise. Nothing but a reset helps then, which is left to somebody; the note says what it was."""
    sim.start()
    sim.until(up)
    time.sleep(1)
    say(sim, mode)
    if mode == "stuck":
        sim.sims.sh(f"touch {sim.dir}/wifi-drop")
    sim.until(lambda st: not up(st), 2)
    time.sleep(9)
    assert not up(sim.status()) and not times(sim, "restarting the XIAO") and writes(sim) == (2 if mode == "stuck" else 1)
    sim.kill()
    say(sim, "")
    sim.start()
    x = sim.until(lambda st: up(st) and st["wifi"]["last_outage"]["ended"], 2)["wifi"]["last_outage"]
    assert x["cause"] == "stuck" and not x["xiao_restarted"] and x["wifi_restarts"] == 0, x


def test_the_note_of_one_cut_short(sim):                                                # noqa: F811
    """As on 2026-12-31: the power goes after two and a half minutes. The next start tells why there was no Wi-Fi."""
    say(sim, "address")
    sim.start(wait=False)
    time.sleep(2.5)
    sim.kill()
    say(sim, "")
    sim.start()
    x = sim.until(lambda st: up(st) and st["wifi"]["last_outage"]["ended"], 2)["wifi"]["last_outage"]
    assert x["cause"] == "no_address" and not x["xiao_restarted"], x


def test_a_second_outage_starts_afresh(sim):                                            # noqa: F811
    """What one outage did is not told of the next."""
    say(sim, "hidden")
    sim.start("SIM_TRIAL=1", wait=False)
    wait_exit(sim, 9)
    say(sim, "")
    sim.start()
    sim.until(lambda st: up(st) and st["wifi"]["last_outage"]["ended"], 2)
    say(sim, "refused 2")
    sim.sims.sh(f"touch {sim.dir}/wifi-drop")
    sim.until(lambda st: st["wifi"]["restarts"] == 1, 3)
    x = sim.until(lambda st: up(st) and st["wifi"]["last_outage"]["ended"], 2)["wifi"]["last_outage"]
    assert x["cause"] == "not_joined" and x["wifi_restarts"] == 1 and not x["xiao_restarted"], x


def test_not_while_the_fpga_is_silent(sim):                                             # noqa: F811
    """An update is not undone while the FPGA waits for its settings, but not later than a minute after its time either."""
    sim.start()
    sim.until(up)
    sim.kill()
    say(sim, "hidden")
    sim.start("SIM_TRIAL=1 SIM_LOSSES=30", wait=False)
    wait_exit(sim, 11)
    at = times(sim, "restarting the XIAO")
    assert 6.0 <= at[-1] < 7.6, at


def test_the_box_plays_on(sim):                                                         # noqa: F811
    """Nothing of this touches the FPGA or the settings, and the API works all the time."""
    sim.start()
    a = put(sim, 1, 1)
    sets.play(sim.host, a)
    before = sim.until(lambda st: up(st) and ca.slots(st)[1] == 0)
    say(sim, "hidden")
    sim.sims.sh(f"touch {sim.dir}/wifi-drop")
    sim.until(lambda st: st["wifi"]["restarts"] == 2, 4)
    st = sim.status()
    assert ca.plays(st, a) and not st["fpga"]["mute"]["on"]
    assert st["fpga"]["commands"] == before["fpga"]["commands"] and st["settings"]["restores"] == before["settings"]["restores"]


def test_on_request(sim):                                                               # noqa: F811
    """PUT /api/debug/wifi, for trying it on the box."""
    sim.start()
    sim.until(up)
    for bad in (-1, 1.5, 11, "1", None, True):
        assert sim.api.call("PUT", "/api/debug/wifi", {"off": bad})[0] == 400
    assert sim.api.call("PUT", "/api/debug/wifi", {"off": 0})[0] == 200
    sim.until(lambda st: up(st) and st["wifi"]["restarts"] == 1, 2)
    assert sim.status()["wifi"]["last_outage"] is None
    assert sim.api.call("PUT", "/api/debug/wifi", {"off": 1})[0] == 200
    sim.until(lambda st: not up(st), 1)
    st = sim.until(lambda st: up(st) and st["wifi"]["last_outage"] and st["wifi"]["last_outage"]["ended"], 3)
    assert st["wifi"]["restarts"] == 2 and st["wifi"]["last_outage"]["test"] and st["wifi"]["last_outage"]["reason"] == 8
    assert sim.api.call("PUT", "/api/debug/wifi", {"off": 6})[0] == 200         # past the 5 minutes: it finds back without a restart
    sim.until(lambda st: not up(st), 1)
    st = sim.until(up, 10)
    assert st["wifi"]["restarts"] == 8 and not times(sim, "restarting the XIAO"), st["wifi"]
    x = sim.until(lambda st: st["wifi"]["last_outage"]["ended"], 1)["wifi"]["last_outage"]
    assert x["test"] and x["wifi_restarts"] == 6 and not x["xiao_restarted"], x
