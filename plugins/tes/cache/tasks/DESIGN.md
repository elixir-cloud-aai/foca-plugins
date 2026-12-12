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

Images with mutable tags are not cached: by default `latest` (also images
without tag); `require_image_digest` restricts the cache to images pinned
by digest (`@sha256:…`). Tags such as `quay.io/biocontainers/x:1.2--h1` are
immutable by convention, so they are accepted.

### Content identity of inputs

TES inputs have no checksum, and the same URL can point to new content
tomorrow, so a URL alone is not an identity. An input has one if:

1. it has inline `content`: its SHA-256;
2. its URL matches a pattern of `immutable_urls` (e.g., content-addressed
   or versioned stores, DRS URIs): the URL itself;
3. `probe_etags` is on and an `https` URL answers a `HEAD` request with a
   strong `ETag`: URL and ETag;
4. `lineage` is on and the URL is an output of an earlier task of the same
   owner that went through the plugin: the key of that task and the output's
   path (provenance-based identity, as in Galaxy's job cache). This is what
   makes caches of whole workflows work: the outputs of a cached step have
   the identity of the step that made them, wherever they were copied to.

A task with any other input is not cached. Lineage assumes that output URLs
are written by tasks through the gateway: whenever a task through the
plugin writes an output URL, its lineage is replaced (or removed, if the
task has no key); writes from elsewhere (uploads, tasks sent to backends
directly) are not seen. Operators whose users do that turn `lineage` off.

Tasks without outputs, or with wildcard output paths (TES 1.1), are not
cached: the first may exist for their side effects, the second can't be
mapped to the earlier outputs file by file yet.

## Owner scoping

The owner is the caller as FOCA identifies it: issuer, subject type,
subject (namespaced by issuer) and the user a service client acts for.
All four go into the store keys (`ctx.store.key_for()`, hashed, HMACs if
the operator sets a key secret), so that two owners never share an entry,
also when a service client acts for several users (whatever ownership the
gateway gives such tasks, the cache stays per user). Callers without
subject or token are not cached.

Each hit is checked a second time by the gateway itself: the plugin reads
the earlier task from the gateway's own `GET /tasks/{id}` with the caller's
token, which answers only for tasks the caller owns. A cache entry that
named another owner's task (e.g., after a bug) would give `403` or `404`
and be dropped, never reused.

## Where entries live

In FOCA's plugin store (`ctx.store`): the gateway's database when it has
one (shared by processes and replicas), otherwise per process. Entries:

- per owner and key, the identifiers of up to `entry_tasks` tasks at the
  gateway, newest first, with a TTL (`cache_ttl`, default 7 days);
- per owner and output URL, the key and output path that wrote it
  (lineage), with the same TTL.

No task payloads, outputs or tokens are stored; the gateway keeps the
tasks themselves. Entries are written in the `response` phase, when a
backend has accepted the task (so the gateway's task identifier is known),
and checked at the next lookup (below).

Slim gateways, without database and workers, are in tension with this:
the cache needs a shared store and the gateway's task endpoint. A slim
gateway can keep a shared store (e.g., Redis behind FOCA's store API) and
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
| `COMPLETE`, all requested output paths among its outputs | hit |
| `QUEUED`, `INITIALIZING`, `RUNNING`, `PAUSED`, `UNKNOWN` | next task of the entry |
| `EXECUTOR_ERROR`, `SYSTEM_ERROR`, `CANCELED`, `CANCELING`, `PREEMPTED`, or `401`, `403`, `404` | the entry is removed: miss |
| other answers, network errors | miss; the entry stays |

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
  copies) and `<tag_prefix>avoided_core_seconds`, which the owner sees.

The routing steps after the cache then choose the backend of the copy task
as for any task (e.g., the closest to the data). The copy task itself
becomes the newest task of the entry: once complete, it is reused as well,
with fresher outputs (cf. retention below).

## Invalidation

- Entries expire after `cache_ttl`, which operators set below the retention of
  the storage that outputs live in (e.g., storage that deletes run data
  after 30 days: a TTL of a few days).
- Failed, canceled or vanished tasks remove their entry (table above).
- Outputs deleted before the TTL: the copy task fails at the backend
  (`SYSTEM_ERROR`), its failure removes the entry at the next lookup, and
  a retry runs the task anew. Clients see one failed task: engines that
  retry failed tasks recover on their own.
- Entries are lists updated by read, change and write: two tasks of one
  owner with the same key accepted at the same time may lose one entry,
  which costs a miss, not a wrong hit.

## Evidence

The plugin records per task, in the gateway's provenance records (counts
and codes only, no personal data): `cache` (`hit`, `miss`, `skipped`),
the reason of a miss or skip (e.g., `input_without_identity`), for hits
`avoided_core_seconds` (CPU cores requested by the earlier task times its
run time), and `cache_stored` in the `response` phase. Hits are also
visible to the owner in the copy task's tags (`source_task`,
`avoided_core_seconds`); the backend that ran the source task is in its
gateway tags.

What to show:

1. A run of a workflow with inputs that have an identity (e.g., test data
   at a versioned URL), then a re-run: hits for the tasks of the re-run,
   per task in the provenance and tags.
2. Avoided core-hours: the sum of `avoided_core_seconds` / 3600.
3. Avoided energy and CO2e: avoided core-hours times the gateway's
   footprint parameters (power per core, PUE, carbon intensity of the
   backend that ran the earlier task), as the gateway's own footprint
   estimates compute them; allocation-based estimates, labelled as such.

Limits to state with the numbers: only tasks whose inputs have an identity
are cached; engines that place each run's scripts at new URLs without
content identity (e.g., a work directory per run) need `immutable_urls`,
`probe_etags` or a client that sends scripts as inline content.

## Not in this version

- Answering hits without a copy task (a task created as `COMPLETE`).
- Wildcard outputs, and inputs inside output directories of earlier tasks.
- Checksums of outputs (TES has none; a TES specification issue may add
  them), which would make lineage independent of the gateway.
- Sharing entries across owners in a group, which would need consent and
  is out of scope.
