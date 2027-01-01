"""The firmware's own C code (web server, sets, settings, link, monitor) with the mock FPGA, built for this PC by
sim/build.sh and driven over HTTP; and main/sets.c with a power cut at every step (sim/sets_test.c). Needs gcc with
its sanitizers here or in WSL (tools/wsl_esp_setup.sh), and cJSON, which a build of the firmware has fetched."""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ESP = HERE.parent
sys.path.insert(0, str(ESP / "host"))
sys.path.insert(0, str(ESP.parent / "host"))

import check_api as ca  # noqa: E402
import sets  # noqa: E402

WSL = ["wsl.exe", "-d", "FedoraLinux-45", "--"]


class Sims:
    """Runs things where the sim runs: here on Linux, else in WSL."""

    def __init__(self):
        self.pre = [] if sys.platform == "linux" else WSL
        self.dir = f"/tmp/eq-sim-test-{time.time_ns()}"

    def sh(self, script: str, data: bytes | None = None, ok: bool = True, **kw) -> str:
        r = subprocess.run([*self.pre, "bash", "-c", script], input=data, capture_output=True, **kw)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        assert not ok or r.returncode == 0, out[-3000:]
        return out

    def path(self, p: Path) -> str:
        return f"/mnt/{p.drive[0].lower()}{p.as_posix()[2:]}" if self.pre else str(p)


@pytest.fixture(scope="module")
def sims():
    s = Sims()
    if s.pre and (sys.platform != "win32" or not shutil.which("wsl.exe")) or \
            subprocess.run([*s.pre, "gcc", "--version"], capture_output=True).returncode:
        pytest.skip("no C compiler")
    if not list((ESP / "managed_components").glob("espressif__cjson/**/cJSON.c")):
        pytest.skip("no cJSON: build the firmware once")
    s.sh(f"bash '{s.path(HERE / 'sim' / 'build.sh')}' {s.dir}", timeout=300)
    yield s
    s.sh(f"rm -rf {s.dir}")


class Sim:
    """One box: its storage is a directory that outlives a restart."""

    def __init__(self, sims: Sims, name: str):
        self.sims, self.dir, self.p = sims, f"{sims.dir}/{name}", None
        sims.sh(f"mkdir -p {self.dir}")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.host = f"127.0.0.1:{self.port}"
        self.api = ca.Api(self.host, 30.0)

    def start(self, env: str = "", wait: bool = True) -> dict:
        self.p = subprocess.Popen([*self.sims.pre, "bash", "-c", f"cd {self.sims.dir}; {env} exec ./eq_sim {self.port} {self.dir} 2>> {self.dir}/log"],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        for _ in range(100):
            try:
                st = self.status()
                if not wait or st["settings"]["state"] == "idle" and st["settings"]["restores"]:
                    return st
            except (OSError, ValueError, KeyError, TypeError):
                pass
            time.sleep(0.1)
        raise AssertionError(f"it does not start: {self.log()[-2000:]}")

    def status(self) -> dict:
        return self.api.call("GET", "/api/status")[1]

    def until(self, what, seconds: float = 10.0) -> dict:
        end = time.monotonic() + seconds
        while True:
            st = self.status()
            if what(st):
                return st
            assert time.monotonic() < end, f"{st['settings']} {st['fpga']['slots']}\n{self.log()[-3000:]}"
            time.sleep(0.05)

    def log(self) -> str:
        return self.sims.sh(f"cat {self.dir}/log")

    def kill(self) -> None:
        """As a power cut."""
        alive = self.p.poll() is None
        self.sims.sh(f"pkill -9 -f '^./eq_sim {self.port} '", ok=False)
        self.p.wait(10)
        assert alive, f"it has ended by itself: {self.log()[-3000:]}"

    def lose_lock(self, ms: int = 1) -> None:
        assert self.api.call("POST", "/api/debug/commands", {"commands": [["B", ms]]})[0] in (200, 502, 504)


@pytest.fixture
def sim(sims, request):
    s = Sim(sims, re.sub(r"\W", "_", request.node.name))
    yield s
    if s.p and s.p.poll() is None:
        s.kill()
    log = s.log()
    assert "Sanitizer" not in log and "runtime error" not in log, log[-3000:]


def put(s: Sim, n: int, seed: int) -> int:
    return sets.put(s.host, ca.test_set(n, seed))


def both(st: dict) -> tuple:
    return ca.slots(st)


def test_the_whole_api(sim, tmp_path):
    """esp32/host/check_api.py, as against the box."""
    sim.start()
    r = subprocess.run([sys.executable, str(ESP / "host" / "check_api.py"), "--host", sim.host, "--flash", "--lock-test"],
                       capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8", "TMP": str(tmp_path), "TMPDIR": str(tmp_path)})
    assert r.returncode == 0, "\n".join(x for x in (r.stdout + r.stderr).splitlines() if not x.startswith("ok"))[-4000:]
    for path in ("/", "/set", "/app.js", "/sets.js", "/style.css"):
        with urllib.request.urlopen(f"http://{sim.host}{path}", timeout=5) as x:
            assert x.status == 200 and len(x.read()) > 500
    assert not list(tmp_path.iterdir())                         # the backup was taken in again


def test_power_cut_at_every_step(sims, tmp_path):
    flat = lambda name, db: sets.make_flat(name, db).encode()       # noqa: E731
    old = {1: flat("one", -1.0), 3: flat("three", -3.0), 4: ca.test_set(1, 4).encode()}
    new = {1: flat("uno", -1.5), 2: flat("three", -3.5), 8: ca.test_set(2, 5).encode()}
    files = {"old.eqb": sets.encode_backup(old, (1, 4, 0)), "new.eqb": sets.encode_backup(new, (2, 8, 1, 1)),
             "a.set": flat("other", -5.0), "b.set": flat("one", -6.0)}
    for n, x in files.items():
        (tmp_path / n).write_bytes(x)
    out = sims.sh(f"mkdir {sims.dir}/cuts && cd {sims.dir} && ./sets_test cuts " + " ".join(f"'{sims.path(tmp_path / n)}'" for n in files),
                  timeout=300)
    assert out.strip().endswith("ok"), out


def test_restart(sim):
    """After a power-up: what was saved, not what was chosen last; and "Default" on a new box."""
    st = sim.start()
    assert both(st)[0] == 0 and st["fpga"]["eq"]["bypass"] is False or st["settings"]["bypass"]
    assert st["settings"]["set"] == 0 and not st["fpga"]["mute"]["on"] and not st["settings"]["saved"]
    a, b = put(sim, 1, 1), put(sim, 2, 2)
    sim.api.call("PUT", "/api/input", {"input": 2})
    sets.play(sim.host, a, save=True)
    sets.play(sim.host, b)
    sim.api.call("PUT", "/api/input", {"input": 1})
    sim.kill()
    st = sim.start()
    assert ca.plays(st, a) and st["settings"]["input"] == st["fpga"]["input"] == 2 and not st["settings"]["unsaved_changes"]
    assert not st["fpga"]["mute"]["on"] and b in ca.listed(sim.api)["check-api-2"].values()
    sim.until(lambda st: both(st) == (a, 0))
    sim.api.call("PUT", "/api/bypass", {"bypass": True})            # saved with the bypass: its set is loaded all the same
    sim.api.call("POST", "/api/settings/save")
    sim.kill()
    st = sim.start()
    assert st["fpga"]["eq"]["bypass"] and both(st)[0] == a and not st["fpga"]["mute"]["on"]


def test_auto_idle(sim):
    """Off on a new box; the optical output goes idle without an input (here after 1 s), and not while it has one. It is a
    setting: it comes back after a lock loss, and after a power-up as it was saved."""
    st = sim.start()
    assert st["fpga"]["toslink"] == {"auto_idle": False, "idle": False} and not st["settings"]["auto_idle"]
    time.sleep(1.5)
    assert not sim.status()["fpga"]["rx"]["locked"] and not sim.status()["fpga"]["toslink"]["idle"]
    assert sim.api.call("PUT", "/api/auto_idle", {"auto_idle": True})[1]["settings"]["unsaved_changes"]
    sim.until(lambda st: st["fpga"]["toslink"]["idle"])
    sim.api.call("PUT", "/api/input", {"input": 3})
    sim.until(lambda st: st["fpga"]["rx"]["locked"] and not st["fpga"]["toslink"]["idle"])
    sim.api.call("PUT", "/api/input", {"input": 1})
    sim.until(lambda st: st["fpga"]["toslink"]["idle"])
    st = sim.api.call("PUT", "/api/auto_idle", {"auto_idle": False})[1]
    assert sim.until(lambda st: not st["fpga"]["toslink"]["idle"])
    sim.api.call("PUT", "/api/auto_idle", {"auto_idle": True})
    sim.lose_lock()
    st = sim.until(lambda st: st["settings"]["restores"] == 2 and st["settings"]["state"] == "idle")
    assert st["fpga"]["toslink"]["auto_idle"] and not st["fpga"]["mute"]["on"]
    sim.kill()                                                  # never saved
    assert not sim.start()["fpga"]["toslink"]["auto_idle"]
    sim.api.call("PUT", "/api/auto_idle", {"auto_idle": True})
    sim.api.call("POST", "/api/settings/save")
    sim.api.call("PUT", "/api/auto_idle", {"auto_idle": False})
    sim.kill()
    st = sim.start()
    assert st["fpga"]["toslink"]["auto_idle"] and not st["settings"]["unsaved_changes"] and not st["fpga"]["mute"]["on"]


def test_a_damaged_set(sim):
    """The saved set can't be read: silence and the reason, not another set; storing it again mends it."""
    sim.start()
    a = put(sim, 1, 1)
    sets.play(sim.host, a, save=True)
    sim.kill()
    file = sim.sims.sh(f"ls {sim.dir}/store/*/{a}.set").strip()
    sim.sims.sh(f"printf '\\377' | dd of={file} bs=1 seek=20000 conv=notrunc")
    st = sim.start()
    assert st["fpga"]["mute"]["on"] and not st["fpga"]["mute"]["by_reset"]
    assert "missing or damaged" in st["settings"]["load_error"] and st["settings"]["set"] == 0, st["settings"]
    assert sim.api.call("POST", "/api/settings/restore")[0] in (404, 409)
    assert put(sim, 1, 1) == a
    sim.lose_lock()                                             # it stays silent through that, too
    st = sim.until(lambda st: st["settings"]["restores"] == 2 and st["settings"]["state"] == "idle")
    assert st["fpga"]["mute"]["on"]
    st = sim.api.call("POST", "/api/settings/restore")[1]
    assert ca.plays(st, a) and not sim.status()["fpga"]["mute"]["on"] and not st["settings"]["load_error"]
    sim.lose_lock()
    st = sim.until(lambda st: st["settings"]["restores"] == 3 and st["settings"]["state"] == "idle")
    assert ca.plays(st, a) and not st["fpga"]["mute"]["on"]


def test_a_mute_of_the_users_own(sim):
    """It stays through a lock loss and while sets are chosen, also if the box had started muted."""
    sim.start()
    a = put(sim, 1, 1)
    sets.play(sim.host, a, save=True)
    sim.api.call("PUT", "/api/mute", {"mute": True})
    sim.lose_lock()
    sim.until(lambda st: st["settings"]["restores"] == 2 and st["settings"]["state"] == "idle")
    sets.play(sim.host, 0)
    sets.play(sim.host, a)
    assert sim.status()["fpga"]["mute"]["on"]
    sim.kill()
    sim.sims.sh(f"rm {sim.dir}/store/*/{a}.set")
    st = sim.start()
    assert st["fpga"]["mute"]["on"] and st["settings"]["load_error"] and a not in [s["id"] for s in ca.listed(sim.api).values()]
    sim.api.call("PUT", "/api/mute", {"mute": True})
    sets.play(sim.host, 0)
    assert sim.status()["fpga"]["mute"]["on"]
    # an import is a choice as well
    sim.kill()
    sim.start()
    assert sim.status()["fpga"]["mute"]["on"]
    st = sim.api.call("PUT", "/api/backup", raw=sets.encode_backup({2: ca.test_set(2, 2).encode()}, (1, 2, 0)))[1]
    assert ca.plays(st, 2) and not sim.status()["fpga"]["mute"]["on"]


def damage(s: Sim, n: int, at: int) -> None:
    file = s.sims.sh(f"ls {s.dir}/store/*/{n}.set").strip()
    s.sims.sh(f"printf '\\377\\376\\375' | dd of={file} bs=1 seek={at} conv=notrunc")


def flat(name: str, db: float) -> sets.FilterSet:
    return sets.make_flat(name, db)


@pytest.mark.parametrize("at", [50, 20000])
def test_another_set_in_the_place_of_the_saved_one(sim, at):
    """It may be much louder: silence, also after a restart and with Restore, until somebody chooses. Head or FIR damaged."""
    sim.start()
    quiet = ca.test_set(1, 1, -12.0)                            # with a FIR of its own, which must be read to play it
    a = sets.put(sim.host, quiet)
    sets.play(sim.host, a, save=True)
    sim.kill()
    damage(sim, a, at)
    sim.start()
    code, ans = sim.api.call("GET", "/api/backup")
    assert code >= 400 and "damaged" in ans["error"], ans
    assert sim.api.call("GET", "/api/sets")[1]["damaged"] == ([a] if at == 50 else [])
    if at != 50:                                                # it is listed still; Restore fails and changes nothing
        code, ans = sim.api.call("POST", "/api/settings/restore")
        st = sim.status()["settings"]
        assert code == 409 and st["load_error"] and not st["saved"]
        assert sim.api.call("DELETE", f"/api/sets/{a}")[0] == 200
    assert sets.put(sim.host, flat("loud", 0.0)) == a
    assert sim.api.call("GET", "/api/sets")[1]["damaged"] == []
    assert sim.api.call("POST", "/api/settings/restore")[0] == 409
    assert sim.api.call("GET", "/api/backup")[0] >= 400
    sim.kill()
    st = sim.start()
    assert st["fpga"]["mute"]["on"] and st["settings"]["load_error"] and not st["settings"]["saved"]
    quiet.name = "quiet-again"
    b = sets.put(sim.host, quiet)                               # the saved one, stored again elsewhere under another name
    assert b != a
    st = sim.api.call("POST", "/api/settings/restore")[1]
    assert ca.plays(st, b) and not sim.status()["fpga"]["mute"]["on"]


def test_a_renamed_set_stays_the_saved_one(sim):
    sim.start()
    a = sets.put(sim.host, flat("x", -20.0))
    sets.play(sim.host, a, save=True)
    assert sim.api.call("POST", f"/api/sets/{a}/rename", {"name": "z"})[0] == 200
    b = sets.put(sim.host, flat("x", 0.0))
    sim.kill()
    assert ca.plays(sim.start(), a)
    sim.kill()
    damage(sim, a, 50)
    st = sim.start()
    assert st["fpga"]["mute"]["on"] and st["settings"]["load_error"] and st["settings"]["set"] != b
    assert sets.main(["--host", sim.host, "delete", f"#{a}"]) == 0 and sim.api.call("GET", "/api/sets")[1]["damaged"] == []


def test_the_storage_does_not_say_where_the_sets_are(sim):
    """Nothing is tidied up then, but the box is silent; an import is the way out."""
    sim.start()
    a = put(sim, 1, 1)
    data = sets.get_backup(sim.host)
    sim.api.call("PUT", "/api/backup", raw=data)                # now they are in the directory b
    for spoil in (": > {}/store/current", "rm {}/store/current"):
        sim.kill()
        sim.sims.sh(spoil.format(sim.dir))
        st = sim.start()
        assert st["fpga"]["mute"]["on"] and "storage" in st["settings"]["load_error"], st["settings"]
        assert sim.sims.sh(f"ls {sim.dir}/store/b").split() == [f"{a}.set", "saved.cfg"]
    st = sim.api.call("PUT", "/api/backup", raw=data)[1]
    assert ca.plays(st, 0) and "check-api-1" in ca.listed(sim.api) and not sim.status()["fpga"]["mute"]["on"]


@pytest.mark.parametrize("before", ["H", "Z", "D", "X", "V", "M"])
def test_an_import_ends_the_silence(sim, before):
    """The saved set was damaged, so the box started muted; the lock is lost while the import's set is loaded."""
    sim.start()
    a = put(sim, 1, 1)
    sets.play(sim.host, a, save=True)
    data = sets.get_backup(sim.host)
    sim.kill()
    damage(sim, a, 50)
    assert sim.start()["fpga"]["mute"]["on"]
    sim.sims.sh(f"touch {sim.dir}/lose-{before}")
    assert sim.api.call("PUT", "/api/backup", raw=data)[0] == 200
    st = sim.until(lambda st: ca.plays(st, a) and st["settings"]["state"] == "idle" and not st["fpga"]["mute"]["on"])
    assert before == "V" or st["settings"]["restores"] == 2 and not st["settings"]["error"]


def test_unmuting_as_the_lock_goes(sim):
    """The 'M' is the first command after the reset: the box must not stay unmuted without its set."""
    sim.start()
    a = put(sim, 1, 1)
    sets.play(sim.host, a)
    sim.api.call("PUT", "/api/input", {"input": 2})
    sim.api.call("PUT", "/api/mute", {"mute": True})
    sim.sims.sh(f"touch {sim.dir}/lose-M")
    sim.api.call("PUT", "/api/mute", {"mute": False})
    st = sim.until(lambda st: st["settings"]["restores"] == 2)
    assert ca.plays(st, a) and st["fpga"]["input"] == 2 and not st["settings"]["fpga_differs"]


@pytest.mark.parametrize("then", ["nothing", "mute", "mute and play"])
def test_a_reset_that_a_command_hides(sim, then):
    """Two losses in a row, the second while the spare slot is filled; then commands before the XIAO has looked at a record.
    Any 'M' ends the reset's own mute in the records, and a play loads something."""
    sim.start()
    a, b = put(sim, 1, 1), put(sim, 2, 2)
    sets.play(sim.host, b)
    sets.play(sim.host, a)
    sim.api.call("PUT", "/api/input", {"input": 2})
    sim.lose_lock()
    sim.until(lambda st: st["settings"]["restores"] == 2)
    sim.sims.sh(f"touch {sim.dir}/lose-D")
    sim.until(lambda st: st["fpga_sensors"]["pll_lock_losses"] == 2, 15)
    if then != "nothing":
        for _ in range(40):                     # as soon as the FPGA takes commands again
            if sim.api.call("PUT", "/api/mute", {"mute": True})[0] == 200:
                break
        if then == "mute and play":
            sim.api.call("POST", f"/api/sets/{b}/play")
    time.sleep(1.5)
    st = sim.until(lambda st: st["settings"]["state"] == "idle")
    n = st["settings"]["set"]
    assert ca.plays(st, n) and st["fpga"]["input"] == 2 and not st["settings"]["fpga_differs"], (st["settings"], st["fpga"]["slots"])
    if then != "nothing":
        assert st["fpga"]["mute"]["on"]
        sim.api.call("PUT", "/api/mute", {"mute": False})
    assert not sim.status()["fpga"]["mute"]["on"]
    k = st["settings"]["restores"]
    time.sleep(1.0)
    assert sim.status()["settings"]["restores"] == k            # and not again and again


def test_muting_as_the_lock_goes(sim):
    """As test_unmuting_as_the_lock_goes, the other way."""
    sim.start()
    a = put(sim, 1, 1)
    sets.play(sim.host, a)
    sim.api.call("PUT", "/api/input", {"input": 2})
    sim.sims.sh(f"touch {sim.dir}/lose-M")
    sim.api.call("PUT", "/api/mute", {"mute": True})
    st = sim.until(lambda st: st["settings"]["restores"] == 2)
    assert ca.plays(st, a) and st["fpga"]["input"] == 2 and not st["settings"]["fpga_differs"]


def test_the_number_of_a_deleted_set(sim):
    """A new set that gets it is not the one that played before."""
    sim.start()
    a, b = put(sim, 1, 1), put(sim, 2, 2)
    sets.play(sim.host, a)
    sets.play(sim.host, b)
    assert sim.api.call("DELETE", f"/api/sets/{a}")[0] == 200 and put(sim, 3, 3) == a
    sim.lose_lock()
    sim.until(lambda st: st["settings"]["restores"] == 2 and both(st) == (b, 0))


@pytest.mark.parametrize("at", [50, 20000])
def test_a_flash_that_refuses_writes(sim, at):
    """LittleFS does for all files if one is damaged badly enough: the message names the set to delete."""
    sim.start()
    a = put(sim, 1, 1)
    sim.kill()
    damage(sim, a, at)
    sim.start()
    sim.sims.sh(f"touch {sim.dir}/no-writes")
    for method, path, data in (("POST", "/api/sets", ca.test_set(2, 2).encode()), ("PUT", "/api/backup", sets.encode_backup({1: ca.test_set(2, 2).encode()}))):
        code, ans = sim.api.call(method, path, raw=data)
        assert code >= 400 and "delete it first" in ans["error"] and (f"#{a}" if at == 50 else "check-api-1") in ans["error"], ans


def test_a_client_that_goes_silent(sim):
    """Nobody else is served while a body is awaited, so not for long. (The shim's receive timeout is 1 s, the XIAO's 5 s.)"""
    sim.start()
    with socket.create_connection(("127.0.0.1", sim.port)) as c:
        c.sendall(b"PUT /api/mute HTTP/1.1\r\nHost: x\r\nContent-Length: 14\r\n\r\n{")
        t0 = time.monotonic()
        assert sim.status()["firmware"] and time.monotonic() - t0 < 6


@pytest.mark.parametrize("seed", [1, 2])
def test_lock_losses_while_it_loads(sim, seed):
    """At every moment of a load, a switch, an import or a restoring: in the end the set chosen last plays, and is heard."""
    sim.start()
    a, b = put(sim, 1, 1), put(sim, 2, 2)
    data = sets.get_backup(sim.host)
    sim.kill()
    sim.start("SIM_LOSSES=20", wait=False)
    codes, want, k = [], 0, seed
    while "no more losses" not in sim.log():
        k += 1
        n = (a, b, 0)[k % 3]
        code, ans = sim.api.call("POST", f"/api/sets/{n}/play")
        codes.append(code)
        want = n if code == 200 else want
        assert code == 200 or code in (409, 502, 503, 504) and "FPGA" in ans["error"], ans
        if k % 4 == 0:
            codes.append(sim.api.call("PUT", "/api/backup", raw=data)[0])
            want = 0 if codes[-1] == 200 else want
    st = sim.until(lambda st: st["settings"]["state"] == "idle" and not st["settings"]["fpga_differs"], 15)
    assert st["fpga_sensors"]["pll_lock_losses"] > 15 and codes.count(200) > 5 and len(codes) - codes.count(200) > 2, codes
    assert ca.plays(st, want), (want, codes, st["settings"], st["fpga"]["slots"])
    assert not st["fpga"]["mute"]["on"] and not st["settings"]["error"], st["settings"]
    sets.play(sim.host, a)
    sets.play(sim.host, b)
    sim.until(lambda st: both(st) == (b, a))
    assert sets.get_backup(sim.host) == data


def test_a_set_that_gets_damaged(sim):
    """After the start, so that it shows only when it is read: the reason is told, and another set can be chosen."""
    sim.start()
    a, b = put(sim, 1, 1), put(sim, 2, 2)
    file = sim.sims.sh(f"ls {sim.dir}/store/*/{a}.set").strip()
    for at in (3000, 20000):                                    # in the EQ, in the FIR
        sim.sims.sh(f"printf '\\377\\376\\375' | dd of={file} bs=1 seek={at} conv=notrunc")
        code, ans = sim.api.call("POST", f"/api/sets/{a}/play")
        assert code == 409 and "is damaged" in ans["error"], ans
        assert sim.status()["settings"]["set"] == 0 and ca.plays(sim.status(), 0)
        assert sim.api.call("GET", "/api/backup")[0] >= 400     # no backup that could not be taken in
        assert put(sim, 1, 1) == a
        sets.play(sim.host, a)
        sets.play(sim.host, b)
        sets.play(sim.host, 0)                                  # now no slot has the first one


def test_without_storage(sim):
    """The partition can't be used: the box is silent until the user wants "Default"; nothing can be stored, and the status
    says so."""
    st = sim.start("SIM_NO_STORAGE=1", wait=False)
    st = sim.until(lambda st: st["settings"]["restores"])
    assert st["fpga"]["mute"]["on"] and "storage" in st["settings"]["load_error"] and not st["settings"]["storage_ok"]
    code, ans = sim.api.call("POST", "/api/sets", raw=ca.test_set(1, 1).encode())
    assert code == 409 and "storage" in ans["error"]
    assert sim.api.call("GET", "/api/sets")[1]["sets"][0]["name"] == "Default"
    assert sim.api.call("POST", "/api/settings/save")[0] in (409, 500)
    assert ca.plays(sets.play(sim.host, 0), 0) and not sim.status()["fpga"]["mute"]["on"]


def test_the_lowest_of_a_rail(sim):
    """A dip in one record is kept, also through a lock loss, until the FPGA is configured again."""
    sim.start()
    low = lambda st: st["fpga_sensors"]["dip15_lowest_v"]           # noqa: E731
    sim.until(lambda st: st["fpga_sensors"]["dip15_v"] and low(st) == st["fpga_sensors"]["dip15_v"]["min"])
    sim.sims.sh(f"touch {sim.dir}/low-rail")
    sim.until(lambda st: abs(low(st) - 3.0) < 0.001)
    sim.lose_lock()
    time.sleep(2.5)
    st = sim.status()
    assert abs(low(st) - 3.0) < 0.001 and st["fpga_sensors"]["dip15_v"]["min"] > 3.2 and st["fpga_sensors"]["vccint_lowest_v"] > 0.95
    sim.sims.sh(f"touch {sim.dir}/configured")
    sim.until(lambda st: low(st) > 3.2)


def test_old_files_go(sim):
    """What the firmware before the sets kept makes room."""
    sim.sims.sh(f"mkdir -p {sim.dir}/store && cd {sim.dir}/store && echo '{{}}' > settings.json && echo x > old.fir && echo y > old.pre")
    sim.start()
    left = sim.sims.sh(f"ls {sim.dir}/store").split()
    assert not {"settings.json", "old.fir", "old.pre"} & set(left), left


def test_the_storage_at_its_fullest(sims):
    """8 new sets beside 8 old ones, with LittleFS itself: lfs_full.c."""
    lfs = ESP / "managed_components" / "joltwallet__littlefs" / "src" / "littlefs"
    conf = dict(x.split("=", 1) for x in (ESP / "sdkconfig").read_text("utf-8").splitlines() if x.startswith("CONFIG_LITTLEFS_"))
    defs = " ".join(f"-D{k}={conf[f'CONFIG_LITTLEFS_{k}']}" for k in ("READ_SIZE", "WRITE_SIZE", "CACHE_SIZE", "LOOKAHEAD_SIZE", "BLOCK_CYCLES"))
    src = " ".join(f"'{sims.path(p)}'" for p in (HERE / "lfs_full.c", lfs / "lfs.c", lfs / "lfs_util.c"))
    out = sims.sh(f"cd {sims.dir} && gcc -O2 -DLFS_NO_DEBUG -DLFS_NO_WARN -DLFS_NO_ERROR {defs} -I'{sims.path(lfs)}' {src} -o lfs_full && ./lfs_full")
    print(out)
    assert int(out.split()[0]) <= 200, out          # and some blocks to spare
