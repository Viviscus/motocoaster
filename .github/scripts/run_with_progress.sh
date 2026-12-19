#!/bin/bash
# run_with_progress.sh <branch> <logfile> <command...>: run a command, pushing its log every 2 minutes
b=$1; log=$2; shift 2
mkdir -p "$(dirname "$log")"
rm -f "$log.rc"  # left over from an earlier command with the same log: would end the wait at once
( "$@" > "$log" 2>&1; echo $? > "$log.rc" ) &
while [ ! -f "$log.rc" ]; do sleep 120; bash .github/scripts/push_progress.sh "$b" "$log"; done
echo "exit $(cat "$log.rc")" >> "$log"
bash .github/scripts/push_progress.sh "$b" "$log"
cat "$log"
exit "$(cat "$log.rc")"
