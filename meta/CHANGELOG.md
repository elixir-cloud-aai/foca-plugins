# Changelog of `foca-plugins`

Each release of the meta distribution is a release train, tagged
`foca-plugins-v<version>` with a semantic version, set by the changes of
its pins. Each lists the plugin versions that its extras pin and the FOCA
versions that it was tested with, then the changes in the sections of the
release notes (Breaking changes, Features, Security, Fixes, Documentation,
Maintenance; empty ones left out), each entry with its issue and pull
request numbers (see "Releasing" in the docs).

## 0.8.0

Release train with `tes.metrics.usage`, which measures the CPU time, peak
memory and block I/O of TES executors from inside their containers. The
other pins are those of 0.7.0. The train and all its plugins support FOCA
0.24 and 0.25 (`foca>=0.24.0,<0.26`), tested against FOCA 0.24.0, FOCA 0.25.0
and FOCA's `dev` branch. `tes.cache.tasks` and the `wes` plugins are not part
of this train. Pins:

- `foca-plugin-generic-metrics-energy-label` 0.1.0
- `foca-plugin-generic-routing-carbon` 0.1.1
- `foca-plugin-generic-routing-random` 0.3.1
- `foca-plugin-tes-data-crypt4gh` 0.2.1
- `foca-plugin-tes-data-placement` 0.3.0
- `foca-plugin-tes-metrics-energy-label` 0.1.0
- `foca-plugin-tes-metrics-usage` 0.1.0
- `foca-plugin-tes-routing-carbon` 0.1.1
- `foca-plugin-tes-routing-distance` 0.3.1

### Features

- Pin `tes.metrics.usage` 0.1.0 in the extras `tes`, `tes-metrics` and
  `experimental`: an opt-in preset wraps each executor of a task so that it
  reports what it used, with the collector image
  `foca-plugin-tes-metrics-usage-collector` 0.1.0 (`linux/amd64` and
  `linux/arm64`); proTES reads the values from 0.11.0 on, if its accounting
  is enabled (#162, #166, #199, #201).

## 0.7.0

Release train with the energy label plugins and FOCA 0.25: the plugins of
0.6.0 in new versions, plus `generic.metrics.energy-label` and
`tes.metrics.energy-label`. The train and all its plugins support FOCA 0.24
and 0.25 (`foca>=0.24.0,<0.26`), tested against FOCA 0.24.0, FOCA 0.25.0
and FOCA's `dev` branch. `tes.cache.tasks`, `tes.metrics.usage` and the
`wes` plugins are not part of this train. Pins:

- `foca-plugin-generic-metrics-energy-label` 0.1.0
- `foca-plugin-generic-routing-carbon` 0.1.1
- `foca-plugin-generic-routing-random` 0.3.1
- `foca-plugin-tes-data-crypt4gh` 0.2.1
- `foca-plugin-tes-data-placement` 0.3.0
- `foca-plugin-tes-metrics-energy-label` 0.1.0
- `foca-plugin-tes-routing-carbon` 0.1.1
- `foca-plugin-tes-routing-distance` 0.3.1

### Features

- Pin `generic.metrics.energy-label` 0.1.0 in the extras `generic`,
  `generic-metrics` (new) and `experimental`, and
  `tes.metrics.energy-label` 0.1.0 in `tes`, `tes-metrics` (new) and
  `experimental`: they grade the requested energy and the CO2e of finished
  tasks against earlier tasks of the same tool, in coarse steps, so that
  single tasks of others are harder to infer (limits in their READMEs,
  "Privacy"); they need the first proTES release with
  [proTES#639](https://github.com/elixir-cloud-aai/proTES/issues/639), not
  0.10.0, which has FOCA 0.23 (#176, #177, #178, #186, #187, #188, #189,
  #192, #193, #194, #195, #197).
- Pin `tes.data.placement` 0.3.0, with which engines can use the owner's
  directory as their work dir (`owner_qualified_urls`, off by default),
  and which records outputs at a Node's bare prefix as directories, also
  without that setting (#164, #170, #189, #193, #195, #197).
- Support FOCA 0.25 in the meta distribution and in all pinned plugins
  (`foca>=0.24.0,<0.26`) (#180, #181, #189, #197).

### Maintenance

- Pin the plugins' versions for FOCA 0.25: `generic.routing.carbon` 0.1.1,
  `generic.routing.random` 0.3.1, `tes.data.crypt4gh` 0.2.1,
  `tes.routing.carbon` 0.1.1 and `tes.routing.distance` 0.3.1; the
  decryption image of `tes.data.crypt4gh` has an updated base image
  (`python:3.13-slim-trixie`, new digest) (#180, #181, #189, #190, #191,
  #197).

## 0.6.0

Release train with `tes.data.placement` 0.2.0, which keeps each owner's
objects in a directory of its own at each Node (breaking: read its upgrade
notes,
[README, "Upgrading", "From 0.1.0"](https://github.com/elixir-cloud-aai/foca-plugins/blob/foca-plugin-tes-data-placement-v0.2.0/plugins/tes/data/placement/README.md#from-010)).
The other pins are those of 0.5.0. Like 0.5.0, it supports FOCA 0.24
(`foca>=0.24.0,<0.25`), tested against FOCA 0.24.0 and FOCA's `dev`
branch. `tes.cache.tasks` is not part of this train. Pins:

- `foca-plugin-generic-routing-carbon` 0.1.0
- `foca-plugin-generic-routing-random` 0.3.0
- `foca-plugin-tes-data-crypt4gh` 0.2.0
- `foca-plugin-tes-data-placement` 0.2.0
- `foca-plugin-tes-routing-carbon` 0.1.0
- `foca-plugin-tes-routing-distance` 0.3.0

### Breaking changes

- Pin `tes.data.placement` 0.2.0 in the extras `tes`, `tes-data` and
  `experimental`: owner directories by default, so (unless
  `shared_work_dir: true`) objects written with 0.1.0 aren't found under
  their logical URLs any more and tasks without an owner that use the work
  dir or a Node's storage are rejected, and tools and engines that write
  or read Node storage outside the gateway (also at a central Node whose
  prefix equals the logical prefix) must use the owner's directory; other
  spellings of URLs at a prefix, and tasks with more than `max_task_urls`
  URLs, are rejected in either case; a minor version bump of the train,
  as its pins are 0.x (#159, #160, #161, #163, #165).

### Security

- With `tes.data.placement` 0.2.0, owners no longer share one layout at
  each Node by default (unless `shared_work_dir: true`): where backends
  hold storage credentials for a Node's prefix, the tasks of one owner
  could read, overwrite or delete the objects that the tasks of another
  owner wrote. The owner directories hold for the URLs that the plugin
  recognises as a Node's, in requests that pass the gateway's `forward`
  phase; what they don't cover is in its README, "Owner directories"
  (#159, #160, #161, #163, #165).

## 0.5.0

Release train with the carbon-aware routing plugins and the location
index: the plugins of 0.4.0 in new versions, plus `generic.routing.carbon`,
`tes.routing.carbon` and `tes.data.placement`.
From this train on, the train and all plugins support the current FOCA
minor version only, now FOCA 0.24 (`foca>=0.24.0,<0.25`), tested against
FOCA 0.24.0 and FOCA's `dev` branch; on FOCA 0.19 to 0.23, use 0.4.0 (see
Breaking changes).
`tes.cache.tasks` is not part of this train. Pins:

- `foca-plugin-generic-routing-carbon` 0.1.0
- `foca-plugin-generic-routing-random` 0.3.0
- `foca-plugin-tes-data-crypt4gh` 0.2.0
- `foca-plugin-tes-data-placement` 0.1.0
- `foca-plugin-tes-routing-carbon` 0.1.0
- `foca-plugin-tes-routing-distance` 0.3.0

### Breaking changes

- Require FOCA 0.24 (`foca>=0.24.0,<0.25`) in the meta distribution and
  in all pinned plugins: from this train on, the plugins support the
  current FOCA minor version only, and a new FOCA minor version comes
  with new plugin releases and a new train; on FOCA 0.19 to 0.23, use
  0.4.0 or older plugin releases (#136, #137, #148, #149).

### Features

- Pin `generic.routing.carbon` 0.1.0 in the extras `generic`,
  `generic-routing` and `experimental`, and `tes.routing.carbon` 0.1.0 in
  `tes`, `tes-routing` and `experimental` (#136, #137).
- Pin `tes.routing.distance` 0.3.0, which can record the input bytes per
  location of routed tasks (#120, #136, #137).
- Pin `tes.data.placement` 0.1.0, a logical work dir and location index
  for TES gateways, in the extras `tes`, `tes-data` and `experimental`
  (#114, #121, #136, #137).

### Maintenance

- Test the plugins against FOCA 0.24.0 and FOCA's `dev` branch only
  (#136, #137, #148, #149).
- Pin the plugins' versions for FOCA 0.24: `generic.routing.random` 0.3.0
  and `tes.data.crypt4gh` 0.2.0 (minor bumps, as they drop FOCA 0.19
  to 0.23, see Breaking changes); the decryption image of
  `tes.data.crypt4gh` has an updated base image
  (`python:3.13-slim-trixie`, new digest) (#102, #136, #137, #146,
  #147, #148, #149).

## 0.4.0

Release train for FOCA 0.23: the plugins of 0.3.0 in new versions, plus
`tes.data.crypt4gh`, each tested against FOCA 0.19, 0.20, 0.21, 0.22 and
0.23 (`foca>=0.19.0,<0.24`; FOCA 0.18 is no longer supported). Pins:

- `foca-plugin-generic-routing-random` 0.2.0
- `foca-plugin-tes-data-crypt4gh` 0.1.1
- `foca-plugin-tes-routing-distance` 0.2.0

### Breaking changes

- Drop FOCA 0.18 (`foca>=0.19.0`), as all plugins do; `tes.routing.distance`
  0.2.0 has breaking changes of its own (see its changelog) (#21).

### Features

- Pin `tes.data.crypt4gh` 0.1.1 in the extras `tes`, `tes-data` and
  `experimental` (#96, #97).

### Maintenance

- Support FOCA 0.23 in the meta distribution (`foca>=0.19.0,<0.24`),
  tested against FOCA 0.23.0 (#96, #97).
- Pin the plugins' versions for FOCA 0.23 (#96, #97).

## 0.3.0

Release train for FOCA 0.22: the same plugins as in 0.2.0, in new versions,
each tested against FOCA 0.18, 0.19, 0.20, 0.21 and 0.22
(`foca>=0.18.0,<0.23`). Pins:

- `foca-plugin-generic-routing-random` 0.1.3
- `foca-plugin-tes-routing-distance` 0.1.3

### Maintenance

- Support FOCA 0.22 in the meta distribution (`foca>=0.18.0,<0.23`), tested
  against FOCA 0.22.0 (#61, #62).
- Support FOCA 0.21 in the meta distribution (`foca>=0.18.0,<0.22`), tested
  against FOCA 0.21.0 (#55, #56).
- Pin the plugins' versions for FOCA 0.21 and 0.22 (#63, #64).

## 0.2.0

Release train for FOCA 0.20: the same plugins as in 0.1.0, in new versions,
each tested against FOCA 0.18, 0.19 and 0.20 (`foca>=0.18.0,<0.21`). Pins:

- `foca-plugin-generic-routing-random` 0.1.2
- `foca-plugin-tes-routing-distance` 0.1.2

### Documentation

- Install plugins in derived images with uv, as images on FOCA 0.20 have
  no pip (#53, #54).

### Maintenance

- Support FOCA 0.20, and pin the plugins' versions for it (#53, #54).

## 0.1.0

First release train: the experimental plugins `generic.routing.random` and
`tes.routing.distance`, resolved together and each tested against FOCA
0.18 and 0.19 (`foca>=0.18.0,<0.20`). Pins:

- `foca-plugin-generic-routing-random` 0.1.1
- `foca-plugin-tes-routing-distance` 0.1.1

### Features

- Add the meta distribution, with extras per group (`generic`, `tes`,
  `wes`), `all` and `experimental` (#1, #2).
- Pin the first plugins, with the subgroup extras `generic-routing` and
  `tes-routing` (#19, #20), in their versions for FOCA 0.18 and 0.19
  (#32, #36).
