#!/bin/sh
set -u

if [ $# -ne 8 ]; then
  echo "usage: db_dump.sh output address port database user password_env sslmode keep_days" >&2
  exit 64
fi
output=$1
dir=$(dirname "$output")
base=$(basename "$output")
job=${base%-*}
partial="$dir/.$base.tmp"
case "$6" in
  "") password="" ;;
  *[!A-Z0-9_]* | [!A-Z]*)
    echo "db_dump.sh: $6 is not a variable name" >&2
    exit 64
    ;;
  *) eval "password=\${$6:-}" ;;
esac
case "$8" in
  "" | *[!0-9]*)
    echo "db_dump.sh: keep_days $8 is not a number of days" >&2
    exit 64
    ;;
esac

umask 077
PGHOST=$2
PGPORT=$3
PGDATABASE=$4
PGSSLMODE=$7
export PGHOST PGPORT PGDATABASE PGSSLMODE
if [ -n "$5" ]; then
  PGUSER=$5
  export PGUSER
fi
if [ -n "$password" ]; then
  PGPASSWORD=$password
  export PGPASSWORD
fi

rm -f "$partial"
pg_dump --format=custom --no-password --file="$partial"
code=$?
if [ "$code" -ne 0 ]; then
  rm -f "$partial"
  echo "db_dump.sh: pg_dump of $4 at $2:$3 exited $code" >&2
  exit "$code"
fi
mv -f "$partial" "$output" || exit 1
digits="[0-9][0-9][0-9][0-9]"
find "$dir" -maxdepth 1 -name "$job-${digits}${digits}T${digits}Z.dump" -mtime +"$8" -exec rm -f {} +
echo "db_dump.sh: wrote $output"
