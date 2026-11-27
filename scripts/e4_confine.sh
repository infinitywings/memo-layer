#!/bin/sh
# Confinement for E4 on macOS (docs/E4.md Section 11): runs
#   e4_confine.sh [--deny-read DIR]... [--bind DIR DIR]... -- <command argv>
# under sandbox-exec with no network, writes only inside the bound
# directories, and no reads of the denied ones or of the home directory,
# apart from the interpreters uv keeps there. The gated arm's checks call it
# as `checks.isolation.confine`, and the harness scores every arm through
# it, since both run code the agent wrote.
#
# The profile starts from allow-default: a deny-default profile that still
# runs Python and pytest is long and breaks between macOS releases. What
# runs here is the function a coding agent just wrote for a calculator
# fixture, the same code its own sandboxed shell already ran.
set -eu
die() { echo "e4-confine: $*" >&2; exit 125; }
writes='(literal "/dev/null") (literal "/dev/dtracehelper")'
binds=''
denied=''
while [ $# -gt 0 ]; do
  case "$1" in
    --) shift; break ;;
    --bind) writes="$writes (subpath \"$2\")"; binds="$binds (subpath \"$2\")"; shift 3 ;;
    --deny-read) denied="$denied (subpath \"$2\")"; shift 2 ;;
    *) die "unknown argument: $1" ;;
  esac
done
[ $# -gt 0 ] || die "no command after --"
# The callers set HOME to a scratch directory, so the user's home comes from the account.
home=$(cd "$(eval echo "~$(id -un)")" && pwd -P)
profile="(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* $writes)"
profile="$profile(deny file-read* (subpath \"$home\"))"
profile="$profile(allow file-read* (subpath \"$home/.local/share/uv/python\") $binds)"
profile="$profile(allow file-read-metadata (subpath \"$home\"))"
[ -z "$denied" ] || profile="$profile(deny file-read* $denied)"
exec /usr/bin/sandbox-exec -p "$profile" "$@"
