# generic.routing.carbon

<!-- --8<-- [start:summary] -->
Routes requests of any API to the backends with the lowest estimated carbon
emissions first: ranks the candidate backends by the emissions of a
reference workload (cores and memory, set in the pipeline step) at each of
them, from the carbon intensity of the backend's electricity grid, its data
centre's PUE and its power draw. Static values from the backend list and
the settings; no data leaves the gateway. For TES, `tes.routing.carbon`
takes the workload from each task's requested resources instead.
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
| Data transfers | none |
| Data stored | none (no plugin store) |
| FOCA | 0.19, 0.20, 0.21, 0.22, 0.23 (`>=0.19.0,<0.24`); WES gateways need 0.23 |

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
[`generic.routing.random`](../random/README.md)) if no candidate has a
known carbon intensity. It never rejects a request.

Annotations: `cores` and `memory_gb` (the workload compared),
`from_request` (always 0: the workload comes from the parameters), `rated`
and `unrated` (backends with and without known carbon intensity),
`invalid_labels` (backends with an invalid label) and `rates` (the
estimated emissions in gCO2e per hour of the first 16 rated backends, in
the new order), and the estimates `chosen_rate_estimate` and
`default_rate_estimate` (see [Savings against default
routing](#savings-against-default-routing)); `rates` and the estimates are
absent where the plugin raises `NotApplicable`. The order is in the
provenance of each request (`route.candidates_out`), so the plugin doesn't
record it again.

The numbers are **estimates for ranking**, based on a reference workload
(not the request's own resources, nor measured ones) and static, average
values: they say which backend is likely greener, not how much a request
emitted. Grid carbon intensity varies by hour and season; yearly averages
capture the large differences between countries (e.g., hydro and nuclear
versus coal), not the daily ones. The ranking ignores data transfers and
queues: combine it with other routing in a pipeline of your own, or keep
`tolerance` above 0 and FOCA's failover to other backends.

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
  the accepted attempt in `attempts`). It is unknown if the backend is not among the first 16
  rated ones (unrated backends follow the rated ones).
- The savings of a request are unknown if `default_rate_estimate` is
  `null`, if a later routing step may have reordered the candidates (known
  from the pipeline configuration), or if the client chose backends
  (`selection`), which may filter or reorder them. Count such requests
  rather than adding them as 0.

Summed over all requests routed with the plugin (for example, those with
the `green` preset), these differences give an estimate of the emissions
avoided against the default routing. Like the ranking, they rest on a
reference workload and static average values: they show the effect of the
routing under those values, not measured emissions. The plugin records
numbers only, no backend names.

## Labels of backends

Set the values of each backend as labels in the gateway's backend list
(FOCA's `Backend.labels`; for backends discovered in a service
registry, on the registry's entry). Labels are strings; numbers are
written as such, e.g., `"1.2"`. Gateways may publish labels in their
service info (proTES does), which makes the basis of the ranking
transparent.

| Label | Unit | Description |
| --- | --- | --- |
| `carbon.zone` | | grid zone of the backend, a key of `intensities` (e.g., a country code); compared without regard to case |
| `carbon.intensity` | gCO2e/kWh, 0 to 5000 | carbon intensity of the backend's electricity; takes precedence over `carbon.zone`, e.g., for a data centre with its own supply |
| `energy.pue` | 1 to 10 | power usage effectiveness of the backend's data centre; default `config.pue` |
| `energy.power_per_core` | W, above 0 to 1000 | power draw per core, e.g., the CPU's TDP divided by its cores; default `config.power_per_core` |
| `energy.power_per_gb` | W/GB, 0 to 100 | power draw per GB of memory; default `config.power_per_gb` |

A backend with neither `carbon.intensity` nor a `carbon.zone` listed in
`intensities` has no known carbon intensity: it is not ranked, but kept,
after the ranked ones. Leave out the labels of a backend whose location
or electricity you don't know, rather than guess.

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
| `config.intensities` | map of zone to number, 0 to 5000 | `{}` | carbon intensity of each grid zone, in gCO2e/kWh; zones are 1 to 32 letters, digits, `_` and `-` (e.g., `FI`, `SE-SE3`), compared without regard to case |
| `config.pue` | number, 1 to 10 | `1.56` | PUE of backends without `energy.pue` |
| `config.power_per_core` | number, above 0 to 1000 | `12.0` | power draw per core, in W, of backends without `energy.power_per_core` |
| `config.power_per_gb` | number, 0 to 100 | `0.3725` | power draw per GB of memory, in W/GB, of backends without `energy.power_per_gb` |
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
backends' grids. Use values that you may publish (labels are public) and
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

## Data transfers

None: the plugin reads the backend list, its settings and its parameters
only.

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

`ranking.py` is shared with `tes.routing.carbon`: change both copies
together (`tests/test_shared_modules.py` checks that they are the same),
and their `tests/test_ranking.py` (checked too, apart from the import
path). The plugin tests in `tests/test_carbon.py` of both plugins have
similar helpers (contract checks, harness and pipeline tests), copied
rather than shared, as each plugin is a distribution of its own and is
tested alone: keep them in step.

## Changelog

See [`CHANGELOG.md`](CHANGELOG.md).
