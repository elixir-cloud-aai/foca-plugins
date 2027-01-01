# Changelog of `foca-plugin-generic-routing-carbon`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-generic-routing-carbon-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## 0.1.1

Support for FOCA 0.25: the plugin now installs alongside FOCA 0.24 and
0.25; it changes nothing else.

### Maintenance

- Support FOCA 0.25 (`foca>=0.24.0,<0.26`), tested against FOCA 0.24.0,
  FOCA 0.25.0 and FOCA's `dev` branch (#180, #181).

## 0.1.0

The first release of the plugin (experimental): it orders the backends of
requests of any API by the estimated carbon emissions of a reference
workload, from grid carbon intensity (static per zone, or live from
Wattnet as an opt-in), PUE and power draw, and records the estimates for
the backend ranked first and for the default backend, so that savings can
be estimated without a second run. It requires FOCA 0.24.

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

### Maintenance

- Require FOCA 0.24 (`foca>=0.24.0,<0.25`), tested against FOCA 0.24.0
  and FOCA's `dev` branch: from release train 0.5.0 on, all plugins
  support the current FOCA minor version only (#136, #137, #148, #149).
