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


def outages(s: Sim) -> list[dict]:
    """In the list of events, the newest first."""
    return [x for x in s.api.call("GET", "/api/events")[1]["events"] if x["kind"] == "wifi_outage"]


def outage(s: Sim, seconds: float = 2) -> dict:
    """The only one, once it is over."""
    s.until(up, seconds)
    time.sleep(0.1)
    x = outages(s)
    assert len(x) == 1, x
    return x[0]


def test_all_is_well(sim):                                                              # noqa: F811
    """Also: the first join is no outage."""
    sim.start()
    st = sim.until(up)
    assert st["wifi"]["restarts"] == 0 and st["wifi"]["ip"] == "127.0.0.1"
    time.sleep(7)                       # longer than an update gets
    st = sim.status()
    assert up(st) and st["wifi"]["restarts"] == 0 and not outages(sim)


def test_a_short_loss(sim):                                                             # noqa: F811
    """After a long time with an address, the clocks start at the loss. The next try comes after 10 s. Each is one event."""
    sim.start()
    sim.until(up)
    time.sleep(7)
    for _ in range(3):
        sim.sims.sh(f"touch {sim.dir}/wifi-drop")
        sim.until(lambda st: not up(st), 2)
        sim.until(up, 2)
    assert sim.status()["wifi"]["restarts"] == 0
    lost, back = times(sim, "not connected: reason"), times(sim, "address ")
    assert len(lost) == 3 and len(back) == 4 and all(0.2 <= b - a < 0.5 for a, b in zip(lost, back[1:])), (lost, back)
    time.sleep(0.1)
    ev = sim.api.call("GET", "/api/events")[1]
    x = outages(sim)
    assert len(x) == 3 and ev["events_total"] == sim.status()["monitor"]["events_total"] >= 3
    for e, a, b in zip(x[::-1], lost, back[1:]):
        assert (e["cause"], e["reason"], e["error"], e["driver_restarts"], e["test"]) == ("not_joined", 200, None, 0, False) and e["reason_text"], e
        assert abs(e["lasted_s"] - (b - a)) < 0.05, (e, a, b)
    # when it was, from the XIAO's uptime, is the same in every answer
    at = [[round(ev["uptime_s"] - e["ago_s"], 2) for e in ev["events"]] for ev in (sim.api.call("GET", "/api/events")[1] for _ in range(3))]
    assert all(abs(p - q) < 0.011 for y in at[1:] for p, q in zip(at[0], y)), at


def test_tries_go_on(sim):                                                              # noqa: F811
    """A try every 10 s, and no restart if one works within the minute. That is no outage yet: the XIAO has just started."""
    say(sim, "refused 99 4")
    sim.start(wait=False)
    sim.until(up, 2)
    assert sim.status()["wifi"]["restarts"] == 0 and not outages(sim)
    lost = times(sim, "not connected: reason")
    assert len(lost) == 4 and all(0.2 <= b - a < 0.4 for a, b in zip(lost, lost[1:])), lost


@pytest.mark.parametrize("mode, cause, reason, error", [
    ("refused", "not_joined", 2, None), ("hidden", "not_joined", 201, None), ("address", "no_address", None, None),
    ("error", "refused", None, "error 0xffffffff"), ("silent", "no_answer", None, None), ("nostart", "no_start", None, "error 0x101")])
def test_a_restart_of_the_driver_helps(sim, mode, cause, reason, error):                # noqa: F811
    """Whatever keeps it off the network for a minute from its start on: the driver is restarted, the XIAO is not, and the event says why."""
    say(sim, f"{mode} 2" if mode != "nostart" else "nostart 99 2")     # (the first restart fails too)
    sim.start(wait=False)
    x = outage(sim, 4)
    n = 2 if mode == "nostart" else 1
    assert sim.status()["wifi"]["restarts"] == n
    assert (x["cause"], x["reason"], x["error"], x["driver_restarts"], x["test"]) == (cause, reason, error, n, False), x
    assert bool(x["reason_text"]) == (reason is not None)
    ev = sim.api.call("GET", "/api/events")[1]
    began = ev["uptime_s"] - outages(sim)[0]["ago_s"] - x["lasted_s"]
    assert x["lasted_s"] >= 1.2 and -0.2 < began < 0.5, (x, began)          # with the XIAO's start, before there was any network
    at = times(sim, "restarting the driver")
    assert len(at) == n and 1.2 <= at[0] < 1.6, at
    time.sleep(6.5)
    assert up(sim.status()) and sim.status()["wifi"]["restarts"] == n and len(outages(sim)) == 1


@pytest.mark.parametrize("mode", ["hidden", "address", "nostart", "stuck"])
def test_an_update_is_undone(sim, mode):                                                # noqa: F811
    """After 5 minutes, also if the driver never returns from a call."""
    say(sim, mode)
    sim.start("SIM_TRIAL=1", wait=False)
    assert sim.status()["app"]["on_trial"]
    wait_exit(sim, 9)
    at = times(sim, "restarting the XIAO")
    assert len(at) == 1 and 6.0 <= at[0] < 7.0, at
    n = len(times(sim, "restarting the driver"))        # every minute; the fifth is due together with the XIAO's
    assert n == 1 if mode == "stuck" else 4 <= n <= 5, n
    say(sim, "")
    sim.start()                                         # as the bootloader does
    sim.until(up)
    assert not outages(sim)                             # the list is in RAM only


@pytest.mark.parametrize("mode, cause", [("hidden", "not_joined"), ("address", "no_address"), ("nostart", "no_start")])
def test_no_restart_later(sim, mode, cause):                                            # noqa: F811
    """An app that is not on trial goes on, past the 5 minutes and the minute after them, and finds back."""
    say(sim, mode)
    sim.start(wait=False)
    time.sleep(9)
    st = sim.status()                                   # (it still runs)
    assert not up(st) and st["wifi"]["restarts"] >= 6 and not times(sim, "restarting the XIAO") and not outages(sim), st["wifi"]
    say(sim, "")
    x = outage(sim, 3)
    assert x["cause"] == cause and x["driver_restarts"] >= 6 and x["lasted_s"] >= 9, x


def test_an_update_that_was_on_the_network_stays(sim):                                  # noqa: F811
    """The trial ends with the first address: a later loss undoes nothing."""
    sim.start("SIM_TRIAL=1")
    assert not sim.until(up)["app"]["on_trial"]
    say(sim, "hidden")
    sim.sims.sh(f"touch {sim.dir}/wifi-drop")
    time.sleep(9)
    assert not up(sim.status()) and not times(sim, "restarting the XIAO")
    say(sim, "")
    assert outage(sim, 3)["reason"] == 201              # as it was after a minute, not as it began


@pytest.mark.parametrize("mode", ["deaf", "stuck"])
def test_a_driver_that_hangs(sim, mode):                                                # noqa: F811
    """While connected (no event tells of it: it shows when the driver is asked for the signal), or when it is restarted during
    an outage that began otherwise. Nothing but a reset helps then, which is left to somebody, unless the call returns after all."""
    sim.start()
    sim.until(up)
    time.sleep(1)
    say(sim, mode)
    if mode == "stuck":
        sim.sims.sh(f"touch {sim.dir}/wifi-drop")
    sim.until(lambda st: not up(st), 2)
    time.sleep(9)
    assert not up(sim.status()) and not times(sim, "restarting the XIAO") and not outages(sim)
    say(sim, "")
    x = outage(sim, 3)
    assert x["cause"] == "stuck" and x["lasted_s"] >= 9, x


def test_a_second_outage_starts_afresh(sim):                                            # noqa: F811
    """What one outage did is not told of the next."""
    sim.start()
    sim.until(up)
    say(sim, "hidden")
    sim.sims.sh(f"touch {sim.dir}/wifi-drop")
    sim.until(lambda st: st["wifi"]["restarts"] == 2, 4)
    say(sim, "")
    assert outage(sim, 3)["driver_restarts"] == 2
    sim.sims.sh(f"touch {sim.dir}/wifi-drop")
    sim.until(lambda st: not up(st), 1)
    sim.until(up)
    time.sleep(0.1)
    x = outages(sim)
    assert [(e["reason"], e["driver_restarts"]) for e in x] == [(200, 0), (201, 2)] and x[0]["lasted_s"] < 1 < x[1]["lasted_s"], x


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
    time.sleep(0.1)
    assert [(e["test"], e["driver_restarts"], e["cause"], e["reason"]) for e in outages(sim)] == [(True, 1, "not_joined", 8)]
    assert sim.api.call("PUT", "/api/debug/wifi", {"off": 1})[0] == 200
    sim.until(lambda st: not up(st), 1)
    assert sim.until(up, 3)["wifi"]["restarts"] == 2
    assert sim.api.call("PUT", "/api/debug/wifi", {"off": 6})[0] == 200         # past the 5 minutes: it finds back without a restart
    sim.until(lambda st: not up(st), 1)
    assert sim.until(up, 10)["wifi"]["restarts"] == 8 and not times(sim, "restarting the XIAO")
    time.sleep(0.1)
    x = outages(sim)
    assert [(e["test"], e["driver_restarts"], e["reason"]) for e in x[:2]] == [(True, 6, 8), (True, 1, 8)] and len(x) == 3, x
