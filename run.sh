#!/bin/sh
# Launch the twin-ears 2.4 GHz scope from its own folder (read-only nmcli scans).
cd "$(dirname "$0")" && exec python3 ./twinears.py "$@"
