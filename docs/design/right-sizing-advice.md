# Design: right-sizing advice

A TES gateway sees what every task requested and, once it finished, how
long it ran and, where measured, what it used. The plugin
[`tes.advice.resources`](https://github.com/elixir-cloud-aai/foca-plugins/tree/dev/plugins/tes/advice/resources)
turns this into advice for the owner of a new task: how many CPU cores and how
much memory the owner's earlier tasks of the same tool needed. This note
explains the choices behind it; its README says how it behaves and how to set
it up.

Advice comes from the owner's own tasks only. Advice from tasks of other users
isn't built: it stays [an option for later](#a-later-option-aggregates).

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
| `user_id` | tasks without owner don't count; the scope itself comes from the caller (see [Scopes](#scopes)) |
| `state` | which tasks count (see [Statistics](#statistics)) |
| `run_seconds` | run time, for the allocation-only rule |
| `end_time` | which samples are the latest, and when they age out |
| `resources` | requested `cpu_cores` and `ram_gb` |
| `measured` | what the task used (see [Measured usage](#measured-usage)) |

The event carries no images, commands or tags of the task (only, for images
in trusted namespaces, the tool of execution reports). So the plugin learns
the tool itself.

### The tool key

In the `request` phase, the plugin computes a **tool key** from the task as
its owner sent it (FOCA's `ctx.original`, without the changes of other
plugins): per executor, in order, the image reference as given (with its tag
or digest) and the last path component of `command[0]` (for example,
`samtools`); if that is an interpreter of the setting `interpreters`, also the
last path component of the script, so that different scripts run by one
interpreter don't share advice. The script is the first argument that is
neither an option nor the value of one (`bash -euo pipefail run.sh`); with an
option that the plugin doesn't know there is no tool key, as the next argument
may be its value. Names
longer than 4096 characters are refused, and matching takes linear time, as
clients choose the command. No other
arguments go into the key, and the key is only ever stored as a keyed hash.

Programs that start another one (`env`, `timeout`, `conda` and so on, a list in
the code) give no tool key either: the plugin doesn't parse their arguments, and
the program alone would mix all tools that it starts.

Tasks with inline code (`sh -c "..."`, `python -c "..."`) have no tool key, and
get no advice: the code differs with each file name, so its hash would hardly
ever match, but use up the owner's tool keys; and the interpreter alone would
mix all tools that it runs.

It also derives the task's **scope** (see [Scopes](#scopes)) from the
caller (FOCA's `Principal`): issuer, subject type and subject of the owner (so
that equal subjects of different issuers stay apart) and, for
service clients, `acting_for`. In the `response` phase, once a backend
accepted the task, it stores keyed hashes of scope and tool key, and of the
owner (`store.key_for()`: no identifiers in clear, and small whatever the
number of executors), under the gateway's task identifier (`ctx.task_id`), with
a time to live (`pending_ttl`, by default 7 days). The event hook takes the
scope from this pending entry.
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

As the plugin reads the task as sent, plugins that add executors (for example,
`tes.metrics.usage`, whose collector becomes `command[0]`) don't change the
key, wherever they are in the pipeline. An owner can send a task that the
collector wraps already, though: the gateway serves it that way, or it came
through another gateway. If such a task has exactly the form that
`tes.metrics.usage` writes, the key comes from the commands after the
collector's, without the executors that it added; anything else with a command of the
collector has no key, as clients choose the commands, and a guess could mix
tools. Client tags such as `biotools_id` are
optional and set by clients; they don't go into the key.

### Measured usage

proTES records the usage that tasks report next to its allocation-based
estimate (`measured`, contract `usage.v1`,
[elixir-cloud-aai/protes#633](https://github.com/elixir-cloud-aai/protes/issues/633)),
for tasks wrapped by `tes.metrics.usage` or measured by their backend. The
task-finished event has it as `measured` since
[elixir-cloud-aai/protes#676](https://github.com/elixir-cloud-aai/protes/pull/676)
(merged after proTES 0.12.0, in no release when this was written): of the
record `source` and `complete` and, per executor, `executor`, `checked`,
`method`, `exit_code`, `wall_seconds`, `cpu_seconds`, `memory_peak_bytes`,
`max_rss_bytes` and `oom_kills`, each only if proTES kept it. None of this is an
input, a command or a log of the task.

What proTES checks: wall time and CPU time against the TES instance's
logs and the requested cores, and drops values that fail. `checked: true`
means both checks could be made; `checked: false` means not both could
(no requested cores, or no known start). Memory values, OOM kills and
exit codes aren't checked at all.
So the plugin uses CPU values only from executors with `checked: true`,
and memory values as the owner reported them (see
[Integrity](#integrity)). Of a task with `complete: false`, or with an executor
without a value, the largest use may be missing, so its usage isn't used at all.

Alternatives, not taken:

- The plugin defines `on_stage_finished` and reads the marker lines
  itself: it would repeat proTES' strict parser and plausibility checks,
  and give every task stages.
- The plugin reads `GET /tasks/{id}/usage`: only the owner may, and the
  event has no token of the owner.

With events of earlier releases, which lack the field, and for tasks that
weren't measured, the plugin works with allocation data only (see [What
works with which data](#what-works-with-which-data)).

## Statistics

Each finished task gives one **sample**:

- from the event: requested cores and memory, run time, state;
- from `measured`, if present: the cores used, per checked executor
  `cpu_seconds / wall_seconds`, the largest over the executors, capped at
  the requested cores times 1.1 (proTES bounds CPU time by the span in the
  TES instance's logs, not by the reported wall time), and skipping
  executors that report less than one second of wall time; the memory
  peak, the largest `memory_peak_bytes` (not `max_rss_bytes`, which is that of
  the largest process only); whether the memory ran out
  (`oom_kills` above 0; exit code 137 alone isn't enough, as any `SIGKILL`
  gives it, for example a time limit of the backend).

Only `COMPLETE` tasks count towards lower requests. `EXECUTOR_ERROR` tasks
count as evidence that memory ran out. Often nothing says so: under
Kubernetes' defaults, an OOM kill also ends the collector, and events of earlier
releases have no usage at all. So a task that failed for an unknown reason is a
suspect as long as no task of the tool completed with as little memory: the
plugin never advises as little as it had. Otherwise an owner who follows too
low an advice, and whose task fails, would get the same advice again. Of such
tasks, the last one of each of the five largest amounts of memory is kept, on
top of the other samples: which of them matter changes when a task completes
with less memory. A task whose memory ran out joins them once it is no longer among
the last samples. No advice names an amount at or below the largest of them that
no completed task got by with. `CANCELED`, `PREEMPTED` and
`SYSTEM_ERROR` tasks are left out: they say nothing about what the tool needs.

The plugin store (FOCA's, kept in proTES' database) has `get`, `set`,
`delete` and atomic `increment`, but no compare-and-set and no listing of
keys. So:

- **Samples:** one entry per scope and tool key holds up to `samples` samples
  (20 by default, at most 33, so that the entry fits FOCA's default
  `max_entry_size` of 4 KiB), each with the start of a keyed hash of its task
  and the task's end: those of the tasks that ended last, whatever the order in
  which events arrive. Creating a task costs one `get`, one `increment` and one
  `set`; a finished task two `get`, one `set` and one `delete`, and an
  `increment` when its tool counts towards the owner's limit. Separate entries per sample and a
  precomputed summary would need a call per sample in the event hook, and
  lose as much if two events come at the same moment.
- **Deduplication:** events may come more than once; a task that is already
  among the samples is skipped. Only after the sample is written does the
  hook delete the task's pending entry, so a hook that fails in between
  leaves the pending entry for a redelivered event.
- **Ageing:** an entry expires `retention` after the end of its latest task,
  and each sample is left out once its task ended longer than `retention` ago.
  Such a sample is deleted when the next one is written, or with the entry, so
  at the latest twice `retention` after its task's end. Entries of their own for
  samples would expire exactly, but see above.
- **Order:** proTES runs the `response` phase before it starts to track the
  task, so the pending entry exists before the event comes.
- **Failures:** the store can't undo an `increment`, so if the write after it
  fails, the task or tool still counts towards the owner's limit.
- **Time:** FOCA ends each store call at the deadline of the hook
  (`plugins.defaults.timeout`, 10 seconds by default), so a stalled database
  delays a request at most that long per phase.
- **Concurrency:** of two events of the same entry at the same moment, one
  sample may be lost, and a new tool key may count twice. If the lost sample had
  the largest need, advice may be too low until another such task finishes. That
  is accepted, as the store can't prevent it, and advice is never applied by
  itself; the README states it.
- **Limits per owner,** so that one owner can't fill the plugin's
  namespace (FOCA's `max_namespace_size`, 16 MiB by default) for everyone:
  at most `max_new_keys` tool keys per `retention` window (default 50),
  counted in the event hook when a key gets its first sample (`command[0]` is
  free text, so a daily limit wouldn't do), and again with the first sample after
  each `retention`: samples extend the entry, so keys in use would else add up
  without limit; and at most `max_pending` pending entries per `pending_ttl`
  window (default 1000, finished tasks included; tasks beyond it get no sample). Both count per owner as proTES stores it, not per user that a client
  names, as such names are the client's word. As the windows are fixed, entries
  of one window can still be live in the next, so one owner holds at most three
  times as many tool keys and twice as many pending entries, about 1 MB: the
  default namespace serves about 15 such owners, and operators size it for the owners they expect.
- **Errors:** store errors in the phases `request` (which only reads) and
  `response` (for example, a full namespace) are recorded as annotations, never
  raised; in the event hook,
  which gets no context, they are logged (proTES logs them without the
  event) and the task gives no sample.
- **Keys** are made with `store.key_for()`; every entry expires after
  `retention` or `pending_ttl`, at most the store's `max_ttl` for the plugin.
  `key_for()` hashes with the store's key secret only if the operator set one
  (`key_secret`, optional in FOCA); without it, the keys are plain hashes, and
  anyone who can read the database can confirm that a given user ran a given
  public tool. proTES refuses to start without a secret if a plugin with the
  hook declares stored data, as this one does; at other gateways, the plugin
  stores nothing then (`key_for()` marks keyed hashes with the prefix `hk:`).
  It stores nothing either unless the store is shared by all processes, as
  another one learns from finished tasks than the one that advises.

## Privacy

### Scopes

Statistics are kept per owner, and advice for an owner draws only on that
owner's own tasks. Two cases need care:

- **Service clients acting for users:** for tasks of a service client that
  named the user it acts for (`acting_for`), statistics are kept per pair
  of client and user, so that advice for one user never draws on another
  user's tasks of the same client.
- **Service clients that name no user:** a client (for example, a WES
  gateway) that creates tasks for many users without naming them owns all
  of them, with `acting_for` empty. Statistics of that client would mix its
  users' tasks, and a client that hands task provenance on to the user of
  a run would pass advice drawn from other users' tasks to that user. So
  such tasks give no samples and get no advice, unless the operator lists the
  client in `single_user_clients`, by issuer and client ID. proTES' rules allow
  that only if the operator knows that the client serves a single user. That
  the client doesn't pass the provenance on isn't enough; and as it is a
  statement about one client, it is a list, not a switch for all clients.

Tasks without owner give no samples.

### Who can learn what

| Who | What |
| --- | --- |
| Owner of the task | advice from their own tasks |
| Other users | nothing |
| Gateway operator | keyed hashes and numbers in the store (nothing that proTES' database doesn't already hold about the tasks themselves); with the store's key secret, hashes can be linked to owners |
| TES backends and their operators | nothing: the plugin adds nothing to forwarded tasks |
| Service client acting for users | advice per pair of client and user, in the provenance of the tasks it owns |
| Service client naming no user | nothing; if listed in `single_user_clients`, advice from all its tasks |

### Integrity

Measured values reported by tasks aren't verified: anyone can write what
they like from inside a container. proTES checks CPU and wall time for
plausibility, but not memory, OOM kills or exit codes. As tasks count for their
owner only, an owner can mislead only themselves. The advice names its basis
(measured usage, run times, or memory that ran out), and it never changes tasks.

### The annotation is personal data

Advice drawn from an owner's own tasks is data about that owner. proTES says
that plugins must not annotate personal data, with one exception since
[elixir-cloud-aai/protes#676](https://github.com/elixir-cloud-aai/protes/pull/676)
("Personal data in annotations" on its operations page): data derived only from
earlier tasks of the same owner, and, for service clients, of the same named
user. Releases up to 0.12.0 have no such exception, so the README names them as
working, but not as allowed by proTES' rules. The provenance is served to the task's owner only and deleted with the
task. The annotation is kept minimal, as the exception asks: the advised values
and their basis, no counts, and no values that they come from. It is stored with
the task, so it lasts as long as the task, not only `retention`; the plugin
lists it in its `data_stored`.

These are proTES' rules. Once proTES is a slim gateway, without a database of
its own, they may no longer bind plugins; this plugin keeps them as its
defaults then, and anything wider stays an opt-in.

## Advice

Rules, with their defaults (`min_samples` and `headroom` are settings, the
others constants of the code):

- **At least `min_samples` samples** (default 5) of completed tasks for advice
  to request less, of those that had at least as many cores as the new task
  requests: a task can't use more cores than it gets, and may need less memory
  with fewer.
- **The largest known need counts,** not a percentile: one key can cover steps
  of different size (for example, subcommands), and a rare large one would fail
  with what suits the others. So one unusual task keeps the advice high until it
  ages out, which wastes resources but no run. Tasks with fewer cores than
  requested, and failed ones, count for the largest need, too, but not towards
  `min_samples`. Of the failed tasks, the one with the largest memory peak and
  the one with the most cores used are kept on top of the samples: they may have
  failed for any reason, for example a full disk. Needs of other tasks that
  are no longer among the samples are forgotten; the README says so.
- **CPU:** advised cores = the most cores used, times
  `headroom` (default 1.25), rounded up, at least 1. Advised only if it is
  at least one core below the request.
- **Memory:** advised memory = the largest
  memory peak, times `headroom`, rounded up to 0.5 GB. Advised only if
  the request is at least 1.5 times as much and at least 1 GB more. The
  cgroup's peak includes the page cache, so it overstates the need: the
  advice errs on the safe side.
- **Memory ran out** (OOM kills) in a recent sample: the advice is to
  request more: twice what that task had, or the largest peak of it and of all completed tasks
  times `headroom` if larger; one sample is enough. It is not given if the new request is above
  what that task had already, or it would grow with each request. Tasks with
  more memory than requested, and than `min_samples` tasks completed with, are
  left out: one unusually large task, or another step that counts
  as the same tool, mustn't drive up small requests that work. Advice to
  request less memory is withheld while such a sample is among the recent ones.
  If advice is withheld because of failed tasks, the reason says so
  (`failed_tasks`), also next to advice on cores: otherwise the owner would
  take it that the request fits.
- **Allocation only:** if the owner ran the tool with different core
  counts (each at least `min_samples` times) and the median run time with
  more cores is less than 20% shorter, the advice is the smaller count.
  This needs no measured usage, but only applies where requests varied; it is
  used only where there are too few samples with measured usage, and never
  names fewer cores than a known task used.

The plugin doesn't annotate how much a changed request would save: with the
difference in cores, that would give the run times of earlier tasks, and the
provenance should hold the result only, not the values that it comes from.

## Delivery

**Provenance annotation, always.** The plugin records the advice with
`ctx.record()` in the `request` phase, as a few small annotations (FOCA's hold
scalars only), for example `{"advice": "given", "cpu_cores": 2, "cpu_basis":
"usage"}`, or a reason code if there is none (for example, `few_samples`).
The provenance is served to the task's owner only (`GET /tasks/{id}/provenance`). A gateway
or engine that passes task provenance to its run's owner passes the advice
on with it.

**Response headers: no.** A header reaches only the client that created
the task, at that moment. The workflow engines and clients that create TES
tasks don't show or keep response headers, and the header would say
nothing that the provenance doesn't.

**TES tags relayed to backends: no.** Tags of the task reach the TES
backend and its operator, are stored with the task, and are copied when
clients submit fetched tasks again. Advice drawn from the owner's history
would leak to backends. (Execution reports export only
allow-listed tag names, so the tag would stay out of them, but not out of
the backends.)

**A gateway tag: yes, once FOCA allows it.** Gateway tags (prefix
`gateway.` by default) are served with the task in `GET /tasks/{id}` and
`GET /tasks` (views `BASIC` and `FULL`), to the owner only, and FOCA strips
them from tasks relayed to backends. An owner-only tag `gateway.advice`
(for example, `cpu_cores=2;ram_gb=4`) would make the advice
visible through the TES API itself: any TES client that shows a task
(command-line clients, portals) shows it, without the proTES-specific
provenance endpoint. That reaches the same audience as the provenance,
more easily, and adds no exposure, which makes it worth the extra work.
But FOCA lets only the app write gateway tags today (its engine refuses
plugin changes under the prefix), so this needs a FOCA feature first (for
example, gateway tags taken from an allow-listed annotation of a plugin,
written by the app with the creation tags, within FOCA's size limit),
then a proTES release that uses it. Until then, the plugin records the
annotations only.

## The API-neutral part and the TES plugin

Gateway plugins are designed for reuse: an API-neutral part and a part for
one API.

- **API-neutral modules** of the plugin's package: `stats.py` (samples and
  their entries in the store) and `advice.py` (the rules). They use only the
  fields of the task-finished event, which proTES keeps free of TES specifics so
  that it can serve other gateways (for example, a WES gateway, whose runs are
  its tasks), and a key.
- **TES plugin** `tes.advice.resources`: the tool key from TES executors
  (`tool.py`), the hooks, the scope and the annotations.

No generic plugin for now: only proTES sends task-finished events. A
plugin for another API would copy the two modules, as the repository's
shared modules are copied (and checked by `tests/test_shared_modules.py`).

## What works with which data

| Advice | Allocation data only | With measured usage |
| --- | --- | --- |
| Fewer cores | only where the owner's requests varied (run times per core count) | yes |
| Less memory | no | yes |
| More memory after it ran out | no | yes (OOM kills), where the backend lets the measurement survive one |
| Disk | no | no (nothing measures disk space) |

## Settings

Admin settings (`Config`): `min_samples` (5), `samples` (20), `headroom`
(1.25), `retention` (30 days), `pending_ttl` (7 days), `max_new_keys` (50
per `retention`), `max_pending` (1000), `single_user_clients` (none) and
`interpreters` (see [The tool key](#the-tool-key)). No client parameters: an
owner who wants no advice uses a pipeline or preset without the plugin.

## A later option: aggregates

Statistics per tool over all users could advise owners who haven't run a tool
often enough. They are left out, without a setting or code: advice for one user
would then come from other users' tasks, which proTES forbids for
annotations, "not even as totals or averages over several users", and for
measured values. If that is taken up again, this is what was worked out:

- Off by default, and only for images of an allow list of public namespaces:
  names of private images, and that such an image ran, can identify a person or
  group.
- Only above minimum numbers of tasks **and** of owners (for example, 5 and
  10), counted by owner, never by `acting_for`. Each owner contributes one value,
  and the aggregate is a trimmed median, rounded to whole cores.
- CPU values only: proTES doesn't check memory values, so any owner could steer
  the memory advice of others.
- Two risks remain: a user who knows when someone else ran a tool can compare
  the advice before and after; and a person with several accounts can narrow
  down another owner's value.

## Not in this version

- Lowering requests by itself.
- Advice from tasks of other users (see [above](#a-later-option-aggregates)).
- Disk.
- Statistics per backend (machines differ; the advice is per tool).
- The gateway tag (needs FOCA, see [Delivery](#delivery)).
- Plugins for other APIs (WES).
