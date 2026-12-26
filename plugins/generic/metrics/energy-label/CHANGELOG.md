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
  same tool, A (lowest) to G (highest), for its owner (#176, #178).
  Each owner counts with at most `max_peers_per_owner` tasks (default 4)
  in the peers of a class, so that one owner can't dominate other users'
  grades or push their tasks out of the window (#176, #178).
