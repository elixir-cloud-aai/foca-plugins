# tes.routing.distance

<!-- --8<-- [start:summary] -->
Routes TES tasks to the backends closest to their input data: ranks the
candidate backends by their distance to the locations of the task's inputs.
Locations come from the backend list or from a local GeoIP database
(offline, the default); online lookups are an explicit opt-in. The
successor of proTES's distance-based task distribution.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.routing.distance` |
| Distribution | `foca-plugin-tes-routing-distance` |
| Import path | `foca_plugins.tes.routing.distance` |
| APIs | `tes` |
| Phases | `route` |
| Capabilities | `routing-by-data-locality` |
| Maturity | experimental |
| Data transfers | none by default; with `provider: dbip`, db-ip.com and Nominatim; with `measure_input_bytes`, `HEAD` requests to the servers of inputs (see [Data transfers](#data-transfers)) |
| Data stored | none by default; with `provider: dbip`, located addresses and daily lookup counts per caller, by hashes (see [Data stored](#data-stored)) |
| FOCA | 0.24 (`>=0.24.0,<0.25`) |

## What it does

`route`:

1. Takes the `url`s of the task's `inputs`, as the client submitted them
   (`ctx.original`), and their hosts, for the schemes `http`, `https`,
   `ftp`, `ftps` and `sftp`. Other inputs are left out: those without URL
   (inline `content`), `file:///…`, and buckets (e.g., `s3://bucket/key`,
   `gs://…`), whose names say nothing about where the data is.
2. Locates each host, at most `max_hosts` per task: host names are
   resolved with the system resolver, all at once, within half of
   `resolve_timeout` (and never beyond the step's deadline), and the first
   **public** address is looked up by the provider. Private addresses
   (e.g., in-cluster storage) are never looked up.
3. Locates each candidate backend: its location in the backend list
   (`location: {latitude: …, longitude: …}`, FOCA's `Backend.location`)
   if configured, or else that of its host's public address (unless
   `locate_backends: false`); backend names are resolved within the rest
   of `resolve_timeout`.
4. Ranks the located backends by the sum of the great-circle distances to
   the located inputs (each input URL counts once, so hosts with more
   inputs weigh more; distances are computed once per host), closest
   first; ties keep the candidates' order.
   Backends without location follow, in their order. No candidate is
   dropped.

It raises `NotApplicable` (so that the step's next alternative routes, e.g.,
[`generic.routing.random`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/generic/routing/random/README.md) or
FOCA's `foca.routing.ordered`) if the task has no input URLs, if none of
its inputs could be located, or if none of the candidates could be
located. It never rejects a request.

Annotations, counts only (and, with `measure_input_bytes`, bytes, see
[Input bytes per location](#input-bytes-per-location-opt-in); hosts,
addresses, URLs and places of inputs could be personal data): `inputs`
(input URLs), `input_hosts`, `located_inputs` (input URLs with a
location), `located_backends`, `lookups` (by the provider), `cache_hits`,
`failed_lookups` and `skipped_lookups` (addresses not looked up for lack
of time, beyond `dbip_max_lookups` or beyond the caller's
`dbip_user_daily_lookups`).
The order is in the provenance of each request (`route.candidates_out`).

### Input bytes per location (opt-in)

With `measure_input_bytes: true`, the plugin also records how many bytes
of a task's inputs are where, so that the data transfers that routing
avoids can be measured for any workflow. For each task it routes (not for
those it raises `NotApplicable` for), after ranking:

1. It asks the servers of the task's `http` and `https` inputs for their
   sizes: a `HEAD` request per input URL, with `Accept-Encoding:
   identity`, through FOCA's guarded HTTP client (`ctx.http`: public
   addresses only, no redirects, `https` only unless the operator allows
   `http` in `plugins.defaults.http`). It looks at most at
   `measure_max_inputs` inputs per task, and starts at most a quarter of
   `measure_threads` (at least 1) new requests per task; further inputs
   get a size only from the cache or from a request already running for
   another task. It asks only for inputs whose hosts it has just resolved
   to a public address (step 2 of [What it does](#what-it-does)). If the
   operator allows private addresses in `ctx.http`
   (`allow_private_addresses`), the plugin asks nothing, so that URLs that
   clients choose can't reach internal hosts. A size is the
   `Content-Length` of a `200` response without content coding, if it is
   a plain decimal number of at most 2^53 - 1.
2. It records, as annotations of the call (counts and bytes only, never
   hosts, addresses or URLs):
   - `sized_inputs`: input URLs with a size;
   - `unsized_inputs`: input URLs without a size;
   - `input_bytes`: bytes of the inputs with a size;
   - `located_input_bytes`: bytes of those whose host was located;
   - `local_input_bytes`: for each candidate, in the order the plugin
     returns (`route.candidates_out` of the step's provenance), the bytes
     of the located inputs within `local_distance_km` (50 km) of it;
     `null` for candidates without location. At most the first 16
     candidates are listed (FOCA's limit of annotation lists).

   There is no breakdown by input location beyond that (bytes near each
   candidate, and in total of located inputs): places of inputs could be
   personal data, and annotations are small.

The route step only orders the candidates: which backend runs the task is
decided later, when the gateway forwards it (the first that accepts it).
So the plugin records the local bytes of every candidate rather than of
one "chosen" backend: a consumer (e.g., the gateway's usage reports) finds
the backend the task went to in the provenance (`forward`) and reads the
element at its position in `route.candidates_out`. The bytes that had to
move are then `located_input_bytes` minus that element, plus the bytes of
inputs without location (`input_bytes` minus `located_input_bytes`). If
the task went to a candidate ranked 17th or later, or to one without
location (`null`), the local bytes of that backend aren't known.

Limits:

- Inputs without a size are counted (`unsized_inputs`), never guessed:
  inputs of other schemes (e.g., `s3://`, `ftp://`, `file://`), servers
  that don't answer `HEAD` with a size (e.g., redirects, errors, chunked
  or encoded responses), a `Content-Length` above 2^53 - 1, URLs longer
  than 8 KiB (in UTF-8), hosts that weren't resolved to a public address in time
  (or beyond `max_hosts`), requests that failed or took too long, inputs
  beyond `measure_max_inputs` or the thread limits below, and all inputs
  where private addresses are allowed.
- Sizes are what servers say; they are not checked. Each input URL counts
  once, also if the task lists it more than once. Sums are capped at
  2^53 - 1 bytes.
- "At a candidate's site" means within `local_distance_km` of its
  location, with the accuracy of the locations (GeoIP databases locate
  addresses to a city, at best).
- The answers of `200` and `404` (also without size) are cached for
  `measure_cache_ttl` (5 minutes), other answers and errors (e.g.,
  timeouts) for `cache_failure_ttl` (1 minute), in the memory of each
  process (at most `cache_size` URLs), by a SHA-256 hash of the URL:
  URLs can hold credentials (e.g., presigned query strings), so they are
  not kept.
- `local_distance_km` is used only with `measure_input_bytes`.
- With [`tes.data.placement`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/data/placement/README.md)
  in the same pipeline, the plugin sees the inputs' logical URLs, as
  placement rewrites them to the Node that holds them only when the task
  is forwarded, after routing. Locations and sizes are then those of the
  logical prefix's host, not of the Node: if the logical prefix equals a
  Node's `https` prefix, `local_input_bytes` credits data held at other
  Nodes to that host. Inputs at a Node's prefix are measured at the URL
  that the client gave, too: placement 0.2.0 maps them into the owner's
  directory at that Node (`<prefix><owner>/...`) only when the task is
  forwarded, so the sizes are those of the plain URL, where nothing may
  be (inputs counted as without size), or an object of the shared layout
  of placement 0.1.0 that the backend no longer reads. Don't combine
  `measure_input_bytes` with placement (0.1.0, or 0.2.0 with its owner
  directories) until routing uses placement's index
  ([foca-plugins#116](https://github.com/elixir-cloud-aai/foca-plugins/issues/116)).

The URLs come from clients, so, as for name resolution, slow or hostile
servers must not tie up the gateway. The measurement makes routing of
each measured task take up to `measure_timeout` (2 seconds) longer, within
the step's deadline:

- all sizes of a call are asked for in parallel, within one
  `measure_timeout`, and never more than half of the time left in the
  step; then the plugin returns the order, with the inputs not answered
  yet counted as without size; the requests end then, too, so their
  threads are free again;
- each process runs at most `measure_threads` (64) requests at a time, in
  threads of their own, one per URL (concurrent tasks with the same input
  share it); a call starts at most a quarter of them. A shared request
  ends by the deadline of the task that started it, so a later task with
  more time may get no size from it;
- the guarded client resolves the host of each request once more, in a
  thread of FOCA's. FOCA bounds these threads (a shared pool per process,
  [foca#858](https://github.com/elixir-cloud-aai/foca/pull/858), from FOCA
  0.24.0 on, which the plugin requires). As the plugin asks only for hosts
  its own bounded resolver has just resolved, the system usually answers
  from its cache.

The measurement never changes the order and never fails routing. It is
off by default, so that gateways send no requests to the servers of
inputs unless the operator decides to.

**Warning: requests on the client's behalf.** The `HEAD` requests go to
URLs that clients choose, from the gateway's network position and with its
IP address, and the sizes come back to the task's owner in the step's
annotations (`input_bytes` and the others). So a client can learn whether
an object exists and how big it is at servers that trust the gateway's
address but not the client's (for example, an IP allow list of a public host):
the guard against private addresses doesn't cover them. Turn
`measure_input_bytes` on only if no server reachable from the gateway
grants it such access.

### Cache and limits

The plugin caches the lookups of addresses, also misses (addresses
without location), so that backends are looked up once until the entry
expires, not per task: `cache_ttl` (1 day) for locations,
`cache_miss_ttl` (1 hour) for misses and `cache_failure_ttl` (1 minute)
for failed lookups (e.g., a service is down; not lookups that only ran
out of time).

- With the `offline` provider, each process caches at most `cache_size`
  addresses (the least recently used go first).
- With `dbip`, the cache is in FOCA's plugin store (`ctx.store`), shared
  by all processes and replicas if the gateway has a database (otherwise
  per process, see FOCA's [plugin
  store](https://foca.readthedocs.io/en/latest/configuration/plugins/#plugin-store)).
  Its entries are limited by the TTLs above, capped by the operator's
  `max_ttl` of the store, not by `cache_size` (0 still turns it off). If
  the store fails or is full, the call goes on without the cache.

Name resolution can't be interrupted, and hosts of inputs come from
clients, so slow or hostile name servers must not tie up the gateway's
plugin workers:

- all host names of a call are resolved in parallel, within one
  `resolve_timeout` (2 seconds), well below FOCA's default step timeout;
- each process resolves at most `resolve_threads` (16) names of inputs
  at a time, and as many names of backends, in threads of their own, so
  that names of inputs can't hold up backends; a call starts at most a
  quarter of the threads for its inputs; further names stay unresolved;
- each name is resolved by one thread at a time; concurrent calls wait
  for it, each until its own deadline;
- the addresses of names, also of names that couldn't be resolved, are
  cached for `resolve_cache_ttl` (5 minutes).

## Configuration

Admin settings, in the gateway app's configuration (FOCA's `plugins`
section):

```yaml
plugins:
  available:
    tes.routing.distance:
      distribution: foca-plugin-tes-routing-distance
      config:
        database: /opt/geoip/dbip-city-lite.mmdb
  pipeline:
    - id: route
      alternatives:
        - plugin: tes.routing.distance
        - plugin: foca.routing.ordered  # if distance routing doesn't apply
```

Configure the locations of your backends in the backend list where you
know them: they are exact, and need no lookup.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `config.provider` | `offline` or `dbip` | `offline` | where locations of addresses come from (see below) |
| `config.database` | path of an existing file | none; required for `offline` | GeoIP database in MaxMind DB format |
| `config.dbip_url` | `https` URL | `https://api.db-ip.com/v2/free` | DB-IP's API (`dbip`) |
| `config.nominatim_url` | `https` URL | `https://nominatim.openstreetmap.org` | Nominatim, e.g., an instance of your own (`dbip`) |
| `config.user_agent` | visible ASCII and spaces, 1 to 256 characters, not starting with a space | `foca-plugin-tes-routing-distance` | user agent of the requests (`dbip`); Nominatim's usage policy asks for one that identifies your gateway, e.g., with a contact |
| `config.nominatim_interval` | seconds, 0 to 60 | `1.0` | time between requests to Nominatim, per process (its policy: at most 1 per second) |
| `config.dbip_backoff` | seconds, 0 to 86400 | `600` | time to ask DB-IP nothing after it refused a lookup, e.g., over its daily quota (`dbip`) |
| `config.dbip_max_lookups` | 1 to 1000 | `5` | uncached lookups per call, for inputs and for backends each (`dbip`), so that no single task uses up DB-IP's quota |
| `config.dbip_user_daily_lookups` | 1 to 1000000, or `null` | `100` | uncached lookups per caller and day, counted in FOCA's plugin store (`dbip`), so that no single user uses up DB-IP's quota; `null` for no limit |
| `config.locate_backends` | boolean | `true` | whether backends without configured location are located by their address |
| `config.max_hosts` | 1 to 1000 | `20` | input hosts to locate per task |
| `config.resolve_timeout` | seconds, up to 60 | `2.0` | time to resolve the host names of a call, in total: half for inputs, the rest for backends (and never beyond the step's deadline) |
| `config.resolve_threads` | 1 to 256 | `16` | host names resolved at a time, per process, for inputs and for backends each (a call: at most a quarter for its inputs) |
| `config.resolve_cache_ttl` | seconds, ≥ 0 | `300` | time to keep the addresses of host names, also of names that couldn't be resolved |
| `config.cache_size` | ≥ 0 | `10000` | entries of each cache of a process (addresses with `offline`; host names of inputs and of backends; sizes of inputs; with `dbip`, places and coordinates); 0 turns the caches off, also that of addresses in the plugin store (`dbip`) |
| `config.cache_ttl` | seconds, ≥ 0 | `86400` | time to keep located addresses |
| `config.cache_miss_ttl` | seconds, ≥ 0 | `3600` | time to keep addresses without location |
| `config.cache_failure_ttl` | seconds, ≥ 0 | `60` | time to keep addresses whose lookup failed as unlocated, and failed size requests (`measure_input_bytes`) |
| `config.measure_input_bytes` | boolean | `false` | whether to record the bytes of the inputs of routed tasks, in total and near each candidate, with `HEAD` requests to the servers of inputs (see [Input bytes per location](#input-bytes-per-location-opt-in)) |
| `config.measure_timeout` | seconds, up to 60 | `2.0` | time to ask for the sizes of a task's inputs, in total (and never more than half of the time left in the step) |
| `config.measure_max_inputs` | 1 to 1000 | `16` | input URLs per task whose sizes are looked for; further ones count as without size; a task starts at most a quarter of `measure_threads` (at least 1) new requests, and further inputs get a size only from the cache or a request already running |
| `config.measure_threads` | 1 to 256 | `64` | `HEAD` requests at a time, per process (a call: at most a quarter) |
| `config.measure_cache_ttl` | seconds, ≥ 0 | `300` | time to keep the answers of `200` and `404` (sizes, also none), by a hash of the URL; other answers and errors are kept for `cache_failure_ttl` |
| `config.local_distance_km` | kilometres, 0 to 20040 | `50` | distance within which an input counts as at a candidate's site (only with `measure_input_bytes`) |

The plugin has no parameters.

### Offline provider (default): a GeoIP database

The plugin reads a local GeoIP database in [MaxMind DB
format](https://maxmind.github.io/MaxMind-DB/); no data leaves the gateway
(apart from DNS queries for the hosts of inputs, see below). We recommend
DB-IP's free **IP to City Lite** database, under the [Creative Commons
Attribution 4.0 International License](https://creativecommons.org/licenses/by/4.0/):
[IP Geolocation by DB-IP](https://db-ip.com). Other databases with
GeoIP2-City-style records (`location.latitude`, `location.longitude`)
work, too, e.g., MaxMind's GeoLite2 City (under MaxMind's own licence
terms, which need an account).

Neither this repository nor the package contains a database: download it
from [DB-IP](https://db-ip.com/db/download/ip-to-city-lite) (MMDB format),
check it, and add it to your gateway's image or mount it, e.g., in a
derived image (see "Installing" in the docs):

```dockerfile
FROM ghcr.io/astral-sh/uv:<version>@sha256:<digest> AS uv

FROM docker.io/elixircloud/protes:<version>@sha256:<digest>
USER root
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=plugins.txt,target=/tmp/plugins.txt \
    UV_NO_CACHE=1 uv pip install --system --require-hashes --only-binary :all: \
        --no-deps --compile-bytecode -r /tmp/plugins.txt \
    && uv pip check --system
USER <user of the app's image>
# Downloaded and checked before the build, e.g.:
#   curl -fsSLO https://download.db-ip.com/free/dbip-city-lite-2026-10.mmdb.gz
#   gunzip dbip-city-lite-2026-10.mmdb.gz
#   sha256sum dbip-city-lite-2026-10.mmdb  # record it, compare it in review
COPY dbip-city-lite-2026-10.mmdb /opt/geoip/dbip-city-lite.mmdb
```

DB-IP updates the database monthly: rebuild the image (or replace the
mounted file and restart) at least every few months, as addresses move.
The plugin opens the file at startup; a missing or invalid file stops the
app with an error.

Attribution: if you show the results of the plugin to others (e.g., in
your gateway's documentation or service info), keep the attribution "IP
Geolocation by DB-IP" with a link to <https://db-ip.com>, as the licence
requires.

### Online provider (`dbip`): an explicit opt-in

With `provider: dbip`, the plugin asks DB-IP's free API for the place of
each address (city, region, country), then Nominatim (OpenStreetMap) for
the place's coordinates, as proTES did. Requests go through the gateway's
guarded HTTP client (`ctx.http`: `https`, public addresses, the step's
deadline). It needs no database, but it sends data to third parties for
tasks whose addresses aren't cached (see below), is slower, and has rate
limits: DB-IP's free API allows 500 requests per day, and Nominatim's
public instance one per second. The plugin caches places and coordinates,
looks up at most `dbip_max_lookups` uncached addresses per call (for
inputs and for backends each), asks DB-IP only if Nominatim has a turn
before the deadline, and backs off for `dbip_backoff` when DB-IP refuses
lookups. Each caller may make at most `dbip_user_daily_lookups` (100)
uncached lookups per day (a fixed window from the caller's first lookup),
counted in FOCA's plugin store by a hash of the caller's identity
(`subject_type` and `subject`; all anonymous callers share one count, and
a service client has one, whichever users it acts for; lookups that sent
no request, e.g., while DB-IP is backed off, don't count); if the store
fails, the call makes no lookups (the budget fails closed). Without a
database, the counts are per process, so the limit is only approximate.
The window is capped by the operator's `max_ttl` of the store: keep it at
a day or more, or the limit holds per `max_ttl` instead of per day.
These limits make it harder, but can't keep users from using up DB-IP's
daily quota (e.g., several users together); distance routing then doesn't
apply (the next alternative routes) until the quota resets. Use `offline`
where that matters, and your own Nominatim instance (`nominatim_url`) if
you can.

DB-IP's page of the free API asks for no attribution; check DB-IP's terms
of service for your use. Nominatim's data is © OpenStreetMap contributors
(ODbL); the plugin uses the coordinates of places only to rank backends.

## Data transfers

- **Default (`offline`):** none to third parties. The system resolver of
  the gateway resolves the host names of inputs and backends (DNS queries,
  as for any connection).
- **`provider: dbip`:**
  - **db-ip.com** (`api.db-ip.com`) gets the public IP addresses of the
    hosts of task inputs and of backends without configured location;
  - **Nominatim** (by default `nominatim.openstreetmap.org`) gets the city,
    region and country of those addresses.

  The hosts of inputs may reveal where users keep their data: tell users,
  e.g., in your gateway's privacy notice. Clients see these transfers in
  the plugin listing (`data_transfers`), whatever the provider.
- **`measure_input_bytes: true`:** the **servers of the task's `http(s)`
  inputs** get a `HEAD` request for each input URL, from the gateway:
  they see the gateway's IP address (besides that of the backend that
  later downloads the input). Nothing goes to parties other than the
  servers the client named; the annotations hold counts and bytes only.

## Data stored

- **Default (`offline`):** nothing in FOCA's plugin store.
- **`provider: dbip`**, in FOCA's plugin store (`ctx.store`):
  - the locations (latitude and longitude) of the public IP addresses of
    the hosts of task inputs and of backends, also misses, keyed by a hash
    of the address, for up to `cache_ttl`;
  - daily lookup counts per caller, keyed by a hash of the caller's
    identity, for a day (only with `dbip_user_daily_lookups`).

  Keys are hashes from `ctx.store.key_for()` (HMACs, if the operator set
  FOCA's key secret, `plugins.defaults.store.key_secret`), never the
  addresses or identifiers as they are. They pseudonymize, but don't
  anonymize: the entries remain personal data, kept at most for the
  operator's `max_ttl` of the store. Clients see them in the plugin
  listing (`data_stored`). Set the key secret with `provider: dbip`:
  without it, anyone who can read the database (or a backup) can recover
  the addresses by hashing all IPv4 addresses.

## Installation

```bash
pip install foca-plugin-tes-routing-distance
```

See "Installing" in the docs for release trains and derived images.

## Development

From the repository root, with the development environment set up (see
"Contributing" in the docs):

```bash
uv run ruff check plugins/tes/routing/distance
uv run python -m scripts.packages mypy plugins/tes/routing/distance
uv run coverage run --source plugins/tes/routing/distance/src \
  -m pytest plugins/tes/routing/distance
uv run coverage report
```

The tests write their own small GeoIP database (`mmdb-writer`, a
development dependency) and need no network.

## Changelog

See [`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/routing/distance/CHANGELOG.md).
