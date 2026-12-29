# Changelog of `foca-plugin-tes-metrics-usage`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-metrics-usage-v<version>`. Each version lists its changes in the
sections of the release notes (Breaking changes, Features, Security, Fixes,
Documentation, Maintenance; empty ones left out), each entry with its issue
and pull request numbers (see "Releasing" in the docs).

## 0.1.0

The first release of the plugin (experimental): it measures what TES tasks
use, not only what they request, from inside the task, on any TES backend
that runs an executor's `command` as its argv, without changes to TES or the
backends. It changes the tasks (an extra volume, a wrapper around each
executor's command, and a setup and a summary executor), so offer it only as
a named preset that clients choose. The values are reported by the task, not
verified. proTES reads them from 0.11.0 on, if its accounting is enabled
([proTES#636](https://github.com/elixir-cloud-aai/proTES/pull/636)); the
image of 0.11.0 doesn't contain the plugin, so install it in a derived
image. Set `image` to the collector image of the same version by digest
(README, "The collector image"). Don't combine the plugin with
`tes.cache.tasks` in one pipeline (README, "Stage hook in proTES").

proTES hides the logs of the added executors from the owner, unless one
failed, as the plugin tells it which ones to show. If the plugin fails to answer, the owner sees
all executor logs with proTES 0.11.0, and none with later releases.

### Features

- Add the plugin `tes.metrics.usage`: an opt-in wrapper that measures the CPU
  time, peak memory and block I/O of each TES executor from inside its
  container (the container's cgroup v2, else the resource usage of its
  processes) and reports them as marker lines at the end of the executor's
  standard error, with its collector `tes-usage` (a static Go binary) and the
  collector image `foca-plugin-tes-metrics-usage-collector` (#162, #166).
- Hide the logs of the added executors from the owner, unless one failed, with
  proTES' hook `on_stage_finished`. If there are none to hide and proTES didn't get the
  view `FULL`, the plugin names all logs, as releases after proTES 0.11.0
  would otherwise show the owner none (#162, #166, #199, #204).

### Documentation

- Link the changelog by absolute URL in the README, so that the link works on
  PyPI (#193, #195).
- Say in the README how to look up and verify the collector image, and which
  proTES version reads the measured values (#199, #201).
- Say which executor logs the owner sees if the hook `on_stage_finished`
  fails: all with proTES 0.11.0, none with later releases (#199, #204).
- Name `tes.cache.tasks` in the README as a plugin that also defines the hook
  `on_stage_finished`, and so can't be combined with this one (#139, #144).

### Maintenance

- Require FOCA 0.24 or 0.25 (`foca>=0.24.0,<0.26`), as all plugins do;
  tested against FOCA 0.24.0, FOCA 0.25.0 and FOCA's `dev` branch (#180,
  #181).
