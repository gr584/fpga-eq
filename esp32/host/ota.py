"""Update the XIAO's firmware over Wi-Fi (POST /api/ota), and check that the new build
came up.

    uv run python esp32/host/ota.py --host eq.local                 (build/eq_ctl.bin)
    uv run python esp32/host/ota.py --host eq.local path/to/eq_ctl.bin
    uv run python esp32/host/ota.py --host eq.local --refusals      (no update: checks
                                                                      that bad uploads are refused)

The password comes from --password, else the environment variable EQ_PASSWORD, else
EQ_PASSWORD in esp32/main/wifi_secrets.h. After an update the script waits for the XIAO
to come back and checks /api/status: the new slot, the uploaded image's ELF SHA-256,
and that the app has marked itself valid (no longer on trial).

--refusals sends uploads that must be refused, and checks the answer and that the
running app is unchanged afterwards: no password, a wrong one, a file that is not an
image, an image for another chip, one of another project, and a truncated one (only
this last one gets written to the spare slot before it fails its check).
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import struct
import sys
import time
from pathlib import Path

ESP32 = Path(__file__).resolve().parents[1]
DESC_OFFSET = 24 + 8  # image header, first segment header
DESC_MAGIC = 0xABCD5432

failures = 0


def check(cond: bool, what: str) -> None:
    global failures
    print(("ok    " if cond else "FAIL  ") + what)
    if not cond:
        failures += 1


def password_from_args(arg: str | None) -> str | None:
    if arg:
        return arg
    if os.environ.get("EQ_PASSWORD"):
        return os.environ["EQ_PASSWORD"]
    secrets = ESP32 / "main" / "wifi_secrets.h"
    if secrets.exists():
        m = re.search(r'^\s*#define\s+EQ_PASSWORD\s+"([^"]*)"', secrets.read_text(), re.M)
        if m:
            return m.group(1)
    return None


def describe(image: bytes) -> dict:
    """The app description in an image (esp_app_desc_t), as the firmware reports it."""
    if len(image) < DESC_OFFSET + 256 or image[0] != 0xE9:
        raise ValueError("not an ESP app image")
    (magic,) = struct.unpack_from("<I", image, DESC_OFFSET)
    if magic != DESC_MAGIC:
        raise ValueError("no app description in the image")

    def text(off: int, n: int) -> str:
        return image[DESC_OFFSET + off:DESC_OFFSET + off + n].split(b"\0")[0].decode()

    return {"version": text(16, 32), "project": text(48, 32),
            "built": f"{text(96, 16)} {text(80, 16)}",
            "elf_sha256": image[DESC_OFFSET + 144:DESC_OFFSET + 176].hex(),
            "chip_id": struct.unpack_from("<H", image, 12)[0]}


class Api:
    def __init__(self, host: str, timeout: float):
        self.host, self.timeout = host, timeout

    def request(self, method: str, path: str, body: bytes | None = None,
                password: str | None = None, timeout: float | None = None):
        conn = http.client.HTTPConnection(self.host, 80, timeout=timeout or self.timeout)
        headers = {}
        if body is not None:
            headers["Content-Type"] = "application/octet-stream"
        if password is not None:
            token = base64.b64encode(f"ota:{password}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        try:
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
            data = r.read()
            return r.status, (json.loads(data) if data else None)
        finally:
            conn.close()

    def status(self):
        return self.request("GET", "/api/status")[1]


def wait_back(api: Api, want_sha: str, want_slot: str, limit_s: float) -> dict | None:
    """Poll /api/status until the new app answers and has marked itself valid, or another one answers: after 5 minutes without
    Wi-Fi the XIAO goes back to the app before."""
    t0 = time.monotonic()
    time.sleep(2)
    last = None
    while time.monotonic() - t0 < limit_s:
        try:
            st = api.status()
            last = st
            app = st.get("app", {})
            if app.get("elf_sha256") == want_sha and app.get("slot") == want_slot \
                    and not app.get("on_trial"):
                print(f"      back after {time.monotonic() - t0:.1f} s")
                return st
            if app.get("elf_sha256") != want_sha and time.monotonic() - t0 > 15:
                print(f"      {app.get('version')} is back after {time.monotonic() - t0:.0f} s, not the new one: that did not get on the network, or crashed")
                return st
        except (OSError, http.client.HTTPException, ValueError):
            pass
        time.sleep(1)
    return last


def update(api: Api, image: bytes, password: str, wait_s: float) -> None:
    desc = describe(image)
    before = api.status()
    app = before.get("app")
    print(f"      running: {app['slot']}, {app['version']}, built {app['built']}, "
          f"ELF {app['elf_sha256'][:16]}" if app else
          f"      running: {before['firmware']} (a build without OTA status)")
    print(f"      sending: {len(image)} bytes, {desc['project']} {desc['version']}, "
          f"built {desc['built']}, ELF {desc['elf_sha256'][:16]}")
    t0 = time.monotonic()
    code, ans = api.request("POST", "/api/ota", image, password, timeout=180)
    dt = time.monotonic() - t0
    check(code == 200, f"POST /api/ota: {code} in {dt:.1f} s ({len(image) / dt / 1024:.0f} KiB/s)"
          + ("" if code == 200 else f": {ans}"))
    if code != 200:
        return
    inst = ans["installed"]
    check(inst["elf_sha256"] == desc["elf_sha256"] and inst["version"] == desc["version"],
          f"the firmware read the image's description: {inst['slot']}, {inst['version']}")
    check(app is None or inst["slot"] != app["slot"], "written to the spare slot")
    st = wait_back(api, desc["elf_sha256"], inst["slot"], wait_s)
    got = (st or {}).get("app", {})
    check(got.get("elf_sha256") == desc["elf_sha256"] and got.get("slot") == inst["slot"],
          f"the new app runs from {inst['slot']}" if st else "the XIAO came back")
    check(got.get("on_trial") is False, "it has marked itself valid (Wi-Fi up)")


def refusals(api: Api, image: bytes, password: str) -> None:
    before = api.status()["app"]

    def expect(name: str, body: bytes, pw: str | None, want: int, hint: str = "") -> None:
        code, ans = api.request("POST", "/api/ota", body, pw, timeout=180)
        err = (ans or {}).get("error", "")
        check(code == want and hint in err, f"{name}: {code} {err!r}")

    expect("no password", image, None, 401)
    expect("wrong password", image, password + "x", 401)
    expect("not an image", b"\x55" + os.urandom(4095), password, 400, "not an ESP app image")
    other_chip = bytearray(image)
    other_chip[12:14] = struct.pack("<H", 0x0009)  # ESP32-S3
    expect("image for another chip", bytes(other_chip), password, 400, "chip id 9")
    other_proj = bytearray(image)
    other_proj[DESC_OFFSET + 48:DESC_OFFSET + 80] = b"hello_world".ljust(32, b"\0")
    expect("image of another project", bytes(other_proj), password, 400, "hello_world")
    expect("empty body", b"", password, 400, "no image")
    expect("truncated image", image[:len(image) // 2], password, 400, "image check failed")
    after = api.status()["app"]
    check(after == before, f"still running {after['slot']}, {after['version']}, unchanged")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("image", nargs="?", default=str(ESP32 / "build" / "eq_ctl.bin"))
    ap.add_argument("--host", default="eq.local")
    ap.add_argument("--password", help="default: EQ_PASSWORD, then esp32/main/wifi_secrets.h")
    ap.add_argument("--refusals", action="store_true",
                    help="check that bad uploads are refused; installs nothing")
    ap.add_argument("--wait", type=float, default=420, help="seconds to wait for the restart; an update that does not get on the network is undone after 5 minutes")
    args = ap.parse_args()

    password = password_from_args(args.password)
    if not password:
        print("no password: give --password, set EQ_PASSWORD, or define it in "
              "esp32/main/wifi_secrets.h")
        return 2
    image = Path(args.image).read_bytes()
    api = Api(args.host, timeout=10)
    if args.refusals:
        refusals(api, image, password)
    else:
        update(api, image, password, args.wait)
    print("all checks passed" if failures == 0 else f"{failures} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
