#!/usr/bin/env python3
"""
twinears.py -- "twin ears" 2.4 GHz Wi-Fi scope

With two Wi-Fi adapters (USB dongles or built-in cards) managed by
NetworkManager, this toy treats them as a pair of ears and shows what each
one *hears* on the 2.4 GHz band. With only one adapter it still runs, and the
second ear is shown as unplugged.

The "spectrum" is not a true RF spectrum: it is estimated from ordinary scan
results by drawing each detected network as a hump around its channel,
weighted by signal strength. It cannot show non-Wi-Fi interference.

  * a mirrored "stereo" spectrum: ear A's band energy grows UP from the
    channel ruler, ear B's grows DOWN, so you can eyeball where they disagree
  * a waterfall of band energy over time (newest row on top)
  * congestion scores for the classic non-overlapping channels 1 / 6 / 11
    plus a "quietest channel" pick
  * an ear-vs-ear comparison: how many radios both ears hear, how many only
    one ear hears, and the average signal difference

How it gets data: ordinary, unprivileged scan results from NetworkManager
("nmcli dev wifi list ifname X --rescan ..."). Nothing else.
  - it never connects to anything, never creates or edits NM profiles
  - it never captures traffic or uses monitor mode, never needs root
  - it only ever asks Wi-Fi devices for scan results; wired, loopback and
    other non-Wi-Fi interfaces are never selected

Privacy: network names (SSIDs) are never even requested from nmcli. BSSIDs
(MAC addresses) are only used in memory to match the same radio across the
two ears; they are salted+hashed with a random per-run salt the moment they
are read and are never printed, logged or written to snapshots. Radios show
up only as anonymous numbers like #07.
The text report, live view and error messages do show local adapter interface
names, but MAC addresses embedded in them (such as wlx + 12 hex digits) are
masked. Other adapter names, such as wlan0, are shown as they are. SVG
snapshots label the adapters as ears A and B.

Modes:
  ./run.sh                          live curses view (q quit, p pause, r rescan)
  ./run.sh --once                   one scan of each ear, text report, exit
  ./run.sh --snapshot F.svg [--seconds N]
                                    scan for N s (default 40), write an SVG
  add --demo to any mode to use made-up radios (no adapters needed)
  --iface DEV [--iface DEV]          pick which Wi-Fi interface(s) to use

Only the Python standard library is used.
"""

import argparse
import curses
import hashlib
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
from collections import deque

BAND_LO, BAND_HI = 2400, 2496          # MHz span we draw
RAMP = " .:-=+*#%@"                    # ASCII intensity ramp for the waterfall
SALT = os.urandom(16)                  # per-run salt for BSSID hashing


def chan_freq(ch):
    """Centre frequency (MHz) of a 2.4 GHz channel number."""
    return 2484 if ch == 14 else 2407 + 5 * ch


# --------------------------------------------------------------------------
# Scanning (unprivileged nmcli only)
# --------------------------------------------------------------------------
# Predictable interface names such as wlx001122334455 contain the adapter's
# MAC address. Also catch separated MAC addresses that nmcli errors may quote.
_MAC_TEXT = re.compile(
    r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}"
    r"|[0-9a-f]{2}(?:-[0-9a-f]{2}){5}"
    r"|[0-9a-f]{12}",
    re.IGNORECASE,
)


def mask_macs(text):
    """Mask MAC addresses in text before displaying it.

    Display only: the real interface names are still kept internally and
    passed to nmcli, so --iface continues to accept the actual names.
    """
    return _MAC_TEXT.sub(lambda m: "*" * len(m.group(0)), str(text))


def list_wifi():
    """Wi-Fi devices NetworkManager knows about, in nmcli's order.

    Returns (list, error). Only devices whose TYPE is "wifi" are returned, so
    wired, loopback and other interfaces are never picked.
    """
    try:
        p = subprocess.run(["nmcli", "-t", "-f", "DEVICE,TYPE", "dev"],
                           capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        return [], "nmcli not found (twin ears needs NetworkManager)"
    except Exception as e:
        return [], "could not run nmcli (%s)" % mask_macs(e)
    if p.returncode != 0:
        return [], "nmcli failed: " + mask_macs((p.stderr.strip() or "unknown error").splitlines()[0])[:80]
    wifi = []
    for line in p.stdout.splitlines():
        # -t output escapes ':' inside names as '\:'
        parts = re.split(r"(?<!\\):", line)
        if len(parts) >= 2 and parts[-1] == "wifi":
            wifi.append(":".join(parts[:-1]).replace("\\", ""))
    return wifi, None


def find_ears(chosen=None):
    """Pick up to two Wi-Fi devices to use as ears.

    With --iface, use exactly the interfaces the user named (they must be
    Wi-Fi devices known to NetworkManager). Otherwise auto-detect: take the
    first two Wi-Fi devices nmcli lists. Returns (devices, error).
    """
    wifi, err = list_wifi()
    if err:
        return [], err
    if chosen:
        bad = [d for d in chosen if d not in wifi]
        if bad:
            return [], ("%s is not a Wi-Fi device known to NetworkManager. "
                        "Wi-Fi devices seen: %s" % (mask_macs(", ".join(bad)), mask_macs(", ".join(wifi)) or "none"))
        return list(chosen[:2]), None
    return wifi[:2], None


_label_lock = threading.Lock()
_labels = {}                           # hashed id -> small anonymous number


def anon(bssid):
    """Salted hash of a BSSID -> stable anonymous label number for this run."""
    h = hashlib.blake2s(SALT + bssid.upper().encode(), digest_size=8).hexdigest()
    with _label_lock:
        if h not in _labels:
            _labels[h] = len(_labels) + 1
    return h


def scan(dev, rescan="yes"):
    """One nmcli scan of a device. Returns (list of (hid, chan, freq, signal), error)."""
    cmd = ["nmcli", "-t", "-f", "SIGNAL,CHAN,FREQ,BSSID",
           "dev", "wifi", "list", "ifname", dev, "--rescan", rescan]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except Exception as e:
        return None, mask_macs(e)
    if p.returncode != 0:
        # NM throttles back-to-back rescans; fall back to its cached results.
        if rescan == "yes":
            return scan(dev, "no")
        # Mask before truncating so a cut-off MAC cannot slip through.
        return None, mask_macs((p.stderr.strip() or "nmcli error").splitlines()[0])[:60]
    rows = []
    for line in p.stdout.splitlines():
        # -t output escapes ':' inside fields as '\:' -> split on bare colons
        parts = re.split(r"(?<!\\):", line, maxsplit=3)
        if len(parts) != 4:
            continue
        try:
            sig, ch = int(parts[0]), int(parts[1])
            freq = int(parts[2].split()[0])
        except ValueError:
            continue
        if not (BAND_LO <= freq <= BAND_HI):
            continue                    # 2.4 GHz only
        rows.append((anon(parts[3].replace("\\", "")), ch, freq, sig))
    return rows, None


class DemoRadio:
    """Made-up neighbourhood for --demo mode / testing without dongles."""
    def __init__(self):
        rnd = random.Random(7)
        self.aps = [(f"demo{i}", rnd.choice([1, 1, 3, 6, 6, 6, 9, 11, 11, 13]),
                     rnd.randint(15, 95)) for i in range(18)]

    def scan(self, ear_idx):
        rows = []
        for name, ch, s in self.aps:
            # stable per-radio offset between the ears (not hash(), which is
            # salted differently on every run)
            s2 = s + random.randint(-6, 6) + (8 if ear_idx else -8) * (sum(map(ord, name)) % 3 - 1)
            if s2 < 12 or random.random() < 0.08:
                continue
            rows.append((anon(name), ch, chan_freq(ch), max(1, min(100, s2))))
        return rows, None


class Ear:
    """Background scanner for one device so the UI never blocks on nmcli."""
    def __init__(self, dev, idx, demo=None, period=6.0):
        self.dev, self.idx, self.demo, self.period = dev, idx, demo, period
        self.rows, self.error, self.stamp = [], None, 0.0
        self.kick = threading.Event()
        self.stop = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self.stop.is_set():
            if self.demo:
                rows, err = self.demo.scan(self.idx)
            elif self.dev:
                rows, err = scan(self.dev)
            else:
                rows, err = None, "unplugged"
            if rows is not None:
                self.rows, self.stamp = rows, time.time()
            self.error = err
            self.kick.wait(self.period)
            self.kick.clear()


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------
def spectrum(rows, bins):
    """Rough band-energy curve: each radio is a cos^2 hump ~22 MHz wide."""
    span = BAND_HI - BAND_LO
    out = [0.0] * bins
    for _, _, f, s in rows:
        for i in range(bins):
            x = BAND_LO + span * (i + 0.5) / bins
            d = abs(x - f)
            if d < 11:
                out[i] += s * math.cos(math.pi * d / 22) ** 2
    return out


def congestion(rows):
    """Score channels 1/6/11: overlap-weighted signal sum (lower = quieter)."""
    score = {}
    for c in (1, 6, 11):
        fc = chan_freq(c)
        score[c] = sum(s * max(0.0, 1 - abs(fc - f) / 25) for _, _, f, s in rows)
    return score


def compare(a, b):
    """Ear-vs-ear stats from two scan lists."""
    da = {h: s for h, _, _, s in a}
    db = {h: s for h, _, _, s in b}
    both = set(da) & set(db)
    delta = [da[h] - db[h] for h in both]
    biggest = sorted(both, key=lambda h: -abs(da[h] - db[h]))[:3]
    return {
        "both": len(both), "a_only": len(set(da) - both), "b_only": len(set(db) - both),
        "avg_delta": (sum(delta) / len(delta)) if delta else 0.0,
        "biggest": [(_labels.get(h, 0), da[h], db[h]) for h in biggest],
    }


def level(v, full=400.0):
    """Squash band energy into 0..1 (soft log curve so weak stuff still shows)."""
    return min(1.0, math.log1p(v) / math.log1p(full))


# --------------------------------------------------------------------------
# Text report (--once)
# --------------------------------------------------------------------------
def report(ears):
    a, b = ears[0].rows, ears[1].rows
    print("twin ears :: 2.4 GHz report (%s UTC)" % time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))
    print(" estimated from scan results, not a true RF spectrum")
    for e in ears:
        tag = "ABCD"[e.idx]
        if e.error and not e.rows:
            print(f"  ear {tag} [{mask_macs(e.dev or '-')}]: {e.error}")
        else:
            strongest = max((r[3] for r in e.rows), default=0)
            print(f"  ear {tag} [{mask_macs(e.dev)}]: hears {len(e.rows)} radios, strongest {strongest}%")
    bins = 48
    for e in ears:
        sp = spectrum(e.rows, bins)
        print(f"  {'AB'[e.idx]} |" + "".join(RAMP[int(level(v) * (len(RAMP) - 1))] for v in sp) + "|")
    print("    " + ruler(bins))
    for e in ears:
        if e.rows:
            sc = congestion(e.rows)
            best = min(sc, key=sc.get)
            print(f"  ear {'AB'[e.idx]} congestion  ch1 {sc[1]:5.0f}  ch6 {sc[6]:5.0f}  ch11 {sc[11]:5.0f}  -> quietest: ch{best}")
    c = compare(a, b)
    print(f"  heard by both: {c['both']}   A only: {c['a_only']}   B only: {c['b_only']}   "
          f"avg A-B: {c['avg_delta']:+.1f} pts")
    for lab, sa, sb in c["biggest"]:
        print(f"    radio #{lab:02d}: A {sa}%  B {sb}%  ({sa - sb:+d})")


def ruler(width):
    """Channel ruler string: channel numbers placed at their centre frequency."""
    line = [" "] * width
    for ch in (1, 3, 6, 9, 11, 13):
        i = int((chan_freq(ch) - BAND_LO) / (BAND_HI - BAND_LO) * width)
        for k, c in enumerate(str(ch)):
            if 0 <= i + k < width:
                line[i + k] = c
    return "".join(line)


# --------------------------------------------------------------------------
# Live curses view
# --------------------------------------------------------------------------
def live(stdscr, ears):
    curses.curs_set(0)
    stdscr.nodelay(True)
    try:
        curses.start_color(); curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_CYAN, -1)
        curses.init_pair(2, curses.COLOR_MAGENTA, -1)
        curses.init_pair(3, curses.COLOR_YELLOW, -1)
        curses.init_pair(4, curses.COLOR_GREEN, -1)
    except curses.error:
        pass
    fall = deque(maxlen=200)
    last_stamp, paused = 0.0, False
    while True:
        k = stdscr.getch()
        if k in (ord("q"), ord("Q"), 27):
            return
        if k in (ord("p"), ord("P")):
            paused = not paused
        if k in (ord("r"), ord("R")):
            for e in ears:
                e.kick.set()
        h, w = stdscr.getmaxyx()
        bins = max(10, w - 6)
        sa, sb = spectrum(ears[0].rows, bins), spectrum(ears[1].rows, bins)
        stamp = max(e.stamp for e in ears)
        if stamp != last_stamp and not paused:
            last_stamp = stamp
            fall.appendleft([(x + y) / 2 for x, y in zip(sa, sb)])
        stdscr.erase()
        put(stdscr, 0, 0, "twin ears :: 2.4 GHz  " + time.strftime("%H:%M:%S")
            + ("  [PAUSED]" if paused else ""), curses.A_BOLD)
        H = max(3, min(8, (h - 12) // 3))
        mid = 2 + H
        for i in range(bins):          # ear A grows up, ear B grows down
            for r in range(int(level(sa[i]) * H + 0.5)):
                put(stdscr, mid - 1 - r, 4 + i, "|", curses.color_pair(1))
            for r in range(int(level(sb[i]) * H + 0.5)):
                put(stdscr, mid + 1 + r, 4 + i, "|", curses.color_pair(2))
        put(stdscr, mid - 1, 0, " A", curses.color_pair(1) | curses.A_BOLD)
        put(stdscr, mid + 1, 0, " B", curses.color_pair(2) | curses.A_BOLD)
        put(stdscr, mid, 4, ruler(bins), curses.color_pair(3))
        y = mid + H + 2
        put(stdscr, y, 0, "waterfall (newest on top)", curses.A_DIM)
        rows_left = h - y - 7
        for j, row in enumerate(list(fall)[:max(0, rows_left)]):
            put(stdscr, y + 1 + j, 4, "".join(RAMP[int(level(v) * (len(RAMP) - 1))] for v in row))
        y = h - 6
        for e in ears:
            tag = "AB"[e.idx]
            if e.rows:
                sc = congestion(e.rows)
                txt = (f"ear {tag} {mask_macs(e.dev)}: {len(e.rows)} radios  ch1 {sc[1]:.0f} ch6 {sc[6]:.0f} "
                       f"ch11 {sc[11]:.0f}  quietest ch{min(sc, key=sc.get)}")
            else:
                txt = f"ear {tag} {mask_macs(e.dev or '-')}: {e.error or 'listening...'}"
            put(stdscr, y + e.idx, 0, txt, curses.color_pair(1 + e.idx))
        c = compare(ears[0].rows, ears[1].rows)
        put(stdscr, y + 2, 0, f"both hear {c['both']}  A only {c['a_only']}  B only {c['b_only']}"
            f"  avg A-B {c['avg_delta']:+.1f} pts", curses.color_pair(4))
        put(stdscr, h - 1, 0, "q quit  p pause  r rescan   (SSIDs + MACs hidden)", curses.A_DIM)
        stdscr.refresh()
        time.sleep(0.25)


def put(win, y, x, s, attr=0):
    """addstr that silently clips instead of crashing at the screen edge."""
    h, w = win.getmaxyx()
    if 0 <= y < h and x < w:
        try:
            win.addstr(y, x, s[: max(0, w - x - 1)], attr)
        except curses.error:
            pass


# --------------------------------------------------------------------------
# SVG snapshot
# --------------------------------------------------------------------------
def snapshot(ears, path, seconds):
    bins, fall, seen = 192, [], 0.0
    end = time.time() + seconds
    while time.time() < end:
        st = max(e.stamp for e in ears)
        if st != seen:
            seen = st
            sa, sb = spectrum(ears[0].rows, bins), spectrum(ears[1].rows, bins)
            fall.insert(0, [(x + y) / 2 for x, y in zip(sa, sb)])
        time.sleep(0.5)
    sa, sb = spectrum(ears[0].rows, bins), spectrum(ears[1].rows, bins)
    # Layout, top to bottom: title, mirrored spectrum, channel numbers,
    # waterfall caption, waterfall rows, stats. Heights follow the number of
    # waterfall rows actually drawn so there is no empty gap at the bottom.
    W, X0, PW, H = 900, 60, 780, 110
    top = 76                                   # top of ear A's spectrum
    mid = top + H                              # channel ruler line
    ch_y = mid + H + 18                        # channel numbers
    cap_y = ch_y + 26                          # waterfall caption
    wy, rh = cap_y + 8, 8                      # first waterfall row
    shown = fall[:30]
    nrows = max(1, len(shown))
    sy = wy + nrows * rh + 26                  # first stats line
    height = sy + 40 + 18
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{height}" '
         f'font-family="monospace" font-size="13">',
         '<rect width="100%" height="100%" fill="#0b0b14"/>',
         f'<text x="{X0}" y="34" fill="#e0e0ff" font-size="20">twin ears :: 2.4 GHz scope'
         f'{"  [DEMO: made-up radios]" if any(e.demo for e in ears) else ""}</text>',
         f'<text x="{X0}" y="54" fill="#8888aa">{time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())} - '
         f'estimated from scan results, not a true RF spectrum - SSIDs + MACs never recorded</text>']
    bw = PW / bins
    for i in range(bins):
        x = X0 + i * bw
        ha, hb = level(sa[i]) * H, level(sb[i]) * H
        o.append(f'<rect x="{x:.1f}" y="{mid - ha:.1f}" width="{bw:.2f}" height="{ha:.1f}" fill="#33e0ff"/>')
        o.append(f'<rect x="{x:.1f}" y="{mid:.1f}" width="{bw:.2f}" height="{hb:.1f}" fill="#ff4fd8"/>')
    for ch in range(1, 14):
        x = X0 + (chan_freq(ch) - BAND_LO) / (BAND_HI - BAND_LO) * PW
        o.append(f'<line x1="{x:.1f}" y1="{mid - H}" x2="{x:.1f}" y2="{mid + H}" stroke="#333355"/>')
        o.append(f'<text x="{x:.1f}" y="{ch_y}" fill="#ffd34f" text-anchor="middle">{ch}</text>')
    o.append(f'<line x1="{X0}" y1="{mid}" x2="{X0 + PW}" y2="{mid}" stroke="#ffd34f"/>')
    o.append(f'<text x="{X0 - 10}" y="{mid - 8}" fill="#33e0ff" text-anchor="end">A</text>')
    o.append(f'<text x="{X0 - 10}" y="{mid + 20}" fill="#ff4fd8" text-anchor="end">B</text>')
    # waterfall heatmap
    o.append(f'<text x="{X0}" y="{cap_y}" fill="#8888aa">waterfall, newest on top ({len(fall)} scans)</text>')
    for j, row in enumerate(shown):
        for i, v in enumerate(row):
            if v <= 0:
                continue
            t = level(v)
            col = f"rgb({int(40 + 215 * t)},{int(20 + 120 * t * t)},{int(120 + 100 * (1 - t))})"
            o.append(f'<rect x="{X0 + i * bw:.1f}" y="{wy + j * rh}" width="{bw + .3:.2f}" height="{rh}" fill="{col}"/>')
    # stats
    for e in ears:
        tag, col = "AB"[e.idx], ["#33e0ff", "#ff4fd8"][e.idx]
        if e.rows:
            sc = congestion(e.rows)
            txt = (f"ear {tag}: {len(e.rows)} radios   congestion ch1 {sc[1]:.0f} / ch6 {sc[6]:.0f} / "
                   f"ch11 {sc[11]:.0f}   quietest: ch{min(sc, key=sc.get)}")
        else:
            txt = f"ear {tag}: {e.error or 'no data'}"
        o.append(f'<text x="{X0}" y="{sy + 20 * e.idx}" fill="{col}">{txt}</text>')
    c = compare(ears[0].rows, ears[1].rows)
    o.append(f'<text x="{X0}" y="{sy + 40}" fill="#7dff7d">heard by both {c["both"]}   A only {c["a_only"]}'
             f'   B only {c["b_only"]}   avg A-B {c["avg_delta"]:+.1f} pts</text>')
    o.append("</svg>")
    with open(path, "w") as f:
        f.write("\n".join(o))
    print(f"wrote {path} ({len(fall)} scans)")


# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="twin-ears 2.4 GHz Wi-Fi scope (needs NetworkManager/nmcli)")
    ap.add_argument("--once", action="store_true", help="one scan, text report")
    ap.add_argument("--snapshot", metavar="FILE.svg", help="write an SVG snapshot")
    ap.add_argument("--seconds", type=int, default=40, help="snapshot listen time")
    ap.add_argument("--demo", action="store_true", help="fake radios, no adapters needed")
    ap.add_argument("--iface", action="append", metavar="DEV",
                    help="Wi-Fi interface to use as an ear (repeat for a second one; "
                         "default: auto-detect up to two Wi-Fi devices). "
                         "Use the actual interface name; MAC-derived names are masked in the display")
    args = ap.parse_args()
    if args.iface and len(args.iface) > 2:
        print("twin ears: --iface can be given at most twice"); return 2
    if args.iface and len(set(args.iface)) != len(args.iface):
        print("twin ears: the same --iface was given twice"); return 2

    demo = DemoRadio() if args.demo else None
    if demo:
        devs = ["demo-A", "demo-B"]
    else:
        devs, err = find_ears(args.iface)
        if err:
            print("twin ears: " + err); return 1
    if not devs:
        print("twin ears: no Wi-Fi devices found in NetworkManager (is an adapter plugged in?). "
              "try ./run.sh --demo to see what it looks like.")
        return 1
    while len(devs) < 2:
        devs.append(None)              # one ear missing -> shown as unplugged
    period = 1.0 if demo else 6.0
    ears = [Ear(d, i, demo, period) for i, d in enumerate(devs)]

    if args.once:
        t0 = time.time()               # wait for the first scan of each ear
        while time.time() - t0 < 35 and any(e.dev and not e.stamp and not e.error for e in ears):
            time.sleep(0.2)
        report(ears)
    elif args.snapshot:
        snapshot(ears, args.snapshot, args.seconds)
    else:
        if not sys.stdout.isatty():
            print("live mode needs a terminal; try --once or --snapshot"); return 1
        curses.wrapper(live, ears)
    for e in ears:
        e.stop.set(); e.kick.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
