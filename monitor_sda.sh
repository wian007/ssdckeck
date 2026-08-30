#!/usr/bin/env bash

# Device to monitor (standaard 'sda', kan als argument worden meegegeven, bijv. ./monitor_sda.sh sdb)
DEVICE="${1:-sda}"
STAT_FILE="/sys/block/${DEVICE}/stat"

if [ ! -f "$STAT_FILE" ]; then
    echo "Fout: '$STAT_FILE' bestaat niet." >&2
    exit 1
fi

echo "Monitoring gestart voor /sys/block/${DEVICE}/stat (elke 5s - stop met Ctrl+C)..."

while true; do
    awk -v d="$(date '+%Y-%m-%d %H:%M:%S')" '{print "[" d "] geschreven GB:", $7*512/1e9, " gelezen GB:", $3*512/1e9}' "$STAT_FILE"
    sleep 5
done
