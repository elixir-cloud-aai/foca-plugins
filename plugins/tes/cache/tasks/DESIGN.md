# Design of `tes.cache.tasks`

A job cache at a TES gateway, scoped to each task's owner, that
recognises a task's inputs by a hash of their bytes. This version
(phase 1) only **counts** the tasks that could have been copied; it
doesn't stop or copy any. This note explains the choices behind the
plugin; the README describes what it does and how to configure it. The
model was agreed in
[#133](https://github.com/elixir-cloud-aai/foca-plugins/issues/133) and
[#139](https://github.com/elixir-cloud-aai/foca-plugins/issues/139).

## Goal and scope

Workflow engines cache within their own runs (Nextflow's `-resume`,
Cromwell's call caching, Snakemake's between-workflow cache); Galaxy reuses
equivalent jobs of one instance (its job cache: tool ID and version,
parameters, inputs, output state). A TES gateway sees the tasks of all runs
and all engines of an owner, so it can recognise repeats across runs and
engines: re-runs of a workflow, a workflow started anew after a failure,
the same step in two workflows.

The plugin compares tasks **of the same owner only**. Owners never learn
anything about other owners' tasks through the cache: a shared cache would
leak them (whether someone ran a task with given inputs is itself
information) and would make one owner's results depend on another's.

An earlier version recognised inputs by their addresses (`immutable_urls`,
`ETag`s, lineage of output URLs recorded by the gateway) and copied earlier
outputs. Addresses prove little, and clients that give every task its own
expiring URLs (most workflow engines) got no hits. So the gateway now lets
the TES service hash the bytes, and compares the hashes; it never reads the
files, and needs no storage credentials.

## Two keys: pre-key and input hash

A task could have been copied if an earlier task of the same owner had

1. the same **pre-key**: a SHA-256 of the canonical JSON (sorted keys,
   compact) of what the gateway sees and what determines the outputs,
   plus the backend and the step's version and image; and
2. the same **input hash**: what the hash step printed for the bytes of
   all inputs, as the user's command sees them.

| Part of the pre-key | In it | Why |
| --- | --- | --- |
| executors | `image`, `command`, `workdir`, `env`, `stdin`, `stdout`, `stderr`, `ignore_error`, in order | what runs |
| inputs | `path`, `type`, and the SHA-256 of inline `content`, sorted by path | where the inputs lie; their bytes are in the input hash |
| outputs | `path`, `type`, `path_prefix`, sorted by path | what it produces, where |
| volumes | sorted | part of the file system |
| backend | its identifier | the hash is the backend's word (see "Trust") |
| step | version and image | another step may hash otherwise |
| input URLs, output URLs | no | they change per run; the bytes count, not the address |
| resources | no | they change speed, not results (as in Galaxy, Cromwell, Snakemake) |
| name, description, tags | no | they don't change results |

A version number in the pre-key lets later versions change it without
false repeats.

Images are inputs too, and tags move (`:dev`, `:main`, `:3`, and also
tags that are immutable only by convention), so by default only images
pinned by a well-formed digest are cached; a malformed digest is never
accepted. Operators whose registries never move tags may turn
`require_image_digest` off: then only images of `mutable_image_tags`
(default `latest`, also images without tag) are refused.

What is never cached: tasks without outputs (nothing could be
copied), tasks without any input with an address (only
inline inputs, as in download tasks whose command holds a URL: what is
behind it may change), tasks with streamed inputs (reading may use them
up), tasks that declare network use (`cache.network`), tasks of callers
that opted out (`cache.mode=off`), and tasks with a path at a reserved
location (below).

## The hash step

The gateway adds the **hash step** (README, "Hash step") as the first
executor of the tasks that can be cached, at the backends that the
operator lists. It runs after the TES service downloaded the inputs and
before the user's command, and prints one line with one hash of all
inputs, and the task's nonce. The step always exits with 0, so the user's
command always runs. The task that the gateway stores, and its owner
sees, stays without the step: the plugin adds it per attempt, in the
`forward` phase, after proTES stored the owner's task.

**Reserved paths.** TES mounts a task's inputs, outputs and volumes into
every executor, the step's too. A task with a path at or below
`/.tes-cache` (the step's request file), `/usr`, `/lib`, `/lib64`, `/bin`,
`/sbin` or `/etc` (the step's program, interpreter and libraries) could
make the step print a hash of its choice, so it gets no step (a security
decision of 18 Dec 2026, recorded in #139). Paths are normalized first
(dot segments, repeated and trailing slashes), paths above a reserved one
(`/`) and paths that aren't absolute count too, and a wildcard output
counts by the directory before its first wildcard. Only the task's owner
could abuse such a path, against their own entries, so what remains is
accepted (README, "Trust assumptions").

**Memory.** The step runs with the task's memory, and its memory grows
with the files and directories it lists (about 1.5 KiB per entry with
paths of 500 bytes). It can't stop the task from being killed when it runs
out, so the plugin derives the step's `max_entries` from the task's
`resources.ram_gb` (or the backend's `default_ram_gb`):
`step_memory_share` of it, less 32 MiB for the interpreter, divided by
`step_entry_bytes`, capped at the step's ceiling of 1000000. If that
leaves fewer entries than the task has inputs, the task gets no step;
otherwise inputs with more files than fit are skipped by the step
(`skip=count`), and the task isn't counted. A task without memory request
at a backend without `default_ram_gb` gets no step.

**Size.** The step adds an executor and an inline input of a few hundred
bytes per input path. proTES limits inline content (128 KiB per input) and
TESK keeps a task in a Kubernetes annotation (256 KiB per job); the
per-backend `max_task_bytes` keeps tasks with the step below that.

## Reading the result: finished stages

FOCA's plugin API has no phase after a task finished (`response` runs
when a backend accepted it). proTES calls a hook of its plugins, which
FOCA doesn't define, when a stage of a task finished at its backend
([proTES#613](https://github.com/elixir-cloud-aai/proTES/issues/613)):
`on_stage_finished(event, store)`, with the owner's task, the finished
remote task (view `FULL` if proTES got it), the backend's URL and the
stage. The plugin answers with the executor logs that the owner sees (all
but the step's), or with a next stage (below). proTES may call the hook
more than once for a stage, so the plugin counts a task only once: it
marks the task first, then adds to the counters (a counter lost on a
store error is lost, never doubled).

The plugin knows a task has its step by the record it stored under the
gateway's task identifier in the `forward` phase (nonce, backend URL,
image, entry key, mode), and checks that the finished task ran at that
backend and begins with that image. If the backend lists no executors, only
the step's line in the first log proves the step: a record may be left of a
refused attempt whose task then ran without the step, and running the owner's
command twice would be worse than no rerun. Records are stored before the task is
sent, so the hook never misses a step that was sent; a record the store
can't keep means no step. If the record is lost or can't be read when the
task finishes, the plugin neither counts the task nor runs it again: an
accepted limit. It then still recognises the step by its command and the
additional executor, only to hide its log.

Without the view `FULL`, proTES shows no executor logs that no plugin
names, as it can't know which ones a plugin would hide. So the plugin names
all logs of tasks without the step then; with the view `FULL`, it leaves the
answer to other plugins.

The line is read only from the step's own log, the first executor's, so a
user's command can't print a line that counts. The nonce only ties the line
to this run of the task: it is no secret, as the user's command can read the
request file. Standard output and error of the step's log are both
searched, as TES services may mix them, and all lines with the nonce must
agree.

## The safety rule

A step that can't start (an image that can't be pulled, a node without
it) must never cost the user their task. If a task with the step failed
(`EXECUTOR_ERROR`, `SYSTEM_ERROR`) and nothing proves that the user's
command started (an exit code, start or end time, or output of an
executor after the step's, in any task log), the plugin asks proTES to
run the owner's task once more without the step, at the same backend
(next stage `normal`). If proTES calls the hook again for the same stage, the
plugin asks again: proTES sends one next stage per finished stage (it marks
the stage as being sent in one atomic update), and a mark of the plugin's own
would lose the rerun if the worker is lost before it sends it. A command that
started but left no such proof
then runs twice, as when an engine retries a failed task; tasks that
declare network use get no step. That the step finished isn't taken as proof
(#139 asks for proof of the user's command): what failed afterwards may
still be due to the step, such as its time. `CANCELED` and `PREEMPTED` tasks aren't
run again: someone ended them on purpose, or the backend will.

proTES runs the `forward` phase of the task's pipeline for the rerun
([proTES#661](https://github.com/elixir-cloud-aai/proTES/pull/661)), so it
has the changes that other plugins make there (for example,
`tes.data.placement` mapping URLs into the owner's directories); this
plugin adds nothing in later stages (`ctx.stage`). proTES keeps a snapshot
for it with the plugins' states, and refuses states that hold signed URLs,
which commands may contain, or that are large. A task without a snapshot
gets no rerun, so the plugin keeps nothing of the task in its state: it
computes the pre-key in the `forward` phase.

A backend that **refuses** the task with the step gets it once more without
the step. The plugin asks FOCA for that when it adds the step
(`ctx.retry_on_refusal()`,
[foca#874](https://github.com/elixir-cloud-aai/foca/issues/874)). FOCA then
builds the request to the same backend anew and runs the `forward` phase
again, so other plugins' changes are made again, and this plugin leaves the
step out (`ctx.refusal_retry`) and removes its record. FOCA can't tell why a
backend refused a task: any refusal of a task with the step for a reason in
`plugins.defaults.refusal_retry_reasons` (by default 400, 413 and 422) is
retried, once, which costs one request if the step wasn't the cause. An
answer that leaves open whether the backend has the task, such as most
server errors, is never retried. TES services that answer too large tasks
that way are why `max_task_bytes` stays.

Both need FOCA 0.25 and the first proTES release after 0.11.0. On older
ones, a refused task would fail and a rerun would lack the changes of other
plugins, so the plugin requires FOCA 0.25, which proTES 0.11.0 excludes.

## Counting

For each task whose step printed a hash after the user's command
started, the plugin reads the entry of the task's owner and pre-key: up
to `entry_tasks` items (input hash, task identifier, run
time, core-seconds, date), newest first. If an item has the same hash and
another task identifier, the task is a **repeat**: it could have been
copied. Unless the caller asked for `cache.mode=refresh`, the plugin adds
the run time of its user's executors (first start to last end) and that
time multiplied by its requested CPU cores to the day's counters, and logs
the repeat at level `INFO` (task identifier and numbers only). Tasks that
completed become the newest item of their entry; an item with the same
hash is replaced, so a refresh renews it.

The counters are kept per day (UTC) in the plugin's store, for all owners
together (`report:<YYYY-MM-DD>:<counter>`, README "Report"), with the
store's `max_ttl`. They hold no personal data, so they can be read
without the owners' keys; the provenance records of the gateway hold,
per task, whether it got the step (`cache: hashed`) or why not.

Core-seconds are allocation-based estimates: requested cores times run
time, as the gateway's footprints. They are a lower bound of what a cache
would save: a tool that writes a date into its output makes the next
step's inputs differ, where a copy would have kept the bytes.

## Owner scoping

The owner is the caller as FOCA identifies it: issuer, subject type,
subject and the user a service client acts for (`Principal.acting_for`).
All four go into the entry's store key (`ctx.store.key_for()`, hashed,
HMACs if the operator sets a key secret), so that two owners never share
an entry, also when a service client acts for several users. Callers
without subject or subject type are not cached.

That only holds if the gateway names the user in `Principal.acting_for`.
proTES does after version 0.10.0
([proTES#605](https://github.com/elixir-cloud-aai/proTES/pull/605)).
`acting_for` only separates entries, and never grants access. A service
client that names no user may serve many users: the plugin skips such
clients (`unattributed_client`), unless the operator sets
`cache_unattributed_clients` for clients that act for one user.

## Where entries live

In FOCA's plugin store: the gateway's database when it has one (shared by
processes and replicas), otherwise per process. Per owner and pre-key the
entry, per task its step's record and an atomic mark that it was
counted, each for `cache_ttl`; per day the counters, and per owner
and day a budget: an owner's tasks get the step only up to
`owner_daily_tasks` a day, so that one owner can't fill the store, which
would switch the cache off for all. No task
payloads, task URLs, file names or tokens are stored. Entries are lists
updated by read, change and write: two tasks finishing at the same
moment may lose one item, which costs a later repeat, not a false one.

## Trust

- The TES service hashes the inputs and reports the line: a malicious TES
  service can report any hash, as it can report any result today. The
  backend is part of the pre-key, so tasks are compared only within one
  backend.
- The owner can't forge another owner's counts (entries are per owner),
  and can't reach the step's files through the task (reserved paths);
  what remains is accepted.
- Determinism: a task that reads the network without saying so is counted
  as a repeat although its result may differ; in phase 1 that only makes
  the numbers too high.

## Phase 2 (not decided)

The step stops the task on a known hash (exit code 79), an output step
after the user's command hashes the outputs, and a second task copies the
earlier outputs. The findings below decide what phase 2 may do.

## What TESK and Poiesis allow

A test on local TESK (chart 0.5.1, tesk-api 2.1.1, tesk-core 0.13.0)
and Poiesis (`c506d9d`), default settings
([generic-issues#257](https://github.com/elixir-cloud-aai/generic-issues/issues/257),
17 Dec 2026), confirmed the approach: a first executor that exits with an
error stops the task before the user's command, nothing is uploaded, and
its exit code and log line are kept (20 of 20 times on each). Three
findings change the design.

**1. Poiesis ends every task after 5 minutes.** It runs executors as
init containers, Kubernetes reports such a pod as `Pending` until they
are all done, and Poiesis ends pods that are `Pending` for over 300 s
([`reconcile.py`](https://github.com/JaeAeich/poiesis/blob/c506d9d04510accfc218056d8185fdd18b046963/poiesis/core/reconcile.py#L232-L236)),
with or without the step. This is a bug in Poiesis, which must be fixed
there first.

- The cache adds no step at Poiesis backends until they run a version
  of Poiesis with the fix: operators list a Poiesis backend only then.
  Until then, its tasks run as without the cache and aren't counted.
- Afterwards, Poiesis' own time limit for a task (3600 s by default)
  still counts the step's time. A task that ends within the limit only
  without the step fails with it, after the user's command started, so
  the safety rule doesn't run it again if Poiesis logged the command's
  executor: the user loses the result.
  `max_bytes` bounds the step's work (hashing 5 GB took 26 s on
  Poiesis in the test). Operators of Poiesis backends set the time
  limit with room for the step (Claude's proposal); a step that cuts
  its time from the limit is left open.

**2. A step after the user's command that can't start costs the user's
finished result**, on TESK and Poiesis. `ignore_error` covers a step
that runs and fails, not one that can't start: an image that can't be
pulled (TESK: `EXECUTOR_ERROR` after about 4 minutes; Poiesis:
`SYSTEM_ERROR` after 5), TESK's queue limit (`maxQueueSeconds`, unset
by default) and Poiesis' time limit. The user's command had finished in
each case, so the safety rule doesn't cover it.

- Phase 1 has no step after the user's command and isn't affected.
- A step before it that can't start falls under the safety rule: the
  task runs again without the step, minutes later.
- Phase 2 may only add an output step that can't cost a finished
  result. Using the hash step's image for it avoids a pull where the
  image already lies on the node, but neither the queue nor the time
  limit, nor a pull on another node (TESK runs each executor in a pod
  of its own, which may land elsewhere). Unless that is
  solved, phase 2 has no output step (Claude's proposal): the copy is
  then checked without output hashes (for example, by sizes, with
  clients that refuse to hand out files changed after their task
  ended), which is weaker: a file replaced by another of the same size
  passes, unless the client refuses it. Decided with phase 2.

**3. With TESK's default settings, a stop runs the hash step three
times.** TESK's chart retries a failed executor twice
(`executorRetries: 2`, `EXECUTOR_BACKOFF_LIMIT`), for all executors of
a deployment. A stop is a failed executor, so it is hashed three times
and ends about 25 s later with a small input, more with large ones. A
failing output step would run three times as well.

- Phase 1 doesn't stop tasks: the step exits with 0 and isn't retried
  (unless its pod fails for other reasons, like any executor).
- In phase 2, a stop must not run the step three times. Setting
  `executorRetries: 0` does it, but takes retries from every user's
  command at that backend, so it is the operator's choice. The plugin
  therefore stops tasks only at TESK backends that the operator
  declares as running without retries, and only counts at others
  (Claude's proposal). A step that recognises its own retry (for
  example, by a mark on the task's volume) is untested and left open.

Also from the test:

- TESK reads whole logs into memory for view `FULL`; polled every 0.5 s
  for 4 tasks at a time, its API ran out of memory. The gateway reads
  `FULL` once per task, when it has finished, and limits how many such
  reads run at a time per backend (Claude's proposal). A log that TESK can't
  read comes back empty, without an error: then there is no line, the
  task isn't counted, and, if it failed, the safety rule decides.
- Cost of the two steps for a 1 MB input: about 10 s on TESK (one pod
  each), about 5 s on Poiesis. A stop takes about 50 s on Poiesis, most
  of it Poiesis' own recorder container being killed; a stopped task
  keeps its volume, inputs included (Poiesis: an hour by default; TESK:
  until its pods are deleted, longer with `KEEP_FAILED_PVC`).
- Not tested: Funnel, the live services, OpenShift and restricted Pod
  Security, S3 and FTP, many inputs and size limits (`max_bytes`,
  `max_entries`), GPUs, several nodes, cancels, exit codes lost when
  pods are deleted early, proTES itself, and the real hash step (a
  shell command stood in for it).


## Not in this version

- Stopping tasks and copying earlier outputs (phase 2).
- Hashing outputs (TES has no checksums; a TES specification issue may add
  them).
- Sharing entries across owners in a group, which would need consent and
  is out of scope.
