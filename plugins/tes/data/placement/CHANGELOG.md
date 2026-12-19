# Changelog of `foca-plugin-tes-data-placement`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-data-placement-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## Unreleased

### Features

- Add the plugin `tes.data.placement`: a logical work dir mapped to the
  storage of each Node, and a location index of task outputs that logical
  inputs are resolved by (#114, #121). It needs FOCA 0.24.0, whose plugin
  store tells plugins its `max_ttl`: a `budget_window` longer than that
  fails the plugin's `forward` step.
