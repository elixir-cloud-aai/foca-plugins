# Changelog of `foca-plugin-tes-cache-tasks`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-cache-tasks-v<version>`. Each version lists its
changes in the sections of the release notes (Breaking changes, Features,
Security, Fixes, Documentation, Maintenance; empty ones left out), each
entry with its issue and pull request numbers (see "Releasing" in the
docs).

## Unreleased

### Documentation

- Say in the README and the design that proTES 0.12.0 is released (#213).

## 0.1.0

The first release of the plugin (experimental), the counting stage of a job
cache for TES gateways: it recognises the tasks of an owner that repeat an
earlier one, by a hash of their inputs' bytes, and counts them, with the run
time and core-seconds that a copy would have saved. **It only counts:** it
reuses no results, and stops or copies no task. The hash is computed at the
TES service, by a small first executor (the hash step) that the plugin adds
to the tasks of the backends that you list.

- **It needs proTES 0.12.0, which isn't released yet,** and FOCA 0.25. The
  latest proTES release, 0.11.0, has FOCA 0.24, so the plugin can't be
  installed with it.
- **Don't combine it with `tes.metrics.usage` in one pipeline:** proTES
  takes the answer of only one of them when a task finishes (README,
  "Limits").
- **List only backends that run executors on `linux/amd64`:** the published
  image of the hash step is for that platform only. Elsewhere, the step can't
  start, and each task runs a second time without it.
- **It needs a store that all processes of the gateway share:** with the
  store turned off, or without a database, no task gets the step
  (`store_not_shared`).
- **It raises the tasks' values in usage records, estimates and energy
  grades:** they include the time of the step and, if a task ran once more
  without the step, the whole failed first stage (README, "Limits").
- Set `step_image` to the image of the hash step of the same version by
  digest (README, "The image of the step").

### Features

- Add the plugin `tes.cache.tasks`: it adds the hash step to the tasks of the
  backends in `backends`, compares the hashes of each owner's tasks (image,
  command, environment, paths and backend must be the same, too), and keeps
  daily counts of the tasks that could have been copied and of the run time
  and core-seconds that copying would have saved. Owners opt out with the
  tag `cache.mode=off`, and declare network use with `cache.network=true`
  (#107, #112, #123, #124, #125, #128, #130, #131, #132, #139, #144).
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
- Say in the README how to look up and verify the image of the hash step, and
  which proTES version the plugin needs (#199, #203).

### Maintenance

- Require FOCA 0.25 (`foca>=0.25.0,<0.26`), which retries refused tasks and
  runs the `forward` phase for later stages of tasks; tested against FOCA
  0.25.0 and FOCA's `dev` branch (#139, #144).
- Update the base image of the hash step image
  (`python:3.13-slim-trixie`, new digest) (#190, #191).
