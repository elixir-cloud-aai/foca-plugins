# Changelog of `foca-plugin-wes-routing-workflow-type`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-wes-routing-workflow-type-v<version>`. Each version
lists its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## Unreleased

### Features

- Add the plugin `wes.routing.workflow-type`: route WES runs to the
  backends that support their workflow type and engine (#86, #92).

### Documentation

- Link the changelog by absolute URL in the README, so that the link
  works on PyPI (#146, #147).

### Maintenance

- Require FOCA 0.24 (`foca>=0.24.0,<0.25`), tested against FOCA 0.24.0
  and FOCA's `dev` branch: from release train 0.5.0 on, all plugins
  support the current FOCA minor version only (#136, #137, #148, #149).
