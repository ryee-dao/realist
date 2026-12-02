#!/usr/bin/env bash
# The listing watch's durable store (engine/listing_watch.py), encrypted on the public data branch.
#
#   .github/scripts/watch-vault.sh open <vault> <watch>   decrypt into <watch>/ what it lacks: the newest month's
#                                                          snapshot(s) and every segment from that month on
#   .github/scripts/watch-vault.sh seal <watch> <vault>   encrypt every <watch>/ segment and snapshot the vault lacks
#
# Vault layout: key-check.gpg (a known phrase, to tell a wrong key from a damaged file), <YYYY-MM>/<stamp>-<id>.json.gz.gpg
# (one segment per run, append-only), snapshots/<YYYY-MM>-<id>.json.gz.gpg (the replayed state, with its own list of the
# segments it includes: open decrypts the newest snapshot that parses and every segment it does not list) and
# archive/<YYYY-MM>-<id>.json.gz.gpg (listings long gone, opened so a re-sighting can restore them). File names carry
# only dates.
# Anything skipped is listed in <watch>/skipped.txt, and engine.listing_watch then refuses to compact that run.
#
# Same mechanism as sealed-cache.sh (gpg, AES-256, integrity-checked, passphrase REALIST_CACHE_KEY), but never an
# unencrypted fallback: without the key, or with a key that does not open key-check.gpg (or, before key-check.gpg
# exists, the newest file in the vault), nothing is opened or written and the step fails, so a wrong key can never
# add files the right key cannot read. A single segment that will not decrypt with the right key is skipped with a
# warning (quarantined) instead of blocking every writer.
set -euo pipefail
mode=${1:?open or seal} from=${2:?source directory} to=${3:?target directory}
gpg_args=(--batch --quiet --yes --pinentry-mode loopback --passphrase-fd 3)
phrase="realist listing watch key check v1"

if [ -z "${REALIST_CACHE_KEY:-}" ]; then
  echo "::error::REALIST_CACHE_KEY is not set: the listing watch vault is neither opened nor written."
  exit 1
fi

decrypt() { gpg "${gpg_args[@]}" --decrypt --output "$2" "$1" 3<<<"$REALIST_CACHE_KEY"; }
encrypt() { gpg "${gpg_args[@]}" --symmetric --cipher-algo AES256 --output "$2" "$1" 3<<<"$REALIST_CACHE_KEY"; }

check_key() {   # $1 = vault; fails unless the key opens the vault
  local vault=$1 got newest
  if [ -f "$vault/key-check.gpg" ]; then
    got=$(gpg "${gpg_args[@]}" --decrypt "$vault/key-check.gpg" 3<<<"$REALIST_CACHE_KEY" 2>/dev/null || true)
    [ "$got" = "$phrase" ] && return 0
    echo "::error::REALIST_CACHE_KEY does not open the listing watch vault (key changed?)."
    return 1
  fi
  newest=""
  [ -d "$vault" ] && newest=$(find "$vault" -type f -name '*.json.gz.gpg' | sort | tail -n 1)
  if [ -n "$newest" ] && ! gpg "${gpg_args[@]}" --decrypt --output /dev/null "$newest" 3<<<"$REALIST_CACHE_KEY" 2>/dev/null; then
    echo "::error::REALIST_CACHE_KEY does not open the newest listing watch file (key changed?)."
    return 1
  fi
}

case "$mode" in
  open)
    mkdir -p "$to/segments" "$to/snapshots"
    : > "$to/skipped.txt"
    [ -d "$from" ] || { echo "No listing watch vault yet."; exit 0; }
    check_key "$from"
    # The newest snapshot that decrypts and parses; older ones are only tried if it does not.
    covers=""
    if [ -d "$from/snapshots" ]; then
      while IFS= read -r file; do
        rel=${file#"$from"/}; target="$to/${rel%.gpg}"
        if [ ! -f "$target" ] && decrypt "$file" "$target.part" 2>/dev/null; then mv "$target.part" "$target"; fi
        if [ -f "$target" ] && covers=$(python3 -m engine.listing_watch snapshot-covers "$target" 2>/dev/null); then
          break
        fi
        rm -f "$target" "$target.part"; covers=""
        echo "$rel" >> "$to/skipped.txt"
        echo "::warning::A listing watch snapshot ($rel) could not be opened; trying an older one."
      done < <(find "$from/snapshots" -type f -name '*.json.gz.gpg' | sort -r)
    fi
    # Every segment the snapshot does not list, whatever its month.
    opened=0 skipped=0
    while IFS= read -r -d '' file; do
      rel=${file#"$from"/}
      name=$(basename "${rel%.gpg}")
      if [ -n "$covers" ] && grep -qxF "$name" <<<"$covers"; then continue; fi
      target="$to/segments/${rel%.gpg}"
      [ -f "$target" ] && continue
      mkdir -p "$(dirname "$target")"
      if decrypt "$file" "$target.part" 2>/dev/null; then
        mv "$target.part" "$target"; opened=$((opened + 1))
      else
        rm -f "$target.part"; skipped=$((skipped + 1)); echo "$name" >> "$to/skipped.txt"
        echo "::warning::A listing watch file ($rel) could not be opened and is skipped."
      fi
    done < <(find "$from" -path "$from/snapshots" -prune -o -path "$from/archive" -prune -o -type f -name '*.json.gz.gpg' -print0 | sort -z)
    # Archived listings: opened so a listing seen again gets its history back (engine.listing_watch restores it).
    if [ -d "$from/archive" ]; then
      while IFS= read -r -d '' file; do
        rel=${file#"$from"/}; target="$to/${rel%.gpg}"
        [ -f "$target" ] && continue
        mkdir -p "$(dirname "$target")"
        if decrypt "$file" "$target.part" 2>/dev/null; then mv "$target.part" "$target"; opened=$((opened + 1))
        else rm -f "$target.part"; echo "::warning::A listing watch archive file ($rel) could not be opened."; fi
      done < <(find "$from/archive" -type f -name '*.json.gz.gpg' -print0 | sort -z)
    fi
    echo "Opened $opened listing watch file(s); skipped $skipped."
    ;;
  seal)
    mkdir -p "$to"
    check_key "$to"
    if [ ! -f "$to/key-check.gpg" ]; then
      tmp=$(mktemp); printf '%s' "$phrase" > "$tmp"
      encrypt "$tmp" "$to/key-check.gpg.part" && mv "$to/key-check.gpg.part" "$to/key-check.gpg"; rm -f "$tmp"
    fi
    sealed=0
    while IFS= read -r -d '' file; do
      rel=${file#"$from"/}
      case "$rel" in segments/*) target="$to/${rel#segments/}.gpg" ;; *) target="$to/$rel.gpg" ;; esac
      [ -f "$target" ] && continue
      mkdir -p "$(dirname "$target")"
      if ! encrypt "$file" "$target.part"; then
        rm -f "$target.part"
        echo "::error::Could not encrypt a listing watch file ($rel)."
        exit 1
      fi
      mv "$target.part" "$target"; sealed=$((sealed + 1))
    done < <(for d in "$from/segments" "$from/snapshots" "$from/archive"; do [ -d "$d" ] && find "$d" -type f -name '*.json.gz' -print0; done | sort -z)
    echo "Sealed $sealed new listing watch file(s)."
    ;;
  *) echo "usage: $0 open <vault> <watch> | seal <watch> <vault>" >&2; exit 2 ;;
esac
