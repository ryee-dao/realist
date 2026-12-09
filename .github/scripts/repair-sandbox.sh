#!/usr/bin/env bash
# Reader repair (engine/repair): run patched code where it can reach nothing that matters. Part of the gate: the
# repair job may never edit this file (engine/repair/gate.py PROTECTED).
#
#   repair-sandbox.sh run <dir> <seconds> -- <command...>   run a command in <dir> (a copy of the tree)
#   repair-sandbox.sh tests [engine.tests.test_module]       the unit tests over a copy of this checkout (the one
#                                                             command the drafting Claude session may run)
#
# Levels, printed first as "repair-sandbox: level=<level>":
#   full  passwordless sudo, unshare and setpriv (GitHub's runners): a new network namespace with only loopback, the
#         unprivileged user "nobody" (it cannot read the runner user's files or processes, has no sudo, and with
#         no_new_privs cannot gain any), an empty environment (no token, no key), a copy of the tree in a temp dir
#   none  anything else (a developer machine): an empty environment only. With REALIST_REPAIR_REQUIRE_SANDBOX=1
#         (every cloud run) this refuses with exit 97 instead of running anything. `tests` always requires the full
#         sandbox unless REALIST_REPAIR_ALLOW_NO_SANDBOX=1 at a terminal (a developer, on purpose).
set -uo pipefail

level() {
  if sudo -n true 2>/dev/null && command -v unshare >/dev/null && command -v setpriv >/dev/null; then echo full
  else echo none; fi
}

run_in() {
  local dir=$1 seconds=$2; shift 2
  local lvl; lvl=$(level)
  echo "repair-sandbox: level=$lvl"
  if [ "$lvl" != full ] && [ "${REALIST_REPAIR_REQUIRE_SANDBOX:-}" = 1 ]; then
    echo "repair-sandbox: no sandbox available and one is required; nothing was run" >&2
    return 97
  fi
  local py; py=$(command -v python3)
  local pydir; pydir=$(dirname "$py")
  mkdir -p "$dir/.home" "$dir/.tmp"
  local envs=(PATH="$pydir:/usr/local/bin:/usr/bin:/bin" HOME="$dir/.home" TMPDIR="$dir/.tmp" LANG=C.UTF-8
              PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 REALIST_REPAIR_IN_SANDBOX=1)
  if [ "$lvl" = full ]; then
    # the copy lives in its own temp folder (under /tmp): only that folder is opened to nobody, nothing above it
    chmod -R a+rwX "$dir" && chmod a+x "$(dirname "$dir")"
    (cd "$dir" && timeout --kill-after=10 "$seconds" sudo -n unshare --net -- sh -c '
        ip link set lo up 2>/dev/null || true
        exec setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs -- "$@"' sh env -i "${envs[@]}" "$@")
    local code=$?
    sudo -n chown -R "$(id -u):$(id -g)" "$dir" 2>/dev/null || true
    return $code
  fi
  (cd "$dir" && timeout --kill-after=10 "$seconds" env -i "${envs[@]}" "$@")
}

case "${1:-}" in
  run)
    dir=${2:?dir} seconds=${3:?seconds}
    [ "${4:-}" = "--" ] || { echo "usage: $0 run <dir> <seconds> -- <command...>" >&2; exit 2; }
    shift 4
    run_in "$dir" "$seconds" "$@"
    ;;
  tests)
    # the drafting session's one command: never without the full sandbox, unless a developer opts out on purpose.
    # The opt-out counts only at a terminal: the session has none, so a variable set in front of its command
    # (REALIST_REPAIR_ALLOW_NO_SANDBOX=1 bash ...) cannot run patched code outside the sandbox
    if [ "${REALIST_REPAIR_ALLOW_NO_SANDBOX:-}" = 1 ] && [ -t 0 ]; then :; else export REALIST_REPAIR_REQUIRE_SANDBOX=1; fi
    module=${2:-}
    if [ -n "$module" ] && ! [[ "$module" =~ ^engine\.tests\.test_[a-z0-9_]+(\.[A-Za-z0-9_]+){0,2}$ ]]; then
      echo "usage: $0 tests [engine.tests.test_module[.Class[.method]]]" >&2; exit 2
    fi
    [ -z "${3:-}" ] || { echo "one test module at most" >&2; exit 2; }
    repo=$(git rev-parse --show-toplevel) || exit 2
    work=$(mktemp -d)
    trap 'sudo -n rm -rf "$work" 2>/dev/null || rm -rf "$work"' EXIT
    mkdir -p "$work/tree"
    (cd "$repo" && git ls-files -co --exclude-standard -z | while IFS= read -r -d '' f; do
       [ -f "$f" ] && [ ! -L "$f" ] && mkdir -p "$work/tree/$(dirname "$f")" && cp "$f" "$work/tree/$f"; done)
    if [ -n "$module" ]; then
      run_in "$work/tree" 900 python3 -m unittest "$module" 2>&1 | tail -n 120
    else
      run_in "$work/tree" 1500 python3 -m unittest discover -s engine/tests -q 2>&1 | tail -n 120
    fi
    exit "${PIPESTATUS[0]}"
    ;;
  *) echo "usage: $0 run <dir> <seconds> -- <command...> | tests [module]" >&2; exit 2 ;;
esac
