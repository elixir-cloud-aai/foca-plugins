# generic.metrics.energy-label

<!-- --8<-- [start:summary] -->
Grades each finished task, for its owner, against earlier tasks of the same
tool, like an energy label: the energy that it requested (before PUE and
grid) and the CO2e that this became where it ran, both from the gateway's
allocation-based footprint of the task, each as one of seven grades, A
(lowest) to G (highest). Works on the gateway's hook for finished tasks
(`on_task_finished` of proTES); proTES is to keep the answer in the task's
usage record and pass the task's tool from the release with
[proTES#639](https://github.com/elixir-cloud-aai/proTES/issues/639) on
(not released yet): with earlier proTES versions, the plugin gives no
notes. For TES gateways, `tes.metrics.energy-label` grades in the same way,
with one class per image, however tasks spell its name. Opt-in, experimental.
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
| Data stored | plugin store: per class (tool), the requested energy and CO2e of its last `window` tasks, at most `max_peers_per_owner` per owner, each with a short tag of a hash of its owner (keyed only with the store's `key_secret`), without task identifiers; per task, its note for a day, under a key derived from the task identifier; per owner, under a key derived from the owner, the number of classes added (for up to `max_ttl`) and of notes kept (for a day) |
| FOCA | 0.24 and 0.25 (`>=0.24.0,<0.26`) |

Gateways know what tasks request, not what they use, so the grades compare
requests: a task that asks for far more cores or memory than its peers gets
a worse grade, whether or not it used them. Waste can't be graded until
gateways know the resources that tasks actually used, from a verified
source.

## What it does

`on_task_finished(event, store)` (a hook of the gateway, not of FOCA's
pipelines; proTES calls it once the final state and the usage record of a
task are stored, see "Finished tasks" in [proTES'
plugin docs](https://github.com/elixir-cloud-aai/proTES/blob/dev/docs/plugins.md#finished-tasks)):

1. Gets the **class** of the task from the event's `tool`: its first
   identifier (proTES' usage records list a bio.tools or RRID identifier
   from the task's tags first, then the image repository) and, with `@`,
   its version.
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
   (highest). The task's own owner's earlier tasks (the event's
   `user_id`) are no peers, nor are tasks without owner. Each owner
   counts with at most `max_peers_per_owner` tasks, their newest. A value
   is graded only against at least `min_peers` such earlier tasks of at
   least `min_owners` other owners, newest first, at the precision kept
   for peers (4 significant digits); the CO2e counts only peers that have
   one.
4. Keeps the task's values as a peer of later tasks (only if it has an
   owner): if its owner has `max_peers_per_owner` peers in the class
   already, the task replaces that owner's oldest one, so that one owner
   holds at most `max_peers_per_owner` of the window's places, however
   many tasks they run. It keeps the task's note for a day (for at most 1000
   tasks per owner and day, see [Limits per owner](#limits-per-owner)), so
   that a task delivered again (proTES delivers at least once, within
   minutes) gets the same note and isn't counted again. The last and newest
   tasks are those graded last, not those that finished last: proTES may
   deliver tasks out of order.
5. Answers with the **note**, or `None` if no value was graded:

```json
{
  "basis": "allocation-based estimate",
  "class": "https://bio.tools/bwa@0.7.17",
  "scale": "A (lowest) to G (highest): seven equal bands of the percentile among earlier tasks of the same class",
  "requested_energy": {
    "grade": "C",
    "peers": 40,
    "value_kwh": 0.017
  },
  "co2e": {
    "grade": "B",
    "peers": 40,
    "value_g": 1.4
  }
}
```

The note holds the task's own values, its grades and the number of peers,
rounded down to a multiple of 5: no percentiles, band edges or other
values that may reveal a single peer's value (quantiles of few peers often
equal one), and no owners or identifiers. The owner's own tasks are no
peers, so that a user can't make up the peers with tasks of their own and
grade against a few other users' tasks. Each owner counts with at most
`max_peers_per_owner` tasks, their newest, so that one busy owner can't
dominate a grade. `min_peers`, `min_owners` and the number in the note
count these capped peers only; rounded down, the number changes only at
multiples of 5, so it mostly doesn't tell whether a new peer came from a
new owner or replaced an owner's oldest one. A grade needs at least
`max(min_owners, ceil(min_peers / max_peers_per_owner))` other owners:
with the defaults, at least 20 tasks of at least 5 other owners, none of
them more than a fifth of the peers. Grades still tell the owner in which
seventh of other users' tasks their task ranks: a user who varies the
requests of many tasks can learn about the spread of other users' values
over the bands of a class, never less than `min_peers` tasks of that many
owners, and, as grades of identical requests change, that peers were
replaced. Raising `max_peers_per_owner` above `min_peers / min_owners`
lets one owner weigh more than `1/min_owners` of the peers; fewer owners
suffice only if both `min_owners` and `ceil(min_peers /
max_peers_per_owner)` are lowered. Measured usage (reported by the tasks
themselves) isn't graded: it isn't verified and must not be compared
between users. The basis of the grades is always named.

Recommended protections, kept by the defaults: the plugin is opt-in (it
grades only on gateways that list it), and each grade needs at least 5
other owners (`min_owners`, and the cap of 4 peers per owner with
`min_peers` 20). On a gateway that several users share, the
store's key secret is a requirement, not an option: don't enable the
plugin on such a gateway without it (proTES, from the release with
proTES#639 on, refuses to start without it).

The owner is the event's `user_id`, the owner of the task. A task that a
service client submits for a user (proTES' `acting_for`) belongs to the
service client: all users of one service client (for example, a WES
gateway that submits their tasks) count as one owner, for the cap, for
`min_owners` and for the tasks left out of their own grades. Their grades
then rest on the tasks of other owners, and grades may be missing where
one service client submits most tasks.

The owner tags in the store are 8 hexadecimal digits of a hash of the owner
(`Store.key_for`). Set the store's key secret
(`plugins.defaults.store.key_secret`): without it, the hash is plain, and
anyone who can read the store (for example, the database or a backup) can
match tags against guessed owners and learn which tools they ran, with the
requested energy of each run. The same holds for the two counters per owner,
whose keys are the full hash: they tell how many classes an owner added and
how many notes were kept. The key secret doesn't hide the values themselves:
peers and notes hold the exact (rounded) values of tasks, so the store, its
database and backups need the access control of the usage records.

In a request pipeline (`request` phase), the plugin leaves requests as they
are and records nothing: FOCA needs a hook of a pipeline phase, and the
plugin needs to be listed in `plugins.available` only.

Errors of the plugin store are logged without data of the task: a store
that fails gives no note; a full store, or one whose entries are too small
for the note, still gives the note, which is then not kept. Peers that
don't fit into one entry of the store (`max_entry_size`, 4096 bytes by
default, about 120 peers) are cut to the newest half; keep `min_peers`
well below that. The store has no transactions, so peers are approximate:
two tasks of a class that finish at the same moment may lose one of their
values as a peer, also a task of another owner than that of a task that
finishes at the same moment (the cap holds for what is stored, not against
such lost updates); a task may rarely count twice, if it is delivered twice
at the same moment, or again after its note wasn't kept (an error, or its
owner's [limit](#limits-per-owner)), or not at all, if its peer couldn't be
stored after its note.

Store size: each graded task keeps a note of about 400 bytes for a day (up
to 1000 per owner and day), and each class up to `max_entry_size` bytes. If
the plugin's namespace (`max_namespace_size`, 16 MiB by default) is full,
notes and new classes are not kept, and grades go stale until entries
expire; what one owner can add is limited (see [Limits per
owner](#limits-per-owner)). Size the namespace for the expected tasks per
day and classes, for example, with
`plugins.available."generic.metrics.energy-label".store.max_namespace_size`.

### Limits per owner

All users share the plugin's part of the store, and gateways may take tools
from free text (for proTES, tags of the tasks), so what one owner can add is
limited:

- **Classes:** an owner may add at most `max_classes_per_owner` classes
  (default 200) within the store's `max_ttl` (30 days by default), counted
  from the first one. Only the task that brings a class into the store
  counts, not further tasks of it, nor classes that others added. A task
  over the limit whose class isn't in the store gets no label and stores
  nothing; classes in the store work as before. 200 classes of one owner
  take about 50 KB, 0.3% of the default 16 MiB. This and the sizes of classes
  below hold for the default `max_peers_per_owner`; with higher values, a
  class takes up to `max_entry_size` bytes.
- **Notes:** each task keeps its note for a day. Of one owner's tasks, at
  most 1000 per day do, counted from the first one (tasks without owner count
  as those of one). If the store's `max_ttl` is shorter than a day, it
  replaces the day in both. Further tasks are graded and count as peers all the same,
  but if they are delivered again, they are graded again, and count twice as
  peers, within `max_peers_per_owner`. This isn't a setting, as it changes no
  other grades.

An owner may have entries of two periods in the store around the time when
the counting starts again, so up to twice the limit: about 100 KB of classes,
and less than 2 MiB of notes. An owner whose tasks keep all their classes in
use can add as many again in each period.

**Service clients** count as one owner, so all users of a WES that submits
their tasks share its limits. If they use more than 200 tools and versions
that are new to the store within 30 days, new ones get no labels until the
30 days are over or another owner runs them. The plugin then logs `owner of a
task over max_classes_per_owner` (level `INFO`, without the owner). Raise
`max_classes_per_owner` for such a gateway: 10000 classes of one owner take
about 2.4 MB. The setting applies to all owners.

**The limits don't cover many owners together,** and don't grow or shrink
with the store. Notes take most of it: about 0.45 KB each, 0.9 KB with the
longest tool names. About 35 owners (18 with the longest names) who each run
1000 or more graded tasks a day fill the default 16 MiB, or half as many
around the times when their counting starts again. So:

- Keep `max_namespace_size` well above 2 MiB, or one owner can fill it.
- For more busy owners, set it to at least 1 MiB for each owner with 1000 or
  more graded tasks a day (2 MiB to be safe), plus the classes.
- Raise it along with `max_classes_per_owner`: the maximum of 100000 classes
  takes about 24 MB, more than the default.

If the store is full, the plugin logs messages that contain `Plugin store
namespace full`. Counting is approximate: two tasks that add the same class
at the same moment may both count, as may two deliveries of one task at the
same moment; an entry may count although it wasn't stored, if the store failed
or the plugin was interrupted; and an owner may get single entries more if the
store is full just when the counting starts again.

### Limits of the classes

Tasks of one tool may need very different resources for different inputs,
and the grades don't know the inputs. Engines that run all steps in one
image (for example, Snakemake through a WES that uses one image for all
tasks) put all their tasks into one class.

## Configuration

```yaml
plugins:
  available:
    generic.metrics.energy-label:
      distribution: foca-plugin-generic-metrics-energy-label
      config:
        min_peers: 20
        min_owners: 5
        window: 100
        max_peers_per_owner: 4
        max_classes_per_owner: 200
```

The plugin needs no pipeline step: gateways call the hook of every plugin
of `plugins.available` that defines it.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `min_peers` | integer, 5 to 1000 | `20` | Fewest earlier tasks of a class that a value is graded against; at least 5, the minimum of proTES' anonymous aggregates (`min_aggregate_tasks`); keep it at least that minimum of the gateway. The number of peers in a note is rounded down to a multiple of 5 and may therefore be below `min_peers` |
| `min_owners` | integer, 1 to `min_peers` | `5` | Fewest owners of those tasks other than the task's own owner; a grade needs at least `ceil(min_peers / max_peers_per_owner)` other owners anyway, so lowering it matters only if that number is below it (with a higher `max_peers_per_owner` or a lower `min_peers`); then lower values let users learn more about other users' tasks |
| `window` | integer, 5 to 1000, at least `min_peers` | `100` | Earlier tasks of a class that are kept as peers, the most recent ones; with the store's default `max_entry_size` (4096 bytes), at most about 120 fit, more are cut to the newest half |
| `max_peers_per_owner` | integer, 1 to `window` | `4` | Most earlier tasks of one owner that a class keeps and that count for a grade and for `min_peers`, their newest; a task of an owner at the cap replaces their oldest peer. Keep it at most `min_peers / min_owners` (the default makes 20 peers come from at least 5 owners); higher values let one owner weigh more in other users' grades |
| `max_classes_per_owner` | integer, 1 to 100000 | `200` | Most classes that one owner may add to the store within the store's `max_ttl` (30 days by default), see [Limits per owner](#limits-per-owner); raise it if a service client submits the tasks of many users |

The plugin has no parameters. The peers of a class expire after the
store's `max_ttl` (30 days by default) without new tasks of the class.

## Gateway contract

The event needs `task_id` (string), `user_id` (string, the owner; tasks
without one are graded but kept as no peer), `tool` (mapping with
`identifiers`, a sequence of strings, and `version`, a string or null) and
`footprint` (mapping with `estimate`, `energy_kwh`, `g_co2e` and
`parameters.pue`), as proTES' usage records hold them. Events without task
identifier, tool or footprint get no note, nor do those whose class
(identifier and version) takes more than 512 bytes as JSON (UTF-8). The
gateway is to keep the answer with the task's usage record, for the task's
owner only: proTES'
events have `tool`, and proTES keeps the answers of `on_task_finished`,
only from the release with
[proTES#639](https://github.com/elixir-cloud-aai/proTES/issues/639) on
(not released yet).

## Installation

```bash
pip install foca-plugin-generic-metrics-energy-label
```

## Development

`grading.py` is shared with `tes.metrics.energy-label`: change both copies
together (`tests/test_shared_modules.py` checks that they are the same), and
their `tests/test_grading.py` too, which differ in the import path only.

## Changelog

See [`CHANGELOG.md`](CHANGELOG.md).
