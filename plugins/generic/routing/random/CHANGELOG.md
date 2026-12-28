# Changelog of `foca-plugin-generic-routing-random`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-generic-routing-random-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## 0.3.1

Support for FOCA 0.25: the plugin now installs alongside FOCA 0.24 and
0.25; it changes nothing else.

### Maintenance

- Support FOCA 0.25 (`foca>=0.24.0,<0.26`), tested against FOCA 0.24.0,
  FOCA 0.25.0 and FOCA's `dev` branch (#180, #181).

## 0.3.0

Moves to FOCA 0.24: the plugin now requires FOCA 0.24 and no longer
installs alongside FOCA 0.19 to 0.23 (use 0.2.0 there); it changes
nothing else.

### Breaking changes

- Require FOCA 0.24 (`foca>=0.24.0,<0.25`): FOCA 0.19 to 0.23 are no
  longer supported (use 0.2.0 there). From release train 0.5.0 on, all
  plugins support the current FOCA minor version only; tested against
  FOCA 0.24.0 and FOCA's `dev` branch (#136, #137, #148, #149).

### Documentation

- Link the changelog by absolute URL in the README, so that the link
  works on PyPI (#146, #147).

## 0.2.0

Support for FOCA 0.23: the plugin now installs alongside FOCA 0.19 to
0.23; FOCA 0.18 is no longer supported.

### Breaking changes

- Drop FOCA 0.18 (`foca>=0.19.0`), as all plugins of the repository
  do: `tes.routing.distance` needs FOCA 0.19's plugin store (#21).

### Maintenance

- Support FOCA 0.23 (`foca>=0.19.0,<0.24`), tested against FOCA 0.23.0
  (#96, #97).

## 0.1.3

Support for FOCA 0.21 and 0.22: the plugin now installs alongside FOCA
0.18 to 0.22.

### Maintenance

- Support FOCA 0.22 (`foca>=0.18.0,<0.23`), tested against FOCA 0.22.0
  (#61, #62).
- Support FOCA 0.21 (`foca>=0.18.0,<0.22`), tested against FOCA 0.21.0
  (#55, #56).

## 0.1.2

Support for FOCA 0.20: the plugin now installs alongside FOCA 0.18, 0.19
and 0.20.

### Maintenance

- Support FOCA 0.20 (`foca>=0.18.0,<0.21`), tested against FOCA 0.18.0,
  0.19.0, 0.20.0 and `dev` (#53, #54).

## 0.1.1

Support for FOCA 0.19: the plugin now installs alongside FOCA 0.18 and
0.19.

### Maintenance

- Support FOCA 0.19 (`foca>=0.18.0,<0.20`), tested against FOCA 0.18.0,
  0.19.0 and `dev` (#32, #36).

## 0.1.0

First release of the plugin: routing to the candidate backends in random
order.

### Features

- Add the plugin `generic.routing.random`: routes to the candidate backends
  in random order, optionally seeded for tests (#7, #12).
