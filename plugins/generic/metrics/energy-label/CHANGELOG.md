# Changelog of `foca-plugin-generic-metrics-energy-label`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-generic-metrics-energy-label-v<version>`. Each version lists its changes in the
sections of the release notes (Breaking changes, Features, Security, Fixes,
Documentation, Maintenance; empty ones left out), each entry with its issue
and pull request numbers (see "Releasing" in the docs).

## 0.1.0

The first release of the plugin (experimental): it grades the energy that
each finished task requested, and its CO2e, against earlier tasks of the
same tool, from A (lowest) to G (highest), for the task's owner. It works
on the gateway's hook for finished tasks (`on_task_finished`) and needs the
task's tool from it, which proTES passes from the release with
[proTES#639](https://github.com/elixir-cloud-aai/proTES/issues/639) on;
with proTES 0.10.0 and earlier, it gives no grades. It supports FOCA 0.24
and 0.25.

### Features

- Add the plugin `generic.metrics.energy-label`: grades the requested
  energy and the CO2e of each finished task against earlier tasks of the
  same tool, A (lowest) to G (highest), for its owner, counting each
  owner with at most `max_peers_per_owner` tasks (default 4), so that one
  owner can't dominate other users' grades (#176, #178).

### Security

- Hide single tasks behind the grades: values are kept and compared only in
  steps of a factor of about 1.4, so that a user who varies requests finds the
  bounds of a step, not another user's value, and an owner gets grades for at
  most `max_grades_per_owner` tasks (default 20) per class and day (#192,
  #194).
- Limit what one owner can add to the plugin's store, which all users share:
  at most `max_classes_per_owner` classes (default 200) within the store's
  `max_ttl`, and 1000 notes per day, so that one user with ever new tools
  can't keep other users from getting grades (#187, #188).

### Fixes

- Raise errors of the plugin store instead of answering `None`, with which
  proTES removes the label that a task has from an earlier delivery (#192,
  #194).

### Documentation

- Say in the README that the limits per owner and the peers hold per process
  without a shared plugin store, and that copy tasks of `tes.cache.tasks` count
  as runs of the tool unless `copy_image` is outside the trusted namespaces
  (#193, #195).
- Name the settings of proTES that labels need (#193, #195).
- Link the changelog by absolute URL in the README, so that the link works on
  PyPI (#193, #195).

### Maintenance

- Support FOCA 0.24 and 0.25 (`foca>=0.24.0,<0.26`), as all plugins do,
  tested against FOCA 0.24.0, FOCA 0.25.0 and FOCA's `dev` branch (#180,
  #181).
