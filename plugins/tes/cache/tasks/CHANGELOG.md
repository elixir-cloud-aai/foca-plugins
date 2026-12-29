# Changelog of `foca-plugin-tes-cache-tasks`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-cache-tasks-v<version>`. Each version lists its
changes in the sections of the release notes (Breaking changes, Features,
Security, Fixes, Documentation, Maintenance; empty ones left out), each
entry with its issue and pull request numbers (see "Releasing" in the
docs).

## Unreleased

### Breaking changes

- The plugin recognises a task's inputs by a hash of their bytes, which a
  first executor (the hash step) computes at the TES service, and only
  counts the tasks of an owner that could have been copied, with the run
  time and core-seconds that copying would have saved: it no longer
  rewrites tasks into copy tasks, routes or reads the gateway's tasks. The
  settings `gateway_url`, `copy_image`, `copy_command`, `copy_resources`,
  `max_outputs`, `max_inputs`, `immutable_urls`, `probe_etags`,
  `lineage_locations`, `max_lineage_checks` and
  `cache_unattributed_clients` and the parameter `reuse` are gone;
  `step_image` is required, and `backends` lists the backends whose tasks
  get the step. Configurations of the earlier, unreleased
  version are refused (#139, #144).
- Require FOCA 0.25 (`foca>=0.25.0,<0.26`) and the first proTES release
  after 0.11.0, which runs the `forward` phase for later stages of tasks and
  lets plugins ask for a retry of refused tasks (#139, #144).

### Features

- Add the plugin `tes.cache.tasks`: an owner-scoped job cache for TES
  gateways (#107, #112, #123, #124, #125, #128, #130, #131, #132, #139, #144).
- Add the hash step, a program for a TES task's first executor that hashes
  the inputs that the TES service downloaded and prints one line with their
  combined hash, and its image `foca-plugin-tes-cache-tasks-hashstep`
  (#138, #140).
- Run a failed task once more without the hash step if nothing proves that
  the user's command started, and send a task that a backend refuses with
  the step to the same backend once more without it; both keep the changes
  of other plugins (#139, #144).
- Add the hash step only if the plugin has a store that all processes of the
  gateway share: with the store turned off, or without a database, tasks run
  without it (`store_not_shared`) (#199, #204).

### Security

- Tasks with an input, output, output path prefix or volume at, below or
  above `/.tes-cache`, `/usr`, `/lib`, `/lib64`, `/bin`, `/sbin` or `/etc`
  get no hash step, as they could replace the step's request, program or
  interpreter (#139, #144).
- Each owner's tasks get the hash step only up to `owner_daily_tasks` (500)
  a day, so that one owner can't fill the plugin's store and switch the cache
  off for all (#139, #144).
- The step's `max_entries` is derived from the task's requested memory, so
  that the step skips inputs with more files than fit instead of running
  out of the task's memory (#139, #144).

### Documentation

- Say that the published image of the hash step is for `linux/amd64` only,
  and that after a rerun of the safety rule, usage records, estimates and
  energy grades cover the failed first stage too (#199, #204).
- Link the changelog, the design and the Dockerfile by absolute URL in the
  README, so that the links work on PyPI (#146, #147, #193, #195).

### Maintenance

- Update the base image of the hash step image
  (`python:3.13-slim-trixie`, new digest) (#190, #191).
