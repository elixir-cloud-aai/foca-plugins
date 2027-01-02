# Design: right-sizing advice

A TES gateway sees what every task requested and, once it finished, how
long it ran and, where measured, what it used. The planned plugin
`tes.advice.resources`
([#173](https://github.com/elixir-cloud-aai/foca-plugins/issues/173)) turns
this into advice for the owner of a new task: how many CPU cores and how
much memory tasks of the same tool needed before. This note explains the
choices behind it. The plugin isn't built yet: the layout, the rules and
all default values below are proposals, open to change in #173.

## Goal and scope

- **Advice, never changes:** the plugin records advice for the task's
  owner; it never changes what a task requests, nor rejects or routes
  tasks. A mode that lowers requests by itself is not part of this design.
- **CPU cores and memory.** Disk isn't covered: nothing measures how much
  disk space a task used (block I/O counts bytes read and written, not
  space).
- **Advice for owners only:** values that tasks report are not verified;
  proTES says they are fit for the owner's own advice, never for billing,
  quotas or comparisons between users.

## Inputs

### The task-finished event

proTES calls the optional hook `on_task_finished(event, store)` of its
plugins once the final state of a task is stored
([elixir-cloud-aai/protes#594](https://github.com/elixir-cloud-aai/protes/issues/594);
"Finished tasks" on proTES' plugins page). The plugin uses these fields of
the event:

| Field | Use |
| --- | --- |
| `task_id` | joins the event to what the plugin noted when the task was created |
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
example, `samtools`); if that is an interpreter of the setting
`interpreters` (by default `python`, `python3`, `Rscript`, `bash`, `sh`,
`perl`, `java`, `node`), also the last path component of the first
argument that isn't an option (the script, for example `script_a.py`), so
that different scripts run by one interpreter don't share advice. No other
arguments go into the key, and the key is only ever stored as a keyed
hash.

It also derives the task's **scope** (see [Scopes](#scopes)) from the
caller (FOCA's `Principal`): the owner as proTES stores it with the task
(`<issuer>|<subject>` for users, so that equal subjects of different
issuers stay apart; `client:<client ID>` for service clients) and, for
service clients, `acting_for`. In the `response` phase, once a backend
accepted the task, it stores keyed hashes of the scope and of the tool key
(`store.key_for()`: no identifiers in clear, and small whatever the number
of executors) under the gateway's task identifier (`client_payload.id` of
the response to the client), with a time to live (`pending_ttl`, by
default 7 days). The event hook takes the scope from this pending entry.
Tasks that finish later, or that the plugin didn't see when they were
created, give no sample.

**Image tags:** a tag (for example `:latest`) may move to an image with
other needs, while its tool key stays the same; the plugin can't resolve
tags (it makes no calls to registries). Digests (`@sha256:...`) give exact
keys; with tags, history from an earlier image counts until it ages out
(`retention`), and the README recommends digests. The advice is never
applied by itself, so a stale value can only mislead an owner who follows
it.

Why the plugin computes the key, rather than proTES: the key needs the
executors, which the event deliberately leaves out, and a key of the plugin's
own can be richer than the tool of execution reports (the image of the
first executor) without exposing commands.

The plugin must see the task before plugins that add executors (for
example, `tes.metrics.usage`, whose collector becomes `command[0]`), so it
must be listed before them in the pipeline. Client tags such as
`biotools_id` are optional and set by clients; they don't go into the key.

### Measured usage

proTES records the usage that tasks report next to its allocation-based
estimate (`measured`, contract `usage.v1`,
[elixir-cloud-aai/protes#633](https://github.com/elixir-cloud-aai/protes/issues/633)),
for tasks wrapped by `tes.metrics.usage` or measured by their backend. The
task-finished event doesn't carry it
([elixir-cloud-aai/protes#636](https://github.com/elixir-cloud-aai/protes/pull/636)
left it out until a plugin needs it). Advice from measured usage needs a
proTES change that adds a field `measured` to the event, with the values
that proTES kept in its record (it leaves out values that fail its checks)
and, per executor, `executor`, `checked`, `method`, `exit_code`,
`wall_seconds`, `cpu_seconds`, `memory_peak_bytes`, `max_rss_bytes` and
`oom_kills`; and of the record `source` and `complete`. As in proTES'
record, `checked` and `complete` are booleans, `method` and `source`
strings (`cgroup2` or `rusage`; `task` or `backend`), `executor` and
`exit_code` integers, and the measurements numbers. None of this is an
input, a command or a log of the task.

What proTES checks: wall time and CPU time against the TES instance's
logs and the requested cores, and drops values that fail. `checked: true`
means both checks could be made; `checked: false` means not both could
(no requested cores, or no known start). Memory values, OOM kills and exit codes aren't checked at all.
So the plugin uses CPU values only from executors with `checked: true`,
and memory values as the owner reported them (see
[Integrity](#integrity)).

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
- from `measured`, if present: the cores used, per checked executor
  `cpu_seconds / wall_seconds`, the largest over the executors, capped at
  the requested cores times 1.1 (proTES bounds CPU time by the span in the
  TES instance's logs, not by the reported wall time), and skipping
  executors that report less than one second of wall time; the memory
  peak, the largest `memory_peak_bytes`; whether the memory ran out
  (`oom_kills` above 0; exit code 137 alone isn't enough, as any `SIGKILL`
  gives it, for example a time limit of the backend).

Only `COMPLETE` tasks count towards lower requests. `EXECUTOR_ERROR` tasks
count only as evidence that memory ran out. `CANCELED`, `PREEMPTED` and
`SYSTEM_ERROR` tasks are left out: they say nothing about what the tool
needs.

The plugin store (FOCA's, kept in proTES' database) has `get`, `set`,
`delete` and atomic `increment`, but no compare-and-set and no listing of
keys. So:

- **Samples:** up to `samples` samples (20 by default) per scope and key,
  in slots. Each sample holds a keyed hash of its task and the task's
  `end_time`. The hook reads all slots of the key, and if none holds the
  task yet, writes the sample into an empty slot or over the sample with
  the oldest `end_time`; so the slots keep the samples of the tasks that
  finished last, whatever the order in which events arrive, and no counter
  is needed (counters keep the expiry of their first write).
- **Deduplication:** events may come more than once; a task whose hash is
  already in a slot is skipped. Only after the sample is written does the
  hook delete the task's pending entry, so a hook that fails in between
  leaves the pending entry for a redelivered event.
- **Summary:** after writing a sample, the hook writes one summary per
  scope and key from the slots it read (count, 95th percentiles of cores
  used and memory peak, median run time per requested core count, OOM
  kills among the samples). Creating a task then costs one `get`.
- **Concurrency:** the store has no compare-and-set, so two events of the
  same key at the same moment may pick the same slot (one sample is lost),
  or the later write of an older summary may replace a newer one. Both
  last until the next event of the key, and affect only advice, never
  access; the README states it.
- **Limits per owner,** so that one owner can't fill the plugin's
  namespace (FOCA's `max_namespace_size`, 16 MiB by default) for everyone:
  at most `max_new_keys` tool keys per `retention` window (default 50),
  counted in the event hook when a key gets its first sample, so that
  several tasks of one new tool count once (a counter with `increment`,
  its `limit` and a time to live of `retention`; `command[0]` is free text,
  so a daily limit wouldn't do); and at most `max_pending` pending entries
  per `pending_ttl` window (default 1000; tasks beyond it get no sample).
  At FOCA's accounting (key, value and 64 bytes per entry), a tool key
  with full slots takes about 6 KB and a pending entry about 0.3 KB. As
  the windows are fixed, entries of one window can still be live in the
  next, so one owner holds at most about twice the limits, about 1.2 MB:
  the default namespace serves about 12 such owners, and operators size it
  for the owners they expect.
- **Errors:** store errors in the `request` phase, including a full
  namespace, are recorded as annotations, never raised; in the event hook,
  which gets no context, they are logged (proTES logs them without the
  event) and the task gives no sample.
- **Keys** are made with `store.key_for()`, from owner, user and tool key;
  every entry expires after `retention` (by default 30 days, at most the
  store's `max_ttl` for the plugin). `key_for()` hashes with the store's
  key secret only if the operator set one (`key_secret`, optional in
  FOCA); without it, the keys are plain hashes, and anyone who can read the
  database can confirm that a given user ran a given public tool. The
  plugin therefore requires a key secret, and refuses to start without one
  (`key_for()` marks keyed hashes with the prefix `hk:`, plain ones with
  `h:`).

## Privacy

### Scopes

**Owner (default):** statistics are kept per owner (`user_id`), and advice
for an owner draws only on that owner's own tasks. Two cases need care:

- **Service clients acting for users:** for tasks of a service client that
  named the user it acts for (`acting_for`), statistics are kept per pair
  of client and user, so that advice for one user never draws on another
  user's tasks of the same client.
- **Service clients that name no user:** a client (for example, a WES
  gateway) that creates tasks for many users without naming them owns all
  of them, with `acting_for` empty. Statistics of that client would mix its
  users' tasks, and a client that hands task provenance on to the user of
  a run would pass advice drawn from other users' tasks to that user. So,
  by default, tasks whose caller was a service client (`subject_type:
  client`) without `acting_for` give no samples and get no advice. An
  operator may enable them (`client_scope: client`) for clients that serve
  a single user or don't pass provenance on.

Tasks without owner give no samples.

**Aggregates (opt-in):** the operator may also enable statistics per tool
across owners (`aggregate: true`). They are served only as advice for
tools for which the owner has too few samples of their own, and only if:

- they cover at least the configured aggregate task minimum (default 5, as proTES'
  minimum for anonymous usage totals) **and** at least
  `min_aggregate_owners` owners (default 10): the task minimum alone would
  let one owner's five tasks form an "aggregate", and a small owner
  minimum lets a median equal one owner's value;
- owners are counted by the owner as proTES stores it only, never by
  `acting_for`: a service client contributes one value over all its
  tasks, whatever users it names, as `acting_for` is whatever the client
  says;
- the tool's images match `aggregate_images`, an allow list of image
  namespaces (default: empty, so no aggregates even when enabled; for
  example, public BioContainers): names of private images can identify a
  person or group, and that such an image ran is itself information.

Aggregates use **CPU values only**, from checked executors: memory values
aren't checked by proTES, so any owner could steer the memory advice of
others (see [Integrity](#integrity)).

Each owner contributes one value per tool (the 95th percentile of their
own checked samples). The aggregate is a trimmed median: the highest and
lowest fifth of the owners' values are left out before the median is
taken. The advice from aggregates is rounded to whole cores, and the
count of owners is never shown.

Layout (no expiring counters, which keep the expiry of their first write):

- **Slots:** per tool, `aggregate_slots` slots (default 100, well above the
  minimum). An owner's slot is found from the keyed hash of the owner (as
  stored, without `acting_for`), modulo the number of slots, probing the
  following slots while a slot holds another owner's live value (at most
  `aggregate_slots` probes; an owner who finds none isn't counted).
- **Values:** each slot value holds the owner's keyed hash, their value
  and the time it was written; writing it with `set` renews its expiry
  (`retention`). An owner's slot number is kept in a per-owner entry
  written with `set` too, renewed with the value. Each write of an owner
  first reads the slot: if two owners claimed the same empty slot at the
  same moment and the other one's value is there now, the owner probes
  again. A lost value thus comes back with the owner's next event; until
  then, the aggregate counts one owner less, which can only withhold it.
- **Counting:** at refresh, owners are counted from the slot values that
  stay live for at least `aggregate_refresh` (written within `retention`
  minus `aggregate_refresh`), deduplicated by the owner hash they hold,
  never by counting slots. The aggregate entry itself expires after
  `aggregate_refresh`, so it is never served after the values it was
  computed from have expired, and is withheld until the next refresh.
- **Refresh:** FOCA has no periodic hook and the store can't list keys, so
  aggregates are refreshed lazily, in the event hook (off the request
  path), by the first event of the tool after `aggregate_refresh` (default
  24 hours): an `increment` with `limit=1` and a time to live of
  `aggregate_refresh` on a per-tool key lets one caller win, also across
  replicas. It reads at most `aggregate_slots` entries within the hook's
  timeout; a refresh that runs out of time writes no aggregate (the
  previous one expires). Creating a task reads only the stored aggregate.

### Who can learn what

| Who | Owner scope | With aggregates |
| --- | --- | --- |
| Owner of the task | advice from their own tasks | also advice per allow-listed tool, rounded to whole cores |
| Other users | nothing | the same rounded advice for allow-listed tools, when they run them |
| Gateway operator | keyed hashes and numbers in the store (nothing that proTES' database doesn't already hold about the tasks themselves); with the store's key secret, hashes can be linked to owners | the same |
| TES backends and their operators | nothing: the plugin adds nothing to forwarded tasks | the same |
| Service client acting for users | advice per pair of client and user, in the provenance of the tasks it owns | the same |
| Service client naming no user | nothing by default; with `client_scope: client`, advice from all its tasks | the same |

**Residual risks of aggregates:**

- **Differencing:** a user who knows when someone else ran an allow-listed
  tool could compare the advice before and after a refresh.
- **Several accounts:** a person with several accounts in the gateway's
  user base can add owners of their own with chosen values. The owner
  minimum, the trimming and the rounding make the advice coarse, but with
  enough accounts they could narrow down another owner's value, or push
  real owners out of the slots.

None of these can be ruled out. That is why aggregates are off by default,
limited to allow-listed public tools and to CPU, and should only be enabled
where accounts are vetted.

### Integrity

Measured values reported by tasks aren't verified: anyone can write what
they like from inside a container. proTES checks CPU and wall time for
plausibility, but not memory, OOM kills or exit codes. In owner scope, an
owner can mislead only themselves. In aggregates, only checked CPU values
count, one value per owner, trimmed; skewing them takes many accounts. The
advice names its basis (own tasks or aggregate), and it never changes
tasks.

Aggregates go against three rules of proTES today: plugins "must not
serve what they learn from events to anyone else" (plugins page,
"Finished tasks"); measured values are task details, for the owner only
(configuration page, "Measured usage"); and measured values are advice for
the owner, never for comparisons between users (API page, "Usage of a
task"). Aggregated advice compares no users and serves only rounded,
trimmed values over at least 10 owners, but it does use one user's values
in advice for another. So aggregates need proTES to change these rules for
anonymous aggregates with such minimums before they are built; until
then, only the owner scope can be built.

### The annotation is personal data

Advice drawn from an owner's own tasks is data about that owner. proTES
says that plugins must not annotate personal data (its operations page,
"Task provenance"); the provenance is served to the task's owner only and
deleted with the task. The annotation is therefore kept minimal: the
advised values and their basis, no sample counts. It is stored with the
task, so it lasts as long as the task, not only `retention`; the plugin
lists it in its `data_stored`. Before the plugin is built, proTES' rule
needs to say whether such owner-only annotations, derived from the owner's
own tasks, are allowed (in the same proTES change as above).

## Advice

Rules, with their defaults (all of them settings):

- **At least `min_samples` samples** (default 5) of the owner, or an
  aggregate that may be served; otherwise no advice.
- **CPU:** advised cores = the 95th percentile of the cores used, times
  `headroom` (default 1.25), rounded up, at least 1. Advised only if it is
  at least one core below the request.
- **Memory** (own samples only): advised memory = the 95th percentile of
  the memory peak, times `headroom`, rounded up to 0.5 GB. Advised only if
  the request is at least 1.5 times as much and at least 1 GB more. The
  cgroup's peak includes the page cache, so it overstates the need: the
  advice errs on the safe side.
- **Memory ran out** (OOM kills) in a recent own sample: the advice is to
  request more (twice the request, or the peak times `headroom` if larger);
  advice to request less memory is withheld while such a sample is among
  the recent ones.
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
for example `{"cpu_cores": 2, "ram_gb": 4, "basis": "owner"}`, or a reason
code if there is none (for example, `few_samples`). The provenance is
served to the task's owner only (`GET /tasks/{id}/provenance`). A gateway
or engine that passes task provenance to its run's owner passes the advice
on with it.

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
But FOCA lets only the app write gateway tags today (its engine refuses
plugin changes under the prefix), so this needs a FOCA feature first (for
example, gateway tags taken from an allow-listed annotation of a plugin,
written by the app with the creation tags, within FOCA's size limit),
then a proTES release that uses it. The first version of the plugin
records the annotation only.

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
| Less memory | no | yes (own samples) |
| More memory after it ran out | no (the event has no exit codes) | yes (OOM kills) |
| Disk | no | no (nothing measures disk space) |
| Savings estimate | for the core-count rule | yes |

## Settings

Admin settings (`Config`): `min_samples` (5), `samples` (20), `headroom`
(1.25), `retention` (30 days), `pending_ttl` (7 days), `max_new_keys` (50
per `retention`), `max_pending` (1000), `client_scope` (`none`), `aggregate` (`false`),
the aggregate task minimum (5), `min_aggregate_owners` (10), `aggregate_images`
(empty), `aggregate_slots` (100), `aggregate_refresh` (24 hours), `interpreters` (see [The tool key](#the-tool-key)). No
client parameters: an owner who wants no advice uses a pipeline or preset
without the plugin.

## Tests planned

- **Unit tests:** the tool key (tags and digests, `command[0]`, several
  executors, no arguments in the key); samples from events (each state,
  with and without `measured`, checked and unchecked executors, exit code
  137 without OOM kills); deduplication (the same event twice gives one
  sample); slots and summaries; the limits on new keys and pending
  entries; cores used capped and tiny wall times skipped; each rule,
  including memory that ran out and the core-count rule.
- **Privacy tests:** one owner's samples never appear in another's advice;
  pairs of client and user are kept apart; tasks of service clients without
  `acting_for` give no samples by default; aggregates are withheld below
  either minimum; owners are counted by `user_id`, so a client naming many
  users counts once; an owner with many tasks counts once; memory never
  enters aggregates; tools outside `aggregate_images` are never aggregated;
  trimming, rounding and the refresh lock; owners counted from live values
  after some expired, and an owner who keeps writing counted once.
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
