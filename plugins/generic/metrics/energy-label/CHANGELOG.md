# Changelog of `foca-plugin-generic-metrics-energy-label`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-generic-metrics-energy-label-v<version>`. Each version lists its changes in the
sections of the release notes (Breaking changes, Features, Security, Fixes,
Documentation, Maintenance; empty ones left out), each entry with its issue
and pull request numbers (see "Releasing" in the docs).

## Unreleased

### Features

- Add the plugin `generic.metrics.energy-label`: grades the requested
  energy and the CO2e of each finished task against earlier tasks of the
  same tool, A (lowest) to G (highest), for its owner, counting each
  owner with at most `max_peers_per_owner` tasks (default 4), so that one
  owner can't dominate other users' grades (#176, #178).

### Maintenance

- Support FOCA 0.24 and 0.25 (`foca>=0.24.0,<0.26`), as all plugins do,
  tested against FOCA 0.24.0, FOCA 0.25.0 and FOCA's `dev` branch (#180,
  #181).
