# tes.data.placement

<!-- --8<-- [start:summary] -->
A logical work dir and a location index for TES gateways that federate
several Nodes: workflow engines keep one logical work dir (a URL prefix),
the plugin maps it to the storage of each Node, records at which Node each
output of a task was written, and rewrites logical input URLs to the Node
that holds the object. The index holds Node names only: no credentials,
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
| FOCA | 0.19, 0.20, 0.21, 0.22, 0.23 (`>=0.19.0,<0.24`) |

Part of federated data placement
([generic-issues#235](https://github.com/elixir-cloud-aai/generic-issues/issues/235)):
outputs stay at the Node that computed them, and tasks go to their data.
This plugin provides the first building block, the logical work dir and the
location index. Writing outputs to the executing Node's storage, routing by
the index, an egress policy and an aggregation Node follow (see
[Limits](#limits)).

## What it does

The admin configures a **logical prefix** (e.g., `s3://work/`), which the
workflow engine uses as its work dir, and the **physical prefix** of each
Node's storage (e.g., `s3://fi-work/` for the Node `fi`). A logical URL maps
to the same path below each Node's prefix: `s3://work/run/1/out.txt` is
`s3://fi-work/run/1/out.txt` at `fi`.

`forward` (per attempt, on the copy of the task for the backend):

1. Rejects the task (`400`) if a logical input URL has dot segments (`.`,
   `..`, also percent-encoded), a backslash, `?`, `#` or whitespace, as its
   physical URL could leave the Node's prefix; and (`422`) if the task has
   more than `max_urls` logical inputs, or more than `max_urls` outputs at
   Nodes.
2. Rewrites the URL of each **logical input** (`inputs[].url` below the
   logical prefix) to the physical URL at the Node that holds the object:
   the Node of the input's entry in the caller's index, else of the
   nearest enclosing directory with an entry (a directory output), else
   the `default_node`. Without `default_node`, a logical input of unknown
   location fails the task (`422`). Inputs elsewhere, and inputs with
   `content`, stay as they are.
3. Notes the **outputs at Nodes**: outputs (`outputs[].url`) below a
   Node's physical prefix, with that Node and their logical path.

`response` (the attempt that the backend accepted): records each noted
output in the caller's index, under its logical path, with the Node whose
storage it was written to. A later write of the same path wins.

The task that the gateway stores and returns to the client keeps its
logical URLs: `forward` changes only the backend's copy. Errors of the
plugin store fail the `forward` step (logical URLs are never forwarded
unresolved); in `response`, after the backend accepted the task, they are
recorded (`store_error`) instead.

Annotations (counts only): `inputs_from_index` and `inputs_at_default_node`
(logical inputs resolved by the index or sent to the default Node),
`inputs_at_other_nodes` (logical inputs at another Node than the
backend's, if the backend has the `node_label` label), `stale_entries`
(entries of Nodes no longer configured, ignored), `outputs_recorded`,
`outputs_unrecorded` and `store_error`.

## Configuration

```yaml
plugins:
  available:
    tes.data.placement:
      distribution: foca-plugin-tes-data-placement
      config:
        prefix: s3://work/
        nodes:
          fi:
            prefix: s3://fi-work/
          cz:
            prefix: https://storage.example.org/work/
        default_node: cz
      # keep index entries as long as the objects (FOCA's default: 30 days)
      store:
        max_ttl: 7776000
  pipeline:
    - id: placement
      alternatives:
        - plugin: tes.data.placement
```

Backends name their Node with a label (`node_label`, default `node`), e.g.,
`labels: {node: fi}` in proTES' backend list; it is used for the annotation
`inputs_at_other_nodes` only.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `prefix` | string | required | Logical prefix of the work dir (scheme and host or bucket; no user information, query, fragment or dot segments). It may equal one Node's prefix, e.g., of the central storage where the engine stages inputs; that Node then maps it to itself |
| `nodes` | map of Node name to `{prefix}` | required (1-64) | Physical prefix of each Node's storage; prefixes must not overlap each other or the logical prefix (except equal to it). Names: lowercase letters, digits, `.`, `_`, `-` |
| `node_label` | string | `node` | Label of backends that names their Node |
| `default_node` | string | none | Node that holds the logical objects that the index doesn't know (e.g., staged inputs, expired entries); without, tasks reading such objects are rejected |
| `ttl` | number (seconds) | the store's `max_ttl` | How long index entries are kept; at most `plugins.available."tes.data.placement".store.max_ttl` |
| `max_urls` | integer | `1000` | Most logical inputs, and most outputs at Nodes, per task |

The plugin has no parameters. Keep the step's `on_failure` at `fail` (the
default): with `skip`, a failed step would forward logical URLs unchanged.

## Data stored

In FOCA's plugin store (namespace of the distribution), per **owner** (the
caller's issuer, subject type and subject, and the user a service client
acts for) and **logical path**, both hashed into the key
(`ctx.store.key_for()`, keyed with the operator's
`plugins.defaults.store.key_secret` if set): `{"node": "<name>"}`, for
`ttl`. Nothing else: no physical URLs (they follow from the settings), no
credentials, no task content. Callers without identity get no entries, and
their logical inputs go to the default Node.

Entries are per owner, so callers never learn where another caller's
objects are, and can't redirect another caller's reads. Readers ignore
other fields of entries, so later versions can add some (e.g., whether an
object may leave its Node).

## Limits

- **Outputs must be written to a Node's storage** to be recorded: this
  plugin doesn't rewrite logical output URLs. Writing outputs to the
  executing Node's storage is
  [foca-plugins#115](https://github.com/elixir-cloud-aai/foca-plugins/issues/115);
  until then, only outputs that tasks write below a Node's physical prefix
  (or below the logical prefix, if a Node's prefix equals it) are indexed.
- **Routing doesn't use the index yet**: a task may be sent to another Node
  than the one that holds its inputs, and then reads them from there
  (`inputs_at_other_nodes`), with the backend's own storage access.
  Routing by the index is
  [foca-plugins#116](https://github.com/elixir-cloud-aai/foca-plugins/issues/116),
  an egress policy for objects that must not leave their Node
  [foca-plugins#117](https://github.com/elixir-cloud-aai/foca-plugins/issues/117).
  FOCA's plugin store has one namespace per distribution, so the plugins
  that read the index must be part of this distribution.
- **No credentials:** the plugin rewrites URLs only; whether a backend can
  read or write a Node's storage is the backend's own business, as before.
- **Entries expire** after `ttl` (at most the store's `max_ttl`); then the
  object counts as unknown (default Node or rejection). Set the store's
  `max_ttl` for this plugin to at least the retention of the work dir.
- **Recorded at acceptance:** outputs are recorded when the backend accepts
  the task, not when it writes them; a task that fails leaves entries for
  objects that may not exist, which then fail the tasks that read them, as
  they would without the plugin.
- **Directory inputs** resolve by their own entry or an enclosing one; the
  files of a directory written by several tasks at several Nodes resolve
  to one Node only.
- **Lookups:** each logical input takes up to 32 store reads (its path and
  enclosing directories, cached per request); paths deeper than 32 levels
  below the prefix are looked up by their 32 nearest levels.
- **Same owner:** a work dir written by one identity (e.g., a WES gateway's
  service client) and read by another isn't shared.

## Installation

```bash
pip install foca-plugin-tes-data-placement
```

## Changelog

See [`CHANGELOG.md`](CHANGELOG.md).
