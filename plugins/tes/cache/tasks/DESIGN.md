# Design of `tes.cache.tasks`

A job cache at a TES gateway: a task that an owner already ran is not run
again; its earlier outputs are copied to where the new task wants them.
This note explains the choices behind the plugin; the README describes
what it does and how to configure it.

## Goal and scope

Workflow engines cache within their own runs (Nextflow's `-resume`,
Cromwell's call caching, Snakemake's between-workflow cache); Galaxy reuses
equivalent jobs of one instance (its job cache: tool ID and version,
parameters, inputs, output state). A TES gateway sees the tasks of all runs
and all engines of an owner, so it can reuse outputs across runs and
engines: re-runs of a workflow, a workflow started anew after a failure,
the same step in two workflows.

The plugin reuses outputs **of the same owner only**. Owners never see the
outputs, run details or even the existence of other owners' tasks through
the cache: a shared cache would leak them (whether someone ran a task with
given inputs is itself information) and would make one owner's results
depend on another's.

## Cache key

The key is a SHA-256 hash of the canonical JSON (sorted keys, compact) of
what determines a task's outputs:

| Part | In the key | Why |
| --- | --- | --- |
| executors | `image`, `command`, `workdir`, `env`, `stdin`, `stdout`, `stderr`, `ignore_error`, in order | what runs |
| inputs | `path`, `type`, and a **content identity** (below), sorted by path | what it runs on |
| outputs | `path`, `type`, `path_prefix`, sorted by path | what it produces, where |
| volumes | sorted | part of the file system |
| resources | no | they change speed, not results (as in Galaxy, Cromwell, Snakemake) |
| name, description, tags, output URLs | no | they don't change results; output URLs are where the copies go |

A version number in the key lets later versions change it without wrong
hits.

Images are inputs too, and tags move (`:dev`, `:main`, `:3`, and also
tags that are immutable only by convention), so by default only images
pinned by a well-formed digest (`@sha256:` and 64, or `@sha512:` and 128
lowercase hexadecimal digits) are cached; a malformed digest is never
accepted. Operators whose registries never move tags may turn
`require_image_digest` off: then only images of `mutable_image_tags`
(default `latest`, also images without tag) are refused, and every other
tag is trusted not to move.

### Content identity of inputs

TES inputs have no checksum, and the same URL can point to new content
tomorrow, so a URL alone is not an identity. Identity comes from content
the plugin can check, or from an operator's explicit trust; when neither
gives one, the task is not cached (fail closed). An input has one if:

1. it has inline `content`: its SHA-256;
2. its URL matches a pattern of `immutable_urls` (for example,
   content-addressed or versioned stores, DRS URIs), which the operator
   vouches for: the URL itself; URLs that clients may resolve to another
   location than they read as (for example, with dot segments; listed in
   the README) never match;
3. `probe_etags` is on and an `https` URL of a file answers a `HEAD`
   request with a strong `ETag`: URL and ETag (the `ETag` of a directory
   URL says nothing about the files below it);
4. the input is a file at a URL in one of the operator's
   `lineage_locations` (none by default) that is an output of an earlier
   task of the same owner that went through the plugin: the key of that
   task and the output's path (provenance-based identity, as in Galaxy's
   job cache). This is what makes caches of whole workflows work: the
   outputs of a cached step have the identity of the step that made them,
   wherever they were copied to.

A task with any other input is not cached. Cheap identities (content,
lineage, immutable URLs) are taken for all inputs, after the cheap checks
of the task (shape, outputs, images, volumes), before any `ETag` is
probed, so that tasks that can't be cached cause no requests.

### Lineage

Lineage follows the writes of output URLs by tasks through the gateway, of
**all** callers: one record per URL (keyed by a hash of the URL, with
lowercase scheme and host and without default port), replaced whenever any
accepted task writes the URL, also tasks that the plugin skips (callers
without identity, unattributed service clients, tasks that can't be
cached) and tasks whose `request` step failed (their outputs are read from
the original request). A record holds the writer's task identifier, its
cache key, and hashes of its owner and output path; owners see nothing of
each other's records, which only ever tell them "no lineage".

Only **plain** URLs get records: those with one spelling, which the README
lists. A write to any other URL (for example, `/x/../a`, `/%61` or
`/a?versionId=1`) may change a file that has a record under its plain URL.
So it marks the file that it may name as written, like a directory output
(see below), the whole host if its path may lead elsewhere, or everything
if clients may not agree on its host. Scheme and host are checked against
what is allowed, not against known tricks.

A record gives lineage only if it fails none of these checks:

- **The location is listed.** The URL or one of its prefixes is one of
  `lineage_locations`, compared by the hashes of the prefixes, so that
  it also works for URLs that earlier tasks read, of which only hashes
  are stored. Writes are recorded everywhere, so that a location that is
  added to others has its history.

- **The writer completed.** A record is written when a backend accepts
  the task, before it writes anything, so it only counts once its writer
  is `COMPLETE`: at a hit, the record of each earlier output URL must name
  the very task (or copy task) that the lookup just read as `COMPLETE`;
  for an input's lineage identity, the plugin reads the writer from the
  gateway, with the caller's token, at most `max_lineage_checks` tasks per
  phase (default 4), each once. A canceled rewriter, or a copy task
  whose copy failed, thus leaves no lineage. A hit reads the generation
  again, so a reset since the request started revokes it.
- **No earlier writer may have written after it.** A record is
  *contested* if, when its writer was accepted, the URL's earlier writer
  may still have been running: another owner's or an unidentified task,
  one that wasn't finished (read from the gateway, within the same
  bound; only `COMPLETE`, `EXECUTOR_ERROR`, `SYSTEM_ERROR`, `CANCELED`
  and `PREEMPTED` are finished, `CANCELING` is not), one whose record
  was contested itself, or one whose record was written after the new
  writer was forwarded to its backend (the `response` step of an older
  writer that ran late, after a newer writer had replaced its data; the
  times are the gateway processes' clocks). A file record is contested,
  too, if the URL or a prefix of it is marked as written by a directory
  (see below), so that it doesn't give lineage once the mark expires.
  Contested records
  give no lineage; the URL gets lineage again once its record expires
  (`cache_ttl` after its last write) or a later writer is accepted after
  an uncontested, finished one.
- **No directory write.** Directory and wildcard outputs write anything
  below their URL. Their URL is marked as written (for all owners, for
  `cache_ttl`), and a file URL has no lineage while it or one of its
  prefixes is marked (one store read per prefix; URLs with more than 32
  parts have none). Directory inputs never get a lineage identity. Marks
  have no time, so files written below a marked prefix later have no
  lineage either, until the mark expires, nor after it (their records
  are contested).
- **The current generation.** Records carry the lineage generation they
  were written in. A task with more than `max_outputs` outputs marks the
  directories that hold its outputs, instead of one store call per output
  (at most `max_outputs`, shortened towards the root as needed, or up to
  1024 top-level locations), so that files there have no lineage, and
  files that later writers write there are contested. Only if its outputs
  lie in more locations does it start a new generation, as it can't be
  told otherwise where it writes: a caller can thus still revoke
  everyone's lineage on purpose, which costs hits, not correctness. Any
  failed write of lineage (for example, a full store) starts a new
  generation as well, which revokes all lineage at once. If the store
  refuses that too, the generation is deleted (a new one is made at the
  next read); if even that fails, lineage is suspended in that gateway
  process (no lineage, no hits) until a reset succeeds. Records have one
  size, and replacements are written before new records, so they never
  grow the store; the generation always exists, so a reset replaces it
  with a value of the same size, which even a full store accepts. Without
  a stored generation (a full store before the first write), nothing has
  lineage.

Writes from outside the gateway (uploads, tasks sent to backends directly)
are not seen, so lineage is a trust assumption of the operator. It is made
per location, not for the whole gateway, as it is rarely true for all the
storage that tasks write to: operators list a location only if nothing but
tasks through the gateway writes there. Elsewhere, earlier outputs can't
be checked, and there are no hits. By default, no location is listed, and
the plugin only records tasks. As long as none is, lineage is off, and
every task with outputs deletes the lineage generation, so that records
from before can't give lineage once a location is listed again (also
across replicas whose settings differ for a while). Tasks accepted while
it was off leave no other trace, so operators list the first location only
once these have ended.

The generation holds a hash of the list of locations, and one made with
another list is replaced when it is next read. Changing the list thus
revokes all lineage: in a location that wasn't listed, others may have
written. That also ends reuse in the locations that stay listed, which
costs hits once, but needs no history per location. A list that is changed
and changed back with no task with outputs in between goes unnoticed.

An input's lineage identity also needs the writer's item in its entry
(it may have been evicted or have expired), and the writer's own `reads`
must still hold, so that the outputs of a reader of rewritten data don't
pass as the writer's.

Remaining gaps, all needing writes that the gateway doesn't see in time:

- Between the check and the read: a URL that a task reads by lineage
  (an input with a lineage identity, or an earlier output that a copy
  task copies) and that another task rewrites after the check, while the
  reader waits or runs, is read as it is then. The store keeps what the
  reader read by lineage and from which writer (`reads`: one small entry
  per file, with hashes instead of URLs, as these may hold credentials);
  the reader is reused, and its outputs give lineage, only while each of
  these URLs still has the lineage of that writer. A rewrite thus reaches
  the reader's own outputs, but no later hit and no reader of them. A
  task that rewrites a URL that it read itself (such as a copy onto the
  same URL) stays valid if its record replaced that very writer's; if
  another task wrote in between, its record is contested.
- A writer whose record couldn't be stored (for example, a full store),
  and that finishes after a later writer of the same URL: the generation
  reset revokes the lineage before, but not the later writer's.
- A writer that the plugin never sees accepted: the backend accepted the
  task, but the gateway didn't get its answer (a timeout, a lost
  connection, a `5xx` status), or the step timed out in the `response`
  phase. The `forward` phase has marked the records of the URLs that it
  writes as contested, so that they give no lineage, also if no backend
  took the task. URLs without a record get none then: a later writer of
  such a URL isn't contested, though the unseen one may still write.
- Two writers of one URL whose `response` steps record it at the same
  moment: both read the earlier record before either writes, so neither
  marks the other as contested (the store has no compare-and-set), and
  the surviving record may not name the task that writes last.
- A writer that runs longer than `cache_ttl`: its record expires, and a
  later writer of the URL sees none, so `cache_ttl` must exceed the
  longest run time of tasks (default 7 days).
- A late `response` step whose gateway process's clock lags behind the
  one that recorded the newer writer by more than the delay.
- A failed write whose reset and delete fail as well, in other gateway
  processes than the one that suspends lineage.
- Tasks accepted while no location was listed that still run when the
  first one is (see above), or a generation that couldn't be deleted then
  (annotation `store_error`).
- A writer with more than `max_outputs` outputs in more than 1024
  top-level locations (annotation `lineage_unmarked`), or whose marks
  can't be stored.

Tasks without outputs are not cached, as they may exist for their side
effects. Tasks with wildcard output paths (TES 1.1) or directory outputs
are not cached either: which files they wrote isn't known, so the plugin
can't check each of them at a hit.

## Owner scoping

The owner is the caller as FOCA identifies it: issuer, subject type,
subject (namespaced by issuer) and the user a service client acts for
(`Principal.acting_for`). All four go into the store keys
(`ctx.store.key_for()`, hashed, HMACs if the operator sets a key secret),
so that two owners never share an entry, also when a service client acts
for several users (whatever ownership the gateway gives such tasks, the
cache stays per user). Callers without subject or subject type are not
cached; callers without token are recorded, but never get hits, as the
lookup needs their token.

That only holds if the gateway names the user in `Principal.acting_for`.
proTES does after version 0.10.0
([proTES#605](https://github.com/elixir-cloud-aai/proTES/pull/605)): it
passes the user that a service client names when it creates a task, as
stored with the task (with the client's issuer), and keeps the client as
the caller and owner of the task. `acting_for` only separates entries and
lineage, and never grants access. The check below can't tell two users of
one client apart, as both tasks are the client's: the key alone does, so
the plugin relies on the client to name the right user. A service client
that names no user may serve many users: the plugin skips such clients
(`unattributed_client`), unless the operator sets
`cache_unattributed_clients` for clients that act for one user, or whose
users may share outputs.

Each hit is checked a second time by the gateway itself: the plugin reads
the earlier task from the gateway's own `GET /tasks/{id}` with the caller's
token, which answers only for tasks the caller owns. A cache entry that
named another owner's task (for example, after a bug) would give `403` or `404`
and be dropped, never reused.

## Where entries live

In FOCA's plugin store (`ctx.store`): the gateway's database when it has
one (shared by processes and replicas), otherwise per process. Entries:

- per owner and key, the identifiers of up to `entry_tasks` tasks at the
  gateway and of the backends that accepted them, with the number of
  files that each read by lineage (`reads`), for copy tasks also the task
  they reuse, its backend and core-seconds, and the task they copied;
  newest first, with a TTL (`cache_ttl`, default 7 days), and a flag
  while a copy is on its way;
- per file that a task read by lineage, hashes of its URL and the URL's
  prefixes, and its writer's identifier;
- per output URL, for all owners, the last writer (task identifier, key,
  hashes of owner and output path), or a mark that a directory or
  wildcard output wrote it, and one lineage generation, with the same
  TTL.

No task payloads, URLs, outputs or tokens are stored; the gateway keeps the
tasks themselves. Entries are written in the `response` phase, when a
backend has accepted the task (so the gateway's task identifier is known),
and checked at the next lookup (below).

Slim gateways, without database and workers, are in tension with this: the
cache needs a shared store and the gateway's task endpoint. A slim gateway
can keep a shared store (for example, Redis behind FOCA's store API) and
read tasks from the backends instead of its own endpoint, or the cache
moves into a separate service; the cache key and owner scoping stay.

## Learning outcomes: the task-finished event

The plugin API has no phase after a task finished: `response` runs when a
backend accepted it. Until gateways tell plugins about finished tasks (a
"task finished" event, planned in proTES), the plugin checks the earlier
tasks of an entry when it looks them up, from the gateway's own task
endpoint (`GET <gateway_url>/tasks/{id}?view=BASIC`, through `ctx.http`
with the caller's token):

| Earlier task | Lookup |
| --- | --- |
| `COMPLETE`, all requested output paths among its outputs, their URLs still with the lineage of the key and path | hit |
| `COMPLETE`, an output URL outside `lineage_locations` | next task of the entry |
| `COMPLETE`, an output URL rewritten since | the task leaves the entry: miss |
| `COMPLETE`, a requested output path missing | miss |
| `QUEUED`, `INITIALIZING`, `RUNNING`, `PAUSED`, `CANCELING`, `UNKNOWN` | next task of the entry |
| `EXECUTOR_ERROR`, `SYSTEM_ERROR`, `CANCELED`, `PREEMPTED` | the task leaves the entry, for a copy task with the task that it copied; next task of the entry |
| `401`, `403`, `404` | the task leaves the entry; next task of the entry |
| other answers, network errors | miss; the entry stays |

The first complete task in `lineage_locations` decides, so a lookup reads
at most `entry_tasks` tasks (2 by default). The reads are synchronous
calls of the gateway to itself while it handles the request: the gateway
needs spare request threads, or more than one replica, for them (cf. the
README's "Limits"). An in-process lookup, without HTTP, would need a
gateway API for plugins and is left for later.

With the event, the plugin will mark entries complete or remove them when
tasks finish, and look up only complete ones; the check through the
gateway's endpoint stays, as the second owner check.

## The copy task

On a hit, the plugin rewrites the new task into a copy task (variant (a)
of the design; answering with a task "born complete" would need a gateway
change and is left for later):

- inputs: for each output of the new task, the earlier task's output with
  the same path (its URL and type), at that path;
- outputs: those of the new task, unchanged;
- one executor, `copy_image` running `copy_command` (default `["true"]`):
  the backend's filer downloads the inputs and uploads the outputs, so the
  copy works with every storage the backend supports (S3, FTP, HTTP, file
  systems), with the backend's credentials, which the gateway never has;
- resources: `copy_resources` (small), with the disk of the new task;
- name, description and other tags as the new task; plus tags
  `<tag_prefix>source_task` (the task whose outputs are reused, through
  copies), `<tag_prefix>source_backend` (the backend that ran it) and
  `<tag_prefix>avoided_core_seconds`, which the owner sees.

Like any task with lineage inputs, a complete copy task is reused only
while what it read still has the lineage of the task it read it from
(its `reads`, see "Remaining gaps" above).

The copy task is pinned to the backend that accepted the task whose
outputs it copies: those lie at that backend's storage, which other
backends can't read, and a URL such as `s3://bucket/key` may name another
object at another backend, which a copy would take for the earlier output.
The plugin's `route` hook keeps only that backend. If it is no candidate,
or doesn't accept the copy, no backend gets it, as a copy can't be turned
back into the original task after the `request` phase: the request fails.
No hook runs then, so the `route` hook flags the entry before, and storing
the accepted copy clears the flag: the first lookup that finds it, usually
the retry's, removes it and runs the task instead of making another copy
that may fail. So the first identical task submitted while a copy is on
its way runs as well, and while the backend stays unavailable, identical
tasks alternate between running and failing until a newer run completes
elsewhere. If the store has no room for the flag, the entry is deleted (a
miss). The `forward` hook refuses any other backend, and the `response`
hook doesn't record a copy that went elsewhere all the same. For the same
reason, a task whose input has a lineage identity is only recorded if the
backend that accepted it is the one that accepted the input's writer:
elsewhere, it may have read another object than the writer wrote.

The copy task itself becomes the newest task of the entry: once complete,
it is reused as well, with fresher outputs (cf. retention below).

## Invalidation

- Entries expire after `cache_ttl`, which operators set below the retention of
  the storage that outputs live in (for example, storage that deletes run data
  after 30 days: a TTL of a few days).
- Failed, canceled or vanished tasks, and tasks whose outputs were
  rewritten, leave their entry (table above).
- Outputs deleted before the TTL: the copy task fails at the backend
  (`SYSTEM_ERROR`); at the next lookup, its failure removes it and the
  task that it copied (`copied`) from the entry, and a retry runs the
  task anew. Clients see one failed task: engines that retry failed tasks
  recover on their own.
- Entries are lists updated by read, change and write: two tasks of one
  owner with the same key accepted at the same time may lose one entry,
  which costs a miss, not a wrong hit.

## Evidence

The plugin records per task, in the gateway's provenance records (counts
and codes only, no personal data): `cache` (`hit`, `miss`, `skipped`),
the reason of a miss or skip (for example, `input_without_identity`), for hits
`source_backend` (the backend that ran the reused task) and
`avoided_core_seconds` (CPU cores requested by the earlier task times its
run time), and `cache_stored` in the `response` phase. Hits are also
visible to the owner in the copy task's tags (`source_task`,
`source_backend`, `avoided_core_seconds`).

The backend comes from FOCA's plugin API, so it works with any gateway:
the `forward` phase notes the backend of each attempt (`Backend.id`), and
the `response` phase, which runs for the attempt that the backend
accepted, stores it with the task's item of the entry; copy tasks keep the
backend of the task they reuse. FOCA doesn't tell hooks which attempt
they serve, so the step must not have `on_failure: skip`: an attempt
whose `forward` hook timed out would be sent anyway, and the backend of
an earlier attempt recorded. Callers can't set the plugin's tags (those
under `tag_prefix` are removed from every task), but the provenance
records are the evidence, the tags a convenience for the owner.

What to show:

1. A run of a workflow with inputs that have an identity (for example,
   test data at a versioned URL), then a re-run: hits for the tasks of the
   re-run, per task in the provenance and tags.
2. Avoided core-hours: the sum of `avoided_core_seconds` / 3600.
3. Avoided energy and CO2e: avoided core-hours times the gateway's
   footprint parameters (power per core, PUE, carbon intensity of the
   backend that ran the earlier task, `source_backend`), as the gateway's
   own footprint estimates compute them; allocation-based estimates,
   labelled as such.

Limits to state with the numbers: only tasks whose inputs have an identity
are cached; engines that place each run's scripts at new URLs without
content identity (for example, a work directory per run) need `immutable_urls`,
`probe_etags` or a client that sends scripts as inline content.

## Trust assumptions

Identity comes from content the plugin checks (inline content, image
digests) or from an operator's explicit trust (`immutable_urls`,
`probe_etags`, `lineage_locations`, `require_image_digest` off);
everything else fails closed. What each of these still trusts is listed
once, in the README ("Trust assumptions"), for the operators who choose
them.

Checksums of inputs and outputs (a TES specification change) would replace
the `ETag` and lineage assumptions with checks. A task-finished event of
the gateway
([proTES#594](https://github.com/elixir-cloud-aai/proTES/issues/594))
narrows lineage's gaps (see "Learning outcomes").

## Next: inputs identified by hash

The model above recognises files by their addresses, which proves
little, and gives no hits to clients that send every task its own
expiring URLs. The model agreed in
[#133](https://github.com/elixir-cloud-aai/foca-plugins/issues/133)
recognises inputs by a hash of their bytes. The gateway must not read
the files, so the TES service hashes them, and the gateway only compares
hashes:

- The gateway adds the **hash step** (README, "Hash step") as the first
  executor of the tasks that can be cached, at the backends that the
  operator lists. The step runs after the TES service downloaded the
  inputs and before the user's command, and prints one line with one
  hash of all inputs. Like the user's command, it relies on nothing
  else changing the inputs in between (README, "Hash step", Limits).
- The gateway reads that line once the task has finished, through a hook
  for finished stages of a task
  ([proTES#613](https://github.com/elixir-cloud-aai/proTES/issues/613)),
  and cuts the step out of the logs that the client sees.
- **Phase 1 only counts**
  ([#139](https://github.com/elixir-cloud-aai/foca-plugins/issues/139)):
  the step always exits with 0, the user's command always runs, and the
  plugin records which tasks could have been copied. Lineage,
  `immutable_urls`, `probe_etags` and the copy task go (copying comes
  back, if at all, in phase 2).
- **The safety rule:** if a task with the step fails and nothing proves
  that the user's command started (a log entry, exit code or start time
  of its first executor), the gateway runs it once more without the
  step. A command that started but left no such proof then runs twice,
  as when an engine retries a failed task; tasks that declare network
  use get no step.
- **Phase 2, not decided:** the step stops the task on a known hash
  (exit code 79), an output step after the user's command hashes the
  outputs, and a second task copies the earlier outputs.

### What TESK and Poiesis allow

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
  the safety rule doesn't run it again: the user loses the result.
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

- Answering hits without a copy task (a task created as `COMPLETE`).
- Wildcard and directory outputs, directory inputs with lineage, and
  inputs inside output directories of earlier tasks.
- Lookups without HTTP calls of the gateway to itself (an in-process
  task lookup for plugins).
- Checksums of outputs (TES has none; a TES specification issue may add
  them), which would make lineage independent of the gateway.
- Sharing entries across owners in a group, which would need consent and
  is out of scope.
