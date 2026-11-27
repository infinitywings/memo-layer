#!/bin/sh
# Confinement for E4 on macOS (docs/E4.md Section 11): runs
#   e4_confine.sh [--deny-read DIR]... [--bind DIR DIR]... -- <command argv>
# under sandbox-exec with no network, writes only inside the bound
# directories, and no reads of the denied ones. The gated arm's checks call
# it as `checks.isolation.confine`, and the harness scores every arm through
# it, since both run code the agent wrote.
set -eu
die() { echo "e4-confine: $*" >&2; exit 125; }
writes='(literal "/dev/null") (literal "/dev/dtracehelper")'
denied=''
while [ $# -gt 0 ]; do
  case "$1" in
    --) shift; break ;;
    --bind) writes="$writes (subpath \"$2\")"; shift 3 ;;
    --deny-read) denied="$denied (subpath \"$2\")"; shift 2 ;;
    *) die "unknown argument: $1" ;;
  esac
done
[ $# -gt 0 ] || die "no command after --"
profile="(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* $writes)"
[ -z "$denied" ] || profile="$profile(deny file-read* $denied)"
exec /usr/bin/sandbox-exec -p "$profile" "$@"
