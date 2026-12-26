# generic.metrics.energy-label

<!-- --8<-- [start:summary] -->
Grades each finished task, for its owner, against earlier tasks of the same
tool, like an energy label: the energy that it requested (before PUE and
grid) and the CO2e that this became where it ran, both from the gateway's
allocation-based footprint of the task, each as one of seven grades, A
(lowest) to G (highest). Works on the gateway's hook for finished tasks
(`on_task_finished` of proTES), whose answer the gateway keeps in the
task's usage record; opt-in, experimental.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `generic.metrics.energy-label` |
| Distribution | `foca-plugin-generic-metrics-energy-label` |
| Import path | `foca_plugins.generic.metrics.energy_label` |
| APIs | any (`*`) |
| Phases | `request` (does nothing), plus the gateway hook `on_task_finished` |
| Maturity | experimental |
| Data transfers | none |
| Data stored | plugin store: per class (tool), the requested energy and CO2e of its last `window` tasks, without owners or task identifiers; per task, its note for a day, under a key derived from the task identifier |
| FOCA | 0.24 (`>=0.24.0,<0.25`) |

Gateways know what tasks request, not what they use, so the grades compare
requests: a task that asks for far more cores or memory than its peers gets
a worse grade, whether or not it used them. Waste can't be graded until
gateways know the resources that tasks actually used, from a verified
source.

## What it does

`on_task_finished(event, store)` (a hook of the gateway, not of FOCA's
pipelines; proTES calls it once the final state and the usage record of a
task are stored):

1. Gets the **class** of the task from the event's `tool`: its first
   identifier (proTES lists a bio.tools or RRID identifier from the task's
   tags first, then the image repository) and, with `@`, its version.
   Without a tool or identifier, the task gets no note.
2. Gets two **values** from the event's `footprint`, only if it is an
   allocation-based estimate (`estimate: allocation-based`):
   - **requested energy** (kWh): `energy_kwh / parameters.pue`, the energy
     before PUE and grid: requested cores and memory times run time times
     the backend's power figures, so that the grade reflects the task's
     request, not the data centre or the grid that it landed on;
   - **CO2e** (g): `g_co2e`, the operational emissions (energy times PUE
     times the grid's carbon intensity); none without a carbon intensity.
3. **Grades** each value against the same value of the last `window`
   earlier tasks of the class: the task's percentile among them (ties
   count half) is cut into seven equal bands, A (lowest values) to G
   (highest). A value with fewer than `min_peers` earlier tasks isn't
   graded; the CO2e counts only peers that have one.
4. Keeps the task's values as a peer of later tasks, and its note for a
   day, so that a task delivered again (proTES delivers at least once,
   within minutes) gets the same note and isn't counted twice.
5. Answers with the **note**, or `None` if no value was graded:

```json
{
  "basis": "allocation-based estimate",
  "class": "https://bio.tools/bwa@0.7.17",
  "scale": "A (lowest) to G (highest): seven equal bands of the percentile among earlier tasks of the same class",
  "requested_energy": {
    "grade": "C",
    "percentile": 0.36,
    "peers": 42,
    "band_edges_kwh": [0.011, 0.014, 0.019, 0.022, 0.03, 0.041],
    "value_kwh": 0.017
  },
  "co2e": {
    "grade": "B",
    "percentile": 0.25,
    "peers": 40,
    "band_edges_g": [0.9, 1.6, 2.4, 3.1, 4.6, 7.2],
    "value_g": 1.4
  }
}
```

The note holds aggregates over at least `min_peers` tasks (percentile,
band edges, number of peers) and the task's own values, never another
task's value, owner or identifier. Measured usage (reported by the tasks
themselves) isn't graded: it isn't verified and must not be compared
between users. The basis of the grades is always named.

In a request pipeline (`request` phase), the plugin leaves requests as they
are and records nothing: FOCA needs a hook of a pipeline phase, and the
plugin needs to be listed in `plugins.available` only.

Errors of the plugin store are logged without data of the task: a store
that fails gives no note; a full store, or one whose entries are too small
for the note, still gives the note, which is then not kept. Peers that
don't fit into one entry of the store (`max_entry_size`, 4096 bytes by
default, about 150 peers) are cut to the newest half. Two tasks of a class
that finish at the same moment may lose one of their values as a peer:
peers are approximate.

Limits of the classes: tasks of one tool may need very different resources
for different inputs, and the grades don't know the inputs. Engines that
run all steps in one image (for example, Snakemake through a WES that uses
one image for all tasks) put all their tasks into one class.

## Configuration

```yaml
plugins:
  available:
    generic.metrics.energy-label:
      distribution: foca-plugin-generic-metrics-energy-label
      config:
        min_peers: 20
        window: 100
```

The plugin needs no pipeline step: gateways call the hook of every plugin
of `plugins.available` that defines it.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `min_peers` | integer, 5 to 1000 | `20` | Fewest earlier tasks of a class that a value is graded against; at least 5, the minimum of proTES' anonymous aggregates (`min_aggregate_tasks`); keep it at least that minimum of the gateway |
| `window` | integer, 5 to 1000, at least `min_peers` | `100` | Earlier tasks of a class that are kept as peers, the most recent ones |

The plugin has no parameters. The peers of a class expire after the
store's `max_ttl` (30 days by default) without new tasks of the class.

## Gateway contract

The event needs `task_id` (string), `tool` (mapping with `identifiers`, a
sequence of strings, and `version`, a string or null) and `footprint`
(mapping with `estimate`, `energy_kwh`, `g_co2e` and `parameters.pue`), as
proTES' usage records hold them. Events without one of them get no note.
The gateway keeps the answer with the task's usage record, for the task's
owner only (proTES: elixir-cloud-aai/proTES#639).

## Installation

```bash
pip install foca-plugin-generic-metrics-energy-label
```

## Changelog

See [`CHANGELOG.md`](CHANGELOG.md).
