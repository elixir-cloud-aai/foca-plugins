# Changelog of `foca-plugin-tes-data-placement`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-data-placement-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## 0.2.0

Owner directories (breaking): each owner's objects are kept in a
directory of its own below each Node's prefix, so that the tasks of one
owner can no longer read, overwrite or delete what the tasks of another
owner wrote, and other spellings of URLs at a prefix are rejected. Objects
written with 0.1.0 aren't moved, tasks without an owner that use the work
dir or a Node's storage are rejected (unless `shared_work_dir: true`), and
processes of 0.1.0 and 0.2.0 must not run side by side: read the upgrade
notes before upgrading
([README, "Upgrading", "From 0.1.0"](https://github.com/elixir-cloud-aai/foca-plugins/blob/foca-plugin-tes-data-placement-v0.2.0/plugins/tes/data/placement/README.md#from-010)).
It needs FOCA 0.24, as 0.1.0 does.

### Breaking changes

- Keep each owner's objects in a directory of its own below each Node's
  prefix, named by a hash of the owner (issuer, subject type, subject and
  the user a service client acts for): every URL of a task in the logical
  work dir or at a Node's storage is mapped into the caller's directory,
  and tasks without an owner that use them are rejected (`403`; not with
  `shared_work_dir: true`, see below). Objects written with 0.1.0 aren't
  moved: set `shared_work_dir: true` to keep the shared layout of 0.1.0
  (single-tenant deployments only), or move them (README, "Upgrading")
  (#159, #160).
- Reject URLs at the host of the logical prefix or of a Node's prefix that
  aren't spelled as prefixes are, and URLs with control characters or
  leading or trailing spaces, also with `shared_work_dir: true` (see
  Security; README, "Upgrading") (#159, #160).
- `LocationIndexPlugin.outputs()` returns mutable mappings, like
  `inputs()`, as outputs at Nodes are rewritten: subclasses must return
  the payload's own items. The new function `owner_segment()` gives the
  name of an owner's directory (#159, #160).

### Security

- Owners no longer share one layout at each Node by default (unless
  `shared_work_dir: true`): where backends hold storage credentials for a
  Node's prefix, the tasks of one owner could read, overwrite or delete
  the objects that the tasks of another owner wrote. The owner directories
  hold for the URLs that the plugin recognises as a Node's; what they
  don't cover (other addresses of the storage, the tasks' own commands) is
  in the README, "Owner directories" (#159, #160).
- Reject other spellings of URLs at a prefix, which storage clients may
  read as URLs below it: URLs with control characters or leading or
  trailing spaces, and URLs at the host of a prefix as clients may read it
  (whatever the scheme and port, IP addresses in canonical form) whose
  path resolves to the prefix or below it, but that the plugin doesn't
  match to the prefix. Control characters in paths below a prefix are
  unsafe (#159, #160).

## 0.1.0

The first release of the plugin (experimental): it maps a logical work dir
that workflow engines use to the storage of each Node, records per owner
at which Node each output of an accepted task was written, and rewrites
logical input URLs to the Node that holds the object. The index holds Node
names only, and each owner's writes are limited by a budget. It needs FOCA
0.24.0. Outputs are recorded when a backend accepts the task, as FOCA has
no hook for the end of a task: of two tasks that write one path at
different Nodes at the same time, the index names the one accepted last,
not the one that writes last (README, "Limits").

### Features

- Add the plugin `tes.data.placement`: a logical work dir mapped to the
  storage of each Node, and a location index of task outputs that logical
  inputs are resolved by (#114, #121). It needs FOCA 0.24.0, whose plugin
  store tells plugins its `max_ttl`: a `budget_window` longer than that
  fails the plugin's `forward` step. Rejection messages show URLs without
  user information, query, fragment and what follows a `%`, backslash or
  whitespace, as failure records keep them (#146, #147).

### Maintenance

- Require FOCA 0.24 (`foca>=0.24.0,<0.25`), tested against FOCA 0.24.0
  and FOCA's `dev` branch: from release train 0.5.0 on, all plugins
  support the current FOCA minor version only (#136, #137, #148, #149).
