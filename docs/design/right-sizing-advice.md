# Design: right-sizing advice

A TES gateway sees what every task requested and, once it finished, how
long it ran and, where measured, what it used. The planned plugin
`tes.advice.resources`
([#173](https://github.com/elixir-cloud-aai/foca-plugins/issues/173)) turns
this into advice for the owner of a new task: how many CPU cores and how
much memory tasks of the same tool needed before. This note explains the
choices behind it; the plugin isn't built yet.

## Goal and scope

- **Advice, never changes:** the plugin records advice for the task's
  owner; it never changes what a task requests, nor rejects or routes
  tasks. A mode that lowers requests by itself is not part of this design.
- **CPU cores and memory.** Disk isn't covered: nothing measures how much
  disk space a task used (block I/O counts bytes read and written, not
  space).
- **Advice for owners only:** values that tasks report are not verified;
  they are fit for advice, never for billing, quotas or comparisons between
  users (as proTES says of its measured usage).

## Inputs

### The task-finished event

proTES calls the optional hook `on_task_finished(event, store)` of its
plugins once the final state of a task is stored
([elixir-cloud-aai/protes#594](https://github.com/elixir-cloud-aai/protes/issues/594);
"Finished tasks" on proTES' plugins page). The plugin uses these fields of
the event:

| Field | Use |
| --- | --- |
| `task_id` | joins the event to what the plugin noted when the task was created; deduplication |
| `user_id`, `acting_for` | the scope of the statistics (see [Privacy](#privacy)) |
| `state` | which tasks count (see [Statistics](#statistics)) |
| `run_seconds` | run time, for the allocation-only rule and the savings estimate |
| `resources` | requested `cpu_cores` and `ram_gb` |

The event carries nothing else of the task: no images, commands, exit
codes or measured usage. So the plugin learns the tool itself, and needs
measured usage from proTES.

### The tool key

In the `request` phase, the plugin computes a **tool key** from the task as
its owner sent it: per executor, in order, the image reference as given
(with its tag or digest) and the last path component of `command[0]` (for
example, `samtools`), never further arguments. In the `response` phase,
once a backend accepted the task, it stores the key under the gateway's task
identifier (`client_payload.id`), with the scope and a time to live
(`pending_ttl`, by default 7 days); the event looks it up there. Tasks that
finish later, or that the plugin didn't see when they were created, give
no sample.

Why the plugin computes the key, rather than proTES: the key needs the
executors, which the event deliberately leaves out, and a key of the plugin's
own can be richer than the tool of execution reports (the image of the
first executor) without exposing commands.

The plugin has to see the task before plugins that add executors (for
example, `tes.metrics.usage`, whose collector becomes `command[0]`): it is
listed before them in the pipeline (the README will say so). Client tags
such as `biotools_id` are optional and set by clients; they don't go into
the key.

### Measured usage

proTES records the usage that tasks report next to its allocation-based
estimate (`measured`, contract `usage.v1`,
[elixir-cloud-aai/protes#633](https://github.com/elixir-cloud-aai/protes/issues/633)),
for tasks wrapped by `tes.metrics.usage` or measured by their backend. The
task-finished event doesn't carry it yet
([elixir-cloud-aai/protes#636](https://github.com/elixir-cloud-aai/protes/pull/636)
left it out until a plugin needs it). This plugin needs a field `measured`
in the event with, per executor, only values that passed proTES' checks
(`checked: true`): `executor`, `method`, `exit_code`, `wall_seconds`,
`cpu_seconds`, `memory_peak_bytes`, `max_rss_bytes`, `oom_kills`; and of
the record `source` and `complete`. These are numbers, so the event still
holds nothing of the task's inputs, commands or logs. This is a change of
proTES (a follow-up issue there).

Alternatives, not taken:

- The plugin defines `on_stage_finished` and reads the marker lines
  itself: it would repeat proTES' strict parser and plausibility checks,
  and give every task stages.
- The plugin reads `GET /tasks/{id}/usage`: only the owner may, and the
  event has no token of the owner.

Without the field, the plugin works with allocation data only (see [What
works with which data](#what-works-with-which-data)).

## Statistics

Each finished task gives one **sample**:

- from the event: requested cores and memory, run time, state;
- from `measured`, if present: the cores used, per executor
  `cpu_seconds / wall_seconds`, the largest over the executors; the memory
  peak, the largest `memory_peak_bytes`; whether the memory ran out
  (`oom_kills` above 0, or exit code 137).

Only `COMPLETE` tasks count towards lower requests. `EXECUTOR_ERROR` tasks
count only as evidence that memory ran out. `CANCELED`, `PREEMPTED` and
`SYSTEM_ERROR` tasks are left out: they say nothing about what the tool
needs.

The plugin store (FOCA's, kept in proTES' database) has `get`, `set` and
atomic `increment`, but no compare-and-set and no listing of keys. So
(Claude's proposal for the layout):

- **Deduplication:** an event is used only if `increment` of a per-task
  marker returns 1; events may come more than once.
- **Samples:** the last `samples` samples (20 by default) per scope and
  key, in slots; `increment` of a per-key counter picks the slot, so
  concurrent events don't overwrite each other.
- **Summary:** after writing a sample, the hook reads the slots and writes
  one summary per scope and key (count, 95th percentiles of cores used and
  memory peak, median run time per requested core count, recent OOMs).
  Creating a task then costs one `get`. Two events of the same key at the
  same moment may write a summary that misses one sample; the next event
  corrects it.
- **Keys** are made with `store.key_for()` (keyed hashes of owner, user and
  tool key); every entry expires after `retention` (by default 30 days, at
  most the store's `max_ttl` for the plugin).

## Privacy

### Scopes

**Owner (default):** statistics are kept per owner (`user_id`) and, if a
service client created the task for a user, per pair of client and user
(`acting_for`). Advice for an owner draws only on that owner's own tasks.
The split by `acting_for` matters: tasks that a service client (for
example, a WES gateway) creates are owned by the client, so without it,
advice for one user's task would draw on other users' tasks, and a client
that passes task provenance on to the user would pass that on. Tasks
without owner give no samples.

**Aggregates (opt-in):** the operator may also enable statistics per tool
across owners (`aggregate: true`). They are served only as advice for
tools for which the owner has too few samples of their own, and only if:

- they cover at least `min_aggregate_tasks` tasks (default 5, as proTES'
  minimum for anonymous usage totals) **and** at least
  `min_aggregate_owners` owners (default 3): the task minimum alone would
  let one owner's five tasks form an "aggregate";
- the tool's images match `aggregate_images`, an allow list of image
  namespaces (default: empty, so no aggregates even when enabled; for
  example, public BioContainers): names of private images can identify a
  person or group, and that such an image ran is itself information.

Each owner contributes one value per statistic (the 95th percentile of
their own samples); the aggregate is the median over owners, so no owner
dominates it or can be read from it. Aggregates are recomputed at most once
per `aggregate_refresh` (default 24 hours), and the advice from them is
rounded (cores to whole cores, memory up to the next power of two GiB),
so that single tasks don't show in changes. The count of owners is shown
in buckets only ("3 or more").

### Who can learn what

| Who | Owner scope | With aggregates |
| --- | --- | --- |
| Owner of the task | advice from their own tasks | also rounded advice per allow-listed tool, and that at least 3 owners ran it within `retention` |
| Other users | nothing | the same rounded advice for allow-listed tools, when they run them |
| Gateway operator | nothing new: keyed hashes and numbers in the store, while proTES' database holds the tasks themselves; with the store's key secret, hashes can be linked to owners | the same |
| TES backends and their operators | nothing: the plugin adds nothing to forwarded tasks | the same |
| Service client acting for users | advice per pair of client and user, in the provenance of the tasks it owns | the same |

**Residual risk of aggregates:** a user who knows when someone else ran an
allow-listed tool could compare the advice before and after a refresh. The
median over owners, rounding, the refresh interval and the owner minimum
make this coarse, but don't rule it out. That is why aggregates are off by
default and limited to allow-listed public tools.

### Integrity

Measured values reported by tasks aren't verified: anyone can write what
they like from inside a container. In owner scope, an owner can mislead
only themselves. In aggregates, one value per owner and the median mean
that skewing the advice takes about half of the contributing owners, that
is, several accounts. Values that failed proTES' checks are never used, the
advice names its basis (own tasks or aggregate), and it never changes tasks.

## Advice

Rules, with defaults (Claude's proposal; all of them settings):

- **At least `min_samples` samples** (default 5) of the owner, or an
  aggregate that may be served; otherwise no advice.
- **CPU:** advised cores = the 95th percentile of the cores used, times
  `headroom` (default 1.25), rounded up, at least 1. Advised only if it is
  at least one core below the request.
- **Memory:** advised memory = the 95th percentile of the memory peak,
  times `headroom`, rounded up to 0.5 GB. Advised only if the request is
  at least 1.5 times as much and at least 1 GB more. The cgroup's peak
  includes the page cache, so it overstates the need: the advice errs on
  the safe side.
- **Memory ran out** in a recent sample: the advice is to request more
  (twice the request, or the peak times `headroom` if larger); advice to
  request less memory is withheld while such a sample is among the recent
  ones.
- **Allocation only:** if the owner ran the tool with different core
  counts (each at least `min_samples` times) and the median run time with
  more cores is less than 20% shorter, the advice is the smaller count.
  This needs no measured usage, but only applies where requests varied.
- **Savings:** the difference in cores and memory, times the median run
  time, as core-hours and GB-hours per task; labelled as an estimate, from
  allocations.

## Delivery

**Provenance annotation, always.** The plugin records the advice with
`ctx.record()` in the `request` phase, as one small annotation `advice`,
for example `{"cpu_cores": 2, "ram_gb": 4, "basis": "owner", "samples":
"10+", "core_hours_saved": 1.5}`, or a reason code if there is none (for
example, `few_samples`). The provenance is served to the task's owner only
(`GET /tasks/{id}/provenance`), with no personal data in it. A gateway or
engine that passes task provenance to its run's owner passes the advice on
with it.

**Response headers: no.** A header reaches only the client that created
the task, at that moment. The workflow engines and clients that create TES
tasks don't show or keep response headers, and the header would say
nothing that the provenance doesn't.

**TES tags relayed to backends: no.** Tags of the task reach the TES
backend and its operator, are stored with the task, and are copied when
clients submit fetched tasks again. Advice drawn from the owner's history,
or from aggregates, would leak to backends. (Execution reports export only
allow-listed tag names, so the tag would stay out of them, but not out of
the backends.)

**A gateway tag: yes, once FOCA allows it.** Gateway tags (prefix
`gateway.` by default) are served with the task in `GET /tasks/{id}` and
`GET /tasks` (views `BASIC` and `FULL`), to the owner only, and FOCA strips
them from tasks relayed to backends. An owner-only tag `gateway.advice`
(for example, `cpu_cores=2;ram_gb=4;basis=owner`) would make the advice
visible through the TES API itself: any TES client that shows a task
(command-line clients, portals) shows it, without the proTES-specific
provenance endpoint. That reaches the same audience as the provenance,
more easily, and adds no exposure, which makes it worth the extra work.
But
FOCA lets only the app write gateway tags today (its engine refuses
plugin changes under the prefix), so this needs a FOCA feature first (for
example, gateway tags taken from an allow-listed annotation of a plugin,
written by the app with the creation tags, within FOCA's size limit),
then a proTES release. The first version of the plugin records the
annotation only; the gateway tag follows in separate issues of FOCA and
proTES.

## The API-neutral part and the TES plugin

Gateway plugins are designed for reuse: an API-neutral part and a part for
one API.

- **API-neutral modules** of the plugin's package: `stats.py` (samples,
  slots, summaries, scopes, the release rules for aggregates, rounding) and
  `advice.py` (the rules). They use only the fields of the task-finished
  event, which proTES keeps free of TES specifics so that it can serve
  other gateways (for example, a WES gateway, whose runs are its tasks),
  and a key.
- **TES plugin** `tes.advice.resources`: the tool key from TES executors,
  the `request` and `response` hooks, the annotation.

No generic plugin for now: only proTES sends task-finished events. A
plugin for another API would copy the two modules, as the repository's
shared modules are copied (and checked by `tests/test_shared_modules.py`).

## What works with which data

| Advice | Allocation data only | With measured usage |
| --- | --- | --- |
| Fewer cores | only where the owner's requests varied (run times per core count) | yes |
| Less memory | no | yes |
| More memory after it ran out | no (the event has no exit codes) | yes |
| Disk | no | no (nothing measures disk space) |
| Savings estimate | for the core-count rule | yes |

## Settings

Admin settings (`Config`; Claude's proposal for names and defaults):
`min_samples` (5), `samples` (20), `headroom` (1.25), `retention` (30
days), `pending_ttl` (7 days), `aggregate` (`false`), `min_aggregate_tasks`
(5), `min_aggregate_owners` (3), `aggregate_images` (empty),
`aggregate_refresh` (24 hours). No client parameters: an owner who wants no
advice uses a pipeline or preset without the plugin.

## Tests planned

- **Unit tests:** the tool key (tags and digests, `command[0]`, several
  executors, no arguments in the key); samples from events (each state,
  with and without `measured`, values that failed checks); deduplication
  (the same event twice gives one sample); slots and summaries; each rule,
  including memory that ran out and the core-count rule.
- **Privacy tests:** one owner's samples never appear in another's advice;
  pairs of client and user are kept apart; aggregates are withheld below
  either minimum; an owner with many tasks counts once; tools outside
  `aggregate_images` are never aggregated; rounding and refresh.
- **FOCA's contract checks**, tests through the engine with the plugin
  test kit's harness (create a task, finish it, create the next: the
  advice is in the annotation), and a pipeline test through the installed
  entry point; store errors are recorded, never raised; the event hook
  stays within its timeout.
- 100% coverage of the package, as for every plugin.

## Not in this version

- Lowering requests by itself.
- Disk.
- Statistics per backend (machines differ; the advice is per tool).
- The gateway tag (needs FOCA, see [Delivery](#delivery)).
- Plugins for other APIs (WES).
