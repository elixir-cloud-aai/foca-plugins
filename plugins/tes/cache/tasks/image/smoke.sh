#!/usr/bin/env bash
# Smoke test of the hash step image (`Dockerfile`), as CI runs it (job
# `smoke-cache`): runs the step as the plugin's executor does, with the
# inputs and the request file mounted read-only, a read-only root file
# system, no network and the image's user (not root), and checks that it
# prints one hash line with the expected hash (computed here with
# `sha256sum`), the same hash when run again and as another user, the
# expected other hash for changed inputs, and skip lines, with exit status
# 0, for inputs above the size limit, a file that the image's user can't
# read, a link out of an input directory and a missing request. Needs
# Docker; the image must be built.
#
# Usage: image/smoke.sh IMAGE

set -euo pipefail

image="${1:?Usage: smoke.sh IMAGE}"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
mkdir -p "${work}/in/dir/sub" "${work}/req"
printf 'alpha' > "${work}/in/a.txt"
printf 'gamma' > "${work}/in/dir/sub/c.txt"
chmod -R a+rX "${work}"

fail() {
  echo "$1" >&2
  exit 1
}

# Writes a request with the size limit $1
request() {
  printf '{"version": 1, "nonce": "smoke1", "max_bytes": %s, "inputs": [%s, %s]}' \
    "$1" '{"path": "/data/a.txt", "type": "FILE"}' \
    '{"path": "/data/dir", "type": "DIRECTORY"}' > "${work}/req/request.json"
  chmod a+r "${work}/req/request.json"
}

# Runs the step with the image's command, as user $1 (empty: the image's)
step() {
  local user=()
  if [[ -n "${1:-}" ]]; then
    user=(--user "$1")
  fi
  docker run --rm --read-only --network none "${user[@]}" \
    -v "${work}/in:/data:ro" -v "${work}/req:/.tes-cache:ro" "${image}"
}

# The expected hash: the encoding of `combine()` in `hashstep.py`, items
# sorted by path (kind, path, then the content's digest for files), with
# the content $1 of `a.txt`
expected() {
  {
    printf 'TESCACHE1\0'
    for entry in "F:/data/a.txt:$1" "D:/data/dir" "D:/data/dir/sub" \
      "F:/data/dir/sub/c.txt:gamma"; do
      kind="${entry%%:*}"
      rest="${entry#*:}"
      path="${rest%%:*}"
      printf '%s' "${kind}"
      printf '%016x' "${#path}" | xxd -r -p
      printf '%s' "${path}"
      if [[ "${kind}" == F ]]; then
        printf '%s' "${rest#*:}" | sha256sum | cut -d' ' -f1 | xxd -r -p
      fi
    done
  } | sha256sum | cut -d' ' -f1
}

request 1000
want="TESCACHE1 smoke1 in=$(expected alpha) stop=0"
got="$(step)"
[[ "${got}" == "${want}" ]] || fail "Hash line differs: got '${got}', want '${want}'"
[[ "$(step)" == "${want}" ]] || fail "Hash differs when run again"
[[ "$(step 12345:12345)" == "${want}" ]] || fail "Hash differs for another user"

printf 'alpha2' > "${work}/in/a.txt"
want="TESCACHE1 smoke1 in=$(expected alpha2) stop=0"
[[ "$(step)" == "${want}" ]] || fail "Hash line differs for changed inputs"

request 5
[[ "$(step)" == "TESCACHE1 smoke1 skip=size" ]] || fail "No skip above the size limit"

# A file that the image's user (65532) can't read, and a link out of an
# input directory, skip
request 1000
chmod 0600 "${work}/in/a.txt"
[[ "$(step)" == "TESCACHE1 smoke1 skip=unreadable" ]] ||
  fail "No skip for an unreadable file"
chmod 0644 "${work}/in/a.txt"
ln -s /etc/hostname "${work}/in/dir/out"
[[ "$(step)" == "TESCACHE1 smoke1 skip=link" ]] || fail "No skip for a link out"
rm "${work}/in/dir/out"

rm "${work}/req/request.json"
[[ "$(step)" == "TESCACHE1 - skip=request" ]] || fail "No skip without request"
echo "Smoke test passed"
