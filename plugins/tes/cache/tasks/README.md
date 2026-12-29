# tes.cache.tasks

<!-- --8<-- [start:summary] -->
A job cache for TES gateways, scoped to each task's owner, that recognises
a task's inputs by their bytes: the TES service hashes them in a small
first executor, the **hash step**, and the gateway compares the hashes, so
it never reads the files. This version **counts** the tasks that could have
been copied from an identical earlier task of the same owner, and the run
time and core time that copying would have saved; it doesn't stop or copy
any task.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.cache.tasks` |
| Distribution | `foca-plugin-tes-cache-tasks` |
| Import path | `foca_plugins.tes.cache.tasks` |
| APIs | `tes` |
| Phases | `request`, `forward`, `response`; and proTES' hook `on_stage_finished` |
| Capabilities | `task-result-caching` |
| Maturity | experimental |
| Data transfers | none |
| Data stored | per owner and pre-key, hashes of input bytes with task identifiers and run times; per task, the hash step's nonce; daily counters (see [Data stored](#data-stored)) |
| FOCA | 0.25 (`>=0.25.0,<0.26`) |
| Gateway | proTES 0.12.0 (not released yet) or later (see [Gateway](#gateway)) |

The design, its limits and the tests that shaped it are in
[`DESIGN.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/DESIGN.md).

## What it does

`request`:

1. Takes the caller as the owner: issuer, subject type, subject and the
   user that a service client acts for. Callers without subject or
   subject type are skipped (`no_owner`). Service clients that name no
   user they act for are skipped too (`unattributed_client`): the users
   behind such a client would share one cache.
2. Reads the caller's tags `<tag_prefix>mode` and `<tag_prefix>network`
   (by default `cache.mode` and `cache.network`), then removes all of the
   caller's tags under `tag_prefix` from the task:
   - `cache.mode=off`: no hash step (`mode_off`); `cache.mode=refresh`:
     the step runs, the task's entry replaces earlier ones, but it is not
     counted as a repeat; any other value: no hash step (`invalid_mode`);
   - `cache.network` with any value but `false` (the task declares that it
     uses the network, so its result may depend on what the network
     answers): no hash step (`network`).
3. Checks that the task can be cached. Tasks that can't run as they are,
   without the step (see [Annotations](#annotations) for the reasons):
   - no input with an address (only inline inputs, as in download tasks
     whose command holds the URL: what is behind it may change);
   - no output (nothing could be copied);
   - an image without digest (by default; with `require_image_digest:
     false`, only images of a tag of `mutable_image_tags`, and images
     without tag), or with a malformed digest;
   - a streamed input (`streamable`), which reading may use up;
   - an input, output, output path prefix or volume at or below one of the
     **reserved paths** `/.tes-cache`, `/usr`, `/lib`, `/lib64`, `/bin`,
     `/sbin` and `/etc` (or above them: `/`), compared after normalization
     (dot segments, repeated and trailing slashes), and paths that aren't
     absolute; for a wildcard output, the directory before its first
     wildcard. TES mounts these into every executor, the hash step's too:
     such a task could replace the step's request file, program,
     interpreter or libraries, and make it print a hash of its choice. Near
     misses such as `/usr2` are fine.

`forward` (each attempt) checks the task again, as plugins may have changed
it since, and computes its **pre-key**: each executor's
image, command, environment, working directory, standard streams and
`ignore_error`; the paths and types of inputs, with the SHA-256 of inline
contents; the paths, types and path prefixes of outputs; the volumes; the
backend and the step's version and image. Not addresses, names, tags, CPU
or memory. It adds the hash step if the backend is listed in `backends`,
and the task fits:

- the backend's label `tes.version` doesn't say TES 1.0 (`tes_1_0`; list
  only backends that run TES 1.1 or later);
- the task has memory for the step: the step may use `step_memory_share`
  of the task's requested `resources.ram_gb` (the backend's
  `default_ram_gb` if the task requests none; without either, no step:
  `no_ram`), less 32 MiB for the interpreter, at `step_entry_bytes` per
  file or directory. That gives the step's `max_entries` (at most
  1000000). If fewer entries fit than the task has inputs, the task gets
  no step (`step_memory`); if its inputs hold more files and directories
  than fit, the step skips them (`skip=count`) instead of running out of
  memory, and the task isn't counted. For example, with the defaults
  (half of the memory, 2 KiB per entry), a task with 1 GB gets about
  228000 entries, one with 0.1 GB about 8000, one with 4 GB about
  960000, and one with about 4.2 GB or more the ceiling of 1000000;
- the owner's budget isn't used up: each owner's tasks get the step for
  at most `owner_daily_tasks` tasks a day (UTC), counted once per task,
  also if it is tried at several backends (`owner_budget`);
- the task with the step, as compact JSON, is at most the backend's
  `max_task_bytes` (`task_too_large`).

Then the step becomes the task's first executor (the backend's `image`,
else `step_image`, running `python3 -I -S /usr/local/bin/tes-cache-hash`),
and its request file an inline input at `/.tes-cache/request.json`, with
a new random nonce, the backend's `max_bytes`, the derived `max_entries`,
and the paths and types of the task's inputs. The nonce, the backend's
URL, the image, the key of the task's entry and the mode are stored under
the gateway's task identifier (`ctx.task_id`) before the task is sent; a
task whose record can't be stored gets no step (`store_error`). The task
that the gateway stores, which its owner sees, stays without the step.

**If the backend refuses the task with the step**, FOCA sends it to the same
backend once more, before any other, and the plugin leaves the step out
(`refused`); the changes of other plugins are made again. This covers the
refusals in the gateway's `plugins.defaults.refusal_retry_reasons` (by
default `http_400`, `http_413` and `http_422`), whatever their cause: the
gateway can't tell whether it was the step. Tasks without the step aren't
sent again.

Further stages of a task, such as the one of the safety rule below, get no
step.

`response`: records whether the accepted task got the step (`cache:
hashed`) or why not (`cache: skipped`, `reason`).

`on_stage_finished` (a hook of proTES, called once the first stage of a
task finished at its backend, before anything of it is stored; see
"Finished stages" in proTES' plugin docs): for tasks with the step, at the
backend that ran it,

1. **the safety rule:** if the task failed (`EXECUTOR_ERROR`,
   `SYSTEM_ERROR`) and nothing proves that the user's command started (no
   exit code, start or end time, or output of an executor after the
   step's, in any task log), the plugin asks proTES to run the owner's
   task once more without the step (stage `normal`, at the same backend),
   so that a step that couldn't start doesn't reach the owner as a
   failure. proTES runs the `forward` phase of the task's pipeline for it,
   so it has the changes of other plugins, for example the owner's
   directories of `tes.data.placement`;
2. otherwise, the owner sees all executor logs but the step's, and, if
   the user's command started and proTES got the view `FULL`, the plugin
   searches the step's log (standard output and error, as TES services may
   mix them; the last task log) for its line with the task's nonce:
   - `in=<hash>`: the hash of all input bytes. If an earlier task of the
     same owner, with the same pre-key at the same backend, had the same
     hash, the task **could have been copied**: it counts as a repeat,
     with the run time of its user's executors (first start to last end)
     and that time multiplied by its requested CPU cores as the time that
     a copy would have saved. A task that is `COMPLETE` becomes the newest
     item of its entry (pre-key and owner), replacing an item with the
     same hash;
   - `skip=<reason>`: counted as skipped;
   - no valid line (none, another nonce, or lines that disagree): counted
     as without line.

Each task is counted once, also if proTES calls the hook again for the
same stage. Tasks without the step, and later stages (`normal`), keep all
their executor logs: without the view `FULL`, proTES would hide them, so
the plugin names them all.

### Annotations

Codes only, in the gateway's provenance records: `cache` (`hashed`,
`skipped`) and `reason`:

| `reason` | Phase | Meaning |
| --- | --- | --- |
| `no_owner` | `request` | The caller has no subject or subject type |
| `unattributed_client` | `request` | A service client that names no user it acts for |
| `invalid_task` | `request`, `response` | The payload is no task, or a field has an unexpected shape |
| `mode_off` | `request` | `cache.mode=off` |
| `invalid_mode` | `request` | `cache.mode` has another value than `off` or `refresh` |
| `network` | `request` | `cache.network` has another value than `false` |
| `no_input_address` | `request` | No input has a URL |
| `streamed_input` | `request` | An input is `streamable` |
| `no_outputs` | `request` | No output, so nothing could be copied |
| `reserved_path` | `request` | An input, output, path prefix or volume is at, below or above a reserved path, or not absolute |
| `mutable_image_tag` | `request` | An image has a tag of `mutable_image_tags`, or no tag (only with `require_image_digest: false`) |
| `image_without_digest` | `request` | An image has no digest (`require_image_digest`, on by default) |
| `invalid_image_digest` | `request` | An image's digest is no `sha256:` (64) or `sha512:` (128 lowercase hexadecimal digits) digest |
| `backend_not_listed` | `response` | The backend that accepted the task isn't in `backends` |
| `tes_1_0` | `response` | The backend's label `tes.version` says TES 1.0 |
| `no_task_id` | `response` | The gateway gave the plugin no task identifier or store |
| `store_not_shared` | `response` | The operator turned the plugin's store off, or the gateway has no database for it (see [Gateway](#gateway)) |
| `no_ram` | `response` | The task requests no memory, and the backend has no `default_ram_gb` |
| `step_memory` | `response` | Fewer files and directories fit into the step's share of the task's memory than the task has inputs |
| `task_too_large` | `response` | The task with the step is larger than the backend's `max_task_bytes` |
| `refused` | `response` | The backend refused the task with the step, and accepted it without |
| `owner_budget` | `response` | The owner's tasks with the step today (UTC) reached `owner_daily_tasks` |
| `not_forwarded` | `response` | The plugin's `forward` hook left no result (for example, it failed with `on_failure: skip`) |
| `store_error` | `response` | The step's record or the owner's budget couldn't be stored |

The reasons of the phase `request` can also come up in `response`, if
another plugin changed the task in between. Whether a task was a repeat isn't
annotated: that is known only once it finished, and proTES lets the hook of
finished stages add no annotations. The [Report](#report) counts repeats, and
the worker logs each with its task identifier.

### Report

The counts are kept in the plugin's store, per day (UTC) and for all
owners together, under keys `report:<YYYY-MM-DD>:<counter>` (plain keys,
no personal data), until the store's `max_ttl`:

| Counter | Counts |
| --- | --- |
| `hashed` | Tasks whose step printed a hash, after the user's command started |
| `repeats` | Those that could have been copied: an earlier task of the same owner had the same pre-key and hash (not with `cache.mode=refresh`) |
| `saved_run_seconds` | Run time of the user's executors of the repeats, in seconds (where known) |
| `saved_core_seconds` | That time multiplied by the requested CPU cores of each repeat (where both are known; not for requests of more than 10000 cores) |
| `skipped` | Tasks whose step skipped the inputs (`skip=<reason>`) |
| `no_line` | Tasks with the step but without a valid line |
| `reruns` | Tasks that the safety rule ran once more without the step |

With proTES and its MongoDB, read them in the database of the tasks:

```javascript
db.plugin_store.find(
  { ns: "foca-plugin-tes-cache-tasks", key: /^report:/ },
  { _id: 0, key: 1, n: 1 },
).sort({ key: 1 })
```

Per task, the store keeps a mark that it was counted (an atomic
counter), by the task's identifier, for `cache_ttl`. Counters and marks
hold no file names, URLs or hashes; the log line of a repeat names its
task identifier, run time and core-seconds only. Core-seconds are
allocation-based estimates (requested cores times run time), and a lower
bound of what a cache would save: a tool that writes a date into its
output makes the next step miss, where a copy would have kept the bytes.

### Trust assumptions

- **The TES service** hashes the inputs and reports the line: a
  malicious TES service can report any hash, as it can report any result
  today. Counts are per backend (the backend is part of the pre-key).
- **The owner** could make their own step print a chosen hash only by
  replacing what the step runs or reads; the reserved paths keep a task's
  inputs, outputs and volumes away from them. What remains (accepted with
  the security decision of 18 Dec 2026): only the task's owner could do
  this, and entries are per owner, so they could falsify only their own
  counts (and, in a later version, their own reused results).
- **Images by digest**: that the backend's container runtime checks the
  digest. With `require_image_digest: false`, also that no image tag
  other than those of `mutable_image_tags` ever moves.
- **Determinism**: that a task's outputs depend only on what the pre-key
  and the hash hold. Tasks that use the network must declare it
  (`cache.network=true`); undeclared network use can't be seen, so such
  a task is counted, and a later version would copy a result that may be
  stale. Owners opt out with `cache.mode=off`.
- **The gateway**: that it names the owner and the user that a service
  client acts for, and gives the hook the backend's finished task as the
  backend reported it.

### Gateway

The plugin needs a gateway that calls `on_stage_finished`, runs the
`forward` phase for later stages, and has FOCA 0.25 (which retries refused
tasks): **proTES 0.12.0 or later**
([proTES#661](https://github.com/elixir-cloud-aai/proTES/pull/661)), which
wasn't released yet when this version of the plugin was: 0.11.0 was the latest.

- proTES 0.11.0 and earlier can't run it: they need an older FOCA, which the
  plugin's requirement excludes, so installing both fails. Don't force it:
  a task refused because of the step would fail, and the rerun of the safety
  rule would lack the changes of other plugins.
- When you upgrade from 0.11.0, stop all of its workers before you enable
  the plugin (see "To the next version" in proTES' upgrade guide): they
  send later stages without the `forward` phase.
- proTES starts only with a key secret of the plugin store
  (`plugins.defaults.store.key_secret`, or the environment variable
  `FOCA_PLUGINS_STORE_KEY_SECRET`), as the plugin keeps data of several
  users.
- The plugin needs its store in the gateway's database, which all processes
  share: the worker that finishes a task looks up the hash step there. If you
  turn the store off (`store.enabled: false`), or the gateway has no
  database, no task gets the step (`store_not_shared`).
- Keep `custom.task_stages.max_stages` at 2 (the default) or more, or the
  safety rule can't run a task again, and
  `custom.controllers.post_task.max_log_size` above 0,
  or nothing is counted.
- On a gateway with FOCA 0.25 but without `on_stage_finished`, don't list
  any `backends`: tasks would get the step, but nothing would read it, hide
  its log or run failed tasks again.

### Limits

- **Counting only.** No task is stopped or copied: the step always exits
  with 0, and the user's command always runs.
- **Reserved paths:** tasks with an input, output, output path prefix or
  volume at, below or above `/.tes-cache`, `/usr`, `/lib`, `/lib64`,
  `/bin`, `/sbin` or `/etc` get no step and aren't counted (see [What it
  does](#what-it-does) and [Hash step](#hash-step)).
- **Refusals that aren't retried:** a backend that refuses the task with
  the step for another reason than those of
  `plugins.defaults.refusal_retry_reasons` (for example `http_503`) fails
  that attempt, as without the plugin, and the gateway tries the next
  candidate. A server error leaves open whether the backend has the task,
  so it is never sent again. `max_task_bytes` keeps the known cause, too
  large tasks, away: some backends answer them with a server error. Don't
  set it above the gateway's own limit for inline contents (proTES'
  `custom.controllers.post_task.max_inline_content`, 128 KiB per input by
  default): a task whose request file for the step exceeds it isn't sent to
  the backend at all.
- **Owner scope:** tasks are never compared across owners, also not
  across users that one service client acts for. That needs the gateway
  to name the user in FOCA's `Principal.acting_for` (proTES after 0.10.0,
  [proTES#605](https://github.com/elixir-cloud-aai/proTES/pull/605)).
  Tasks of a client that names no user are never cached.
- **Logs:** the line is read only from the view `FULL`; if proTES doesn't
  get it (for example, with `post_task.max_log_size: 0`), or the TES
  service can't read the log (TESK reads logs from live pods), the task
  isn't counted (`no_line`), and the safety rule decides only from the
  logs it got.
- **If the rerun can't be sent**, the owner gets no result, and may see the
  step's log. A task that is being canceled ends as `CANCELED`. If the
  backend refuses the rerun, or its answer leaves open whether it has it,
  the task ends as `SYSTEM_ERROR` (in the second case, the rerun may still
  run, untracked). The task ends as its first stage did, with a system log
  that says so, if another plugin rejects the stage (for example, `tes.data.placement` up to 0.3.0 for owners
  whose write budget is used up, fixed in 0.3.1,
  [#200](https://github.com/elixir-cloud-aai/foca-plugins/issues/200)), or if
  proTES has no snapshot of the `forward` phase, as another plugin's state
  holds a signed URL or the states are too large.
- **The safety rule** runs a task twice if its command started but left
  no proof (no exit code, time or output), as an engine retries a failed
  task; tasks that declare network use get no step. This also applies if
  the step itself finished: a backend that logs an executor only once it
  ended (Poiesis) leaves no proof if it loses the pod of a running command,
  or if the command's image can't be pulled. The task then runs again from
  the start.
- **Records:** the step's record lives `cache_ttl` (7 days): a task that
  runs longer, or whose record the store lost or can't read when it
  finishes, isn't counted, and **the safety rule doesn't apply**: if the
  step couldn't start, the owner gets the failure. The step's log is still
  hidden if the backend lists the task's executors. This is an accepted
  limit: the record is stored before the task is sent, so it needs a
  store failure or a task that runs longer than `cache_ttl`. Set
  `cache_ttl` above the longest run time of tasks.
- **Entries** keep `entry_tasks` items (8) per owner and pre-key, newest
  first, for `cache_ttl`; two tasks finishing at the same moment may lose
  one item, which costs a later repeat, nothing else.
- **Counts are a lower bound** where the store or timing gets in the way:
  tasks with the same inputs that finish at the same moment may not count as
  repeats of each other, and a task whose counts can't all be stored (the
  store failed, or the worker was lost in between) isn't counted again, so
  that nothing counts twice. A task that ran while the earlier one was still
  running does count as a repeat if it finishes after it.
- **Backends that list no executors** in finished tasks (TES requires them):
  a task counts as one with the step only if its line is in the first executor's log of the last attempt.
  Otherwise the owner sees all logs, the step's too, and the safety rule
  doesn't apply, as the plugin can't tell whether the backend refused the
  step and ran the task without it.
- **Place in the pipeline:** put the plugin after all plugins that change
  executors, input or output paths, or volumes in the `forward` phase (none
  in this repository does). It computes the pre-key when its turn comes:
  what a later plugin changes isn't in it, so different tasks could count as
  repeats, and an executor added before the step keeps the plugin from
  finding it. FOCA gives plugins no view of the pipeline, so the plugin can't
  check this at startup. Plugins that change only URLs, such as
  `tes.data.placement`, may come before or after.
- **Memory:** the step runs with the task's memory, so tasks without
  requested memory get no step unless the backend states a
  `default_ram_gb`. `step_entry_bytes` (2 KiB) is above the measured
  1.5 KiB per entry with paths of 500 bytes; raise it for longer paths.
- **Time:** the step's time counts against time limits of the TES
  service (for example, Poiesis' 3600 s by default), and is part of the run
  time in the gateway's usage records and estimates; `max_bytes` bounds
  its work. If the safety rule runs a task again, these records and
  estimates cover both runs: the whole failed first stage, with the step, and
  the rerun. So do the grades of the energy label plugins
  ([`tes.metrics.energy-label`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/metrics/energy-label/README.md)):
  tasks with the step get higher values than the same tasks without it.
- **Platform:** the published image of the step is for `linux/amd64` only. At
  a backend that runs executors on other platforms (for example,
  `linux/arm64`), the step can't start, and the safety rule runs each task a
  second time. Don't list such a backend, or build the image for its
  platform and set it as the backend's `image`.
- **Poiesis** ends tasks whose pod is `Pending` for over 300 s, which
  init-container executors are until they're done
  ([`DESIGN.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/DESIGN.md), "What TESK and Poiesis allow"): list a
  Poiesis backend only once it runs a version with that fixed.
- **Resources** are not part of the pre-key: a task whose outputs depend
  on its resources (for example, on the number of cores it finds) is
  counted as a repeat of the same task with other resources.
- **Volumes** are part of the pre-key by their paths only (in TES, empty
  directories that a task's executors share).
- **Other plugins with a hook of finished stages:** proTES takes the first
  answer other than `None`, by plugin ID. Don't combine the plugin with
  [`tes.metrics.usage`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/metrics/usage/README.md#stage-hook-in-protes)
  in one pipeline: for tasks with the step, and for all tasks if proTES
  doesn't get the view `FULL`, that plugin can't hide the logs of its own
  executors.
- **Source backend:** FOCA doesn't tell hooks which attempt they serve.
  With `on_failure: skip` on the step, an attempt whose `forward` hook
  timed out is sent without the step, while the record of an earlier
  attempt's step may remain: don't set it.

## Configuration

```yaml
plugins:
  available:
    tes.cache.tasks:
      distribution: foca-plugin-tes-cache-tasks
      config:
        step_image: docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep@sha256:<digest>
        # only backends whose operators agreed, running TES 1.1 or later, and
        # executors on linux/amd64 (the platform of the published image)
        backends:
          tes-a:
            default_ram_gb: 4
          tes-b:
            image: registry.example.org/mirror/tes-cache-hash@sha256:<digest>
            max_bytes: 5368709120  # 5 GiB
  pipeline:
    - id: cache
      alternatives:
        - plugin: tes.cache.tasks
    - id: route
      alternatives:
        - plugin: generic.routing.random
```

The step runs in the `request`, `forward` and `response` phases, and
proTES calls the plugin's `on_stage_finished` for tasks that it ran for.
Don't set `on_failure: skip` (see [Limits](#limits)).

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `step_image` | string | (required) | Image of the hash step, pinned by digest (`docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep@sha256:…`) |
| `backends` | map of backend identifiers to objects | `{}` | Backends whose tasks get the hash step (FOCA's `Backend.id`, the normalized base URL unless configured otherwise), with the settings below; none by default: no task gets the step. List only backends that run executors on the platform of the step's image: `linux/amd64` for the published one (see [Limits](#limits)) |
| `step_memory_share` | number | `0.5` | Share of a task's memory that the step may use (above 0, at most 1) |
| `step_entry_bytes` | integer | `2048` | Memory of the step per file or directory, in bytes (at least 512) |
| `cache_ttl` | number | `604800` (7 days) | Seconds that entries, the steps' records and the marks of counted tasks are kept, cut to the store's `max_ttl` if larger; above the longest run time of tasks |
| `entry_tasks` | integer | `8` | Items kept per owner and pre-key (1 to 16, so that an entry of about 0.13 KB per item stays below FOCA's default `max_entry_size` of 4 KiB) |
| `mutable_image_tags` | list of strings | `["latest"]` | Image tags that are not cached; has an effect only with `require_image_digest: false` |
| `require_image_digest` | boolean | `true` | Cache only images pinned by digest; turn it off only if image tags other than `mutable_image_tags` never move |
| `tag_prefix` | string | `cache.` | Prefix of the tags that the plugin reads (`mode`, `network`); callers' tags under it are removed from every task; empty: none are read or removed |
| `owner_daily_tasks` | integer | `500` | Most tasks per owner and day (UTC) that get the step (at least 1); further tasks run without it (`owner_budget`), so that one owner can't fill the store (see [Data stored](#data-stored)) |

Per backend (`backends.<id>`):

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `image` | string | `step_image` | Image of the step at this backend (for example, a mirror), pinned by digest |
| `max_bytes` | integer | `10737418240` (10 GiB) | Largest total size of a task's inputs that the step hashes; larger inputs are skipped (`skip=size`) |
| `max_task_bytes` | integer | `131072` (128 KiB) | Largest size of the outgoing task with the step, as compact JSON (at least 1024); larger tasks get no step. proTES allows 128 KiB of inline content per input (the step's request file is one), and TESK keeps the whole task in a Kubernetes annotation (256 KiB for all of a job's annotations) |
| `default_ram_gb` | number | none | Memory that the backend gives tasks that request none, in GB; without it, such tasks get no step |

The plugin has no parameters.

Tags of clients (under `tag_prefix`, removed before the task is stored
and sent):

| Tag | Values | Effect |
| --- | --- | --- |
| `cache.mode` | `off`, `refresh` | `off`: no step, not counted; `refresh`: the step runs and the entry is replaced, but the task isn't counted as a repeat; other values: no step |
| `cache.network` | `true` (any value but `false`) | The task uses the network: no step |

## Hash step

The plugin comes with a small program for TES executors, the **hash
step**, and its image
(`docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep:<version>`,
from [`image/Dockerfile`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/image/Dockerfile)). It runs as a task's first
executor, after the TES service downloaded the inputs and before the
user's command, so that the TES service, not the gateway, reads the files
and tells the gateway only one hash of all of them.

The step (`hashstep.py`, `tes-cache-hash` in the image) reads a request
file, by default `/.tes-cache/request.json`:

```json
{"version": 1, "nonce": "c2f1", "max_bytes": 10737418240,
 "max_entries": 100000,
 "inputs": [{"path": "/data/a.txt", "type": "FILE"},
            {"path": "/data/ref", "type": "DIRECTORY"}]}
```

The nonce is 1 to 64 characters of `A-Z`, `a-z`, `0-9`, `_` and `-`; the
paths are absolute container paths; `max_entries` (default 100000, at
most 1000000) limits the files and directories hashed, `max_bytes` their
total size.

It hashes each input as the user's command sees it: a file by its content
(links followed), a directory by every file and directory below it. The
combined hash is the SHA-256 of `TESCACHE1` and a null byte, followed by
each file and directory sorted by path: its kind (`F` or `D`), the length
of its path (8 bytes, big-endian), the path, and for files the SHA-256 of
the content. It prints exactly one line, of fewer than 300 bytes, and
always exits with 0, so that it never fails a task:

```text
TESCACHE1 c2f1 in=<64 hexadecimal digits> stop=0
TESCACHE1 c2f1 skip=<reason>
```

| Reason | When |
| --- | --- |
| `request` | the request file is missing, not a regular file (it is opened without blocking), larger than 16 MiB or invalid (the nonce is `-` if it has no valid one) |
| `missing` | an input doesn't exist |
| `type` | an input isn't of its declared type, or a directory holds something that is neither a file nor a directory (for example, a named pipe) |
| `link` | a directory holds a link to a directory, or to anything outside it |
| `size` | the inputs together are larger than `max_bytes` (checked before anything is read) |
| `count` | the inputs hold more than `max_entries` files and directories |
| `changed` | a file or directory changed between listing and reading: another size, no longer a regular file or directory, or another one (device and inode), or a file's size or times changed between listing and the end of reading (so a `chmod`, a rename or a new hard link of an input in that time skips too) (files, and directories below an input, are opened without following a link at their path, files also without blocking, and read up to their listed size) |
| `unreadable` | an input can't be read |
| `error` | an unexpected error |

The image runs the step in Python's isolated mode (`python3 -I -S`), as a
user that isn't root (any user works). Hashing uses OpenSSL's SHA-256
through Python's `hashlib`.

### The image of the step

The release workflow of the repository builds the image with each release of
the plugin (for `linux/amd64`), scans, attests and signs it, and tags it with
the plugin's version (there is no `latest`). Set `config.step_image` to the
image of the installed plugin version, by the digest of its tag, which this
prints:

```bash
docker buildx imagetools inspect --format '{{ json .Manifest }}' \
  docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep:<version> | jq -r .digest
```

Verify the signature and the attestation before you use it:

```bash
image=docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep@sha256:<digest>
cosign verify "${image}" \
  --certificate-identity-regexp '^https://github\.com/elixir-cloud-aai/foca-plugins/\.github/workflows/release\.yml@refs/tags/foca-plugin-tes-cache-tasks-v' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
gh attestation verify "oci://${image}" --repo elixir-cloud-aai/foca-plugins
```

### Limits of the step

TES mounts a task's inputs, outputs and volumes into every
executor, the hash step's too. A path at, below or above (`/`)
`/.tes-cache`, `/usr`, `/lib`, `/lib64`, `/bin`, `/sbin` or `/etc` could
replace the request file, the step, the interpreter or its libraries,
and so change the line: the plugin gives tasks with such paths no step
(`reserved_path`, see [What it does](#what-it-does)); other gateways that add the step must do the same.
The hash covers paths and contents, not file modes or owners. The step
assumes that nothing else writes to the inputs while it runs or before
the user's command starts (TES runs a task's executors one after the
other, after the inputs were downloaded): the `changed` checks catch the
changes that it can see, not every change. The step has no time limit of
its own: `max_bytes` and `max_entries` (which counts a directory listed
by several inputs each time, at most 1000000) bound its work. The step's
memory grows with the entries and the length of their paths (about 1.5
KiB per entry with paths of 500 bytes, about 150 MiB at the default of
100000, measured as the step's peak resident memory; more with longer
paths): it runs with the task's memory, so the plugin derives
`max_entries` from the task's requested memory (see [What it
does](#what-it-does)), as the step can't stop the task from being killed
when it runs out. Where the TES service has no time limit, a file system
that stops answering stalls the step as it would stall the user's command
on the same files.

## Data transfers

None. The plugin calls nothing; the TES service reads the inputs, as it
does without the plugin.

## Data stored

In FOCA's plugin store, keyed by hashes (HMACs with the store's key secret,
which proTES requires, see [Gateway](#gateway)) of the owner's identity and the
pre-key, or of the task identifier:

- per owner and pre-key, for `cache_ttl`: up to `entry_tasks` items, each
  the combined hash of a completed task's input bytes, its identifier at
  the gateway, run time, core-seconds and date;
- per task, for `cache_ttl`: the nonce of its hash step, the backend's
  URL, the step's image, the key of its entry and its `cache.mode`; and
  a mark that it was counted;
- per owner and day, for one day: the number of tasks that got the step
  (for `owner_daily_tasks`);
- per day, for all owners: the counters of the [Report](#report), under
  plain keys.

No task payloads, task URLs, file names, hashes of single files or
tokens are stored (the step's record holds the backend's URL). The
entries are personal data (they belong to an identifiable owner): set a
`max_ttl` of the store that fits your retention.

Between the stages of a task, proTES also stores the plugin's state with it:
the `cache.mode`, and that the task got the step; nothing of the task.

**Size.** Each task with the step adds about 0.9 KB as FOCA counts it
(its record, about 0.45 KB; its mark, about 0.15 KB; a new entry,
about 0.3 KB, or a further item of one, about 0.13 KB), kept for
`cache_ttl`; the daily counters and
budgets are negligible. Once the namespace
(`plugins.defaults.store.max_namespace_size`, 16 MiB by default, about
18000 tasks) is full, tasks get no step (`store_error`) and aren't
counted until entries expire, for all owners. So each owner gets the
step for at most `owner_daily_tasks` tasks a day (500 by default, about
3 MiB per owner over 7 days): size the namespace for the owners you
expect, or lower `owner_daily_tasks` or `cache_ttl`. A service client
that names the users it acts for has a budget per user, so a client
that names a new user in each request isn't bounded: enable such
clients only if you trust them to name users truthfully, as the owner
scope already requires (see [Limits](#limits)).

## Installation

```bash
pip install foca-plugin-tes-cache-tasks
```

See "Installing" in the docs for release trains and derived images.

## Development

From the repository root, with the development environment set up (see
"Contributing" in the docs):

```bash
uv run ruff check plugins/tes/cache/tasks
uv run python -m scripts.packages mypy plugins/tes/cache/tasks
uv run coverage run --source plugins/tes/cache/tasks/src \
  -m pytest plugins/tes/cache/tasks
uv run coverage report
```

The tests use FOCA's plugin test kit (an in-memory store) and stand-ins
of proTES' events of finished stages, and need no network. The smoke test
of the hash step image needs Docker:

```bash
docker build -f plugins/tes/cache/tasks/image/Dockerfile \
  -t foca-plugin-tes-cache-tasks-hashstep:dev plugins/tes/cache/tasks
plugins/tes/cache/tasks/image/smoke.sh foca-plugin-tes-cache-tasks-hashstep:dev
```

## Changelog

See [`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/CHANGELOG.md).
