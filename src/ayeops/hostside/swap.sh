set -eu
D=$1
S=$D/.aye-staging
K=$D/.aye-lock
NL='
'
safe() {
  case /$1/ in
    //* | */./* | */../* | *//* | /.aye-*) return 1 ;;
  esac
}
env_sum() {
  if [ -n "$key" ]; then
    sum=$(printf '%s' "$value" | sha256sum)
    echo "$key ${sum%% *}"
  fi
}
env_sums() {
  if [ ! -f "$1" ] || [ -L "$1" ] || [ ! -r "$1" ]; then
    return 0
  fi
  key=
  value=
  while IFS= read -r line || [ -n "$line" ]; do
    rest=${line#"${line%%[![:space:]]*}"}
    case $rest in
      export[[:space:]]*)
        rest=${rest#export}
        rest=${rest#"${rest%%[![:space:]]*}"}
        ;;
    esac
    case $rest in
      "" | "#"*) continue ;;
    esac
    name=
    case $rest in
      *=*)
        name=${rest%%=*}
        name=${name%"${name##*[![:space:]]}"}
        ;;
    esac
    case $name in
      "" | [0-9]* | *[!A-Za-z0-9_]*)
        if [ -n "$key" ]; then
          value=$value$NL$line
        fi
        continue
        ;;
    esac
    env_sum
    key=$name
    value=${rest#*=}
  done < "$1"
  env_sum
}
for tool in setsid flock; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "refused: $tool is not installed, the containers could not be started" >&2
    exit 1
  fi
done
mkdir -p "$D"
if [ -L "$K" ]; then
  echo "refused: $K is a symbolic link" >&2
  exit 1
fi
if [ ! -w "$K" ]; then
  rm -f "$K"
fi
(umask 077 && : >> "$K")
exec 9>> "$K"
n=0
until flock -n 9; do
  if [ "$n" -ge 600 ]; then
    echo "refused: an earlier deploy still starts containers in $D" >&2
    exit 1
  fi
  n=$((n + 1))
  echo waiting
  sleep 1
done
if [ ! -L "$D/.aye-deploys" ]; then
  mkdir -p "$D/.aye-deploys"
fi
rm -rf "$S"
mkdir -p "$S"
tar -xzf - --no-same-owner -C "$S"
cd "$S"
if [ -n "$(find . ! -type f ! -type d)" ]; then
  echo "refused: the archive holds links or special files" >&2
  exit 1
fi
while IFS= read -r f; do
  if ! safe "$f"; then
    echo "refused: unsafe path $f in .aye-files" >&2
    exit 1
  fi
done < .aye-files
rm -f "$D/.aye-env"
while IFS= read -r f; do
  mkdir -p "$D/$(dirname "$f")"
  if [ -f "$D/$f" ] && cmp -s "$f" "$D/$f"; then
    continue
  fi
  mv -f "$f" "$D/$f"
  echo "changed $f"
done < .aye-files
if [ -f "$D/.aye-files" ]; then
  while IFS= read -r f; do
    if safe "$f" && ! grep -qxF -- "$f" .aye-files && [ -f "$D/$f" ]; then
      rm -f "$D/$f"
      echo "removed $f"
    fi
  done < "$D/.aye-files"
fi
mv -f .aye-files "$D/.aye-files"
rm -rf .aye-env
(umask 077 && env_sums "$D/.env" > .aye-env)
mv -f .aye-env "$D/.aye-env"
cd "$D"
rm -rf "$S"
for f in /etc/systemd/system/ayeops-"${D##*/}"-backup-*; do
  if [ -e "$f" ] || [ -L "$f" ]; then
    echo "installed ${f##*/}"
  fi
done
