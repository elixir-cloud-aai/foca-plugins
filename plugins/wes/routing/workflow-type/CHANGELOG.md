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
- Link `generic.routing.random` by absolute URL in the README, too (#193, #195).

### Maintenance

- Require FOCA 0.24 or 0.25 (`foca>=0.24.0,<0.26`), as all plugins do;
  tested against FOCA 0.24.0, FOCA 0.25.0 and FOCA's `dev` branch (#136,
  #137, #148, #149, #180, #181).
