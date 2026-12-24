#!/usr/bin/env bash
# Smoke test of the collector image (`Dockerfile`), as CI runs it (job
# `smoke-usage`) and the release workflow on the pushed digest: runs the
# plugin's three kinds of executors as a TES backend would, each in a
# container of its own with the task's volume mounted, a read-only root file
# system and no network: the setup executor in the collector image (as its
# user, not root), a wrapped executor in another image (BusyBox, without the
# collector, as another user), and the summary executor in the collector
# image. Checks the setup marker, that the wrapped command keeps its
# standard output and exit code (also 128+N for a signal), the executor
# marker as the last line of standard error with method `cgroup2` (Docker on
# cgroup v2 gives containers a private cgroup namespace), `--no-marker`, and
# the summary markers. Needs Docker; the image must be built.
#
# Usage: image/smoke.sh IMAGE

set -euo pipefail

image="${1:?Usage: smoke.sh IMAGE}"
# A user image without the collector, by digest (as in the plugin's README)
user_image="busybox:1.37.0-musl@sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d"
work="$(mktemp -d)"
volume="${work}/volume"
errors="${work}/stderr"
# The executors' files belong to their users: removed as root, in a container
cleanup() {
  docker run --rm --network none --user 0 -v "${work}:/work" "${user_image}" \
    rm -rf /work/volume > /dev/null 2>&1 || true
  rm -rf "${work}"
}
trap cleanup EXIT
mkdir "${volume}"
# As TES backends' empty volumes: writable for the executors' users
chmod 1777 "${volume}"
prefix='TES-USAGE/1 '
# Pulled first, so that Docker's messages don't mix into the executors'
# standard error
docker pull -q "${user_image}" > /dev/null

fail() {
  echo "$1" >&2
  exit 1
}

# Runs an executor: image $1, user $2 (empty: the image's), then the command;
# prints standard error to the file `stderr` and standard output to stdout
executor() {
  local image="$1" user=()
  if [[ -n "$2" ]]; then
    user=(--user "$2")
  fi
  shift 2
  docker run --rm --read-only --network none "${user[@]}" \
    -v "${volume}:/vol/usage" "${image}" "$@" 2> "${errors}"
}

# The last line of the last standard error
last() {
  tail -n 1 "${errors}"
}

executor "${image}" "" tes-usage install --dest /vol/usage/bin --wrapped 1,2,3 > /dev/null ||
  fail "Setup executor failed: $(cat "${errors}")"
[[ "$(last)" == "${prefix}"'{"v":1,"kind":"setup","wrapped":[1,2,3],"collector":"'* ]] ||
  fail "No setup marker: $(cat "${errors}")"
[[ -x "${volume}/bin/tes-usage" ]] || fail "Collector not installed"

run=(/vol/usage/bin/tes-usage run)
set +e
stdout="$(executor "${user_image}" 12345:12345 "${run[@]}" --executor 1 \
  --out /vol/usage/1.json -- sh -c 'echo out; echo err >&2; exit 3')"
code=$?
set -e
[[ "${code}" == 3 ]] || fail "Exit code ${code}, want 3"
[[ "${stdout}" == out ]] || fail "Standard output changed: '${stdout}'"
[[ "$(head -n 1 "${errors}")" == err ]] || fail "Standard error changed: $(cat "${errors}")"
marker="$(last)"
[[ "${marker}" == "${prefix}"'{"v":1,"kind":"executor","executor":1,"method":"cgroup2","exit_code":3,'* ]] ||
  fail "No executor marker with method cgroup2: ${marker}"
[[ "${marker}" == *'"cpu_seconds":'* && "${marker}" == *'"memory_peak_bytes":'* ]] ||
  fail "No CPU time or peak memory: ${marker}"
[[ "${prefix}$(cat "${volume}/1.json")" == "${marker}" ]] || fail "JSON file differs from marker"

set +e
executor "${user_image}" 12345:12345 "${run[@]}" --executor 2 --out /vol/usage/2.json \
  -- sh -c 'kill -KILL $$' > /dev/null
code=$?
set -e
[[ "${code}" == 137 ]] || fail "Exit code ${code} after SIGKILL, want 137"
[[ "$(last)" == *'"executor":2,"method":"cgroup2","exit_code":137,'* ]] || fail "Wrong marker after SIGKILL"

executor "${user_image}" "" "${run[@]}" --executor 3 --out /vol/usage/3.json --no-marker \
  -- sh -c 'echo quiet >&2' > /dev/null || fail "Executor with --no-marker failed"
[[ "$(cat "${errors}")" == quiet ]] || fail "Marker despite --no-marker"

executor "${image}" "" tes-usage summary --dir /vol/usage --wrapped 1,2,3 > /dev/null ||
  fail "Summary executor failed"
[[ "$(grep -c "^${prefix}"'{"v":1,"kind":"summary"' "${errors}")" == 3 ]] ||
  fail "Not three summary markers: $(cat "${errors}")"
echo "Smoke test passed"
