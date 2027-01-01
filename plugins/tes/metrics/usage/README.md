# tes.metrics.usage

<!-- --8<-- [start:summary] -->
Measures what TES tasks use, not only what they request: CPU time, peak
memory and block I/O of each executor, measured from inside its container
(the container's cgroup v2, else the kernel's resource usage of its
processes), on any TES backend that runs an executor's `command` as its
argv, without changes to TES or the backends. Adds a volume, a setup
executor that installs the collector `tes-usage` (a static binary from the
plugin's image), a wrapper around each executor's command and a summary
executor; each executor's values end its standard error as one marker line,
which reaches the gateway in the executor logs. Opt-in only, as a named
preset; values are reported by the task, not verified.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.metrics.usage` |
| Distribution | `foca-plugin-tes-metrics-usage` |
| Import path | `foca_plugins.tes.metrics.usage` |
| APIs | `tes` |
| Phases | `request`, plus proTES' stage hook `on_stage_finished` |
| Capabilities | `usage-measurement` |
| Maturity | experimental |
| Data transfers | none |
| Data stored | none (no plugin store) |
| FOCA | 0.24 and 0.25 (`>=0.24.0,<0.26`) |

TES 1.1 has no fields for measured usage, so the plugin is a workaround: the
task measures itself and reports through its own output. The contract that
it implements (executors, marker lines, the `usage.v1` fields) is described
below. proTES reads the markers from 0.11.0 on, if its accounting is enabled
([Measured usage](https://protes.readthedocs.io/en/v0.11.0/configuration/#measured-usage)
in its docs), into the task's usage record, next to the allocation-based
estimate, for the task's owner only.

## What it does

`request`:

1. Leaves the task to the gateway app, unchanged, if its `executors` is
   absent, null, empty or no list, its `volumes` is neither null nor a
   list, or an executor is no object or has no `command` that is a
   non-empty list of strings: the app rejects such tasks.
2. Rejects the task with `422 Unprocessable Content` if an input, output or
   volume is the reserved `volume` (`/vol/usage`), inside it or one of its
   parent directories (for example, `/vol` or `/`), in any spelling (for
   example, `//vol/./usage`); for an output with wildcards, the directory
   before its first wildcard counts (for example, `/vol` for `/vol/use*`).
   Relative paths, and paths with a `..` component (after a symbolic
   link, `..` may lead anywhere), are rejected too. The same holds for each
   executor's `workdir`, `stdin`, `stdout` and `stderr`, which may not be
   the volume or inside it (its parents are fine). These checks catch
   mistakes, not deliberate bypasses (for example, a link that an earlier
   executor creates): the task's own code can write to the volume anyway,
   and the values are reported by the task, not verified. The message
   names the field and position, not the path. For inputs, outputs and volumes, the
   rule is that of `tes.data.crypt4gh`, plus the one on `..`.
3. Keeps a task that is wrapped already (see [The wrapped-task
   predicate](#the-wrapped-task-predicate)), apart from step 2 (for which
   its own entry of the volume doesn't count), with the same annotations,
   so that a task sent through two gateways with the same settings is
   wrapped once. Chain gateways with this plugin only if their `image` and
   `volume` are the same: otherwise the second one wraps the task again.
4. Otherwise, it adds `volume` to the task's `volumes`, inserts the setup
   executor at index 0, wraps every other executor, and appends the summary
   executor if `summary` (the default):

```text
task as submitted           task as forwarded (and stored)
-----------------           ------------------------------
volumes: [/data]            volumes: [/data, /vol/usage]
exec 0: bwa mem ...   ==>   exec 0  setup:    tes-usage install --dest /vol/usage/bin --wrapped 1,2
exec 1: samtools ...        exec 1  wrapped:  /vol/usage/bin/tes-usage run --executor 1 \
                                                --out /vol/usage/1.json -- bwa mem ...
                            exec 2  wrapped:  /vol/usage/bin/tes-usage run --executor 2 \
                                                --out /vol/usage/2.json -- samtools ...
                            exec 3  summary:  tes-usage summary --dir /vol/usage --wrapped 1,2
```

- Setup executor: `{"image": <image>, "command": ["tes-usage", "install",
  "--dest", "<volume>/bin", "--wrapped", "<indices>"]}`, nothing else (no
  `env`, streams or `ignore_error`). It copies the collector into
  `<volume>/bin/`, so that the other executors run it from the volume, in
  their own images.
- Wrapped executor: only `command` changes, to `["<volume>/bin/tes-usage",
  "run", "--executor", "<i>", "--out", "<volume>/<i>.json", "--",
  <original command …>]`, with `--no-marker` before `--` if the executor
  sets `stderr` (a file), as the backend's redirection would put the marker
  into the user's file. `image`, `workdir`, `env`, `stdin`, `stdout`,
  `stderr` and `ignore_error` stay as they are. `<i>` is the executor's
  index in the forwarded task, so index *i* is the same in the stored task,
  the forwarded task and the backend's executor logs.
- Summary executor: `{"image": <image>, "command": ["tes-usage", "summary",
  "--dir", "<volume>", "--wrapped", "<indices>"]}`, without `ignore_error`
  of its own: it runs when no executor before it stopped the task (after
  successes, and after failures of executors with `ignore_error: true`).
  It repeats each executor's JSON file as a marker line, for executors
  whose own marker is lost (`--no-marker`, or a backend that keeps only the
  head of the output).

Annotations (positions only, not sensitive): `setup_index` (0),
`summary_index` (or `null`), `wrapped_count`, and `wrapped` (the list of
positions) if there are at most 16 wrapped executors (FOCA's limit of
annotation lists). They are a cross-check only: FOCA drops the annotations
of oversized provenance records.

`on_stage_finished` (proTES only, best effort): for the first stage of a
task that this plugin ran for and that matches the predicate, it answers
proTES with the executor logs that the owner sees: per task log, the
wrapped executors' logs present in it, plus the setup or summary
executor's log if its `exit_code` is non-zero or missing, so that a failed
one stays visible with its reason. If it has nothing to hide (no task log has
a wrapped executor's log, or it is a later stage of the task), it answers
nothing and all logs stay; if proTES didn't get the view `FULL`, it names all
logs instead, as proTES releases after 0.11.0 hide them all if no plugin
answers then. The owner and clients then see
the user's executors at log indices 0 to n-1, while the stored `executors`
still list the added ones: `executors[i+1]` belongs to `logs[t].logs[i]`.

### The wrapped-task predicate

A task is wrapped (with the plugin's `image` and `volume`) if:

- its `volumes` has `volume` exactly once;
- `executors[0]` has the image `image` and `command[0:2] == ["tes-usage",
  "install"]`;
- the last executor is the summary executor (image `image`, `command[0:2]
  == ["tes-usage", "summary"]`) or isn't;
- every executor *i* between them (at least one) has `command[0:5] ==
  ["<volume>/bin/tes-usage", "run", "--executor", "<i>", "--out"]`.

It yields `setup_index` (0), `wrapped` (the indices between) and
`summary_index` (the last index or `null`). The request phase, the stage
hook and proTES (which reads markers only for tasks that match it, with the
image and volume of this plugin's settings) use the same predicate.

### The collector

`tes-usage` is a static Go binary (`collector/`, standard library only,
Apache-2.0):

- `tes-usage install --dest <dir> --wrapped <i,j,…>` copies its own
  executable to `<dir>/tes-usage` (mode 0755, via a temporary file and a
  rename), creates `<dir>` (0755) and tries to make its parent, the volume,
  sticky and writable for all (01777), so that executors running as other
  users can write their JSON files; then prints the `setup` marker. A copy
  error exits with 1 and a one-line message, so the task fails before user
  code runs.
- `tes-usage run --executor <i> --out <file> [--no-marker] -- <argv…>`
  removes `<file>` of an earlier attempt (so that a summary never repeats
  a stale record), then starts the command as a child, with the same
  standard streams, working directory and environment, without a shell
  (the program is looked up in `PATH`); becomes the child subreaper of its
  descendants (unless it is PID 1) and reaps them; forwards SIGTERM,
  SIGINT, SIGHUP, SIGQUIT, SIGUSR1, SIGUSR2 and SIGWINCH to the child.
  When the child exits, it reads the counters at once, writes the JSON
  file (only to a regular file: not through a link, never blocking on a
  FIFO; if it can't, it writes the line `tes-usage: usage record not
  written` on standard error, with `--no-marker` into the executor's
  `stderr` file, where only the task's owner sees it), writes
  the marker on standard error unless `--no-marker`, and exits with the
  child's exit status, or 128+N if signal N killed it. A command that
  can't be started exits with 127 (not found) or 126 (not executable),
  with that exit code in the marker. If the collector loses track of the
  child (its wait fails), it writes `tes-usage: lost track of the command`
  and exits with 125, without a record or marker, as the exit status is
  unknown.
- `tes-usage summary --dir <dir> --wrapped <i,j,…>` reads `<dir>/<i>.json`
  for each index (at most 4096 bytes each, strictly: unknown members,
  another executor's record or trailing data are refused) and prints one
  `summary` marker per file it could read; always exits with 0.
- Exit code 125 is the collector's own error: wrong arguments (with a
  usage message) or a lost child (with the line above); the last line on
  standard error tells them apart.

What it measures, method `cgroup2`, only if the container's own cgroup v2
can be read safely: `/proc/self/cgroup` has the single line `0::<path>`
(without `..`), `/sys/fs/cgroup<path>/cpu.stat` exists, and the collector's
own PID is in that directory's `cgroup.procs` (so that it never reports a
cgroup that isn't the container's own, for example, the host's root
cgroup mounted into the container):

| Field | Source | If missing |
| --- | --- | --- |
| `cpu_seconds`, `cpu_user_seconds`, `cpu_system_seconds` | `cpu.stat`: `usage_usec`, `user_usec`, `system_usec` | method `rusage` |
| `memory_peak_bytes` | `memory.peak` (includes page cache) | omitted |
| `oom_kills` | `memory.events`: `oom_kill` | omitted |
| `io_read_bytes`, `io_write_bytes` | `io.stat`: sums of `rbytes`, `wbytes` | omitted |
| `memory_limit_bytes` | `memory.max` (omitted if `max`) | omitted |
| `cpu_limit_cores` | `cpu.max`: quota / period (omitted if `max`) | omitted |

Always: `max_rss_bytes` (peak RSS of the largest child, `ru_maxrss` of
`getrusage(RUSAGE_CHILDREN)`) and `wall_seconds` (command start to exit).
Without a usable cgroup v2 (method `rusage`), the CPU times are those of
the children that were reaped, and there are no cgroup fields. The
container's counters include the collector itself. The collector never
reads or reports the command's arguments, environment or file names.

### Marker lines

All markers go to the container's standard error, as its last writes: a
newline, then the markers, one per line: the prefix `TES-USAGE/1 ` and one
compact JSON object, at most 4096 bytes per line. For example:

```text
TES-USAGE/1 {"v":1,"kind":"executor","executor":1,"method":"cgroup2","exit_code":0,"wall_seconds":12.503,"cpu_seconds":10.12,"cpu_user_seconds":9.8,"cpu_system_seconds":0.32,"memory_peak_bytes":734003200,"max_rss_bytes":612368384,"io_read_bytes":1048576,"io_write_bytes":0,"oom_kills":0,"memory_limit_bytes":2147483648,"cpu_limit_cores":2,"collector":"0.1.0"}
```

- Members of all markers: `v` (1), `kind` (`setup`, `executor`,
  `summary`), `collector` (version of `tes-usage`).
- `setup`: `wrapped` (the indices, increasing).
- `executor` and `summary`: `executor` (the index in the forwarded task),
  `method`, `exit_code`, and the measured fields above. All fields but
  `method` and `exit_code` are optional: absent means unknown, never zero.
  Seconds and cores are decimal numbers with at most 6 fractional digits.
- The JSON file `<volume>/<i>.json` holds the executor marker's JSON
  object, without the prefix.

Backends differ in where container output lands (TESK returns the whole pod
log as `stdout`; Poiesis stores the mixed container log as `stdout`), so
readers search both `stdout` and `stderr` of each executor log.

## Configuration

Opt-in only: put the plugin into a named preset that clients choose with
the reserved tag `gateway.pipeline` of a task, never into the default
pipeline, as it changes the clients' tasks. Place it **last among the
preset's `request` plugins**, so that it wraps the executors that other
plugins added too (their usage counts as the task's), and add no plugin
after it that adds or moves executors (the indices would no longer match
the predicate). For example, for proTES (a chosen preset replaces the
default pipeline: repeat its steps, for example, the routing):

```yaml
plugins:
  available:
    tes.metrics.usage:
      distribution: foca-plugin-tes-metrics-usage
      config:
        # The collector image of the installed plugin version, by digest
        image: docker.io/elixircloud/foca-plugin-tes-metrics-usage-collector@sha256:<digest>
  presets:
    measured:
      - id: measure
        alternatives:
          - plugin: tes.metrics.usage
      - id: route
        alternatives:
          - plugin: generic.routing.random
  client_pipelines:
    enabled: true
    allowed: [presets]
```

```json
{"tags": {"gateway.pipeline": "measured"}, "executors": [...]}
```

FOCA's presets have no description of their own: the plugin's description,
listed in the gateway's plugin listing (`GET /plugins`), says what it adds
to a task. Tell clients in your documentation, too, that the task's
`executors`, as stored and served, list the added executors, while the
executor logs hide them where the stage hook works (so the stored
`executors` and the logs no longer pair by position).

proTES' image doesn't contain the plugin: install it in an image derived
from that of proTES (see "Installing" in the docs). In proTES' Helm chart,
set the same under `plugins.available`, `plugins.presets` and
`plugins.client_pipelines`.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `config.image` | image reference pinned by digest (`<name>@sha256:<64 hex>`); required | none | the collector image (see [The collector image](#the-collector-image)); the plugin refuses to load with a tag only |
| `config.volume` | absolute, normalized path below `/`, without whitespace or commas | `/vol/usage` | the volume reserved for the plugin; tasks may not use it, paths in it or its parents |
| `config.summary` | boolean | `true` | append the summary executor (without it, executors with a `stderr` file report nothing the gateway can read) |

The plugin has no parameters.

### Stage hook in proTES

proTES gives every task stages as soon as a plugin listed in
`plugins.available` defines the hook `on_stage_finished`, whether or not a
task runs it: listing this plugin enables stages for all tasks. proTES asks
the plugins that ran for a task in the order of their IDs and takes the
first answer other than "finish". So the added executors' logs aren't hidden
if another plugin with this hook answers first. If the hook fails (an error,
a timeout or an invalid answer), what the owner sees depends on proTES:

- **0.11.0:** all executor logs, also those of the added executors;
- **later releases:** no executor logs, as proTES can't tell which ones were
  to be hidden. The usage record is still made from all of them.

Don't combine this plugin with another plugin
that defines the hook in the same preset (such as `tes.cache.tasks`), and
don't let clients depend on the hiding: they should take a failed task's
exit code from the last executor log with a non-null `exit_code`, not from
`logs[0].logs[0]`.

### With `tes.data.crypt4gh`

In one preset, put `tes.data.crypt4gh` before this plugin: the decryption
and teardown executors are then wrapped and measured as the task's.
`tes.data.crypt4gh` recognises a task that it changed by its decryption
executor at index 0, which this plugin moves to index 1. So the two don't
chain across gateways: a task that passes two gateways that both run both
plugins is rejected with `422` by the second gateway's `tes.data.crypt4gh`
(its volume is in use), instead of getting a second decryption executor;
run both plugins in one of the gateways only.

## Requirements and limits

On the backends, nothing beyond Linux and a volume from which a file may be
executed: the user images need no shell, no writable root file system and
no `/tmp`; the collector writes only to the volume and to standard error.
The setup executor runs as the image's user (65532, not root), which must
be able to create `<volume>/bin` in the task's volume; whether a backend's
volumes allow that, and executing files, is for the operator to check.

- **Values are reported by the task, not verified:** user code can forge or
  suppress them (print a marker, overwrite `<i>.json`, kill the
  collector). They are advice for the task's owner and input to labelled
  footprints and right-sizing hints, never for billing, quotas, scheduling
  that affects other users, or comparisons between users. Only
  measurement from outside the container (by the backend) resists
  tampering.
- **No energy:** it can't be measured from inside a container.
- **Block I/O only:** network file systems and object storage are not
  counted.
- **OOM kills:** under Kubernetes' default (`memory.oom.group`), an OOM kill
  takes down the collector with the command, so that executor reports
  nothing; with `singleProcessOOMKill: true` it survives and reports
  `oom_kills`. On cgroup v1 there is no `oom_kills`.
- **Executors are added to the task** and to its run time, and the stored
  `executors` no longer pair with the executor logs by position.
- **One CPU architecture per task:** the binary that the setup executor
  copies runs only on nodes of its architecture; backends that run each
  executor on its own node (for example, TESK) may mix them. Offer the
  preset only at single-architecture backends.
- **Lost markers:** a backend that keeps only the head of the output, or an
  executor with a `stderr` file, loses the executor's own marker; the
  summary executor repeats it, if it runs; with `summary: false`, an
  executor with a `stderr` file reports nothing the gateway can read.
  Executors killed by the backend (cancellation, OOM) report nothing.
- **Daemons:** processes that the command leaves running are still in the
  cgroup counters at its exit, not in `rusage`.

## The collector image

The collector image (`image/Dockerfile`) holds only the static binary
`/usr/local/bin/tes-usage` (no shell, no libraries), multi-arch
(`linux/amd64`, `linux/arm64`), and runs as the user 65532. It is built
from the plugin's directory (only the collector's sources go into the
build context, `.dockerignore`):

```bash
docker build -f plugins/tes/metrics/usage/image/Dockerfile \
  -t tes-usage plugins/tes/metrics/usage
```

CI builds it for every pull request and push, runs its smoke test
(`image/smoke.sh`: the three kinds of executors in their own containers,
with a read-only root file system and no network, the wrapped one in
another image as another user) and scans it with Trivy. The release
workflow builds it with each release of the plugin, scans and smoke tests
the pushed digest, attests and signs it (the scan and the smoke test run
on `linux/amd64` only; CI vets the `linux/arm64` binary and checks that it
and its tests build), and tags it with the plugin's version, as
`docker.io/elixircloud/foca-plugin-tes-metrics-usage-collector:<version>`
(see "Images" in "Releasing" in the docs; there is no `latest`).

Set `config.image` to the image of the installed plugin version, by the
digest of its tag (that of the multi-platform index), which this prints:

```bash
docker buildx imagetools inspect --format '{{ json .Manifest }}' \
  docker.io/elixircloud/foca-plugin-tes-metrics-usage-collector:<version> | jq -r .digest
```

Verify the signature and the attestation before you use it:

```bash
image=docker.io/elixircloud/foca-plugin-tes-metrics-usage-collector@sha256:<digest>
cosign verify "${image}" \
  --certificate-identity-regexp '^https://github\.com/elixir-cloud-aai/foca-plugins/\.github/workflows/release\.yml@refs/tags/foca-plugin-tes-metrics-usage-v' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
gh attestation verify "oci://${image}" --repo elixir-cloud-aai/foca-plugins
```

## Data transfers

None: the plugin sends nothing anywhere. The values leave the task in its
executor logs, which the backend returns to the gateway as for any task.

## Installation

```bash
pip install foca-plugin-tes-metrics-usage
```

## Development

The plugin's Python tests run as those of the other plugins (see
"Contributing" in the docs). The collector's checks and tests need Go (the
version of `image/Dockerfile`) on Linux (see "Go guidelines" in
"Contributing" for the coverage threshold):

```bash
cd plugins/tes/metrics/usage/collector
test -z "$(gofmt -l .)" && go vet ./... && go test -race -cover ./...
```

They cover the marker format and limits, the cgroup guard and its
fallback, exit codes (including 128+N), stream passthrough, signal
forwarding, orphan reaping, install and summary, also end to end through
the binary. CI runs them in the job `collector`, and the image's smoke
test in the job `smoke-usage`.

## Changelog

See [`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/metrics/usage/CHANGELOG.md).
