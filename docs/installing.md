# Installing

Plugins are Python distributions. A gateway app loads the plugins that are
installed in its environment **and** listed in its configuration (FOCA's
`plugins.available`; see FOCA's [plugins
page](https://foca.readthedocs.io/en/latest/plugins/)): installed is not
enabled. Installing a whole group and enabling two plugins is valid;
security-conscious operators install only what they enable, to keep
dependencies (and scanner findings) out of their images.

!!! note "Experimental plugins only"

    The plugins released so far, `generic.routing.random` (0.3.1),
    `tes.routing.distance` (0.3.1), `tes.data.crypt4gh` (0.2.1),
    `tes.data.placement` (0.3.1), `generic.routing.carbon` and
    `tes.routing.carbon` (0.1.1 each), and `generic.metrics.energy-label`,
    `tes.metrics.energy-label`, `tes.metrics.usage` and `tes.cache.tasks`
    (0.1.0 each), are experimental; the latest release train is
    `foca-plugins` 0.8.0, which pins all ten. `wes.workflow.trs`,
    `wes.workflow.git`, `wes.routing.workflow-type` and
    `tes.advice.resources` (all experimental) are not released yet.
    Distributions named below that don't exist yet are examples of the
    naming scheme.

## Release trains: the meta distribution

The meta distribution `foca-plugins` has no code, only extras that pin
plugins of this repository to exact versions. Each release of it is a
**release train** (a semantic version, set by the changes of its pins; see
[Releasing](releasing.md#versions)): plugins tested together against the
FOCA minor versions that it declares: 0.5.0 and 0.6.0 support FOCA 0.24
only (`foca>=0.24.0,<0.25`), 0.7.0 and 0.8.0 support FOCA 0.24 and 0.25
(`foca>=0.24.0,<0.26`). Support for a new FOCA minor version comes with
new plugin releases and a new train. For an older FOCA,
install an older train (0.4.0: FOCA 0.19 to 0.23) or older plugin
releases.

| Extra | Installs | Now |
| --- | --- | --- |
| `foca-plugins[<group>]` (`generic`, `tes`, `wes`) | the stable and experimental plugins of a group | `[generic]`: `generic.metrics.energy-label`, `generic.routing.carbon`, `generic.routing.random`; `[tes]`: `tes.cache.tasks`, `tes.data.crypt4gh`, `tes.data.placement`, `tes.metrics.energy-label`, `tes.metrics.usage`, `tes.routing.carbon`, `tes.routing.distance`; `[wes]`: empty |
| `foca-plugins[<group>-<subgroup>]`, e.g., `[tes-routing]` | those of a subgroup | `[generic-metrics]`, `[generic-routing]`, `[tes-cache]`, `[tes-data]`, `[tes-metrics]`, `[tes-routing]` (a subgroup's extra is added with its first plugin) |
| `foca-plugins[all]` | all stable plugins | empty |
| `foca-plugins[experimental]` | all experimental plugins | all ten plugins |

The column "Now" shows the extras on `dev`, for the next release train;
those of `foca-plugins` 0.8.0 are the same.
`wes.workflow.trs`, `wes.workflow.git`, `wes.routing.workflow-type` and
`tes.advice.resources` are in no extra yet, as they are not released yet. With its first release, each
joins the extras of its group and subgroup and `[experimental]`: for example,
`wes.workflow.trs` and `wes.workflow.git` join `[wes]`, `[wes-workflow]` and
`[experimental]`, `wes.routing.workflow-type` joins `[wes]`,
`[wes-routing]` and `[experimental]`, and `tes.advice.resources` joins
`[tes]`, `[tes-advice]` and `[experimental]`.

For example:

```bash
pip install "foca-plugins[tes-routing]==0.8.0"
```

The example plugin `generic.example.noop` is never published, so it is in
no extra.

!!! warning "`[tes]`, `[tes-cache]` and `[experimental]` of 0.8.0 need FOCA 0.25"

    They contain `tes.cache.tasks`, which needs FOCA 0.25 and proTES 0.12.0
    (not released yet; proTES 0.11.0 has FOCA 0.24). With FOCA 0.24, use the
    other extras, for example `foca-plugins[tes-data,tes-metrics,tes-routing]`
    for all other TES plugins. Keep the installer from replacing FOCA: pin
    the version that the gateway has, for example with a constraints file
    (`pip install --constraint`), so that extras that don't fit fail to
    install.

    On top of a proTES image, add [single plugins](#single-distributions), not
    extras: proTES pins a train of its own (0.11.0 has 0.6.0). The recipe for
    [gateway images](gateway-images.md) keeps all packages of the image as
    they are.

## Single distributions

Install plugins directly to choose versions yourself, or to combine plugins
of this repository with those of others, e.g. (the second name is an
example):

```bash
pip install "foca-plugin-tes-routing-distance==0.3.1" "org-example-cost-routing==<version>"
```

Each plugin declares the FOCA minor versions that it supports
(`foca>=X,<Y`, for example `foca>=0.24.0,<0.26`) and its plugin API
version; FOCA refuses plugins of another API version at startup.
Installers that resolve an older FOCA pick older plugin releases, if any
support it.

## A derived image (recommended)

Add plugins to a gateway app by building an image derived from the app's
release image, with the plugins and the base image pinned by hash and digest.
This is explicit and reviewable, and works for plugins of any repository.
[Gateway images](gateway-images.md) says how: choosing and pinning the
plugins, verifying them, building, scanning, signing, deploying and
upgrading the image.

Then enable the plugins in the app's configuration, for example, in a Helm
values file of the app's chart, which selects the derived image and renders
the `plugins` section; the chart never installs code.

Not recommended: installing plugins at container start (for example, in an
init container): it is unpinned and unreviewed, and breaks read-only root
file systems.

## Verifying distributions

Every wheel and sdist is published with [PEP 740
attestations](https://peps.python.org/pep-0740/) (Sigstore) by the release
workflow of this repository, and with GitHub artifact attestations (SLSA
build provenance). pip does not verify attestations yet; verify them before
building an image, e.g.:

```bash
gh attestation verify foca_plugin_tes_routing_distance-<version>-py3-none-any.whl \
  --repo elixir-cloud-aai/foca-plugins
```
