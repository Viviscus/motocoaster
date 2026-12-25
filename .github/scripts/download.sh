#!/bin/bash
# download.sh <url> <file>: download a big map file; Geofabrik limits the speed, so allow long downloads
# and pick up where an interrupted attempt stopped (-C -) instead of starting again.
url=$1; f=$2
for attempt in 1 2 3 4 5 6; do
  if curl -fSL --connect-timeout 30 --max-time 5400 -C - -o "$f.part" "$url"; then
    mv "$f.part" "$f"; exit 0
  fi
  echo "download attempt $attempt stopped, resuming in 30 s"; sleep 30
done
exit 1
