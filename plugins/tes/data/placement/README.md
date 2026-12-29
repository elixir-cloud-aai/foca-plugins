# tes.data.placement

<!-- --8<-- [start:summary] -->
A logical work dir and a location index for TES gateways that federate
several Nodes: workflow engines keep one logical work dir (a URL prefix),
the plugin maps it to the storage of each Node, records at which Node each
output of a task was written, and rewrites logical input URLs to the Node
that holds the object. Each owner's objects are kept below a sub-prefix of
its own at each Node. The index holds Node names only: no credentials,
no request data.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.data.placement` |
| Distribution | `foca-plugin-tes-data-placement` |
| Import path | `foca_plugins.tes.data.placement` |
| APIs | `tes` |
| Phases | `forward`, `response` |
| Capabilities | `logical-work-dir`, `data-location-index` |
| Maturity | experimental |
| Data transfers | none |
| Data stored | per owner and logical output URL (both hashed), the name of the Node that holds the object (see [Data stored](#data-stored)) |
| FOCA | 0.24 and 0.25 (`>=0.24.0,<0.26`; see [FOCA versions](#foca-versions)) |

Part of federated data placement
([generic-issues#235](https://github.com/elixir-cloud-aai/generic-issues/issues/235)):
outputs stay at the Node that computed them, and tasks go to their data.
This plugin is the first building block: the logical work dir and the
location index. Writing outputs to the executing Node's storage, routing by
the index and an egress policy are open issues (see [Limits](#limits)).

## What it does

The admin configures a **logical prefix** (for example `s3://work/`), which the
workflow engine uses as its work dir, and the **physical prefix** of each
Node's storage (for example `s3://node-a-work/` for the Node `node-a`). A
logical URL maps to the same path below the caller's **owner directory** at
each Node's prefix (see [Owner directories](#owner-directories)):
`s3://work/run/1/out.txt` is `s3://node-a-work/<owner>/run/1/out.txt` at
`node-a`, where `<owner>` is a hash of the caller's identity. With
`shared_work_dir: true`, all callers share one layout instead:
`s3://node-a-work/run/1/out.txt`.

The logical prefix may equal one Node's prefix, for example of a central
storage. With owner directories (the default), that Node doesn't map the
logical prefix to itself, but into each owner's directory below the same
prefix: `s3://work/run/1/out.txt` is `s3://work/<owner>/run/1/out.txt`
there. Engines and tools that write or read that storage themselves, outside
the gateway, must use the owner's directory (see
[Owner directories](#owner-directories), "Outside the gateway"); with
`owner_qualified_urls: true`, such engines can use the owner's directory
as their work dir (see
[Engines that use their work dir](#engines-that-use-their-work-dir)).

`forward` (per attempt, on the copy of the task for the backend), in this
order:

1. Rejects the task (`422`) if it has more than `max_task_urls` input and
   output URLs in total, wherever they point, before any other check: each
   URL gets the spelling check below, so the cap bounds its cost.
2. Rejects the task (`400`) if the path of an input or output URL below
   the logical prefix or a Node's prefix is unsafe, as its physical URL
   could leave the prefix: it has a dot segment (`.`, `..`, also as
   `..;`), a backslash, `?`, `#`, whitespace or percent-encoding (`%`), or
   it is a prefix's root with a query or fragment. Prefixes match with
   lowercase scheme and host, with percent-encoded letters, digits, `-`,
   `.`, `_` and `~` of the authority (host and port) decoded, and without
   the default port of HTTP(S). Rejection messages show a URL without
   user information (also when spelled without `//`), and cut before its
   first `?`, `#`, `%`, backslash, whitespace or control character
   (scheme, host, port and the path up to there; a URL that starts with
   one is described instead), as FOCA keeps them in failure records: a
   presigned URL's signature isn't kept.
   Also rejects (`400`) other spellings of URLs at a prefix, which storage
   clients may read as URLs below it and which would bypass the owner
   directories:
   - URLs with control characters (for example a tab or newline, which
     URL parsers remove) or leading or trailing spaces;
   - URLs at the host of the logical prefix or of a Node's prefix that the
     plugin doesn't match to the prefix, but whose path resolves to the
     prefix or below it (percent-encoded, with dot or empty segments,
     backslashes or path parameters after `;`). The host counts as clients
     may read it, whatever the scheme and port (for example `http://` for
     an `https://` prefix, a port with leading zeros, or user
     information): as Python's `urllib.parse.urlsplit` parses it, also
     with backslashes read as slashes as WHATWG URL parsers do, and a
     scheme followed by any number of slashes or backslashes read as
     `<scheme>://` (WHATWG URL parsers and curl read `https:host/path`,
     `https:/host/path` and `http:\\host` so) for the schemes that
     WHATWG URL parsers read with a host (`http`, `https`, `ws`, `wss`,
     `ftp`) and those of the prefixes (for example `s3`), not for `file`
     (in `file:///path`, the third slash starts the path) or opaque URLs
     such as `urn:`, with percent-encoded
     unreserved characters decoded, NFKC-normalized, case-folded,
     IDNA-encoded, without trailing dots, and IP addresses in their
     canonical form (also IPv4 forms such as `3221225985`, IPv4-mapped
     IPv6 addresses such as `[::ffff:10.0.0.5]`, and IPv6 addresses
     without a zone ID such as `%25eth0`).

   Control characters in paths below a prefix are unsafe, like whitespace.
   URLs at such a host but outside its prefix stay as they are, also with
   a query or fragment (for example presigned URLs), a percent-encoded
   file name, or another scheme or port. The check applies with
   `shared_work_dir: true`, too. The inputs are checked first, then the
   outputs, one by one; an **output in the logical work dir** but no
   Node's storage is rejected there, too (`422`): it would be written
   where the index can't find it (writing outputs to the executing Node's
   storage is
   [foca-plugins#115](https://github.com/elixir-cloud-aai/foca-plugins/issues/115)).
3. Rejects the task (`403`) if it has a logical input, or an input or
   output URL at a Node's storage, but **no owner**: the caller isn't
   identified, or is a service client that names no user it acts for
   (unless `index_unattributed_clients`). Not with `shared_work_dir: true`,
   where such tasks get no index and read from the `default_node`.
4. Rejects the task (`422`) if it has more than `max_urls` logical inputs,
   or more than `max_urls` outputs at Nodes.
   With `owner_qualified_urls: true`, the path of each input URL in the
   logical work dir or at a Node, and of each output URL at a Node (step 2
   rejects the other outputs in the logical work dir), that names the
   caller's own directory first (`s3://work/<owner>/run/1/in.txt`) is
   taken without it
   (`run/1/in.txt`) in the steps below, so that it is mapped into the
   directory once. At a central Node, such logical inputs are inputs at
   that Node (step 6), and don't count towards `max_urls` (see
   [Engines that use their work dir](#engines-that-use-their-work-dir)).
5. Rewrites the URL of each **logical input** (`inputs[].url` below the
   logical prefix) to the physical URL, in the caller's owner directory, at
   the Node that holds the object:
   the Node of the input's entry in the caller's index, else of the
   nearest enclosing directory output (an output of type `DIRECTORY`, or
   whose URL ends with `/`; file outputs cover no paths below them), else
   the `default_node`. Without `default_node`, a logical input of unknown
   location fails the task (`422`), as does a task whose inputs need more
   than `max_lookups` index reads. Inputs elsewhere, and inputs with
   `content`, stay as they are.
6. Rewrites each **input and output at a Node** (`inputs[].url` and
   `outputs[].url` below a Node's physical prefix) to the same path in the
   caller's owner directory at that Node: `s3://node-a-work/run/1/out.txt`
   becomes `s3://node-a-work/<owner>/run/1/out.txt`. Not with
   `shared_work_dir: true`.
7. Rejects the task (`422`) if its outputs at Nodes exceed what is left of
   the caller's write budget (`max_writes_per_owner` entries per
   `budget_window`). This step only checks the budget; `response` takes
   it. Later stages of a task (FOCA 0.25) aren't checked, as they record
   nothing (see [Limits](#limits), "Later stages").
8. Notes the **outputs at Nodes**, with their Node and their path below the
   Node's prefix as given by the client (without the owner directory),
   which is their logical path.

`response` (the attempt that the backend accepted): takes the noted
outputs from the caller's write budget, then records each of them in the
caller's index, under its logical path, with the Node whose storage it was
written to. Of two tasks that write the same path, the one accepted
last wins, not the one that writes last (see
[Limits](#limits), "Recorded at acceptance"). Only accepted tasks take
budget, once each: tasks that `forward` or a later step rejects, failed
attempts and tasks that no backend accepts take none. Tasks of one caller
that pass the check in `forward` at the same time may together exceed the
budget; the outputs of those beyond it aren't recorded (`budget_exceeded`).

The task that the gateway stores and returns to the client keeps its
logical URLs: `forward` changes only the backend's copy. No logical URL
is forwarded unresolved: logical inputs are rewritten or the task is
rejected, and logical outputs are rejected. Errors of the plugin store
fail the `forward` step; in `response`, after the backend accepted the
task, they are recorded (`store_error`) instead.

Annotations: the counts `inputs_from_index` and `inputs_at_default_node`
(logical inputs resolved by the index or sent to the default Node),
`inputs_at_other_nodes` (logical inputs at another Node than the
backend's, if the backend has the `node_label` label; also those read in
place at a central Node, with `owner_qualified_urls: true`), `stale_entries`
(entries of Nodes no longer configured, ignored), `outputs_recorded`,
`outputs_unrecorded` and `owner_qualified_urls` (URLs that named the
caller's own directory, with `owner_qualified_urls: true`); the flags
`budget_exceeded` and `store_error`.

## Configuration

```yaml
plugins:
  available:
    tes.data.placement:
      distribution: foca-plugin-tes-data-placement
      config:
        prefix: s3://work/
        nodes:
          node-a:
            prefix: s3://node-a-work/
          node-b:
            prefix: https://storage.example.org/work/
        default_node: node-b
      # keep index entries as long as the objects (FOCA's default: 30 days)
      store:
        max_ttl: 7776000
  pipeline:
    - id: placement
      alternatives:
        - plugin: tes.data.placement
```

Backends name their Node with a label (`node_label`, default `node`), for example
`labels: {node: node-a}` in proTES' backend list; it is used for the
annotation `inputs_at_other_nodes` only.

The index must be shared by all processes of the gateway: give FOCA a
database for the plugin store. Without one, each process keeps its own
index, and a process that didn't record an output sends its readers to
the default Node. The same holds with the store off for the plugin
(`plugins.available."tes.data.placement".store.enabled: false`): FOCA
then keeps the plugin's entries in the memory of each process. The write
budgets are then per process, too: an owner gets up to
`max_writes_per_owner` entries in each.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `prefix` | string | required | Logical prefix of the work dir (scheme and host or bucket; no user information, query, fragment, dot segments or percent-encoding). It may equal one Node's prefix, for example of a central storage. With owner directories (the default), that Node maps it into each owner's directory below the same prefix (`<prefix><owner>/...`), not to itself: what writes or reads that storage outside the gateway must use the owner's directory, or `shared_work_dir: true` (single tenant only; see [Owner directories](#owner-directories), "Outside the gateway") |
| `nodes` | map of Node name to `{prefix}` | required (1-64) | Physical prefix of each Node's storage; prefixes must not overlap each other or the logical prefix (except equal to it). Names: lowercase letters, digits, `.`, `_`, `-` |
| `node_label` | string | `node` | Label of backends that names their Node |
| `default_node` | string | none | Node that holds the logical objects that the index doesn't know (for example expired entries, or inputs staged in the owner's directory at that Node); without, tasks reading such objects are rejected. Logical inputs sent there are mapped into the caller's owner directory, like all URLs at a Node (not with `shared_work_dir: true`). If a Node's prefix equals the logical prefix, it must be that Node (or none) |
| `ttl` | number (seconds, at least 1) | the store's `max_ttl` | How long index entries are kept; FOCA caps it at `plugins.available."tes.data.placement".store.max_ttl` |
| `max_urls` | integer (1-10000) | `100` | Most logical inputs, and most outputs at Nodes, per task |
| `max_task_urls` | integer (1-100000) | `1000` | Most input and output URLs per task in total, wherever they point; tasks with more are rejected (`422`) before any other check, as every URL gets the spelling check (step 2 of [What it does](#what-it-does)). Keep it at least `max_urls` |
| `max_lookups` | integer | `1000` | Most index reads per task (per attempt) to locate its logical inputs |
| `max_writes_per_owner` | integer | `1000` | Most index entries per owner and `budget_window` (overwrites count too) |
| `budget_window` | number (seconds, at least 1) | `86400` | Window of the write budgets, fixed from an owner's first write in it; at most the store's `max_ttl` for this plugin, which caps the counters' lifetime: with a longer window, the plugin fails every task (see below) |
| `index_unattributed_clients` | boolean | `false` | Whether service clients that name no user they act for get an index and an owner directory (all users behind such a client would share them) |
| `owner_qualified_urls` | boolean | `false` | Whether input URLs in the logical work dir or at a Node, and output URLs at a Node (outputs in the logical work dir but no Node's storage are rejected anyway), may name the caller's own directory (`<prefix><owner>/...`), which is then not mapped into it again, so that engines can use the owner's directory as their work dir (see [Engines that use their work dir](#engines-that-use-their-work-dir)). Other owners' directories are still mapped into the caller's. Not with `shared_work_dir: true` (the settings are refused) |
| `shared_work_dir` | boolean | `false` | Whether all owners share one layout below each Node's prefix, as in version 0.1.0, instead of an owner directory each. **Single-tenant deployments only** (see [Owner directories](#owner-directories)); the plugin logs a warning at startup |

The plugin has no parameters.

**Budget window and `max_ttl`:** the plugin store caps the lifetime of
the write budget counters at its `max_ttl` for this plugin
(`plugins.available."tes.data.placement".store.max_ttl`, else
`plugins.defaults.store.max_ttl`; FOCA's default: 30 days), so a longer
`budget_window` would give owners a new budget every `max_ttl`. The
plugin therefore refuses such settings: its `forward` step fails for every
task (a plugin error, logged with both values; clients get `503`, as no
backend can be tried), until `budget_window` is at most `max_ttl`. FOCA exposes `max_ttl` to plugins only through the
store of a call (`ctx.store.max_ttl`), not at startup, so the check runs
with the first task rather than when the gateway starts.

**Sizing the store:** each entry takes about 150 bytes of the namespace
(`max_namespace_size`, FOCA's default 16 MiB, about 100,000 entries).
Entries live for `ttl`, so one owner can keep up to `max_writes_per_owner`
× (`ttl` / `budget_window` + 1) entries alive: at the defaults and a
`ttl` of 30 days, about 31,000 entries (about 4.6 MB), so about 3 owners
that use their full budget fill 16 MiB. Size `max_namespace_size`,
`ttl` and the budget for the number of owners you expect. When the
namespace is full, outputs of accepted tasks aren't recorded
(`store_error`), and their readers go to the default Node, until entries
expire.

## Owner directories

By default, each owner gets a directory of its own below each Node's
prefix, and every URL of a task in the logical work dir or at a Node's
storage is mapped into the caller's directory in the backend's copy of the
task. So a task can't name another owner's objects: a URL that contains
another owner's directory ends up below the caller's own
(`s3://node-a-work/<caller>/<other>/…`). The task that the gateway stores
and returns keeps the client's URLs.

The **owner** is the owner of the location index (see
[Data stored](#data-stored)): the caller's issuer, subject type and subject,
and the user a service client acts for. The directory's name is the first 32
hexadecimal digits of the SHA-256 of these four values as a compact JSON
array (UTF-8, no spaces, empty strings for missing values), for example of
`["https://issuer.example.org","user","alice",""]`; no subject appears in
object paths. The name is a fixed function of the owner, with no secret,
so that tools that place objects for an owner outside the gateway can
compute it; isolation doesn't rely on it being secret. In Python:

```python
import hashlib, json

owner = [issuer, subject_type, subject, acting_for or ""]
encoded = json.dumps(owner, separators=(",", ":"), ensure_ascii=False)
directory = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]
```

Consequences:

- **Plain URLs in tasks:** by default, tasks name the logical URL or the
  plain URL at a Node (`s3://node-a-work/run/1/out.txt`), never the form
  with the owner directory: that is mapped again, to
  `s3://node-a-work/<owner>/<owner>/run/1/out.txt`, where nothing is. The
  owner directory is only for tools that read or write a Node's storage
  outside the gateway. With `owner_qualified_urls: true`, tasks may name
  the form with the caller's own directory, too (see
  [Engines that use their work dir](#engines-that-use-their-work-dir)).
- **Tasks without an owner** that use the work dir or a Node's storage are
  rejected (`403`), rather than writing to a directory nobody owns.
- **Staged inputs:** objects that the engine or the user places at a Node's
  storage outside the gateway (for example inputs staged at the
  `default_node`) must be placed in the owner's directory, or the owner's
  tasks won't find them.
- **Direct reads:** clients that read outputs from a Node's storage outside
  the gateway find them in the owner's directory.
- **Outside the gateway:** anything that writes or reads a Node's storage
  without passing the gateway must use `<prefix><owner>/...`, where
  `<prefix>` is the Node's prefix, or keep `shared_work_dir: true`
  (single-tenant deployments only). That includes staging tools, engines
  that read their work dir directly (for example an engine's own control
  files next to a task's outputs), and the pattern of a central Node whose
  prefix equals the logical prefix and that is the `default_node`: there,
  `s3://work/run/1/in.txt` is forwarded as
  `s3://work/<owner>/run/1/in.txt`, so an engine that staged
  `s3://work/run/1/in.txt` itself, or that looks for outputs at
  `s3://work/run/1/`, doesn't find them. With
  `owner_qualified_urls: true`, such engines can use the owner's directory
  as their work dir instead (see
  [Engines that use their work dir](#engines-that-use-their-work-dir)).
- **Forward phase only:** the mapping and the spelling check run in
  `forward`, so the isolation holds only for requests that pass it. A
  gateway that relays requests to backends outside the pipeline (for
  example later stages of a task re-sent from the stored task) must
  refuse, or map as the plugin does, the URLs that `StorageMap.locate()`
  or `StorageMap.check_spelling()` act on.
- **One owner per identity:** a user acting through a service client (for
  example a WES gateway) and the same user calling directly are different
  owners, with different directories (see [Limits](#limits), "Same
  identity").
- **Isolation needs the storage's help, too:** the owner directories keep
  the tasks of one owner from naming the objects of another in their input
  and output URLs, as far as the gateway recognises them as URLs of a
  Node's storage (other spellings of a Node's scheme and host are
  rejected; see step 2 of [What it does](#what-it-does)). A backend that
  holds storage credentials for a Node's whole prefix can still reach
  every directory through an address of the storage that the settings
  don't name (for example another host name of the same storage, or a
  path-style URL of a bucket configured as `s3://<bucket>/`), or through
  the tasks' own commands; credentials scoped per owner or per task are a
  matter for the backends and the storage.

`shared_work_dir: true` keeps the layout of version 0.1.0: all owners share
the paths below each Node's prefix, and tasks without an owner read from
the `default_node`. Use it **only for single-tenant deployments**: where
backends can read or write a Node's storage, the tasks of any owner can
then read, overwrite or delete the objects that the tasks of others wrote.
The plugin logs a warning at startup when it is on.

### Engines that use their work dir

Engines that stage files in their work dir, or read it directly (for
example their own control files next to a task's outputs), can work with
owner directories if their work dir is the owner's directory, for example
`s3://work/<owner>/` at a central Node whose prefix is the logical prefix
and that is the `default_node`. The admin sets
`owner_qualified_urls: true`; the engine stays as it is, with only its
work dir set to the owner's directory (see "Finding the directory" below
for its name). Then:

- **URLs keep the caller's own directory:** a task's input or output URL
  in the logical work dir or at a Node whose path starts with the caller's
  directory (`s3://work/<owner>/run/1/in.txt`, or the directory itself)
  is forwarded with it, once: the gateway takes its path without the
  directory (`run/1/in.txt`) and maps that into the directory as usual.
  The engine finds the outputs where it looks for them. Outputs must still
  be written to a Node's storage: an output in the logical work dir, with
  or without the directory, is rejected (`422`, step 2) unless a Node's
  prefix is the logical prefix (see [Limits](#limits)).
- **Staged files are read where they are:** where a Node's prefix is the
  logical prefix (the central Node), an input URL with the caller's
  directory names that Node's object, like any URL at a Node: it is
  forwarded as it is, without index lookup, so the engine's tasks read
  the files it staged there itself, even if the index names another Node
  for that path or a directory around it. Plain logical URLs
  (`s3://work/run/1/in.txt`) still resolve by the index.
- **One index entry per path:** outputs are recorded under their path
  without the directory (`run/1/out.txt`), with or without it in the URL,
  so plain logical inputs find them. Without a central Node, a logical
  URL with the directory resolves by the index like the plain one.
- **No access to other owners:** only the caller's own directory is
  taken off, and only as the first segment, spelled exactly as computed
  (32 lowercase hexadecimal digits; paths have no percent-encoding or dot
  segments). Every other path, also one that names another owner's
  directory, is mapped into the caller's directory as before
  (`s3://work/<caller>/<other>/...`). The physical URLs that a task can
  reach are those below the caller's directory, with or without the
  setting.
- **One directory taken off:** `s3://work/<owner>/<owner>/a` is the path
  `<owner>/a` in the caller's directory. A path whose first segment is
  the caller's own directory name means the directory itself with the
  setting, and a sub-directory of that name without it: turn the setting
  on before engines write such paths.
- **Finding the directory:** the directory's name is a fixed function of
  the owner as the gateway sees it (see above), with no secret: the
  issuer, subject type and subject of the token that calls the gateway,
  and the user that a service client acts for. A user that calls the
  gateway directly computes it from the claims of its own token; a WES
  gateway that calls it as a service client, for a user, computes it
  from its own client and that user (a different directory than the
  user's own; see "One owner per identity"). The same name holds at every
  Node.
- **Where outputs are:** outputs are written where the task's URLs say.
  An engine that reads its work dir directly finds the outputs of tasks
  that write to the central Node; outputs written to other Nodes are in
  the owner's directory there (`<prefix of the Node><owner>/...`), and are
  found by later tasks through the index, not by the engine's direct
  reads.

## Upgrading

### From 0.1.0

Owner directories are the new default (breaking). Objects written under
the shared layout of 0.1.0 are **not moved**, and the index entries of
0.1.0 now point into the owners' directories, where those objects aren't:
the tasks that read them fail. Either:

- keep reading the old objects with the old layout: set
  `shared_work_dir: true` (single-tenant deployments only, see above); or
- move the objects of each owner into its directory at each Node (see
  [Owner directories](#owner-directories) for its name), or let them
  expire and re-run the tasks that wrote them.

Tasks without an owner that use the work dir or a Node's storage are now
rejected (`403`), unless `shared_work_dir: true`; with 0.1.0, they read
from the `default_node`.

URLs at the host of the logical prefix or of a Node's prefix that aren't
spelled as prefixes are (step 2 of [What it does](#what-it-does)) are now
rejected (`400`), also with `shared_work_dir: true`: for example
`https://storage.example.org//work/x`, or `http://` for an `https://`
prefix, with a path at or below the prefix. Spell them as the prefix is.
URLs anywhere with control characters or leading or trailing spaces, which
0.1.0 forwarded, are rejected, too, as are tasks with more than
`max_task_urls` input and output URLs (default 1000; `422`).

**Storage access outside the gateway:** staging tools, engines that read
their work dir directly, and the pattern of a central Node whose prefix
equals the logical prefix (for example the `default_node` where the engine
stages inputs) worked with 0.1.0, where that Node mapped the logical prefix
to itself. With owner directories, it maps it into each owner's directory:
anything that writes or reads Node storage outside the gateway must use
`<prefix><owner>/...` (see [Owner directories](#owner-directories),
"Outside the gateway"), or keep `shared_work_dir: true` (single-tenant
deployments only). Otherwise the tasks don't find staged inputs, and the
engine doesn't find their outputs.

**Rolling upgrades:** gateway processes of 0.1.0 and of this version map
logical paths to different physical paths, and share one index: while
both run, a task may read from the layout that the other version didn't
write. Upgrade all processes at once (stop-first), or keep clients from
using the work dir until all run the new version, as when the plugin is
first enabled.

## Data stored

In FOCA's plugin store (namespace of the distribution), per **owner** (the
caller's issuer, subject type and subject, and the user a service client
acts for) and **logical path**, both hashed into the key
(`ctx.store.key_for()`, keyed with the operator's
`plugins.defaults.store.key_secret` if set): `{"node": "<name>"}`, with
`"directory": true` for directory outputs, for
`ttl`; and per owner, the number of entries written in the current
`budget_window` (the write budget). Nothing else: no physical URLs (they follow
from the settings), no credentials, no task content. Callers without
identity, and service clients that name no user they act for (unless
`index_unattributed_clients`), get no entries: by default, their tasks
are rejected (`403`) if they use the logical work dir or a Node's storage;
with `shared_work_dir: true`, their logical inputs go to the default Node.

Entries are per identity, so callers never learn where the objects of
another identity are, and can't redirect its reads. With
`index_unattributed_clients`, all users behind a service client are one
identity: any of them can redirect the others' reads. Readers ignore
other fields of entries, so later versions can add some (for example whether an
object may leave its Node).

## Limits

- **Outputs must be written to a Node's storage**: this plugin doesn't
  rewrite logical output URLs, and rejects them. Writing outputs to the
  executing Node's storage is
  [foca-plugins#115](https://github.com/elixir-cloud-aai/foca-plugins/issues/115).
- **Routing doesn't use the index yet**: a task may be sent to another Node
  than the one that holds its inputs, and then reads them from there
  (`inputs_at_other_nodes`), with the backend's own storage access.
  Routing by the index is
  [foca-plugins#116](https://github.com/elixir-cloud-aai/foca-plugins/issues/116),
  an egress policy for objects that must not leave their Node
  [foca-plugins#117](https://github.com/elixir-cloud-aai/foca-plugins/issues/117).
  FOCA's plugin store has one namespace per distribution, so plugins of
  other distributions can't read the index.
- **No credentials:** the plugin rewrites URLs only; whether a backend can
  read or write a Node's storage is the backend's own business, as before.
  The owner directories separate the owners' objects only as far as the
  tasks' URLs go (see [Owner directories](#owner-directories)).
- **Entries expire** after `ttl` (at most the store's `max_ttl`); then the
  object counts as unknown (default Node or rejection). Set the store's
  `max_ttl` for this plugin to at least the retention of the work dir.
- **Recorded at acceptance:** outputs are recorded when the backend accepts
  the task, not when it writes them: FOCA runs gateway plugins when a task
  is created, and has no hook for the end of a task. So:
  - A task that fails leaves entries for objects that may not exist, which
    then fail the tasks that read them, as they would without the plugin.
  - **Concurrent writes of one path at two Nodes:** if a task writes a
    logical path at one Node while an earlier task that writes the same
    path at another Node still runs, the index names the Node of the task
    accepted last, even if the other task writes last. Readers then get the
    copy of the task accepted last; the other Node keeps a copy that the
    index doesn't name. Nothing is overwritten (each Node has its own
    storage), but the index can disagree with what a shared file system
    would show. Writes of one path at the same Node aren't affected (the
    storage keeps the last write, and the index names that Node). Outputs
    are recorded path by path: of two tasks whose acceptances are recorded
    at the same moment (by several gateway processes), each may win some
    of the paths they share.
    Engines that give each task a work dir of its own (for example
    Nextflow, whose task dirs are named by a unique hash) don't write one
    path twice; engines that write fixed paths can, if two runs share a
    work dir. Clients should give each run a work dir of its own below
    the logical prefix.
  - If the store fails while recording a task's outputs (`store_error`),
    the outputs not recorded keep their older entries.
- **Node names are stable:** entries name the Node, not its prefix.
  Changing a Node's prefix sends the readers of its live entries to the
  new prefix; give the new storage a new Node name instead.
- **Nearest entry wins:** an input resolves by its own entry first, then by
  the nearest enclosing directory output. A file entry is not replaced when a
  later task writes its enclosing directory at another Node, so the file
  then resolves to its older copy. The files of a directory input written
  by several tasks at several Nodes resolve to one Node only.
- **Lookups:** each logical input takes up to 32 index reads (its path and
  enclosing directories, cached per request); paths deeper than 32 levels
  below the prefix are looked up by their 32 nearest levels.
- **Write budget lockout:** an owner that has used its budget can't
  submit tasks with outputs at Nodes until its `budget_window` ends
  (later stages of its accepted tasks still run).
  Tasks of one owner submitted at the same time can pass the check
  together; those beyond the budget run, but their outputs aren't
  recorded (`budget_exceeded`).
- **Paths:** logical inputs and outputs whose paths hold `%`,
  whitespace, `?`, `#`, backslashes, dot segments or control characters
  are rejected (`400`), even if the storage would accept them.
- **Case of paths:** paths below a prefix are compared as spelled, also at
  `http(s)` Nodes (only scheme and host are case-insensitive): the plugin
  assumes that the storage treats paths as case-sensitive, as S3 and most
  object stores do. At a storage that doesn't, a URL such as
  `https://storage.example.org/WORK/x` for the prefix
  `https://storage.example.org/work/` names the same objects, but isn't
  mapped into the owner's directory.
- **Storage access outside the gateway:** staging tools, engines that read
  their work dir directly and a central `default_node` whose prefix equals
  the logical prefix must use the owner's directory (engines as their
  work dir, with `owner_qualified_urls: true`), or `shared_work_dir: true`
  (single tenant only); see [Owner directories](#owner-directories),
  "Outside the gateway", and
  [Engines that use their work dir](#engines-that-use-their-work-dir).
- **Forward phase only:** URLs are mapped and checked only in `forward`;
  gateways that relay requests outside it must refuse or map the URLs that
  `locate()` or `check_spelling()` act on (see
  [Owner directories](#owner-directories)).
- **URLs per task:** at most `max_task_urls` input and output URLs (default
  1000), as the spelling check runs on each of them.
- **Later stages (FOCA 0.25):** outputs that appear only in a later stage of
  a task are mapped into the owner's directory, but not recorded in the
  index, as FOCA has no `response` phase for later stages. Tasks that read
  them by their logical URL go to the `default_node`, or are rejected
  (`422`) without one. Name all outputs at Nodes in the first stage. As
  later stages record nothing, they take nothing from the write budget, and
  run also if it is used up. An input that one of the task's own outputs
  replaces (the same logical path, or a directory output around it) is read
  where the first stage read it: by then, the index names the Node of the
  output, which a failed first stage may never have written. The plugin keeps
  the locations of such inputs in the task's state if the output goes to
  another Node. FOCA limits the states of all plugins to 64 KiB per task: a
  task with very many long paths can exceed it, and then gets no later stage.
  If another task of the same owner writes the same logical path at another
  Node between the stages, the later stage may read that task's file: tasks
  that overwrite one path at the same time have no guaranteed content.
- **Fail closed:** keep the step's `on_failure` at `fail` (the default):
  with `skip`, a failed step would forward logical URLs unchanged.
- **Same identity:** a work dir written by one identity (for example a WES
  gateway's service client acting for a user) and read by another isn't
  shared: each has its own index and owner directory.

## FOCA versions

The plugin reads the plugin store's `max_ttl` (`ctx.store.max_ttl`), which
FOCA adds in 0.24.0. Like all plugins of the repository, it supports FOCA
0.24 and 0.25 (`foca>=0.24.0,<0.26`); CI tests it with FOCA 0.24.0, FOCA
0.25.0 and FOCA's `dev` branch. With the later stages of FOCA 0.25, see
[Limits](#limits), "Later stages".

## Installation

```bash
pip install foca-plugin-tes-data-placement
```

## Changelog

See [`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/data/placement/CHANGELOG.md).
