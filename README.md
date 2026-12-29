# twin-ears

**A 2.4 GHz Wi-Fi scope for the Linux terminal that compares what two Wi-Fi adapters hear.**

![twin-ears demo snapshot](screenshots/twin-ears-demo.png)

*Snapshot from `--demo`: made-up radios, no adapters needed.*

With two Wi-Fi adapters managed by NetworkManager (USB dongles or built-in cards), twin-ears treats them as a pair of ears and shows what each one hears on the 2.4 GHz band. With only one adapter it still runs, and the second ear shows as unplugged.

The "spectrum" is **estimated from scan results, not a true RF spectrum**. Each detected network is drawn as a hump around its channel, weighted by signal strength, so the plot cannot show non-Wi-Fi interference or the real shape of the band.

## Features

- **Mirrored spectrum:** ear A's estimated band energy grows up from the channel ruler (cyan), ear B's grows down (magenta), so you can see where the two disagree.
- **Waterfall:** estimated band energy over time, newest scan on top.
- **Congestion:** overlap-weighted scores for channels 1 / 6 / 11 and a "quietest" pick.
- **Ear vs ear:** radios both adapters hear, ones only one hears, and the average signal gap.
- **Auto-detect:** uses up to two Wi-Fi devices known to NetworkManager, or the ones you pick with `--iface`.
- **Demo mode:** `--demo` uses made-up radios and works with no adapters.

## Requirements

- Linux
- Python 3, standard library only (including `curses`)
- NetworkManager, with the `nmcli` command
- One or two Wi-Fi adapters managed by NetworkManager (not needed for `--demo`)

## Run it

```bash
./run.sh                                  # live terminal view (q quit, p pause, r rescan)
./run.sh --once                           # one scan per ear, text report
./run.sh --snapshot ears.svg              # listen 40 s (--seconds N), write an SVG
./run.sh --iface wlan0 --iface wlan1      # choose which Wi-Fi interfaces to use
./run.sh --demo                           # made-up radios, works with no adapters
```

## Options

```
--once                 one scan, text report
--snapshot FILE.svg    write an SVG snapshot
--seconds N            snapshot listen time (default 40)
--iface DEV            Wi-Fi interface to use as an ear (repeat for a second one;
                       default: auto-detect up to two Wi-Fi devices)
--demo                 fake radios, no adapters needed
-h, --help             show help
```

## Notes

- Only unprivileged `nmcli dev wifi list ifname <device> --rescan yes|no` scan results are used. No root, no monitor mode, no traffic capture. It never connects to a network and never creates or edits NetworkManager profiles.
- Only devices that NetworkManager reports as Wi-Fi are used, so wired and other non-Wi-Fi interfaces are never selected.
- Network names (SSIDs) are never even requested. BSSIDs (MAC addresses) are salted and hashed in memory, with a fresh salt each run, only to match one radio across both ears. Radios appear as anonymous #numbers.
- The text report, live terminal view and error messages show the names of your local Wi-Fi adapters. MAC addresses embedded in those names, as in `wlx` followed by 12 hex digits, are masked in the display and in error messages. Other adapter names, such as `wlan0`, are shown as they are, so check any custom interface names before sharing terminal output. `--iface` still takes the actual, unmasked interface name from `nmcli dev`. SVG snapshots label the adapters as ears A and B.
- If an adapter is missing, its ear shows as unplugged. With none, it suggests `--demo`.
- Nothing runs in the background after you quit.

## Files

- `twinears.py`: the whole toy, commented
- `run.sh`: launcher
- `screenshots/`: demo preview

## License

MIT License. Copyright (c) 2026 odgerz. See [LICENSE](LICENSE).
