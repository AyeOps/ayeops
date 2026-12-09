set -u
D=$1
E=$D/.env
C=$D/.aye-docker
K=$C/logins
umask 077
refuse() {
  echo "refused: $*" >&2
  exit 1
}
for f in "$E" "$C" "$C/config.json" "$K"; do
  if [ -L "$f" ]; then
    refuse "$f is a symbolic link"
  fi
done
mkdir -p "$C" || exit 1
chmod 700 "$C" || exit 1
if [ ! -f "$C/config.json" ]; then
  rm -f "$K"
fi
DOCKER_CONFIG=$C
export DOCKER_CONFIG
value() {
  V=
  if [ ! -f "$E" ]; then
    return 0
  fi
  while IFS= read -r L || [ -n "$L" ]; do
    L=${L#"${L%%[![:space:]]*}"}
    case $L in
      export[[:space:]]*)
        L=${L#export}
        L=${L#"${L%%[![:space:]]*}"}
        ;;
    esac
    case $L in
      *=*) ;;
      *) continue ;;
    esac
    N=${L%%=*}
    N=${N%"${N##*[![:space:]]}"}
    if [ "$N" != "$1" ]; then
      continue
    fi
    L=${L#*=}
    L=${L#"${L%%[![:space:]]*}"}
    case $L in
      \"*)
        L=${L#\"}
        L=${L%%\"*}
        ;;
      \'*)
        L=${L#\'}
        L=${L%%\'*}
        ;;
      *)
        L=${L%%[[:space:]]#*}
        L=${L%"${L##*[![:space:]]}"}
        ;;
    esac
    V=$L
  done < "$E"
}
key() {
  case $1 in
    AYE_REGISTRY_*) ;;
    *) return 1 ;;
  esac
  case $1 in
    *[!A-Z0-9_]*) return 1 ;;
  esac
}
code=0
while read -r word r u t rest || [ -n "${word:-}" ]; do
  if [ "$word" != login ]; then
    continue
  fi
  case $r in
    "" | [!a-z0-9]* | *[!a-z0-9.:-]*)
      echo "refused $r"
      code=1
      continue
      ;;
  esac
  if ! key "$u" || ! key "$t"; then
    echo "refused $r"
    code=1
    continue
  fi
  value "$u"
  user=$V
  if [ -z "$user" ]; then
    echo "missing $r $u"
    code=1
    continue
  fi
  value "$t"
  token=$V
  if [ -z "$token" ]; then
    echo "missing $r $t"
    code=1
    continue
  fi
  sum=$(printf '%s %s:%s' "$r" "$user" "$token" | sha256sum | cut -d ' ' -f 1)
  if [ -f "$C/config.json" ] && [ -f "$K" ] && grep -qxF "$r $sum" "$K"; then
    echo "kept $r"
    continue
  fi
  server=$r
  if [ "$r" = docker.io ]; then
    server=
  fi
  if out=$(printf '%s' "$token" | docker login --username "$user" --password-stdin $server 2>&1 >/dev/null); then
    {
      if [ -f "$K" ]; then
        while read -r a b; do
          if [ "$a" != "$r" ]; then
            echo "$a $b"
          fi
        done < "$K"
      fi
      echo "$r $sum"
    } > "$K.new" && mv -f "$K.new" "$K"
    echo "ok $r"
  else
    case $out in
      *"$token"*) out="docker login failed, its message held the token and is withheld" ;;
    esac
    echo "failed $r $(printf '%s' "$out" | tr -d '\r' | tr '\n' ' ' | cut -c 1-200)"
    code=1
  fi
done
exit "$code"
