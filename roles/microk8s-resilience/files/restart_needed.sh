#!/bin/bash
# Usage: restart_needed.sh SERVICE FILE... Prints yes if a file changed after the service
# started. Compares times, so an interrupted run is completed by the next one.
set -euo pipefail
service=$1
shift
stamp=$(systemctl show "$service" -p ActiveEnterTimestamp --value)
[ -n "$stamp" ] || { echo "$service has no start time" >&2; exit 1; }
started=$(date -d "$stamp" +%s)
answer=no
for file in "$@"; do
  changed=$(stat -c %Y "$file")
  if [ "$changed" -ge "$started" ]; then
    answer=yes
  fi
done
echo "$answer"
