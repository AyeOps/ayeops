set -eu
D=$1
echo detached
for tool in setsid flock; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "$tool is not installed, docker compose up did not run" >&2
    exit 1
  fi
done
(umask 077 && : >> "$D/.aye-lock")
exec 9>> "$D/.aye-lock"
n=0
until flock -n 9; do
  if [ "$n" -ge 600 ]; then
    echo "refused: an earlier deploy still starts containers in $D, docker compose up did not run" >&2
    exit 1
  fi
  n=$((n + 1))
  echo waiting
  sleep 1
done
cd "$D"
L=$(mktemp)
exec 3> "$L" 4< "$L"
rm -f "$L"
setsid docker compose up -d --remove-orphans < /dev/null >&3 2>&1 3>&- 4<&- &
code=0
wait "$!" || code=$?
cat <&4 >&2
exit "$code"
