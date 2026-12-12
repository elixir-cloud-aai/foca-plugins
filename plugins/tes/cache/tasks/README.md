# tes.cache.tasks

<!-- --8<-- [start:summary] -->
A job cache for TES gateways, scoped to each task's owner: a task that its
owner already ran is not run again; the gateway rewrites it into a small
copy task that copies the earlier outputs to the requested output URLs.
Tasks match by executors, the content identity of their inputs and their
output paths. Only the caller's own tasks are reused.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.cache.tasks` |
| Distribution | `foca-plugin-tes-cache-tasks` |
| Import path | `foca_plugins.tes.cache.tasks` |
| APIs | `tes` |
| Phases | `request`, `response` |
| Capabilities | `task-result-caching` |
| Maturity | experimental |
| Data transfers | none by default; with `probe_etags`, `HEAD` requests to the hosts of task inputs (see [Data transfers](#data-transfers)) |
| Data stored | task identifiers per owner and cache key, and the cache keys of output URLs, by hashes (see [Data stored](#data-stored)) |
| FOCA | 0.19, 0.20, 0.21, 0.22, 0.23 (`>=0.19.0,<0.24`) |

The design, its limits and how to show the savings are in
[`DESIGN.md`](DESIGN.md).

## What it does

`request`:

1. Takes the caller as the owner: issuer, subject type, subject and the
   user that a service client acts for. Callers without subject are
   skipped.
2. Computes the task's **cache key**: a hash of its executors (image,
   command, working directory, environment, standard streams,
   `ignore_error`), its inputs (path, type and content identity), its
   outputs (path, type, path prefix) and its volumes; not its resources,
   name, description, tags or output URLs. Inputs are identified by:
   - inline `content`: its SHA-256;
   - **lineage**: an output URL of an earlier task of the same owner
     through the plugin (`lineage`): that task's key and output path;
   - a URL that matches a pattern of `immutable_urls`: the URL;
   - with `probe_etags`, an `https` URL whose `HEAD` answers with a strong
     `ETag`: URL and `ETag`.

   Tasks that can't be cached run as they are: tasks without outputs, with
   wildcard output paths, with more than `max_outputs` outputs, with an
   input without identity, or with an image of a mutable tag
   (`mutable_image_tags`, also images without tag; with
   `require_image_digest`, every image without digest).
3. Looks up the owner's entry of the key: up to `entry_tasks` task
   identifiers at the gateway, newest first. Each is read from the
   gateway's own task endpoint (`GET <gateway_url>/tasks/{id}?view=BASIC`,
   through `ctx.http`, with the caller's token, so that the gateway checks
   ownership again):
   - `COMPLETE`, with all requested output paths among its outputs: a
     **hit**;
   - `QUEUED`, `INITIALIZING`, `RUNNING`, `PAUSED` or `UNKNOWN`: the next
     task of the entry;
   - another state, or `401`, `403` or `404`: the entry is removed, and the
     task runs;
   - other answers or errors: the task runs, the entry stays.
4. On a hit, rewrites the task into a **copy task**: the earlier outputs
   become its inputs, at the paths of the outputs; the outputs stay; one
   executor (`copy_image`, `copy_command`); resources `copy_resources` and
   the task's `disk_gb`; the task's name, description and tags, plus
   `<tag_prefix>source_task` (the task whose outputs are reused) and
   `<tag_prefix>avoided_core_seconds`. The backend's filer copies the data,
   with the backend's own credentials. Later routing steps route the copy
   task like any task.

`response` (the backend accepted the task):

1. Adds the gateway's identifier of the task (`client_payload.id`) to the
   entry of its key, newest first; copy tasks too, with the task they
   reuse and its avoided core-seconds.
2. With `lineage`, records the key and path of each output URL, or removes
   the record if the task has no key, as its outputs then have no identity.

Store errors are recorded, never raised: the plugin never fails a task.
It never rejects a request.

Annotations, codes and numbers only: `cache` (`hit`, `miss`, `skipped`),
`reason` (e.g., `input_without_identity`, `mutable_image_tag`,
`no_outputs`, `invalidated`, `lookup_failed`, `outputs_mismatch`,
`reuse_off`, `no_lookup`, `store_error`), `avoided_core_seconds` (hits:
requested CPU cores of the earlier task times its run time) and, in the
`response` phase, `cache_stored` and `store_error`.

### Limits

- **Owner scope:** outputs are never reused across owners, also not
  across users that one service client acts for.
- **Inputs need an identity.** TES has no checksums of inputs, so URLs of
  mutable storage aren't trusted. Workflow engines that place each run's
  scripts at new URLs without identity (e.g., one work directory per run)
  get hits only for tasks whose inputs have one; send scripts as inline
  content, or declare immutable URLs.
- **Lineage** assumes that output URLs are written by tasks through the
  gateway only. Turn `lineage` off if users write them otherwise (uploads,
  tasks sent to backends directly).
- **Retention:** set `cache_ttl` below the retention of the storage of outputs.
  If outputs are deleted before, the copy task fails, its failure removes
  the entry at the next lookup, and a retry runs the task anew.
- **Gateway endpoint:** `gateway_url` must be the gateway's public `https`
  URL, as `ctx.http` connects to public addresses only (unless the
  operator allows private ones in `plugins.defaults.http`).
- **Store:** with a database, entries are shared by all processes and
  replicas; without one, each process has its own cache. Two tasks with
  the same key accepted at the same time may lose one entry (a miss, never
  a wrong hit).

## Configuration

```yaml
plugins:
  available:
    tes.cache.tasks:
      distribution: foca-plugin-tes-cache-tasks
      config:
        gateway_url: https://tes-gateway.example.org/ga4gh/tes/v1
        copy_image: docker.io/library/busybox:1.37
        cache_ttl: 259200  # 3 days, below the retention of the output storage
        immutable_urls:
          - "https://zenodo\\.org/records/[0-9]+/files/.*"
  pipeline:
    - id: cache
      alternatives:
        - plugin: tes.cache.tasks
      on_failure: skip
    - id: route
      alternatives:
        - plugin: generic.routing.random
```

Put the cache step before the routing steps, so that copy tasks are routed
like other tasks; `on_failure: skip` keeps tasks running if the plugin
fails. Pin `copy_image` by digest in production.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `gateway_url` | URL | (required) | Public `https` base URL of the gateway's TES API, for `GET /tasks/{id}` |
| `copy_image` | string | (required) | Image of the copy executor; must have `copy_command` |
| `copy_command` | list of strings | `["true"]` | Command of the copy executor |
| `copy_resources` | object | `{cpu_cores: 1, ram_gb: 0.5}` | Resources of copy tasks (plus the task's `disk_gb`) |
| `cache_ttl` | number | `604800` (7 days) | Seconds that cache entries and lineage records are kept, at most the store's `max_ttl` |
| `entry_tasks` | integer | `3` | Tasks kept per key (1 to 8) |
| `max_outputs` | integer | `64` | Most outputs of a cached task (1 to 1024) |
| `immutable_urls` | list of regular expressions | `[]` | Input URLs whose content never changes (whole match) |
| `probe_etags` | boolean | `false` | Identify `https` inputs by a strong `ETag` (`HEAD` request) |
| `lineage` | boolean | `true` | Identify inputs by the earlier tasks that wrote them |
| `mutable_image_tags` | list of strings | `["latest"]` | Image tags that are not cached |
| `require_image_digest` | boolean | `false` | Cache only images pinned by digest |
| `tag_prefix` | string | `cache.` | Prefix of the tags of copy tasks; empty for none |

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `reuse` | boolean | `true` | Reuse earlier tasks; `false` records tasks only (e.g., to fill the cache, or to measure without it) |

## Data transfers

None by default. With `probe_etags`, the plugin sends `HEAD` requests to
the URLs of `https` inputs that have no other identity, from the gateway,
without credentials: the hosts of the inputs see the gateway's address and
the URLs, as they do when backends download them.

The lookups go to the gateway itself (`gateway_url`), with the caller's
own token.

## Data stored

In FOCA's plugin store, for up to `cache_ttl`, keyed by hashes (HMACs if the
operator set `plugins.defaults.store.key_secret`) of the owner's identity
and of the cache key or URL:

- per owner and cache key: identifiers of the owner's tasks at the
  gateway, and for copy tasks the identifier of the task they reuse and
  its core-seconds;
- with `lineage`, per owner and output URL: the cache key and output path
  of the task that wrote it.

No task payloads, outputs, tokens or names are stored. The entries are
personal data (they belong to an identifiable owner): set the key secret,
and a `max_ttl` of the store that fits your retention.

## Installation

```bash
pip install foca-plugin-tes-cache-tasks
```

## Changelog

See [`CHANGELOG.md`](CHANGELOG.md).
