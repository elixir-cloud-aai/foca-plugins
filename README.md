<!-- markdownlint-disable MD033 MD041 -- logo first; <picture> for dark mode -->
<a href="https://elixir-on.cloud/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo_elixir_on_cloud_night.png">
    <img src="docs/images/logo_elixir_on_cloud.png" alt="ELIXIR On-Cloud">
  </picture>
</a>
<!-- markdownlint-enable MD033 MD041 -->

# FOCA plugins

[![License][badge-license]][badge-url-license]
[![Build_status][badge-build-status]][badge-url-build-status]
[![Docs][badge-docs]][badge-url-docs]
[![Coverage][badge-coverage]][badge-url-coverage]
[![GitHub_tag][badge-github-tag]][badge-url-github-tag]
[![PyPI_release][badge-pypi]][badge-url-pypi]
[![DOI][badge-doi]][badge-url-doi]

<!-- --8<-- [start:synopsis] -->
Plugins for gateway services built with
[FOCA](https://github.com/elixir-cloud-aai/foca), such as
[proTES](https://github.com/elixir-cloud-aai/proTES) (GA4GH TES) and, later,
[proWES](https://github.com/elixir-cloud-aai/proWES) (GA4GH WES), brought to
you by [ELIXIR On-Cloud](https://elixir-on.cloud/). Gateways accept requests
from clients and forward them to backends; plugins process these requests
on the way: they change tasks (e.g., add inputs or executors), reject them
by policy, choose and order the backends, and adapt each forwarded request.

FOCA's plugin engine (`foca.plugins`) loads plugins from installed Python
distributions (entry point group `foca.plugins`) and runs them in the
pipelines that operators configure; the same plugins serve every gateway
app. This repository holds the plugins of ELIXIR On-Cloud: one distribution
per plugin (`foca-plugin-<group>-<subgroup>-<name>`), grouped by the gateway
API (`generic`, `tes`, `wes`) and by function (e.g., `routing`, `policy`),
plus the meta distribution `foca-plugins`, whose extras install a group or
subgroup of plugin versions tested together. Plugins from other
repositories work the same way.
<!-- --8<-- [end:synopsis] -->

<!-- --8<-- [start:status] -->
**Status:** the plugin API is new in FOCA 0.18.0; from release train
0.5.0 on, the plugins support FOCA 0.24 (older FOCA versions keep older
releases), and from 0.7.0 on also FOCA 0.25 (`foca>=0.24.0,<0.26`).
Plugins so far, all experimental:
`generic.routing.random`, `tes.routing.distance`, `tes.data.crypt4gh`,
`generic.routing.carbon` and `tes.routing.carbon` (route to the backends
with the lowest estimated carbon emissions first), `tes.data.placement`
(a logical work dir and location index for TES gateways),
`generic.metrics.energy-label` and `tes.metrics.energy-label` (grade the
requested energy and CO2e of each finished task against earlier tasks of
the same tool, for its owner), `tes.metrics.usage` (measures the CPU
time, peak memory and block I/O of TES executors from inside their
containers, opt-in), `tes.cache.tasks` (counts the tasks of an owner
that repeat an earlier one; it reuses no results; needs FOCA 0.25 and proTES
0.12.0), and `tes.advice.resources` (advises task owners on the CPU cores and
memory to request, from their own earlier tasks; for proTES 0.13.0, which isn't
released yet), plus the example `generic.example.noop`, the template of new
plugins (never published).
`wes.workflow.trs` and `wes.workflow.git` (run WES workflows from a TRS
or from Git repositories) and `wes.routing.workflow-type` (route WES runs
by their workflow type) are not released yet; they join a later train.
The latest release train is `foca-plugins` 0.9.0.
<!-- --8<-- [end:status] -->

**Read the [documentation][docs]** for installing plugins, writing them,
the plugin catalogue, contributing and releasing.

## Installation

<!-- --8<-- [start:install] -->
Install plugins into the environment of the gateway app, usually in an
image derived from the app's image, then enable them in the app's
configuration (FOCA's `plugins` section): installed is not enabled. Either
a group or subgroup of a release train, as an extra of the meta
distribution `foca-plugins` (e.g., `foca-plugins[tes-routing]==0.9.0`), or
single plugin distributions (`foca-plugin-<group>-<subgroup>-<name>`).
<!-- --8<-- [end:install] -->

See [Installing][docs-installing] for the extras and single distributions,
and [Gateway images][docs-gateway-images] for building a pinned, scanned and
signed image with the plugins that you choose.

## Layout

<!-- --8<-- [start:layout] -->
```text
plugins/<group>/<subgroup>/<name>/  one distribution per plugin:
  pyproject.toml                    foca-plugin-<group>-<subgroup>-<name>
  src/foca_plugins/<group>/<subgroup>/<name>/
  tests/, README.md, CHANGELOG.md, LICENSE
meta/                               the meta distribution foca-plugins (extras only)
scripts/                            change detection, checks, new plugins
docs/                               this documentation (MkDocs)
pyproject.toml                      uv workspace root: tool configuration, dev groups
```

| Item | Convention |
| --- | --- |
| Plugin ID (entry point name) | `<group>.<subgroup>.<name>`, e.g., `tes.routing.distance` |
| Distribution | `foca-plugin-<group>-<subgroup>-<name>` |
| Import path | `foca_plugins.<group>.<subgroup>.<name>` (with `_` for `-`) |
| Entry point group | `foca.plugins` |
| Release tag | `<distribution>-v<version>` |

`foca_plugins`, `foca_plugins.<group>` and `foca_plugins.<group>.<subgroup>`
are namespace packages (PEP 420, no `__init__.py`), shared by all plugin
distributions.
<!-- --8<-- [end:layout] -->

## Citation

<!-- --8<-- [start:citation] -->
If you use FOCA plugins, please cite them with their DOI
[10.5281/zenodo.23858996](https://doi.org/10.5281/zenodo.23858996), which
always resolves to the latest version on [Zenodo](https://zenodo.org/); the
Zenodo record lists the DOI of each version, too. The citation metadata is in
[`CITATION.cff`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/CITATION.cff):
on GitHub, "Cite this repository" in the sidebar of the repository formats it
as APA or BibTeX.
<!-- --8<-- [end:citation] -->

## Contributing

Contributions are welcome! See the [contributing guide](https://github.com/elixir-cloud-aai/.github/blob/main/CONTRIBUTING.md) and
[Contributing][docs-contributing] in the documentation, and mind our [code of
conduct](CODE_OF_CONDUCT.md). To start a plugin, run
`python scripts/new_plugin.py <group> <subgroup> <name>` (see [Writing a
plugin][docs-writing]).

[badge-build-status]: <https://github.com/elixir-cloud-aai/foca-plugins/actions/workflows/ci.yml/badge.svg?branch=dev>
[badge-coverage]: <https://codecov.io/gh/elixir-cloud-aai/foca-plugins/branch/dev/graph/badge.svg?branch=dev>
[badge-doi]: <https://zenodo.org/badge/DOI/10.5281/zenodo.23858996.svg>
[badge-docs]: <https://img.shields.io/readthedocs/foca-plugins>
[badge-github-tag]: <https://img.shields.io/github/v/tag/elixir-cloud-aai/foca-plugins?filter=foca-plugins-v*&label=tag&color=C39BD3>
[badge-license]: <https://img.shields.io/badge/license-Apache%202.0-blue.svg>
[badge-pypi]: <https://img.shields.io/pypi/v/foca-plugins?color=C39BD3>
[badge-url-build-status]: <https://github.com/elixir-cloud-aai/foca-plugins/actions/workflows/ci.yml?query=branch%3Adev>
[badge-url-coverage]: <https://codecov.io/gh/elixir-cloud-aai/foca-plugins?branch=dev>
[badge-url-doi]: <https://doi.org/10.5281/zenodo.23858996>
[badge-url-docs]: <https://foca-plugins.readthedocs.io/en/latest/>
[badge-url-github-tag]: <https://github.com/elixir-cloud-aai/foca-plugins/releases>
[badge-url-license]: <https://www.apache.org/licenses/LICENSE-2.0>
[badge-url-pypi]: <https://pypi.org/project/foca-plugins/>
[docs]: <https://foca-plugins.readthedocs.io/en/latest/>
[docs-contributing]: <https://foca-plugins.readthedocs.io/en/latest/contributing/>
[docs-gateway-images]: <https://foca-plugins.readthedocs.io/en/latest/gateway-images/>
[docs-installing]: <https://foca-plugins.readthedocs.io/en/latest/installing/>
[docs-writing]: <https://foca-plugins.readthedocs.io/en/latest/writing-plugins/>
