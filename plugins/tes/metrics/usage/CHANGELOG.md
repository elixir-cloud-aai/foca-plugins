# Changelog of `foca-plugin-tes-metrics-usage`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-metrics-usage-v<version>`. Each version lists its changes in the
sections of the release notes (Breaking changes, Features, Security, Fixes,
Documentation, Maintenance; empty ones left out), each entry with its issue
and pull request numbers (see "Releasing" in the docs).

## Unreleased

### Features

- Add the plugin `tes.metrics.usage`: an opt-in wrapper that measures the CPU
  time, peak memory and block I/O of each TES executor from inside its
  container (the container's cgroup v2, else the resource usage of its
  processes) and reports them as marker lines at the end of the executor's
  standard error, with its collector `tes-usage` (a static Go binary) and the
  collector image `foca-plugin-tes-metrics-usage-collector` (#162, #166).

### Documentation

- Link the changelog by absolute URL in the README, so that the link works on
  PyPI (#193, #195).

### Maintenance

- Require FOCA 0.24 or 0.25 (`foca>=0.24.0,<0.26`), as all plugins do;
  tested against FOCA 0.24.0, FOCA 0.25.0 and FOCA's `dev` branch (#180,
  #181).
