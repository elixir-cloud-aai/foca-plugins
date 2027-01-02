# Changelog of `foca-plugin-tes-data-placement`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-data-placement-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## 0.4.0

The location index follows the tasks: outputs count as written when their
task completes, not when a backend accepts it, and outputs of failed or
canceled tasks are dropped. That works on gateways that tell plugins when a
task finished (proTES 0.11.0 or later). **Breaking with proTES:** the app and
the worker don't start without a key secret of the plugin store, and setting
one for the first time makes the index, and all other entries of the store,
unreachable. Let running workflows finish first, and read the upgrade notes
([README, "Upgrading", "From
0.3.1"](https://github.com/elixir-cloud-aai/foca-plugins/blob/foca-plugin-tes-data-placement-v0.4.0/plugins/tes/data/placement/README.md#from-031)).
It needs FOCA 0.24 or 0.25, as 0.3.1 does. It can't be added to the proTES
images 0.11.0 and 0.12.0, which contain an older version: wait for a proTES
release that pins it (planned: 0.13.0), or build proTES with the new pin.

### Breaking changes

- With proTES, the plugin store needs a key secret
  (`plugins.defaults.store.key_secret`, or the environment variable
  `FOCA_PLUGINS_STORE_KEY_SECRET`), as the plugin now learns when tasks finish:
  the app and the worker don't start without it. Setting it for the first time
  makes all earlier entries of the store unreachable, the location index
  included. The worker now loads all available plugins, and needs the files that
  they check (README, "Upgrading", "From 0.3.1") (#145, #206, #213).

### Features

- Record outputs as written when their task completes, not when a backend
  accepts it, on gateways that call the hook `on_task_finished` (proTES 0.11.0
  or later): of two tasks that write one path at different Nodes, the index
  names the one that ended last, and outputs of failed or canceled tasks are
  dropped. Outputs of unfinished tasks are found only if no finished write is
  known. Other gateways resolve inputs as before. The plugin store needs more
  space: about 180 bytes per output instead of 150, and 310 to 430 for outputs
  whose task hasn't finished, or on gateways that don't call the hook (README,
  "Finished tasks" and "Sizing the store") (#145, #206).

## 0.3.1

Two fixes for later stages of a task (FOCA 0.25): they no longer fail if the
owner's write budget is used up, and they read an input that the task itself
replaces at another Node from where the first stage read it. Upgrade if a
plugin of your gateway starts later stages, such as `tes.cache.tasks`, which
runs a failed task once more; without one, nothing changes. No configuration
changes.

### Fixes

- Don't check the write budget for later stages of a task (FOCA 0.25), which
  record nothing in the index: an owner whose budget was used up got no
  further stage (#199, #200, #202).
- Read an input that the task's own output replaces (the same logical path,
  or a directory output around it) in later stages (FOCA 0.25) where the
  first stage read it: a rerun could be sent to the output's Node, where the
  failed first stage had written nothing (#199, #204).

### Documentation

- Remove the limit with the job cache `tes.cache.tasks` from the README: the
  cache no longer compares URLs (#139, #144).

## 0.3.0

Work dirs for engines, and support for FOCA 0.25: with the new setting
`owner_qualified_urls` (off by default), tasks can name their owner's own
directory in URLs, so that a workflow engine can use that directory as its
work dir (README, "Engines that use their work dir"). Without the setting,
URLs are mapped as in 0.2.0. Outputs at a Node's bare prefix are now found
as directories. The plugin installs alongside FOCA 0.24 and 0.25.

### Features

- Let engines use the owner's directory as their work dir: with
  `owner_qualified_urls: true`, input URLs in the logical work dir or at
  a Node, and output URLs at a Node, that name the caller's own directory
  (`<prefix><owner>/...`) keep it, rather than being mapped into it again;
  outputs are recorded under their paths without the directory, and at a
  Node whose prefix is the logical prefix, input URLs with the directory
  are read there without index lookup, so that engines read the files
  they staged; other owners' directories are still mapped into the
  caller's (#164, #170).

### Fixes

- Record an output at a Node's bare prefix (for example `s3://node-a-work/`)
  as a directory output, also without `owner_qualified_urls`, so that inputs
  below it are found (#164, #170).

### Documentation

- Say in the README that `lineage_locations` of `tes.cache.tasks` must not
  overlap the prefixes while `owner_qualified_urls` is on, that outputs that
  appear only in a later stage (FOCA 0.25) aren't recorded in the index, and
  that write budgets hold per process without a shared plugin store (#193,
  #195).

### Maintenance

- Support FOCA 0.25 (`foca>=0.24.0,<0.26`), tested against FOCA 0.24.0,
  FOCA 0.25.0 and FOCA's `dev` branch (#180, #181).

## 0.2.0

Owner directories (breaking): each owner's objects are kept in a
directory of its own below each Node's prefix, so that the tasks of one
owner can no longer read, overwrite or delete what the tasks of another
owner wrote, and other spellings of URLs at a prefix are rejected. Objects
written with 0.1.0 aren't moved, tasks without an owner that use the work
dir or a Node's storage are rejected (unless `shared_work_dir: true`), and
processes of 0.1.0 and 0.2.0 must not run side by side. Anything that
writes or reads Node storage outside the gateway (staging tools, engines
that read their work dir directly, a central `default_node` whose prefix
equals the logical prefix) must now use `<prefix><owner>/...`, or keep
`shared_work_dir: true` (single tenant only): such a Node no longer maps
the logical prefix to itself. Read the upgrade notes before upgrading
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
  (single-tenant deployments only), or move them (README, "Upgrading").
  A Node whose prefix equals the logical prefix (for example a central
  `default_node`) maps it into each owner's directory below the same
  prefix, no longer to itself: tools and engines that write or read Node
  storage outside the gateway must use `<prefix><owner>/...`, or keep
  `shared_work_dir: true` (README, "Owner directories", "Outside the
  gateway") (#159, #160, #161, #165).
- Reject URLs at the host of the logical prefix or of a Node's prefix that
  aren't spelled as prefixes are, and URLs with control characters or
  leading or trailing spaces, also with `shared_work_dir: true` (see
  Security; README, "Upgrading") (#159, #160).
- Reject tasks with more than `max_task_urls` input and output URLs in
  total (new setting, default 1000), with `422`, before any other check:
  it bounds the cost of the spelling check, which every URL gets
  (#161, #165).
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
  in the README, "Owner directories". They hold only for requests that
  pass `forward`: gateways that relay requests to backends outside it must
  refuse or map the URLs that `locate()` or `check_spelling()` act on
  (#159, #160, #161, #165).
- Reject other spellings of URLs at a prefix, which storage clients may
  read as URLs below it: URLs with control characters or leading or
  trailing spaces, and URLs at the host of a prefix as clients may read it
  (whatever the scheme and port, IP addresses in canonical form) whose
  path resolves to the prefix or below it, but that the plugin doesn't
  match to the prefix: also a special scheme (`http`, `https`, `ws`,
  `wss`, `ftp`) or a prefix's scheme followed by fewer or more than two
  slashes or backslashes (`https:host/path`, `https:/host/path`,
  `http:\\host`), which WHATWG URL parsers and curl read as `://`,
  IPv4-mapped IPv6 addresses of an IPv4 host (`[::ffff:10.0.0.5]`) and
  IPv6 hosts with a zone ID. Control characters in paths below a prefix
  are unsafe. Rejection messages leave out user information also of URLs
  spelled without `//`, and describe a URL that starts with whitespace or
  a control character instead of showing it (#159, #160, #161, #165).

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
