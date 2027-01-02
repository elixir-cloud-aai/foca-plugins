# Changelog of `foca-plugins`

Each release of the meta distribution is a release train, tagged
`foca-plugins-v<version>` with a semantic version, set by the changes of
its pins. Each lists the plugin versions that its extras pin and the FOCA
versions that it was tested with, then the changes in the sections of the
release notes (Breaking changes, Features, Security, Fixes, Documentation,
Maintenance; empty ones left out), each entry with its issue and pull
request numbers (see "Releasing" in the docs).

## 0.9.0

Release train with a new, experimental plugin, `tes.advice.resources`, which
tells task owners how many CPU cores and how much memory to request, from
their own earlier tasks, and with `tes.data.placement` 0.4.0, which records
outputs as written once their task completed. Before you use them:

- **`tes.data.placement` 0.4.0 is breaking with proTES:** the app and the
  worker don't start without a key secret of the plugin store, and setting one
  for the first time makes all earlier entries of the store unreachable. Read
  its upgrade notes ([README, "Upgrading", "From
  0.3.1"](https://github.com/elixir-cloud-aai/foca-plugins/blob/foca-plugin-tes-data-placement-v0.4.0/plugins/tes/data/placement/README.md#from-031)).
- **You can't add `tes.data.placement` 0.4.0 to the proTES images 0.11.0 and
  0.12.0:** they contain an older version, which the recipe for [gateway
  images](https://foca-plugins.readthedocs.io/en/latest/gateway-images/) never
  replaces. Wait for a proTES release that pins 0.4.0 (planned: 0.13.0), or
  build proTES with the new pin. Set the key secret for it only together with
  that upgrade, not before.
- **Use `tes.advice.resources` from proTES 0.13.0 on, which isn't released
  yet:** the rules of earlier releases don't allow its advice, and they don't
  pass measured usage, which most of the advice needs. It also needs the key
  secret, and a store in a database.
- **With FOCA 0.24, the extras `[tes]`, `[tes-cache]` and `[experimental]`
  can't be installed,** as in 0.8.0: they contain `tes.cache.tasks`, which
  needs FOCA 0.25. The new extra `[tes-advice]` can.
- **On top of a proTES image, add single plugins that it doesn't contain yet,
  not extras:** proTES pins a train of its own (0.12.0 has 0.8.0).

The train supports FOCA 0.24 and 0.25 (`foca>=0.24.0,<0.26`), and so do all
its plugins but `tes.cache.tasks` (`foca>=0.25.0,<0.26`); tested against FOCA
0.24.0, FOCA 0.25.0 and FOCA's `dev` branch. The `wes` plugins are not part
of this train. Pins:

- `foca-plugin-generic-metrics-energy-label` 0.1.0
- `foca-plugin-generic-routing-carbon` 0.1.1
- `foca-plugin-generic-routing-random` 0.3.1
- `foca-plugin-tes-advice-resources` 0.1.0 (new)
- `foca-plugin-tes-cache-tasks` 0.1.0
- `foca-plugin-tes-data-crypt4gh` 0.2.1
- `foca-plugin-tes-data-placement` 0.4.0 (was 0.3.1)
- `foca-plugin-tes-metrics-energy-label` 0.1.0
- `foca-plugin-tes-metrics-usage` 0.1.0
- `foca-plugin-tes-routing-carbon` 0.1.1
- `foca-plugin-tes-routing-distance` 0.3.1

### Breaking changes

- Pin `tes.data.placement` 0.4.0 in the extras `tes`, `tes-data` and
  `experimental`: with proTES, it needs a key secret of the plugin store; it
  records outputs as written when their task completes, and drops those of
  failed or canceled tasks (#145, #206, #213).

### Features

- Pin `tes.advice.resources` 0.1.0 in the extras `tes`, `tes-advice` (new)
  and `experimental`: it advises the owner of a new task, in the task's
  provenance, on the CPU cores and memory to request (#110, #173, #175, #211,
  #213, #215, #216).

## 0.8.0

Release train with two new, experimental plugins: `tes.metrics.usage`
measures the CPU time, peak memory and block I/O of TES executors from
inside their containers, and `tes.cache.tasks` counts the tasks that repeat
an earlier one of the same owner. Both add executors to the tasks that they
run for. Before you use them:

- **`tes.cache.tasks` only counts:** it reuses no results, and stops or
  copies no task.
- **`tes.cache.tasks` needs proTES 0.12.0, which isn't released yet,** and
  FOCA 0.25. `tes.metrics.usage` works with proTES 0.11.0.
- **`tes.cache.tasks` is for backends on `linux/amd64`,** the only platform
  of its image, and for gateways whose processes share a store in a database;
  without one, no task gets its step.
- **`tes.cache.tasks` raises the tasks' usage records, estimates and energy
  grades:** they include its step and, if a task ran once more without the
  step, the whole failed first stage.
- **Don't combine the two in one pipeline:** proTES takes the answer of only
  one of them when a task finishes.
- **With FOCA 0.24, the extras `[tes]`, `[tes-cache]` and `[experimental]`
  can't be installed,** as they contain `tes.cache.tasks`. The other extras
  can: `[tes-data,tes-metrics,tes-routing]` has all other TES plugins. Pin
  FOCA when you install (for example with a constraint), or the installer
  may replace it by 0.25.
- **On top of a proTES image, add single plugins, not extras:** proTES pins a
  train of its own (0.11.0 has 0.6.0). For example,
  `foca-plugin-tes-metrics-usage==0.1.0` fits proTES 0.11.0.

The train supports FOCA 0.24 and 0.25 (`foca>=0.24.0,<0.26`), and so do all
its plugins but `tes.cache.tasks` (`foca>=0.25.0,<0.26`); tested against FOCA
0.24.0, FOCA 0.25.0 and FOCA's `dev` branch. The `wes` plugins are not part
of this train. Pins:

- `foca-plugin-generic-metrics-energy-label` 0.1.0
- `foca-plugin-generic-routing-carbon` 0.1.1
- `foca-plugin-generic-routing-random` 0.3.1
- `foca-plugin-tes-cache-tasks` 0.1.0 (new)
- `foca-plugin-tes-data-crypt4gh` 0.2.1
- `foca-plugin-tes-data-placement` 0.3.1 (was 0.3.0)
- `foca-plugin-tes-metrics-energy-label` 0.1.0
- `foca-plugin-tes-metrics-usage` 0.1.0 (new)
- `foca-plugin-tes-routing-carbon` 0.1.1
- `foca-plugin-tes-routing-distance` 0.3.1

### Features

- Pin `tes.metrics.usage` 0.1.0 in the extras `tes`, `tes-metrics` and
  `experimental`: an opt-in preset wraps each executor of a task so that it
  reports what it used, with the collector image
  `foca-plugin-tes-metrics-usage-collector` 0.1.0 (`linux/amd64` and
  `linux/arm64`); proTES reads the values from 0.11.0 on, if its accounting
  is enabled (#162, #166, #199, #201, #203).
- Pin `tes.cache.tasks` 0.1.0 in the extras `tes`, `tes-cache` (new) and
  `experimental`: a first executor hashes the inputs of a task at the TES
  service, with the image `foca-plugin-tes-cache-tasks-hashstep` 0.1.0
  (`linux/amd64`), and the plugin counts the tasks that could have been
  copied, with the run time and core-seconds that this would have saved
  (#107, #112, #139, #140, #144, #199, #203).

### Fixes

- Pin `tes.data.placement` 0.3.1, which no longer refuses later stages of
  accepted tasks if the owner's write budget is used up, and reads inputs
  that the task itself replaces at another Node from where its first stage
  read them (#199, #200, #202, #203, #204).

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
