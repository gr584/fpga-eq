#!/bin/bash
# Soak recording on the test bed (runs there, not on the Windows PC): records the
# Juli@'s S/PDIF input (card 2, device 1) for $1 seconds into $2/ (see soak_host.py).
#
#   ./soak_juli_rec.sh SECONDS OUTDIR      # run it inside tmux, so ssh may disconnect
#
# Sets Multi Track Internal Clock = IEC958 In for the recording (on its internal clock
# the Juli@ cannot record S/PDIF: the AK4114 measures the input rate against the card's
# own clock and the ak4114 driver stops the capture) and 48000 again on exit.
# Writes juli.raw (S32_LE stereo, raw), arecord.err, and mon.log: once a second the time
# and juli.raw's size; every 5 s also the AK4114 controls numid 24..27 (parity, V-bit,
# C-CRC, Q-CRC errors; each read returns the count since the previous read and resets
# it), 28 (external rate) and 33 (IEC958 Audio). 10 ms periods keep the file size close
# to the recorded sample count.
set -u
dur=$1; out=$2
mkdir -p "$out"; cd "$out" || exit 1
restore() { amixer -c 2 -q cset name="Multi Track Internal Clock" 48000; }
trap restore EXIT
amixer -c 2 -q cset name="Multi Track Internal Clock" "IEC958 In"
sleep 1
# clear the driver's error counters (reading resets them)
for c in 24 25 26 27; do
  amixer -c 2 cget numid=$c > /dev/null
done
arecord -D hw:2,1 -f S32_LE -r 48000 -c 2 -t raw --period-size=480 --buffer-size=48000 \
  -d "$dur" juli.raw 2> arecord.err &
rec=$!
python3 - "$rec" <<'EOF' > mon.log
import os, subprocess, sys, time
pid = int(sys.argv[1])
names = ["24", "25", "26",
         "27", "28", "33"]
def get(n):
    o = subprocess.run(["amixer", "-c", "2", "cget", f"numid={n}"], capture_output=True, text=True).stdout
    for l in o.splitlines():
        if ": values=" in l:
            return l.split("=", 1)[1].strip()
    return "?"
k = 0
print("t size " + " | ".join(names), flush=True)
while True:
    try:
        os.kill(pid, 0)
    except OSError:
        break
    t = time.time()
    try:
        sz = os.path.getsize("juli.raw")
    except OSError:
        sz = -1
    extra = ""
    if k % 5 == 0:
        extra = " " + " | ".join(get(n) for n in names)
    print(f"{t:.4f} {sz}{extra}", flush=True)
    k += 1
    time.sleep(1.0 - (time.time() % 1.0))
EOF
wait $rec
echo "arecord exit $?" >> arecord.err
