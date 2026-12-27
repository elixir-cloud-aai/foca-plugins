# tes.cache.tasks

<!-- --8<-- [start:summary] -->
A job cache for TES gateways, scoped to each task's owner: a task that its
owner already ran is not run again; the gateway rewrites it into a small
copy task that copies the earlier outputs to the requested output URLs.
Tasks match by executors, the content identity of their inputs and their
output paths. Only the caller's own tasks are reused, and only while their
outputs still hold what they wrote.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.cache.tasks` |
| Distribution | `foca-plugin-tes-cache-tasks` |
| Import path | `foca_plugins.tes.cache.tasks` |
| APIs | `tes` |
| Phases | `request`, `route`, `forward`, `response` |
| Capabilities | `task-result-caching` |
| Maturity | experimental |
| Data transfers | none by default; with `probe_etags`, `HEAD` requests to the hosts of task inputs (see [Data transfers](#data-transfers)) |
| Data stored | task and backend identifiers per owner and cache key, and the last writers of output URLs, by hashes (see [Data stored](#data-stored)) |
| FOCA | 0.24 and 0.25 (`>=0.24.0,<0.26`) |

The design, its limits and how to show the savings are in
[`DESIGN.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/DESIGN.md).

## What it does

`request`:

1. Takes the caller as the owner: issuer, subject type, subject and the
   user that a service client acts for. Callers without subject or
   subject type are skipped (`no_owner`). Service clients that name no
   user they act for are skipped too (`unattributed_client`), unless
   `cache_unattributed_clients` is on: the users behind such a client
   would share one cache (see [Limits](#limits)). Callers without token
   are recorded, but never get hits (`no_lookup`), as the lookup needs
   their token.
2. Computes the task's **cache key**: a hash of its executors (image,
   command, working directory, environment, standard streams,
   `ignore_error`), its inputs (path, type and content identity), its
   outputs (path, type, path prefix) and its volumes; not its resources,
   name, description, tags or output URLs. Cheap checks come first (the
   task's shape, outputs, images, volumes, and the identities that need no
   request), so that tasks that can't be cached cause no `HEAD` requests.
   Inputs are identified by:
   - inline `content`: its SHA-256;
   - a URL that matches a pattern of `immutable_urls`: the URL (never
     URLs with dot segments in their path (also with path parameters,
     `..;x`), user information, a wrong number of slashes before the
     host, or, anywhere, backslashes, control characters, whitespace, or
     percent-encoded dots, slashes, semicolons, backslashes or percent
     signs);
   - **lineage** (files in `lineage_locations` only; none by default):
     an output URL of an earlier task of the same owner through the
     plugin that is `COMPLETE` (read from the gateway, at most
     `max_lineage_checks` tasks per phase): that task's key and output
     path, unless the URL was rewritten since, or may have been (see
     the `response` phase), the same is true of a URL that the task
     itself read by lineage, or the task is no longer in its entry
     (`entry_tasks`, `cache_ttl`);
   - with `probe_etags`, an `https` file URL whose `HEAD` answers with a
     strong `ETag`: URL and `ETag`.

   Any other input has no identity, and the task is not cached: when
   identity can't be verified, there is no hit. What each identity still
   trusts is listed in [Trust assumptions](#trust-assumptions).

   Tasks that can't be cached run as they are (see
   [Annotations](#annotations) for the reasons): tasks without outputs,
   with wildcard output paths, with outputs of type `DIRECTORY`, with
   more than `max_outputs` outputs or `max_inputs` inputs, with an input
   without identity, with an image with a malformed digest, or with an
   image without digest (by default; with `require_image_digest: false`,
   only images of a tag of `mutable_image_tags`, and images without tag).
3. Looks up the owner's entry of the key: up to `entry_tasks` task
   identifiers at the gateway, newest first. Each is read from the
   gateway's own task endpoint (`GET <gateway_url>/tasks/{id}?view=BASIC`,
   through `ctx.http`, with the caller's token, so that the gateway checks
   ownership again), until the first that is `COMPLETE` with all outputs in
   `lineage_locations`, which decides:
   - `COMPLETE`, with all requested output paths among its outputs, and
     each of its output URLs still recorded as written last by this very
     task, uncontested (no other task, of any caller, rewrote it since, or
     may have), and the same for each URL that it read by lineage (for a
     copy task, the outputs that it copied): a **hit**; otherwise the
     task runs, and an earlier task with rewritten files leaves the entry;
   - `QUEUED`, `INITIALIZING`, `RUNNING`, `PAUSED`, `CANCELING` or
     `UNKNOWN`: the next task of the entry;
   - another state (the task failed or was canceled): the task leaves the
     entry, for a copy task with the task that it copied, and the next is
     read;
   - `401`, `403` or `404`: the task leaves the entry, and the next is
     read;
   - other answers or errors: the task runs, the entry stays.

   Outputs outside `lineage_locations` can't be checked: a task with one
   stays in the entry, but is passed over (`unverifiable`).
   Without any location, the plugin only records tasks.
4. On a hit, rewrites the task into a **copy task**: the earlier outputs
   become its inputs, at the paths of the outputs; the outputs stay; one
   executor (`copy_image`, `copy_command`); resources `copy_resources` and
   the task's `disk_gb`; the task's name, description and tags, plus
   `<tag_prefix>source_task` (the task whose outputs are reused),
   `<tag_prefix>source_backend` (the backend that ran it) and
   `<tag_prefix>avoided_core_seconds`. The backend's filer copies the
   data, with the backend's own credentials. A hit needs the backend
   that holds the outputs to copy (that accepted the task they come
   from); if it isn't known, the task runs (`unknown_backend`).

In every task, the caller's own tags under `tag_prefix` are removed.

`route`: **pins** a copy task to the backend that holds the outputs it
copies, as other backends can't read them, or would read other objects at
the same URL (`s3://bucket/key` names an object of each backend's own
storage). If that backend is no candidate (`backend_unavailable`), or
doesn't accept the copy, no other backend gets it, and the request fails
(`503`). The entry is therefore flagged until a backend accepts the copy,
or until the next identical task is looked up: that task, usually the
retry, runs itself (`copy_not_accepted`). Later ones may be copied again,
and fail again while the backend is unavailable. Candidates of other tasks
are left unchanged.

`forward` (each attempt): refuses to send a copy task to another backend
than its pin, and notes the identifier of the backend (FOCA's
`Backend.id`), so that the `response` phase knows which backend accepted
the task. With `lineage_locations`, it also marks the records of the
task's output URLs as contested, as the gateway may never learn that the
backend accepted the task (a timeout, a lost connection); the `response`
phase replaces them. The outbound request is left unchanged.

`response` (the backend accepted the task; a task that read an input
with a lineage identity at another backend than the input's writer, or a
copy at another backend than its pin, may have read other data: it is
recorded without key, so that it is never reused and its outputs give no
lineage, `backend_mismatch`):

1. Adds the gateway's identifier of the task (`client_payload.id`) and
   the backend that accepted it to the entry of its key, newest first;
   copy tasks too, with the task they reuse, its backend and its avoided
   core-seconds.
2. With `lineage_locations`, records the task as the last writer of each
   output URL, for **every** accepted task: also of callers that the
   plugin skipped, and of tasks whose `request` step failed (outputs from
   the original request). See "Lineage" in [`DESIGN.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/DESIGN.md):
   - file outputs: one record per URL, for all callers (scheme and host
     lowercased, without default port): the task identifier, its key (if
     any), and hashes of its owner and output path. The record is
     *contested*, and gives no lineage, if the URL's earlier writer may
     still write after it: another owner's or an unidentified task, one
     that isn't finished (read from the gateway, at most
     `max_lineage_checks` tasks; `CANCELING` isn't finished), a contested
     record, or a record written after this task was forwarded; or if a
     directory output marked the URL or a prefix;
   - directory and wildcard outputs: their URL is marked as written, and
     files at or below it have no lineage any more;
   - outputs whose URL isn't plain (see [Lineage
     locations](#lineage-locations)): the file that the URL may also name
     is marked likewise, or the whole host, or everything;
   - a task with more than `max_outputs` outputs: marks on the
     directories that hold its outputs, instead of one record per
     output; if they lie in too many locations to mark
     (`lineage_unmarked`), a new lineage generation, which revokes all
     lineage at once (`lineage_reset`);
   - any failed write of lineage (for example, a full store): a new generation
     too; if the store refuses that, the generation is deleted; if that
     fails as well, lineage is suspended in this gateway process until a
     reset succeeds (`lineage_suspended`).

Store errors are recorded, never raised. A request fails because of the
plugin only if the backend that a copy task is pinned to doesn't take it
(`503`; the next identical task runs), or if its `request` or `route` hook
times out (`500`, see [Configuration](#configuration)).

### Annotations

Codes and numbers only: `cache` (`hit`, `miss`, `skipped`), `reason`
(below), `source_backend` (hits: identifier of the backend that ran the
reused task), `avoided_core_seconds` (hits: requested CPU cores of the
earlier task times its run time) and, in the `response` phase,
`cache_stored`, `backend_mismatch`, `lineage_reset`,
`lineage_suspended`, `lineage_unmarked` (a task with too many outputs in
too many locations to mark) and `store_error`. In the `route` phase,
`reason` is `backend_unavailable` if the backend that a copy task is
pinned to is no candidate.

| `reason` | `cache` | Meaning |
| --- | --- | --- |
| `no_owner` | `skipped` | The caller has no subject or subject type |
| `unattributed_client` | `skipped` | A service client that names no user it acts for, and `cache_unattributed_clients` is off |
| `invalid_task` | `skipped` | The payload is no task, or a field has an unexpected shape |
| `no_outputs` | `skipped` | The task has no outputs |
| `too_many_outputs` | `skipped` | The task has more than `max_outputs` outputs |
| `too_many_inputs` | `skipped` | The task has more than `max_inputs` inputs |
| `wildcard_output` | `skipped` | An output path has a wildcard (TES 1.1) |
| `directory_output` | `skipped` | An output is of type `DIRECTORY` |
| `mutable_image_tag` | `skipped` | An image has a tag of `mutable_image_tags`, or no tag (only with `require_image_digest: false`) |
| `image_without_digest` | `skipped` | An image has no digest (`require_image_digest`, on by default) |
| `invalid_image_digest` | `skipped` | An image's digest is no `sha256:` (64) or `sha512:` (128 lowercase hexadecimal digits) digest |
| `input_without_identity` | `skipped` | An input has no content identity |
| `reuse_off` | `miss` | The step's parameter `reuse` is `false`: the task is only recorded |
| `no_lookup` | `miss` | No token of the caller, or no store or HTTP client |
| `unverifiable` | `miss` or `hit` | An output of an earlier task lies outside `lineage_locations` (empty by default), or its URL isn't plain: it can't be checked, and the next task of the entry is read (`hit` if that one can be reused) |
| `store_error` | `miss` | The store failed during the lookup |
| `lookup_failed` | `miss` | The gateway's answer for an earlier task was unusable |
| `outputs_mismatch` | `miss` | The complete earlier task lacks a requested output path |
| `stale_outputs` | `miss` | An output URL of the complete earlier task was (or may have been) rewritten since, by any caller, or a URL that it read by lineage was (for a copy task, an output that it copied); it leaves the entry |
| `copy_not_accepted` | `miss` | No backend has accepted the last copy of the entry's tasks (it was refused, or is still on its way): this task runs, the next may hit again |
| `unknown_backend` | `miss` | The backend that holds the earlier outputs isn't known, so a copy task can't be pinned to it |
| `invalidated` | `miss` or `hit` | An earlier task failed or is not the caller's; it left the entry, for a failed copy task with the task that it copied (the next may still hit) |

### Trust assumptions

The plugin treats an input, or an earlier output, as unchanged only where
it can check that, or where the operator vouches for it. What remains
trusted:

- **Inline content** (SHA-256): nothing; the task carries the content.
- **Images by digest**: that the backend's container runtime checks the
  digest (registries serve content by digest). With
  `require_image_digest: false`, also that no image tag other than those
  of `mutable_image_tags` ever moves (for example, `:dev`, `:main` and
  `:3` do).
- **`immutable_urls`**: the operator's word that the content behind every
  matching URL never changes, and is the same for every backend (a URL
  such as `s3://bucket/key` names another object at each backend's own
  storage).
- **`ETag`s** (`probe_etags`): that the server gives a strong `ETag` that
  changes whenever the content does, and the same content to the
  gateway's `HEAD` request and to the backend (no content negotiation or
  credentials that change it); and that the content didn't change between
  the earlier task's `HEAD` request and its backend's download, and back
  again. The plugin can't see what the backend downloaded.
- **`lineage_locations`**: the operator's word that **nobody writes below
  a listed URL except through this gateway**: no uploads, no tasks sent to
  a backend directly, no other writers with access to the storage, no
  deletion and recreation. The plugin can't check this, and reuses wrong
  files if it isn't true. Also that the files there are always written
  under the listed scheme and host (`s3://bucket/f` and
  `https://s3.example.org/bucket/f` are two files for the plugin, as are
  `http` and `https` URLs): as callers choose the URLs, list a location
  only if backends can't write it by another address (also not by an IP
  address or another host name). Also that the plugin's step runs for
  every task that the gateway accepts: in every pipeline and preset that
  clients can choose (for example, in `plugins.client_pipelines.prepend`),
  without a timeout in its `response` phase. And that all tasks accepted
  while no location was listed have ended when the first one is: the
  plugin didn't record what they may still write. Writes in the gaps
  listed under "Lineage" in [`DESIGN.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/DESIGN.md) are not seen either.
- **Determinism**: that a task's outputs depend only on what the key
  holds (executors, input identities, output paths, volumes); tasks that
  read the network, the clock or random sources, or whose outputs depend
  on resources, must not be cached (`reuse: false`).
- **Read time**: a URL read by lineage (an input with a lineage
  identity, or an earlier output that a copy task copies) that is
  rewritten after the check, while the task waits or runs, is read as it
  is then; later lookups no longer reuse that task, and its outputs give
  no lineage.
- **The gateway**: that its `GET /tasks/{id}` answers only for the
  caller's own tasks, with their true state and outputs.

### Limits

- **Owner scope:** outputs are never reused across owners, also not across
  users that one service client acts for. That needs the gateway to name
  the user in FOCA's `Principal.acting_for`. proTES does so in versions
  after 0.10.0
  ([proTES#605](https://github.com/elixir-cloud-aai/proTES/pull/605)), for
  service clients that name the user in its `on_behalf_of_header` (for
  example, a WES gateway); up to 0.10.0 it doesn't, and all service
  clients are skipped. The user only separates entries and gets no access:
  the client owns the tasks, the lookups use its token, and the plugin
  relies on it to name the right user. Clients that name no user are
  skipped. With `cache_unattributed_clients`, such a client is one owner,
  and **all users behind it share its cache**: turn it on only for clients
  that act for one user, or whose users may see each other's outputs.
- **Inputs need an identity.** TES has no checksums of inputs, and the
  content behind a URL can change, so URLs of mutable storage aren't
  trusted. Workflow engines that place each run's scripts at new URLs
  without identity (for example, one work directory per run) get hits
  only for tasks whose inputs have one; send scripts as inline content,
  or declare immutable URLs.
- **No hits by default.** Earlier outputs can only be checked in locations
  that the operator vouches for (`lineage_locations`, above), so the
  plugin only records tasks until the operator lists one.
- **Lineage** needs plain URLs (see [Lineage
  locations](#lineage-locations)). A URL that two tasks wrote at
  overlapping times, or that another owner or a skipped caller wrote, has
  no lineage until its record expires (`cache_ttl` after its last write).
  A task that reads an earlier output is not reused once another task
  rewrote that output, also if with the same content: if each run of a
  workflow writes the same URLs, only tasks without inputs from earlier
  steps hit; write to new URLs per run. Set `cache_ttl` above the longest
  run time of tasks: the record of a writer that runs longer expires. The
  gaps that remain are listed under "Lineage" in [`DESIGN.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/DESIGN.md).
- **Directory outputs** are not cached, and directory inputs have no
  lineage: their contents can't be checked file by file. A directory or
  wildcard output, of any caller, revokes the lineage of all URLs below
  it for `cache_ttl`, also of files written there later. URLs with more
  than 32 parts have no lineage.
- **Resources** are not part of the key, so that a retry with more
  CPU, memory or disk hits: tasks whose outputs depend on their
  resources (for example, on the scratch space or the number of cores) must not
  be cached; give them distinct parameters or turn `reuse` off.
- **Volumes** are part of the key by their paths only: in TES, they are
  empty directories that executors of one task share ("initialized as
  empty directories by the system when the task starts", TES 1.1), not
  inputs.
- **Retention:** set `cache_ttl` below the retention of the storage of
  outputs. If outputs are deleted before, the copy task fails; at the next
  lookup, the failure removes it and the task that it copied from the
  entry, so that a retry runs the task anew.
- **Backends' storage:** a copy task reads the earlier outputs at their
  URLs, so the backend that wrote them must be able to read them there,
  too.
- **Signed or expiring output URLs:** don't use the plugin for tasks that
  write to them. Such a URL often only allows writing, and can't be read
  once it has expired. Those with a query string (as S3 presigned URLs
  have) are never reused. Others (for example, if a workflow engine gives
  each task URLs with a signature in the path) make each copy fail once
  before the task runs anew: don't list such locations. How to pass
  credentials safely is an open question
  ([generic-issues#247](https://github.com/elixir-cloud-aai/generic-issues/issues/247)).
- **Gateway endpoint:** `gateway_url` must be the gateway's public `https`
  URL, as `ctx.http` connects to public addresses only (unless the
  operator allows private ones in `plugins.defaults.http`).
- **Self-calls:** each lookup calls the gateway itself, synchronously,
  while it handles the request: up to `entry_tasks` `GET` requests (2 by
  default) per created task, plus up to `max_lineage_checks` (4) in each
  of the `request` and `response` phases to check writers of lineage. A
  gateway needs spare request threads for them, or at least two replicas
  behind its public URL: with one worker and few threads (for example,
  proTES' chart default of 1 worker with 4 threads), concurrent creates
  can take all threads and the lookups wait until their deadline (a miss,
  `lookup_failed`). Keep `entry_tasks` small.
- **Store:** with a database, entries are shared by all processes and
  replicas; without one, or with the store off for the plugin
  (`plugins.available."tes.cache.tasks".store.enabled: false`), each process
  has its own cache and **doesn't see what tasks of other processes
  overwrite**, so it may reuse overwritten files: set `lineage_locations`
  only with a database, or if the gateway has a single process. Two tasks with
  the same key accepted at the same time may lose one entry (a miss, never
  a wrong hit). A lookup reads one store entry per prefix of each output
  URL to check its lineage; `max_inputs` and `max_outputs` bound the reads
  per task. With `lineage_locations`, a task adds a record per output
  (about 0.45 KB as FOCA counts it, with key and overhead) and an entry
  per input read by lineage (about 0.2 KB, plus 70 bytes per part of its
  URL), besides its own entry (about 0.2 KB, more for copies) and a mark
  per directory or wildcard output (about 0.15 KB); all owners share one
  namespace. Entries of inputs stay until they expire, also if their task
  is dropped. Once the namespace is full
  (`plugins.defaults.store.max_namespace_size`), each task that writes a
  new URL revokes all lineage, so there are hardly any hits until entries
  expire: size it for the tasks of one `cache_ttl`.
- **Energy labels:** a copy task keeps the task's tags, also those that name
  its tool (`biotools_id`, `rrid`). With
  [`tes.metrics.energy-label`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/metrics/energy-label/README.md)
  or its generic variant, copies thus count as runs of the tool and distort its
  grades, if `copy_image` is in a namespace that proTES trusts
  (`custom.accounting.reports.images`; by default, it trusts Docker Hub's
  official images, such as `busybox`). Use a `copy_image` outside the trusted
  namespaces: copies then get no label and aren't compared with.
- **Source backend:** FOCA doesn't tell hooks which attempt they serve.
  With `on_failure: skip` on the step, an attempt whose `forward` hook
  timed out is sent anyway, and the backend of an earlier attempt is
  recorded, to which later copy tasks would be pinned: don't set it.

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
        # only locations where nobody writes except through this gateway
        # (see "Trust assumptions"); without any, there are no hits
        lineage_locations:
          - s3://gateway-results/runs
  pipeline:
    - id: cache
      alternatives:
        - plugin: tes.cache.tasks
    - id: route
      alternatives:
        - plugin: generic.routing.random
```

The step runs in all four phases; put it before the routing steps, which
then rank only the backend that a copy task is pinned to. Don't set
`on_failure: skip`: if a hook timed out, a copy task could go to a backend
that can't read the outputs, or reads others at the same URLs. The price
is that a timeout of its `request` or `route` hook fails the request
(`500`), and one of its `forward` hook the attempt, so give the step a
`timeout` that fits its calls to the gateway, and the gateway enough
threads for them (see "Self-calls" under [Limits](#limits)). Pin
`copy_image` by digest in production, and with energy labels, take it from
a namespace that the gateway doesn't trust (see "Energy labels" under
[Limits](#limits)).

As the plugin implements `route`, FOCA doesn't add its default routing step
(`if_missing_phase: route`) to presets and client pipelines that contain
the plugin: give them a routing step of their own, or put the cache step
into `plugins.client_pipelines.prepend`, which doesn't count.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `gateway_url` | URL | (required) | Public `https` base URL of the gateway's TES API, for `GET /tasks/{id}` |
| `copy_image` | string | (required) | Image of the copy executor; must have `copy_command` |
| `copy_command` | list of strings | `["true"]` | Command of the copy executor |
| `copy_resources` | object | `{cpu_cores: 1, ram_gb: 0.5}` | Resources of copy tasks (plus the task's `disk_gb`) |
| `cache_ttl` | number | `604800` (7 days) | Seconds that cache entries and lineage records are kept, at most the store's `max_ttl`; above the longest run time of tasks |
| `entry_tasks` | integer | `2` | Tasks kept per key (1 to 8), and so the most `GET` requests to the gateway per lookup |
| `max_outputs` | integer | `64` | Most outputs of a cached task (1 to 1024); tasks with more revoke the lineage of all files in the directories they write to |
| `max_inputs` | integer | `64` | Most inputs of a cached task (1 to 1024) |
| `immutable_urls` | list of regular expressions | `[]` | Input URLs whose content never changes, as the operator vouches (whole match; never ambiguous URLs, cf. [What it does](#what-it-does)) |
| `probe_etags` | boolean | `false` | Identify `https` file inputs by a strong `ETag` (`HEAD` request) |
| `lineage_locations` | list of URL prefixes | `[]` | Where earlier outputs may be reused, and identify the inputs that read them, unless rewritten since. List a location only if nobody writes there except through this gateway (see [Trust assumptions](#trust-assumptions) and [Lineage locations](#lineage-locations)) |
| `max_lineage_checks` | integer | `4` | Most earlier tasks read from the gateway per phase to check lineage (0 to 64); beyond, inputs have no lineage identity and outputs' records are contested |
| `mutable_image_tags` | list of strings | `["latest"]` | Image tags that are not cached; has an effect only with `require_image_digest: false` |
| `require_image_digest` | boolean | `true` | Cache only images pinned by digest; turn it off only if image tags other than `mutable_image_tags` never move |
| `tag_prefix` | string | `cache.` | Prefix of the tags of copy tasks; callers' own tags under it are removed from every task; empty: no tags, and none are removed |
| `cache_unattributed_clients` | boolean | `false` | Cache service clients that name no user they act for, as one owner per client (see [Limits](#limits)) |

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `reuse` | boolean | `true` | Reuse earlier tasks; `false` records tasks only (for example, to fill the cache, or to measure without it) |

### Lineage locations

`lineage_locations` switches reuse on, per storage location:

- A location covers the URLs below it by whole path segments:
  `s3://bucket/a` covers `s3://bucket/a/x`, but not `s3://bucket/ab`.
  Scheme, host and port must be the same, and case matters in the path.
  One trailing slash is ignored.
- A hit needs **every** output of the earlier task in a listed location,
  and an input has a lineage identity only there. A task that reads in one
  location and writes to another needs both listed.
- **With `owner_qualified_urls` of
  [`tes.data.placement`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/data/placement/README.md#engines-that-use-their-work-dir)**,
  no location may cover, or lie below, a Node's prefix or the logical prefix:
  one object then has two URLs there, with and without the owner's directory.
  The cache takes them for two objects, doesn't see that a task overwrote a
  file by its other URL, and may return the new content as the result of the
  earlier task.
- Only plain URLs count: printable ASCII with a scheme, and without user
  information, query string, fragment, `%`, `;`, backslashes, or empty or
  dot segments in the path. Other URLs may be another spelling of a listed
  file, so they are never reused.
- A task that writes to another URL ends the lineage of what it may name,
  for `cache_ttl` and for all callers: one file (for example, `/a%20b`),
  the whole host (dot segments, backslashes), or everything, if the host
  can't be read for certain (for example, `s3://{bucket}/a`, or with a
  space). One such task, also a mistyped one that no backend accepts, thus
  ends reuse for all callers, and only time brings it back.
- Changing the list ends the reuse of everything written before, in all
  locations (`lineage_reset`): the plugin can't tell who wrote to a
  location while it wasn't listed. The change is noticed when the next
  task with outputs is accepted, so removing a location and adding it
  again with no task in between changes nothing.

## Hash step

The plugin comes with a small program for TES executors, the **hash
step**, and its image
(`docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep:<version>`,
from [`image/Dockerfile`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/image/Dockerfile)). It is meant to run as a
task's first executor, after the TES service downloaded the inputs and
before the user's command, so that the TES service, not the gateway,
reads the files and tells the gateway only one hash of all of them. The
plugin doesn't add it to tasks yet: this release ships the step and its
image only.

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

**Limits.** TES mounts a task's inputs, outputs and volumes into every
executor, the hash step's too. A path at or below `/.tes-cache`, `/usr`,
`/lib`, `/lib64`, `/bin`, `/sbin` or `/etc` could replace the request file,
the step, the interpreter or its libraries, and so change the line: tasks
with such paths must not get the step. The hash covers paths and
contents, not file modes or owners. The step assumes that nothing else
writes to the inputs while it runs or before the user's command starts
(TES runs a task's executors one after the other, after the inputs were
downloaded): the `changed` checks catch the changes that it can see, not
every change. The step has no time limit of its own: `max_bytes` and
`max_entries` (which counts a directory listed by several inputs each
time, at most 1000000) bound its work. The step's memory grows with the
entries and the length of their paths (about 1.5 KiB per entry with paths
of 500 bytes, about 150 MiB at the default of 100000, measured as the
step's peak resident memory; more with longer paths): it runs with the
task's memory, so a gateway that adds it chooses `max_entries` to fit
the task's RAM, as the step can't stop the task from being killed when
it runs out. A gateway that adds the step may also set a time limit for
its executor where the TES service has one. Where it has none,
a file system that stops answering stalls the step as it would stall the
user's command on the same files.

## Data transfers

None by default. With `probe_etags`, the plugin sends `HEAD` requests to
the URLs of `https` inputs that have no other identity, from the gateway,
without credentials: the hosts of the inputs see the gateway's address and
the URLs, as they do when backends download them.

The requests go to the URLs as the client gave them. With
[`tes.data.placement`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/data/placement/README.md)
0.2.0 or later and its owner directories (the default) in the same
pipeline, inputs at a Node's `https` prefix are read by the backend from
the owner's directory (`<prefix><owner>/...`), which placement maps them
into only when the task is forwarded: the `ETag` is then that of the plain URL, where
nothing may be, or where an object of the shared layout of placement 0.1.0
that wasn't moved can give a cache hit for content that the backend no
longer reads. Don't combine `probe_etags` with placement's owner
directories.

The lookups go to the gateway itself (`gateway_url`), with the caller's
own token.

## Data stored

In FOCA's plugin store, for up to `cache_ttl`, keyed by hashes (HMACs if
the operator set `plugins.defaults.store.key_secret`) of the owner's
identity and of the cache key or URL:

- per owner and cache key: identifiers of the owner's tasks at the gateway
  and of the backends that accepted them, and for copy tasks the
  identifiers of the task they reuse and of the one they copied, the
  backend of the former and its core-seconds; and a flag while a copy is
  on its way;
- with `lineage_locations`, per file that such a task read by lineage:
  hashes of its URL and of the URL's prefixes, and the identifier of the
  task that wrote it;
- with `lineage_locations`, per output URL of every accepted task (of all
  callers), keyed by a hash of the URL: the identifier of the task that
  wrote it last, its cache key, and hashes of its owner and output path,
  or a marker that a directory or wildcard output wrote it; and one random
  lineage generation, with a hash of `lineage_locations`.

No task payloads, URLs, outputs, tokens or names are stored. The entries are
personal data (they belong to an identifiable owner): set the key secret,
and a `max_ttl` of the store that fits your retention.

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

The tests use FOCA's plugin test kit (a fake HTTP client and an in-memory
store) and need no network. The smoke test of the hash step image needs
Docker:

```bash
docker build -f plugins/tes/cache/tasks/image/Dockerfile \
  -t foca-plugin-tes-cache-tasks-hashstep:dev plugins/tes/cache/tasks
plugins/tes/cache/tasks/image/smoke.sh foca-plugin-tes-cache-tasks-hashstep:dev
```

## Changelog

See [`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/CHANGELOG.md).
