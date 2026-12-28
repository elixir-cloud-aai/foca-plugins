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
| Data stored | plugin store: per class (tool), the requested energy and CO2e, in steps, of its last `window` tasks, at most `max_peers_per_owner` per owner, each with a short tag of a hash of its owner (keyed only with the store's `key_secret`), without task identifiers; per task, its note for a day, under a key derived from the task identifier; per owner, under a key derived from the owner, the number of classes added (for up to `max_ttl`), of notes kept and, per class, of graded tasks (for a day each) |
| FOCA | 0.24 and 0.25 (`>=0.24.0,<0.26`) |

Gateways know what tasks request, not what they use, so the grades compare
requests: a task that asks for far more cores or memory than its peers gets
a worse grade, whether or not it used them. Waste can't be graded until
gateways know the resources that tasks actually used, from a verified
source.

## What it does

`on_task_finished(event, store)` (a hook of the gateway, not of FOCA's
pipelines; proTES calls it once the final state and the usage record of a task
are stored, see "Finished tasks" in [proTES' plugin
docs](https://github.com/elixir-cloud-aai/proTES/blob/dev/docs/plugins.md#finished-tasks)):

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
3. **Grades** each value against the same value of the last `window` earlier
   tasks of the class, both as steps (see below): the task's percentile among
   them (ties count half) is cut into seven equal bands, A (lowest values) to G
   (highest). The task's own owner's earlier tasks (the event's `user_id`) are
   no peers, nor are tasks without owner. Each owner counts with at most
   `max_peers_per_owner` tasks, their newest. A value is graded only against at
   least `min_peers` such earlier tasks of at least `min_owners` other owners,
   and only for the owner's first `max_grades_per_owner` tasks of the class per
   day; the CO2e counts only peers that have one.
4. Keeps the steps of the task's values as a peer of later tasks (only if it
   has an owner): if its owner has `max_peers_per_owner` peers in the class
   already, the task replaces that owner's oldest one, so that one owner holds
   at most `max_peers_per_owner` of the window's places, however many tasks
   they run. It keeps the task's note for a day (for at most 1000 tasks per
   owner and day, see [Limits per owner](#limits-per-owner)), so that a task
   delivered again (proTES delivers at least once, within minutes) gets the
   same note and isn't counted again. The last and newest tasks are those
   graded last, not those that finished last: proTES may deliver tasks out of
   order.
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

**Steps:** values are kept and compared only as steps, the task's own value
included, so that no grade tells another task's value (see
[Privacy](#privacy)). A step of the requested energy covers a factor of about
1.4 (the square root of 2). The step of the CO2e is that of the middle of the
energy's step, times PUE and carbon intensity, so it covers up to a factor of
2, and between grids a task may rank better than one with less CO2e (up to
about 30% less). Values below about 0.000001 (kWh or g) share the lowest step;
tasks in the lowest step of the energy are in that of the CO2e, too. All tasks
in a step rank the same, so:

- Where requests vary over an order of magnitude or more, some grades differ
  from those of exact values: 11% to 23% in simulated classes, nearly all by
  one letter.
- Where all tasks request about the same, grades say little. Tasks in one step
  get the same grade, but if a bound between two steps falls among them, nearly
  equal requests can get grades up to four letters apart (for example, B and F).

Each owner counts with at most `max_peers_per_owner` tasks, their newest, so
that one busy owner can't dominate a grade. `min_peers`, `min_owners` and the
number in the note count these capped peers only; rounded down, the number
changes only at multiples of 5, so it mostly doesn't tell whether a new peer
came from a new owner or replaced an owner's oldest one. A grade needs at least
`max(min_owners, ceil(min_peers / max_peers_per_owner))` other owners: with the
defaults, at least 20 tasks of at least 5 other owners, none of them more than a
fifth of the peers. Raising `max_peers_per_owner` above `min_peers /
min_owners` lets one owner weigh more than `1/min_owners` of the peers; fewer
owners suffice only if both `min_owners` and `ceil(min_peers /
max_peers_per_owner)` are lowered. Measured usage (reported by the tasks
themselves) isn't graded: it isn't verified and must not be compared between
users. The basis of the grades is always named.

### Privacy

A note holds the task's own values, its grades and the number of peers,
rounded down to a multiple of 5: no percentiles, band edges, steps, owners or
identifiers of other tasks. What a user can still learn, by varying the
requests of many tasks and watching where the grades change:

- **How other users' tasks spread over the steps, but no value.** Grades depend
  only on how many peers are in each step, so the search ends at the bounds of
  a step: some peer's value lies within that factor of about 1.4, without
  telling whose (but see cooperating accounts below). The step of the CO2e is
  that of the middle of the energy's step, so that both grades together don't
  narrow it down further.
- **Roughly how the peers spread over grids**, as the steps of energy and CO2e
  differ by the PUE and the carbon intensity.
- **That peers were replaced**, as grades of the same request change over
  time.

`max_grades_per_owner` slows this down: an owner gets grades for at most 20
tasks per class and day (default), counted from the first one. Further tasks
get no note, but count as peers. The store counts atomically, so the limit
holds however many tasks finish at once, if all processes share the store: see
[Limits per owner](#limits-per-owner), "Several processes".

**Known limit: cooperating accounts.** The owner's own tasks are no peers, so a
single account can't make up the peers and grade against a few other users'
tasks. Several accounts can: with the defaults, four accounts of one person
can hold 16 of 20 peers, and a fifth one learns the steps (not the values) of
the remaining four, which may all be tasks of one known user. Each account also
has its own limit of grades. A person who controls several service clients is
several owners, too. Where accounts or service clients are easy to get:

- Raise `min_owners`: with `k` cooperating accounts, a grade rests on tasks of
  at least `min_owners - k + 1` other owners. For example, 9 leaves at least 5
  if 5 accounts cooperate.
- Raise `min_peers` along with it, to `max_peers_per_owner` times `min_owners`
  (36 for this example), so that no owner is more than one in `min_owners` of
  the peers, and keep `window` well above that.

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
step of the requested energy of each run. The same holds for the counters per
owner, whose keys are the full hash: they tell how many classes an owner added,
how many notes were kept and how many tasks were graded. The key secret doesn't
hide what the entries hold: the steps of peers, and for a day the notes with the
tasks' own values. So the store, its database and backups need the access
control of the usage records.

In a request pipeline (`request` phase), the plugin leaves requests as they
are and records nothing: FOCA needs a hook of a pipeline phase, and the
plugin needs to be listed in `plugins.available` only.

### Store

If the store fails before the note is known, or is too full to count the task's
class or grade, the plugin raises the error instead of answering `None`: proTES
logs it and keeps the note that the task may have from an earlier delivery,
whereas `None` would remove it. It doesn't call the plugin again for that
delivery, so a task without a note gets none. If the store fails or is full
later, the task gets its note, but the note or the peer isn't kept. A task
delivered again whose note wasn't kept is graded again, and loses its note if
its owner has no grades left for the class (`max_grades_per_owner`), also if
the task itself got the last one. So may a task delivered twice at the same
moment. Errors are logged without data of the task.

Peers that don't fit into one entry of the store (`max_entry_size`, 4096 bytes
by default, about 200 peers) are cut to the newest half; keep `min_peers` well
below that. The store has no transactions, so peers are approximate: two tasks
of a class that finish at the same moment may lose one of their values as a
peer, also a task of another owner than that of a task that finishes at the
same moment (the cap holds for what is stored, not against such lost updates);
a task may rarely count twice, if it is delivered twice at the same moment, or
again after its note wasn't kept (an error, or its owner's
[limit](#limits-per-owner)), or not at all, if its peer couldn't be stored
after its note.

Store size: each task of a class in the store keeps a note of about 400 bytes
(less without grades; none if over `max_grades_per_owner`) for a day (up to
1000 per owner and day), and each class up to `max_entry_size` bytes. If the
plugin's namespace (`max_namespace_size`, 16 MiB by default) is full, notes and
new classes are not kept, tasks whose class or grade can't be counted get no
label, and other grades go stale, until entries expire; what one owner can add
is limited (see [Limits per owner](#limits-per-owner)). Size the namespace for
the expected tasks per day and classes, for example, with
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
  take about 40 KB, 0.3% of the default 16 MiB. This and the sizes of classes
  below hold for the default `max_peers_per_owner`; with higher values, a
  class takes up to `max_entry_size` bytes.
- **Notes:** each task keeps its note for a day, unless it is over
  `max_grades_per_owner`. Of one owner's tasks, at most 1000 per day do,
  counted from the first one (tasks without owner count as those of one). If
  the store's `max_ttl` is shorter than a day, it replaces the day in both.
  Further tasks are graded and count as peers all the same, but if they are
  delivered again, they are graded again, and count twice as peers, within
  `max_peers_per_owner`. This isn't a setting, as it changes no other grades.
- **Grades:** of one owner's tasks of a class, at most `max_grades_per_owner`
  per day (default 20) get grades, see [Privacy](#privacy) (tasks without owner
  count as those of one). Further ones are peers all the same (if they have an
  owner), but not remembered: delivered again, they count twice, as above. The
  counters take about 0.14 KB per owner and class, only for classes with enough
  peers of other owners.

An owner may have entries of two periods in the store around the time when
the counting starts again, so up to twice the limit: about 80 KB of classes,
and less than 2 MiB of notes. An owner whose tasks keep all their classes in
use can add as many again in each period.

**Service clients** count as one owner, so all users of a WES that submits
their tasks share its limits. If they use more than 200 tools and versions that
are new to the store within 30 days, new ones get no labels until the 30 days
are over or another owner runs them. The plugin then logs `owner of a task over
max_classes_per_owner` (level `INFO`, without the owner). They also share its
grades (`max_grades_per_owner`; the plugin logs `owner of a task over
max_grades_per_owner`). Raise both settings for such a gateway: 10000
classes of one owner take about 2.1 MB. The settings apply to all owners.

**The limits don't cover many owners together,** and don't grow or shrink with
the store. Notes take most of it: about 0.45 KB each, 0.9 KB with the longest
tool names, 0.15 KB for tasks without grades. About 35 owners (18 with the
longest names) who each have 1000 or more graded tasks a day (of at least 50
classes, with the default `max_grades_per_owner`) fill the default 16 MiB, or
half as many around the times when their counting starts again. So:

- Keep `max_namespace_size` well above 2 MiB, or one owner can fill it.
- For more busy owners, set it to at least 1 MiB for each owner with 1000 or
  more graded tasks a day (2 MiB to be safe), plus the classes.
- Raise it along with `max_classes_per_owner`: the maximum of 100000 classes
  takes about 21 MB, more than the default.

If the store is full, the plugin or the gateway logs messages that contain
`Plugin store namespace full`. Counting is approximate: two tasks that add the
same class at the same moment may both count, as may two deliveries of one task
at the same moment; an entry may count although it wasn't stored, if the store
failed or the plugin was interrupted; and an owner may get single entries more
if the store is full just when the counting starts again.

**Several processes need a shared store:** without a database for FOCA's plugin
store, or with the store off for the plugin
(`plugins.available."generic.metrics.energy-label".store.enabled: false`), each
process (in proTES, each process of the Celery workers) keeps its own peers,
notes and counts. An owner then gets up to `max_grades_per_owner` grades of a
class per process and day, and up to `max_classes_per_owner` classes per
process; a task delivered again to another process is graded again; and classes
take longer to get enough peers. Give FOCA a database and leave the store on,
unless the gateway runs the hook in a single process.

### Limits of the classes

Tasks of one tool may need very different resources for different inputs,
and the grades don't know the inputs. Engines that run all steps in one
image (for example, Snakemake through a WES that uses one image for all
tasks) put all their tasks into one class.

**Copies of the job cache:** on a hit,
[`tes.cache.tasks`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/README.md)
replaces a task by a small copy task that keeps its tool tags. If its
`copy_image` is in a trusted namespace (`custom.accounting.reports.images` of
proTES), copies count as runs of the tool: they get its labels, and as peers
they make real runs look worse. Use a `copy_image` outside the trusted
namespaces: copies then get no label and are no peers.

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
        max_grades_per_owner: 20
```

The plugin needs no pipeline step: gateways call the hook of every plugin
of `plugins.available` that defines it.

Labels need these settings of proTES, too (the [README of
`tes.metrics.energy-label`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/metrics/energy-label/README.md#configuration)
has an example):

- `custom.accounting.enabled` and `custom.accounting.footprint.enabled`:
  `true`, or events have no footprint;
- `custom.accounting.reports.images`: the trusted namespaces; events of tasks
  with other images have no tool;
- `custom.accounting.reports.tags`: the tags whose identifiers make classes
  (`biotools_id`, `rrid`);
- for grades of the CO2e, the carbon intensity of the TES instances
  (`custom.accounting.footprint`).

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `min_peers` | integer, 5 to 1000 | `20` | Fewest earlier tasks of a class that a value is graded against; at least 5, the minimum of proTES' anonymous aggregates (`min_aggregate_tasks`); keep it at least that minimum of the gateway. The number of peers in a note is rounded down to a multiple of 5 and may therefore be below `min_peers` |
| `min_owners` | integer, 1 to `min_peers` | `5` | Fewest owners of those tasks other than the task's own owner; a grade needs at least `ceil(min_peers / max_peers_per_owner)` other owners anyway, so lowering it matters only if that number is below it (with a higher `max_peers_per_owner` or a lower `min_peers`); then lower values let users learn more about other users' tasks |
| `window` | integer, 5 to 1000, at least `min_peers` | `100` | Earlier tasks of a class that are kept as peers, the most recent ones; with the store's default `max_entry_size` (4096 bytes), at most about 200 fit, more are cut to the newest half |
| `max_peers_per_owner` | integer, 1 to `window` | `4` | Most earlier tasks of one owner that a class keeps and that count for a grade and for `min_peers`, their newest; a task of an owner at the cap replaces their oldest peer. Keep it at most `min_peers / min_owners` (the default makes 20 peers come from at least 5 owners); higher values let one owner weigh more in other users' grades |
| `max_classes_per_owner` | integer, 1 to 100000 | `200` | Most classes that one owner may add to the store within the store's `max_ttl` (30 days by default), see [Limits per owner](#limits-per-owner); raise it if a service client submits the tasks of many users |
| `max_grades_per_owner` | integer, 1 to 1000 | `20` | Most tasks per class and day that one owner gets grades for (per process without a shared store, see [Limits per owner](#limits-per-owner)); further ones get no note, but count as peers. Higher values let users find out faster how other users' tasks spread over the steps (see [Privacy](#privacy)); raise it if a service client submits the tasks of many users |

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

See [`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/generic/metrics/energy-label/CHANGELOG.md).
