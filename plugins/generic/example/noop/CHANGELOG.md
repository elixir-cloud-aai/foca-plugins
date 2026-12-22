# Changelog of `foca-plugin-generic-example-noop`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-generic-example-noop-v<version>`. Each version lists its
changes in the sections of the release notes (Breaking changes, Features,
Security, Fixes, Documentation, Maintenance; empty ones left out), each
entry with its issue and pull request numbers (see "Releasing" in the docs).

## Unreleased

The example is never released (see its README).

### Features

- Add the example plugin `generic.example.noop`, the template of new plugins.

### Maintenance

- Require FOCA 0.24 (`foca>=0.24.0,<0.25`), tested against FOCA 0.24.0
  and FOCA's `dev` branch: from release train 0.5.0 on, all plugins
  support the current FOCA minor version only (#136, #137, #148, #149).
