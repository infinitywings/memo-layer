#!/bin/sh
# Confinement for E4 to E10 (docs/E4.md Section 11): runs
#   e4_confine.sh [--deny-read DIR]... [--bind DIR DIR]... -- <command argv>
# with no network, writes only inside the bound directories, and no reads of
# the denied ones or of the home directory, apart from the interpreters uv
# keeps there: under sandbox-exec on macOS, where E4 to E9 ran, and under
# bubblewrap on Linux. The gated arm's checks call it as
# `checks.isolation.confine`, and the harness scores every arm through it,
# since both run code the agent wrote.
#
# The macOS profile starts from allow-default: a deny-default profile that still
# runs Python and pytest is long and breaks between macOS releases. What
# runs here is the function a coding agent just wrote for a calculator
# fixture, the same code its own sandboxed shell already ran.
set -eu
die() { echo "e4-confine: $*" >&2; exit 125; }

if [ "$(uname -s)" = Linux ]; then
  command -v bwrap >/dev/null 2>&1 || die "bubblewrap is not installed"
  home=$(cd "$(getent passwd "$(id -u)" | cut -d: -f6)" && pwd -P)
  uvpy="$home/.local/share/uv/python"
  # Collected one per line: a later mount covers an earlier one, so the order is root, denials, grants.
  nl='
'
  denied=''
  binds=''
  while [ $# -gt 0 ]; do
    case "$1" in
      --) shift; break ;;
      --bind) binds="$binds--bind${nl}$2${nl}$3${nl}"; shift 3 ;;
      --deny-read)
        # What lies under the home directory is already covered.
        case "$2/" in "$home"/*) ;; *) [ ! -d "$2" ] || denied="$denied--tmpfs${nl}$2${nl}" ;; esac
        shift 2 ;;
      *) die "unknown argument: $1" ;;
    esac
  done
  [ $# -gt 0 ] || die "no command after --"
  base="--ro-bind${nl}/${nl}/${nl}--dev${nl}/dev${nl}--unshare-pid${nl}--proc${nl}/proc${nl}--unshare-net${nl}--unshare-ipc${nl}--die-with-parent${nl}--new-session${nl}--tmpfs${nl}$home${nl}"
  [ ! -d "$uvpy" ] || base="$base--ro-bind${nl}$uvpy${nl}$uvpy${nl}"
  IFS="$nl"
  set -f
  # shellcheck disable=SC2086
  set -- $base $denied $binds -- "$@"
  unset IFS
  exec bwrap "$@"
fi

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
