# Changelog of `foca-plugin-tes-routing-carbon`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-routing-carbon-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## Unreleased

### Features

- Add the plugin `tes.routing.carbon`: route TES tasks to the backends
  with the lowest estimated carbon emissions of their requested cores and
  memory first, from grid carbon intensity, PUE and power draw
  (#111, #113).
- Record estimates of the emissions per hour at the backend ranked first
  and at the default backend (`chosen_rate_estimate`,
  `default_rate_estimate`), so that the savings against the default
  routing can be estimated from the tasks routed, without a second run
  (#122, #126).
