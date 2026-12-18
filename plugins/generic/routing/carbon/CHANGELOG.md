# Changelog of `foca-plugin-generic-routing-carbon`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-generic-routing-carbon-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## Unreleased

### Features

- Add the plugin `generic.routing.carbon`: route requests of any API to
  the backends with the lowest estimated carbon emissions of a reference
  workload first, from grid carbon intensity, PUE and power draw
  (#111, #113).
- Record estimates of the emissions per hour at the backend ranked first
  and at the default backend (`chosen_rate_estimate`,
  `default_rate_estimate`), so that the savings against the default
  routing can be estimated from the requests routed, without a second run
  (#122, #126).
- Take the carbon intensity of grid zones live from Wattnet (opt-in,
  `live`), refreshed in the background, with the last value for up to
  `max_age` and then the static values as the fallback; record each
  intensity used (also static ones), its source and its time (#127,
  #129).
