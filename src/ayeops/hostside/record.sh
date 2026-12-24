set -eu
D=$1
R=$D/.aye-deploys
P=$R/ayeops_deploy.prom
S=$R/services
M=ayeops_deploy_timestamp_seconds
KEEP=20
umask 022
refuse() {
  echo "refused: $*" >&2
  exit 1
}
clean() {
  printf '%s' "$1" | tr -cd 'A-Za-z0-9 ._:+@/=-' | cut -c 1-100
}
if [ -L "$R" ]; then
  refuse "$R is a symbolic link"
fi
mkdir -p "$R"
for f in "$P" "$S"; do
  if [ -L "$f" ]; then
    refuse "$f is a symbolic link"
  fi
  rm -f "$f.new"
done
: > "$S.new"
result=
commit=
built=
by=
ago=0
touched=" "
while IFS= read -r line || [ -n "$line" ]; do
  word=${line%% *}
  rest=${line#"$word"}
  rest=${rest# }
  case $word in
    result) result=$(clean "$rest") ;;
    commit) commit=$(clean "$rest") ;;
    build_time) built=$(clean "$rest") ;;
    by) by=$(clean "$rest") ;;
    ago)
      case $rest in
        "" | *[!0-9]* | 0?* | ???????*) continue ;;
      esac
      ago=$rest
      ;;
    service)
      name=${rest%% *}
      sum=${rest#* }
      case $name in
        "" | *[!A-Za-z0-9._-]*) continue ;;
      esac
      case $sum in
        "" | *[!0-9a-f]*) continue ;;
      esac
      echo "$name $sum" >> "$S.new"
      ;;
    touched)
      case $rest in
        "" | *[!A-Za-z0-9._-]*) continue ;;
      esac
      touched="$touched$rest "
      ;;
  esac
done
changed=
removed=
baseline=no
if [ -f "$S" ]; then
  baseline=yes
  while IFS=' ' read -r name sum; do
    case $touched in
      *" $name "*)
        changed=$changed${changed:+,}$name
        continue
        ;;
    esac
    if ! grep -qxF -- "$name $sum" "$S"; then
      changed=$changed${changed:+,}$name
    fi
  done < "$S.new"
  while IFS=' ' read -r name sum; do
    if ! cut -d ' ' -f 1 "$S.new" | grep -qxF -- "$name"; then
      removed=$removed${removed:+,}$name
    fi
  done < "$S"
fi
now=$(($(date +%s) - ago))
{
  echo "# HELP $M Unix time of each aye deploy of this host, newest last."
  echo "# TYPE $M gauge"
  if [ -f "$P" ]; then
    grep "^$M{" "$P" | grep -v "^$M{at=\"$now\"," | tail -n $((KEEP - 1)) || true
  fi
  echo "$M{at=\"$now\",baseline=\"$baseline\",build_time=\"$built\",by=\"$by\",changed=\"$changed\",commit=\"$commit\",removed=\"$removed\",result=\"$result\"} $now"
} > "$P.new"
mv -f "$P.new" "$P"
mv -f "$S.new" "$S"
echo "recorded $now"
echo "baseline $baseline"
echo "changed $changed"
echo "removed $removed"
