# Changelog of `foca-plugin-tes-metrics-energy-label`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-metrics-energy-label-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left out),
each entry with its issue and pull request numbers (see "Releasing" in the
docs).

## Unreleased

### Documentation

- Explain the minimum of `min_peers` without a setting of proTES (#207, #212).
- Say that the hash step and the reruns of `tes.cache.tasks` raise the values
  and grades of a task (#199, #204).
- Remove the limit about copy tasks of the job cache `tes.cache.tasks` from
  the README: the cache no longer makes any (#139, #144).

## 0.1.0

The first release of the plugin (experimental), the TES variant of
`generic.metrics.energy-label`: it grades the energy that each completed
TES task requested, and its CO2e, against earlier tasks of the same tool or
image, from A (lowest) to G (highest), for the task's owner. It needs the
first proTES release with
[proTES#639](https://github.com/elixir-cloud-aai/proTES/issues/639). It
supports FOCA 0.24 and 0.25, so it doesn't install alongside proTES 0.10.0,
which has FOCA 0.23. On gateways that several users share, set the plugin
store's `key_secret` (README, "Privacy").

### Features

- Add the plugin `tes.metrics.energy-label`: grades the requested energy
  and the CO2e of each completed TES task against earlier tasks of the same
  tool (bio.tools or RRID identifier from the task's tags, else the
  executor image), A (lowest) to G (highest), for its owner; the TES
  variant of `generic.metrics.energy-label` (#177, #186).
- Keep the label that a task has from an earlier delivery if the plugin store
  fails: the plugin raises the error, whereas an answer `None` would make
  proTES remove the label (#192, #194).

### Security

- Hide single tasks behind the grades: values are kept and compared only in
  steps of a factor of about 1.4, so that a user who varies requests finds the
  bounds of a step, not another user's value, and an owner gets grades for at
  most `max_grades_per_owner` tasks (default 20) per class and day. Known
  limit: several cooperating accounts can still narrow down the steps of
  other users' tasks (README, "Privacy") (#192, #194).
- Limit what one owner can add to the plugin's store, which all users share:
  at most `max_classes_per_owner` classes (default 200) within the store's
  `max_ttl`, and 1000 notes per day, so that one user with ever new tool
  tags can't keep other users from getting grades (#187, #188).

### Documentation

- Say in the README that the limits per owner and the peers hold per process
  without a shared plugin store, and that copy tasks of `tes.cache.tasks` count
  as runs of the tool unless `copy_image` is outside the trusted namespaces
  (#193, #195).
