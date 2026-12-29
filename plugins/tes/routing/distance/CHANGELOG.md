# Changelog of `foca-plugin-tes-routing-distance`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-routing-distance-v<version>`. Each version lists
its changes in the sections of the release notes (Breaking changes,
Features, Security, Fixes, Documentation, Maintenance; empty ones left
out), each entry with its issue and pull request numbers (see "Releasing"
in the docs).

## 0.3.1

Support for FOCA 0.25: the plugin now installs alongside FOCA 0.24 and
0.25; its code is unchanged, and the README says more about its limits
together with `tes.data.placement` and about the GeoIP database in a gateway
image.

### Documentation

- Say in the README that `measure_input_bytes` measures inputs at a
  Node's prefix at the URL that the client gave, not in the owner
  directory that `tes.data.placement`, from 0.2.0 on, maps them into: don't
  combine it with placement (0.1.0, or later versions with their owner
  directories) (#161, #165).
- Show in the README only how to add the GeoIP database to a gateway
  image; the docs page "Gateway images" describes the rest (#105,
  #179).

### Maintenance

- Support FOCA 0.25 (`foca>=0.24.0,<0.26`), tested against FOCA 0.24.0,
  FOCA 0.25.0 and FOCA's `dev` branch (#180, #181).

## 0.3.0

The plugin can now record the bytes of each routed task's inputs per
location (opt-in, `measure_input_bytes`, off by default), so that data
locality can be measured; with the default settings it routes as 0.2.0
did. It now requires FOCA 0.24 and no longer installs alongside FOCA
0.19 to 0.23 (use 0.2.0 there).

### Breaking changes

- Require FOCA 0.24 (`foca>=0.24.0,<0.25`): FOCA 0.19 to 0.23 are no
  longer supported (use 0.2.0 there). From release train 0.5.0 on, all
  plugins support the current FOCA minor version only; tested against
  FOCA 0.24.0 and FOCA's `dev` branch (#136, #137, #148, #149).

### Features

- Record the input bytes per location of each routed task, as an opt-in
  (`measure_input_bytes`, default `false`): sizes from `HEAD` requests to
  the servers of `http(s)` inputs, bounded in time and threads
  (`measure_timeout`, `measure_max_inputs`, `measure_threads`), cached by
  a hash of the URL (`measure_cache_ttl`, failures `cache_failure_ttl`),
  only for hosts the plugin resolved, never sent where private addresses
  are allowed; annotations `sized_inputs`, `unsized_inputs`,
  `input_bytes`, `located_input_bytes` and `local_input_bytes` (bytes
  within `local_distance_km` of each candidate, in the order returned),
  counts and bytes only (#119, #120).

### Documentation

- Link `generic.routing.random` by absolute URL in the README, so that the
  link works on PyPI (#136, #137).
- Warn that `measure_input_bytes` sends `HEAD` requests to URLs that
  clients choose with the gateway's address, and returns the sizes to the
  task's owner (#146, #147).
- Note that FOCA 0.24.0 bounds its resolver threads (#146, #147,
  #148, #149).
- Add a limit for pipelines with `tes.data.placement`, where the plugin
  sees logical URLs (#146, #147).
- Link the changelog by absolute URL in the README (#146, #147).

## 0.2.0

The plugin keeps the locations of addresses in FOCA's plugin store,
shared by all processes and replicas, limits the uncached `dbip` lookups
of each caller per day, and installs alongside FOCA 0.19 to 0.23; FOCA
0.18 is no longer supported. Check the breaking changes before upgrading.

### Breaking changes

- Require FOCA 0.19 (`foca>=0.19.0`), for its plugin store (#21).
- With `provider: dbip`, each caller now gets at most 100 uncached
  lookups per day by default (`dbip_user_daily_lookups`; set `null` for
  the earlier behaviour), and the plugin keeps locations and lookup counts
  in FOCA's plugin store: with a database, in its collection
  `plugin_store`, as personal data (hashed keys) for up to `cache_ttl` or a
  day; set FOCA's `plugins.defaults.store.key_secret` and review
  `max_ttl` before upgrading (#21).

### Features

- With `provider: dbip`, keep the locations of addresses (also misses and
  failures) in FOCA's plugin store (`ctx.store`), shared by all processes
  and replicas, instead of per process (#21).
- With `provider: dbip`, limit the lookups of each caller to
  `dbip_user_daily_lookups` (default 100) per day, counted in the plugin
  store by a hash of the caller's identity; `null` turns the limit off
  (#21).
- Declare the plugin's entries in the plugin store (`data_stored`) (#21).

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

### Documentation

- Install the plugin in derived images with uv, as images on FOCA 0.20
  have no pip (#53, #54).

### Maintenance

- Support FOCA 0.20 (`foca>=0.18.0,<0.21`), tested against FOCA 0.18.0,
  0.19.0, 0.20.0 and `dev` (#53, #54).

## 0.1.1

Support for FOCA 0.19: the plugin now installs alongside FOCA 0.18 and
0.19. It still caches lookups per process, not in FOCA 0.19's plugin
store.

### Maintenance

- Support FOCA 0.19 (`foca>=0.18.0,<0.20`), tested against FOCA 0.18.0,
  0.19.0 and `dev` (#32, #36).

## 0.1.0

First release of the plugin: routing of TES tasks to the backends closest
to their inputs.

### Features

- Add the plugin `tes.routing.distance`: routes TES tasks to the backends
  closest to their inputs, with locations from the backend list, a local
  GeoIP database (default) or, as an opt-in, DB-IP and Nominatim; name
  resolution bounded in time and threads, lookups cached per process
  (#8, #13).
