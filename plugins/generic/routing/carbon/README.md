# generic.routing.carbon

<!-- --8<-- [start:summary] -->
Routes requests of any API to the backends with the lowest estimated
carbon emissions first: ranks the candidate backends by the emissions of a
reference workload (cores and memory, set in the pipeline step) at each of
them, from the carbon intensity of the backend's electricity grid, its
data centre's PUE and its power draw. Static values from the backend list
and the settings, or optionally live values per grid zone from
[Wattnet](https://wattnet.eu); no data of requests leaves the gateway. For
TES, `tes.routing.carbon` takes the workload from each task's requested
resources instead.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `generic.routing.carbon` |
| Distribution | `foca-plugin-generic-routing-carbon` |
| Import path | `foca_plugins.generic.routing.carbon` |
| APIs | all (`*`) |
| Phases | `route` |
| Capabilities | `routing-by-carbon-emissions` |
| Maturity | experimental |
| Data transfers | none by default; with `live`, grid zones to Wattnet (see [Data transfers](#data-transfers)) |
| Data stored | none (no plugin store) |
| FOCA | 0.19, 0.20, 0.21, 0.22, 0.23, 0.24 (`>=0.19.0,<0.25`); WES gateways need 0.23 |

## What it does

`route`:

1. Takes the reference workload from the step's parameters `cores` and
   `memory_gb`. It never reads the request: the plugin works the same for
   every API, and the parameters describe a typical request of the
   gateway (or of a preset, see [below](#a-preset-that-clients-choose)).
2. Estimates the emissions of that workload per hour at each candidate
   backend with the model of [Green
   Algorithms](https://www.green-algorithms.org/) (Lannelongue, Grealey and
   Inouye 2021, [doi:10.1002/advs.202100707](https://doi.org/10.1002/advs.202100707)):

    ```text
    power (W)            = cores x power per core + memory (GB) x power per GB
    emissions (gCO2e/h)  = power x PUE x carbon intensity (gCO2e/kWh) / 1000
    ```

    The run time is the same at every backend, so the ranking needs none.
    The values of each backend come from its [labels](#labels-of-backends)
    and the [settings](#configuration). With the default PUE and power of
    every backend, only the carbon intensity decides the order, and the
    workload changes the estimates, not the order; it matters once
    backends have labels of their own for PUE or power.
3. Ranks the backends with a known carbon intensity by these emissions,
   lowest first; ties keep the candidates' order. With `tolerance`,
   backends within that relative margin of the lowest of a group count as
   equal and are tried in random order, so that load spreads over similar
   backends rather than piling onto the greenest one. Backends without a
   known carbon intensity, or with an invalid label (logged as a warning),
   follow in their order. No candidate is dropped.

It raises `NotApplicable` (so that the step's next alternative routes, e.g.,
FOCA's `foca.routing.ordered` or
[`generic.routing.random`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/generic/routing/random/README.md)) if no candidate has a
known carbon intensity. It never rejects a request.

Annotations: `cores` and `memory_gb` (the workload compared),
`from_request` (always 0: the workload comes from the parameters), `rated`
and `unrated` (backends with and without known carbon intensity),
`invalid_labels` (backends with an invalid label), `rates` (the estimated
emissions in gCO2e per hour of the first 16 rated backends, in the new
order) and, for the same backends, `intensities` (the carbon intensity
used, in gCO2e/kWh), `intensity_sources` (where it came from: the live
provider, for example, `wattnet`, the label `carbon.intensity` as `label`,
or `intensities` as `settings`) and `intensity_times` (the time a live
value refers to, for example, `2026-12-15T10:00:00Z`; `null` for static
values); the estimates `chosen_rate_estimate` and `default_rate_estimate`
with `default_intensity_source` and `default_intensity_time` (see [Savings
against default routing](#savings-against-default-routing)). Where the
plugin raises `NotApplicable`, it records the workload and the counts
only. The order is in the provenance of each request
(`route.candidates_out`), so the plugin doesn't record it again.

The numbers are **estimates for ranking**, based on a reference workload
(not the request's own resources, nor measured ones) and average values
(with `live`, the carbon intensity follows the grid; PUE and power draw
stay static): they say which backend is likely greener, not how much a
request emitted. Grid carbon intensity varies by hour and season; yearly
averages capture the large differences between countries (for example,
hydro and nuclear versus coal), not the daily ones. The ranking ignores
data transfers and queues: combine it with other routing in a pipeline of
your own, or keep `tolerance` above 0 and FOCA's failover to other
backends.

### Savings against default routing

So that the emissions that carbon-aware routing avoids can be estimated
from the requests it routed, without a second run with the default routing,
the plugin records two more annotations for each request it ranks (not for
those it raises `NotApplicable` for). Both are **estimates** in gCO2e per
hour of the reference workload of the step, with the same model and values
as the ranking (whatever carbon intensities the operator configured),
rounded to 3 decimals like `rates`:

- `chosen_rate_estimate`: at the backend that the plugin ranks first;
- `default_rate_estimate`: at the default backend; `null` if its carbon
  intensity is unknown or one of its labels is invalid.

The **default backend** is the first candidate that the plugin receives:
the backend that the route phase would have tried first had the carbon
step been left out. With the plugin in the first (or only) routing step,
as in the preset [below](#a-preset-that-clients-choose), that is the first
backend of the gateway's list (the first of `route.candidates_in` in the
provenance that isn't at the gateway's own URL, which FOCA removes before
routing). For configured backends, that is the backend that FOCA's
`foca.routing.ordered` tries first; backends discovered in a service
registry, though, come in the registry's order, which
`foca.routing.ordered` shuffles. If the gateway's default pipeline routes
otherwise (for example at random), or the list holds discovered backends,
put the default routing in a step of its own before the carbon step: the
steps of a phase run in turn, each on the order of the one before, so the
backend that the earlier step put first is the default backend. The
provenance doesn't record the order between two steps
(`route.candidates_in` is the order before the whole phase), so read the
estimate from `default_rate_estimate`, not from `rates`:

```yaml
plugins:
  presets:
    green:
      - id: default-order  # the default pipeline's routing
        alternatives:
          - plugin: generic.routing.random
      - id: route
        alternatives:
          - plugin: generic.routing.carbon
            params: {tolerance: 0.1}
          - plugin: foca.routing.ordered
```

The route step only orders the candidates: the gateway forwards the
request to the first that accepts it. A consumer (for example, the
gateway's usage reports) estimates the savings of a request as
`default_rate_estimate` minus the estimate at the backend the request went
to, times the hours it ran:

- If it went to the backend ranked first, that estimate is
  `chosen_rate_estimate`.
- Otherwise (failover), it is the element of `rates` at the backend's
  position in `route.candidates_out` (in the provenance, the backend of
  the accepted attempt in `attempts`). It is unknown if the backend is not
  among the first 16 rated ones (unrated backends follow the rated ones).
- The savings of a request are unknown if `default_rate_estimate` is
  `null`, if a later routing step may have reordered the candidates (known
  from the pipeline configuration), or if the client chose backends
  (`selection`), which may filter or reorder them. Count such requests
  rather than adding them as 0.

Summed over all requests routed with the plugin (for example, those with
the `green` preset), these differences give an estimate of the emissions
avoided against the default routing. Like the ranking, they rest on a
reference workload and average values (or live carbon intensities, see
below): they show the effect of the routing under those values, not
measured emissions. The plugin records numbers only, no backend names.

### Live carbon intensity (opt-in)

With the setting `live`, the plugin takes the carbon intensity of the grid
zones it lists from a live source, so that the ranking follows the hourly
changes of the grid (for example, wind and solar), not only yearly averages. The
first source is [Wattnet](https://wattnet.eu), an open-source service of
the Spanish National Research Council (CSIC) that computes the carbon
intensity of electricity per ENTSO-E zone (countries, and bidding zones
of some countries) in 15-minute steps, with flow tracing of imports.

- **Refresh:** each process of the gateway that routes requests refreshes
  all zones of `live.zones` in a background thread, then again every
  `refresh_interval` (15 minutes, plus up to 10% at random); requests
  within a refresh are at least `request_interval` apart (1 s). Routing
  reads the newest values from memory and never waits on the network. The
  thread starts when the process first uses its plugins (FOCA creates them
  on first use) and waits 1 to 5 seconds before its first request: until
  then, the process ranks on the static values, so its first requests
  always do.
- **Which value:** for a backend whose `carbon.zone` has a live value at
  most `max_age` (3 hours) old, counted from the time the value refers to,
  the live value counts; otherwise the label `carbon.intensity`, then the
  zone's entry in `intensities`; without any, the backend is unrated, as
  without `live`. Expect Wattnet's newest values to be at least about an
  hour old, as ENTSO-E's data are due within an hour after each period. A
  backend with `carbon.intensity` and no `carbon.zone` (for example, a
  data centre with its own supply) always keeps its label. So keep static
  values for all zones as the fallback (for example, yearly averages, see
  [Data](#data)).
- **Zones:** use Wattnet's codes ([list](https://github.com/wattnet/wattnet-docs/blob/main/docs/methodology/zone-definition.md#current-zone-list)) in `live.zones`,
  `carbon.zone` and `intensities`. Most are country codes, but countries
  with several bidding zones have no code of their own: for example, use
  `SE3`, not `SE` or `SE-SE3`, for Stockholm. A zone that Wattnet doesn't
  know never gets a live value; the log warns at each refresh.
- **Which values of Wattnet:** the newest point of the last `max_age` in
  the answer to `GET /v1/footprints` (carbon footprint of one zone, in
  Wattnet's unit gCO2/kWh). Points of series with `zone_status: missing`
  are left out: they are forecasts, which Wattnet shows for recent
  intervals until their data arrive. `preview` points (some inputs
  estimated) count. Values outside 0 to 5000 are refused. `scope`
  `life-cycle` (default, as in Wattnet) includes the emissions of building
  the plants, which is closer to the life-cycle yearly averages in
  [Data](#data); `operational` counts only those of generation.
- **Failures:** a failed request is logged as a warning (without
  credentials) and the zone keeps its last value until it is older than
  `max_age`. After a failed refresh, the next one comes sooner, after 1
  minute at first, doubling up to `refresh_interval`. Errors that concern
  all zones (a `429`, a `Retry-After`, refused or missing credentials) end
  the refresh; the next one waits for the `Retry-After` (at most 1 hour)
  and goes on with the zone that was refused, or after it if the refresh
  got no further than that zone.
- **Credentials:** an account at Wattnet's [developer
  portal](https://developers.wattnet.eu) and an API credential (OAuth 2.0
  client credentials; the Free level is enough for a few processes and
  zones). The plugin reads the client ID and secret from the environment
  variables `WATTNET_CLIENT_ID` and `WATTNET_CLIENT_SECRET` (names in
  `live.wattnet.client_id_env` and `live.wattnet.client_secret_env`), or
  from files, for example, keys of a mounted Kubernetes Secret
  (`live.wattnet.client_id_file`, `live.wattnet.client_secret_file`, which
  take precedence). Never put them in the settings: these refuse fields
  for secrets. The token that Wattnet issues is kept in memory and renewed
  before it expires (after 1 hour).
- **Rate limits:** Wattnet's Free level allows 60 requests per minute
  (bursts of 20), counted per account, so for all processes and gateways
  that use it together. A refresh sends one request per zone in each
  process and in each plugin: with both `generic.routing.carbon` and
  `tes.routing.carbon` on `live`, each has its own refresh, token and
  requests, so requests count per process and per plugin (twice as many
  with both on the same account). With many workers, zones or both
  plugins, raise `request_interval` (for example, to 10 s for 8 workers,
  20 s for 8 workers with both plugins) or `refresh_interval`.
- **Requests** go through FOCA's guarded HTTP client: `https` only, to
  public addresses, without redirects, within `live.wattnet.timeout`
  (10 s).

```yaml
plugins:
  available:
    generic.routing.carbon:
      config:
        intensities: {FI: 75.71, CZ: 480.57, DE: 333.77, FR: 33.44}  # fallback
        live:
          provider: wattnet
          zones: [FI, CZ, DE, FR]
          # refresh_interval: 900
          # max_age: 10800
          wattnet:
            client_secret_file: /var/run/secrets/wattnet/client_secret
            client_id_file: /var/run/secrets/wattnet/client_id
```

Each value in the annotations comes with its source and time
(`intensity_sources`, `intensity_times`), so that every estimate can be
traced to the data it used.

The interface of the live values (`live.py`: `Provider`, `Reading`,
`LiveIntensities`) doesn't depend on routing, so that other sources (for
example, ENTSO-E data) can be added, and other components (for example,
footprint reports of a gateway) can use the same values.

## Labels of backends

Set the values of each backend as labels in the gateway's backend list
(FOCA's `Backend.labels`; for backends discovered in a service
registry, on the registry's entry). Labels are strings; numbers are
written as such, e.g., `"1.2"`. Gateways may publish labels in their
service info (proTES does), which makes the basis of the ranking
transparent.

| Label | Unit | Description |
| --- | --- | --- |
| `carbon.zone` | | grid zone of the backend, a key of `intensities` and, with `live`, one of `live.zones` (for example, a country code); compared without regard to case |
| `carbon.intensity` | gCO2e/kWh, 0 to 5000 | carbon intensity of the backend's electricity; takes precedence over the zone's entry in `intensities`, for example, for a data centre with its own supply, but not over a live value of the zone (see [Live carbon intensity](#live-carbon-intensity-opt-in)) |
| `energy.pue` | 1 to 10 | power usage effectiveness of the backend's data centre; default `config.pue` |
| `energy.power_per_core` | W, above 0 to 1000 | power draw per core, e.g., the CPU's TDP divided by its cores; default `config.power_per_core` |
| `energy.power_per_gb` | W/GB, 0 to 100 | power draw per GB of memory; default `config.power_per_gb` |

A backend with neither `carbon.intensity` nor a `carbon.zone` that has a
recent live value or an entry in `intensities` has no known carbon
intensity: it is not ranked, but kept, after the ranked ones. Leave out
the labels of a backend whose location or electricity you don't know,
rather than guess.

These labels can serve other components too, e.g., footprint reports of
the gateway: they describe the backend, not this plugin.

## Configuration

Labels of the backends, in the gateway app's backend list (where the app
keeps it, e.g., proTES's `custom.tes.backends`; other fields of each entry
as the app requires):

```yaml
- url: https://backend.example.org
  labels: {carbon.zone: SE, energy.pue: "1.2"}
- url: https://backend.example.com
  labels: {carbon.zone: DE}
- url: https://backend.example.net  # location unknown: not ranked
```

Admin settings, in the gateway app's configuration (FOCA's `plugins`
section):

```yaml
plugins:
  available:
    generic.routing.carbon:
      distribution: foca-plugin-generic-routing-carbon
      config:
        # gCO2e/kWh, life-cycle, yearly averages of 2024: Electricity Maps
        # (2025), via Green Algorithms' data (ODbL); see "Data" below
        intensities:
          SE: 22.6
          FR: 33.44
          DE: 333.77
          PL: 703.49
  pipeline:
    - id: route
      alternatives:
        - plugin: generic.routing.carbon
        - plugin: foca.routing.ordered  # if no backend has a known intensity
```

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `config.intensities` | map of zone to number, 0 to 5000 | `{}` | carbon intensity of each grid zone, in gCO2e/kWh; zones are 1 to 32 letters, digits, `_` and `-` (for example, `FI`, `SE3`), compared without regard to case |
| `config.pue` | number, 1 to 10 | `1.56` | PUE of backends without `energy.pue` |
| `config.power_per_core` | number, above 0 to 1000 | `12.0` | power draw per core, in W, of backends without `energy.power_per_core` |
| `config.power_per_gb` | number, 0 to 100 | `0.3725` | power draw per GB of memory, in W/GB, of backends without `energy.power_per_gb` |
| `config.live` | object or `null` | `null` | live carbon intensities (see [Live carbon intensity](#live-carbon-intensity-opt-in)); off if `null` |
| `config.live.provider` | `wattnet` | `wattnet` | source of the values |
| `config.live.zones` | list of 1 to 32 zones | (required) | zones to refresh, as in `carbon.zone` and with the provider's codes; compared without regard to case |
| `config.live.refresh_interval` | number, 60 to 86400 | `900` | seconds between refreshes |
| `config.live.max_age` | number, 7200 to 86400 | `10800` | seconds after the time of a value up to which it is used; at least 1.1 times `refresh_interval` plus 3600, plus `request_interval` per zone after the first, as the newest data are about 1 hour old or more |
| `config.live.request_interval` | number, 0 to 60 | `1.0` | least seconds between two requests of a refresh |
| `config.live.wattnet.scope` | `life-cycle` or `operational` | `life-cycle` | scope of Wattnet's carbon footprint |
| `config.live.wattnet.client_id_env` | name of an environment variable | `WATTNET_CLIENT_ID` | variable with the client ID |
| `config.live.wattnet.client_secret_env` | name of an environment variable | `WATTNET_CLIENT_SECRET` | variable with the client secret |
| `config.live.wattnet.client_id_file` | path or `null` | `null` | file with the client ID; takes precedence over the variable |
| `config.live.wattnet.client_secret_file` | path or `null` | `null` | file with the client secret; takes precedence over the variable |
| `config.live.wattnet.timeout` | number, above 0 to 60 | `10.0` | seconds per request |
| `config.live.wattnet.api_url`, `token_url` | `https` URL | Wattnet's | API (version 1) and token endpoint |
| `params.cores` | number, above 0 to 100000 | `1.0` | cores of the reference workload |
| `params.memory_gb` | number, 0 to 10000000 | `4.0` | memory of the reference workload, in GB |
| `params.tolerance` | number, 0 to 1 | `0.0` | relative difference of emissions up to which backends count as equal and are tried in random order (e.g., `0.1` for 10%) |

Settings and parameters are finite numbers: integers count, booleans,
NaN and infinity are refused.

The defaults of PUE and power are those of Green Algorithms: PUE 1.56, the
global average of the [Uptime Institute's 2024
survey](https://datacenter.uptimeinstitute.com/rs/711-RIA-145/images/2024.GlobalDataCenterSurvey.Report.pdf)
(Green Algorithms data
[`v3.1/data-centres/default-PUE_2024.csv`](https://github.com/Cambridge-Sustainable-Computing-Lab/Green-Algorithms-data/blob/0a1d169b22af38e020fadc5c61409030a8d086ca/v3.1/data-centres/default-PUE_2024.csv)),
12 W per core for an unknown CPU
([`v2.2/CPUs.csv`](https://github.com/Cambridge-Sustainable-Computing-Lab/Green-Algorithms-data/blob/0a1d169b22af38e020fadc5c61409030a8d086ca/v2.2/CPUs.csv),
model `Any`) and 0.3725 W per GB of memory
([`v3.1/hardware-impacts.csv`](https://github.com/Cambridge-Sustainable-Computing-Lab/Green-Algorithms-data/blob/0a1d169b22af38e020fadc5c61409030a8d086ca/v3.1/hardware-impacts.csv),
`memoryPower`). Replace them with your own where you know them.

### A preset that clients choose

To leave the default routing as it is and let clients opt in per request,
define the carbon routing as a preset and let clients choose presets
(FOCA's `plugins.presets` and `plugins.client_pipelines`). Clients choose
it with the reserved tag `gateway.pipeline` of the request, for APIs whose
requests carry tags (e.g., TES tasks and WES runs; WES gateways, and
with them WES presets, need FOCA 0.23 or later). Presets can also set a
reference workload that fits the requests that choose them:

```yaml
plugins:
  presets:
    green:
      - id: route
        alternatives:
          - plugin: generic.routing.carbon
            params: {cores: 4, memory_gb: 16, tolerance: 0.1}
          - plugin: foca.routing.ordered
  client_pipelines:
    enabled: true
    allowed: [presets]  # names only, no pipelines of the clients' own
```

```json
{"tags": {"gateway.pipeline": "green"}}
```

A chosen preset replaces the default pipeline: steps that must run for
every request (e.g., policies or identity tags) belong in
`client_pipelines.prepend` as well (see FOCA's [plugin
configuration](https://foca.readthedocs.io/en/latest/configuration/plugins/)).

## Data

The plugin contains no carbon data: operators set the values of their
backends' grids, and, with `live`, the plugin gets live values from
Wattnet. Use values that you may publish (labels are public) and
cite their source. Open sources of yearly averages per country or zone,
for example:

- [Electricity Maps](https://www.electricitymaps.com/) yearly carbon
  intensity per zone, direct and life-cycle, for 2024 under the [Open
  Database License](https://opendatacommons.org/licenses/odbl/1-0/), as
  redistributed by Green Algorithms
  ([`CI-electricitymap-yearly_2024.csv`](https://github.com/Cambridge-Sustainable-Computing-Lab/Green-Algorithms-data/blob/0a1d169b22af38e020fadc5c61409030a8d086ca/v3.1/carbon-intensity/electricitymap/CI-electricitymap-yearly_2024.csv);
  attribution: "Electricity Maps (2025). 2024 Yearly Carbon Intensity Data
  (Version January 27, 2025)"). The example above uses its life-cycle
  values.
- The European Environment Agency's greenhouse gas emission intensity of
  electricity generation per EU country.

Use one basis (direct or life-cycle, one year) for all zones, and the same
values wherever the gateway reports footprints, so that ranking and
reports agree.

**Wattnet's live values** come under the [Wattnet
terms](https://wattnet.eu/terms), not an open data licence: Wattnet asks
for attribution and gives no guarantee of accuracy or availability (it is
a research tool, not a certified measurement service). Attribute them
where you show or report them, for example, "Carbon intensity: Wattnet
(wattnet.eu), CSIC". Wattnet was built in the GreenDIGIT project (Horizon
Europe, grant 101131207), which ends on 28 February 2027; if the service
ends, the plugin falls back to the static values. Wattnet's
[API](https://github.com/wattnet/wattnet-api) is open source (Apache-2.0).
To use an instance of your own (`live.wattnet.api_url` and `token_url`),
it needs its own data store, a public `https` address and an OAuth 2.0
token endpoint (client credentials) in front, which the API doesn't
include; this is untested.

## Data transfers

- **Default:** none; the plugin reads the backend list, its settings and
  its parameters only.
- **With `live`:** **Wattnet** (`auth.wattnet.eu`, `api.wattnet.eu`, or
  the URLs set) gets the operator's API credentials and the grid zones of
  `live.zones`, from each process of the gateway; nothing about requests,
  users or backends. Clients see this transfer in the plugin listing
  (`data_transfers`), whatever the settings.

## Installation

```bash
pip install foca-plugin-generic-routing-carbon
```

See "Installing" in the docs for release trains and derived images.

## Development

From the repository root, with the development environment set up (see
"Contributing" in the docs):

```bash
uv run ruff check plugins/generic/routing/carbon
uv run python -m scripts.packages mypy plugins/generic/routing/carbon
uv run coverage run --source plugins/generic/routing/carbon/src \
  -m pytest plugins/generic/routing/carbon
uv run coverage report
```

`ranking.py` and `live.py` are shared with `tes.routing.carbon`: change
both copies of each together (`tests/test_shared_modules.py` checks that
they are the same), and their `tests/test_ranking.py` and
`tests/test_live.py` (checked too, apart from the import path). The plugin
tests in `tests/test_carbon.py` of both plugins have similar helpers
(contract checks, harness and pipeline tests), copied rather than shared,
as each plugin is a distribution of its own and is tested alone: keep them
in step.

## Changelog

See [`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/generic/routing/carbon/CHANGELOG.md).
