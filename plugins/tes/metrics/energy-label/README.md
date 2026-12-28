# tes.metrics.energy-label

<!-- --8<-- [start:summary] -->
Grades each completed TES task, for its owner, against earlier tasks of the
same tool (from the task tags `biotools_id` and `rrid`) or else of the same
executor image, like an energy label: the energy that it requested (before
PUE and grid) and the CO2e that this became where it ran, both from the
gateway's allocation-based footprint of the task, each as one of seven
grades, A (lowest) to G (highest). The TES variant of
`generic.metrics.energy-label`. Works on proTES' hook for finished tasks
(`on_task_finished`) and needs the first proTES release with
[proTES#639](https://github.com/elixir-cloud-aai/proTES/issues/639) (not
released yet): with earlier versions, it gives no notes. Opt-in,
experimental.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.metrics.energy-label` |
| Distribution | `foca-plugin-tes-metrics-energy-label` |
| Import path | `foca_plugins.tes.metrics.energy_label` |
| APIs | `tes` |
| Phases | `request` (does nothing), plus proTES' hook `on_task_finished` |
| Maturity | experimental |
| Data transfers | none |
| Data stored | plugin store: per class (tool or image, and version), the requested energy and CO2e, in steps, of its last `window` completed tasks, at most `max_peers_per_owner` per owner, each with a short tag of a hash of its owner (keyed with the store's `key_secret`), without task identifiers; per task, its note for a day, under a key derived from the task identifier; per owner, under a key derived from the owner, the number of classes added (for up to `max_ttl`), of notes kept and, per class, of graded tasks (for a day each) |
| FOCA | 0.24 and 0.25 (`>=0.24.0,<0.26`) |

Gateways know what tasks request, not what they use, so the grades compare
requests: a task that asks for far more cores or memory than its peers gets
a worse grade, whether or not it used them.

Use either this plugin or
[`generic.metrics.energy-label`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/generic/metrics/energy-label/README.md)
on a TES gateway, not both: they grade tasks in the same way, each with peers
of its own. With proTES, they differ in the classes of images only: this plugin
puts all spellings of an image name into one class (see [Classes of
tasks](#classes-of-tasks)), the generic one makes a class of each. It also
checks itself, rather than relying on the gateway, that a task completed and
which kind of identifier comes first.

## What it does

proTES calls `on_task_finished(event, store)` once the final state and the
usage record of a task are stored (see "Finished tasks" in [proTES' plugin
docs](https://github.com/elixir-cloud-aai/proTES/blob/dev/docs/plugins.md#finished-tasks)).
For tasks with the final state `COMPLETE`, the plugin:

1. Gets the **class** of the task from the event's `tool` (see [Classes of
   tasks](#classes-of-tasks)).
2. Gets two **values** from the event's `footprint`, only if it is an
   allocation-based estimate:
   - **requested energy** (kWh): `energy_kwh / parameters.pue`, the energy
     before PUE and grid: requested cores and memory times run time times
     the power figures of the TES instance, so that the grade reflects the
     task's request, not the data centre or the grid that it landed on;
   - **CO2e** (g): `g_co2e`, the operational emissions (energy times PUE
     times the grid's carbon intensity); none without a carbon intensity.
3. **Grades** each value against the same value of the last `window` earlier
   tasks of the class, both as [steps](#steps): the task's percentile among
   them (ties count half) is cut into seven equal bands, A (lowest values) to G
   (highest). Only tasks of other owners are peers, each owner with at most
   `max_peers_per_owner` tasks, their newest. A value is graded only against at
   least `min_peers` such tasks of at least `min_owners` other owners, and only
   for the owner's first `max_grades_per_owner` tasks of the class per day.
4. Keeps the steps of the task's values as a peer of later tasks (only if it
   has an owner), and its note for a day (for at most 1000 tasks per owner and
   day, see [Limits per owner](#limits-per-owner)), so that a task delivered
   again (proTES delivers at least once) gets the same note and isn't counted
   again. The last and newest tasks are those graded last, not those that
   finished last: proTES may deliver tasks out of order.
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

proTES keeps the note in the task's usage record and serves it in
`plugin_notes` of `GET /tasks/{id}/usage`, to the task's owner only.

### Steps

Values are kept and compared only as steps, the task's own value included, so
that no grade tells another task's value (see [Privacy](#privacy)). A step of
the requested energy covers a factor of about 1.4 (the square root of 2). The
step of the CO2e is that of the middle of the energy's step, times PUE and
carbon intensity, so it covers up to a factor of 2, and between grids a task
may rank better than one with less CO2e (up to about 30% less). Values below
about 0.000001 (kWh or g) share the lowest step; tasks in the lowest step of
the energy are in that of the CO2e, too. All tasks in a step rank the same, so:

- Where requests vary over an order of magnitude or more, some grades differ
  from those of exact values: 11% to 23% in simulated classes, nearly all by
  one letter.
- Where all tasks request about the same, grades say little. Tasks in one step
  get the same grade, but if a bound between two steps falls among them, nearly
  equal requests can get grades up to four letters apart (for example, B and F).

### Classes of tasks

A class is an identifier and, with `@`, a version. The identifier is the
first of these that the event's `tool` has:

| Task | Identifier | Example of a class |
| --- | --- | --- |
| with a valid tag `biotools_id` | the bio.tools IRI | `https://bio.tools/bwa@0.7.17` |
| with a valid tag `rrid` | the RRID's IRI | `https://identifiers.org/RRID/RRID:SCR_010910@0.7.17` |
| without these tags | the image repository | `docker://quay.io/biocontainers/bwa@0.7.17` |

The version always comes from the image tag, without the build of
BioContainers (`0.7.17` for `0.7.17--h5bf99c6_8`). Images with a digest, with
the tag `latest` or without tag have no version: all such tasks of a tool or
image share one class.

Image names are compared in their canonical form, with registry: `ubuntu`,
`library/ubuntu` and `docker.io/library/ubuntu` are all
`docker://docker.io/library/ubuntu`.

**Tasks without a label:** proTES passes a `tool` only for tasks that
completed and whose image is in a namespace that the operator trusts
(`custom.accounting.reports.images`: by default Docker Hub's official images
and BioContainers), as other image names may name users. All other tasks get
no note and are no peers, also if they have a tool tag: list the namespaces
of your own published tool images there, but none that anyone can push to.
Tags count only if listed in `custom.accounting.reports.tags` (by default,
both are). Tasks without estimate (for example, without requested
cores or known run time) get no note either.

Limits of the classes:

- **Engines with one image:** engines that run all steps in one image (for
  example, Snakemake through a WES that uses one image for all tasks) put
  all their tasks into one class, whose grades compare different tools and
  say little. Tool tags on the tasks give them classes of their own.
- **Tags aren't verified:** a tool tag is a claim of the user who creates
  the task; proTES checks only its form, not whether the image has the
  tool. A task with the tag of another tool is graded against, and counts
  as a peer of, that tool's tasks. `max_peers_per_owner` limits how much
  each owner can influence the grades of others this way.
- **Spelling:** tool tags are compared as they are, so `bwa` and `BWA` are
  two classes; so are the versions of image tags, for example, `0.7.17` of
  one image and `v0.7.17_cv1` of another image of the same tool.
- **Several executors:** without tool tags, the class is that of the
  executor image that proTES takes as the task's tool: the first one, or,
  for tasks wrapped by `tes.metrics.usage`, the first wrapped one. The
  values are those of the whole task.
- **Executors added by plugins:** `tes.data.crypt4gh` puts its decryption
  executor first in tasks with Crypt4GH inputs, so proTES takes its image as
  their tool. Such tasks get no label, also with a tool tag, unless that
  image is in a trusted namespace; if it is, all of them without tool tags
  are in the class of that image.
- **Copies of the job cache:** on a hit,
  [`tes.cache.tasks`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/cache/tasks/README.md)
  replaces a task by a small copy task that keeps its tool tags. If its
  `copy_image` is in a trusted namespace (`custom.accounting.reports.images` of
  proTES), copies count as runs of the tool: they get its labels, and as peers
  they make real runs look worse. Use a `copy_image` outside the trusted
  namespaces: copies then get no label and are no peers.
- **Inputs:** tasks of one tool may need very different resources for
  different inputs, which the grades don't know.

### Who counts as an owner

The owner is the event's `user_id`. A task that a service client submits for
a user (`acting_for`) belongs to the service client: **all users of one
service client (for example, a WES that submits their tasks) count as one
owner**, for `max_peers_per_owner`, for `min_owners` and for the tasks left
out of their own grades. A gateway that gets most of its tasks from one or a
few such clients will therefore often give no grades: with the defaults, a
grade needs 20 earlier tasks of the class, of at least 5 other owners. Don't
lower `min_owners` for this: its users would learn more about each other's
tasks. They also share the client's [limits](#limits-per-owner).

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

A grade needs at least `max(min_owners, ceil(min_peers / max_peers_per_owner))`
other owners.

The plugin keeps data of several users, which it declares (`data_stored`):
proTES refuses to start without the **key secret** of the plugin store
(`plugins.defaults.store.key_secret`, or the environment variable
`FOCA_PLUGINS_STORE_KEY_SECRET`; see "Data of several users" in [proTES' plugin
docs](https://github.com/elixir-cloud-aai/proTES/blob/dev/docs/plugins.md#data-of-several-users)).
With it, the owner tags in the store, and the keys of the counters per owner
(classes added, notes kept, tasks graded), are keyed hashes that can't be
matched against guessed users. It doesn't hide what the entries hold: the steps
of peers, and for a day the notes with the tasks' own values. The store, its
database and backups need the access control of the usage records.

### Store

The store has no transactions, so peers are approximate: two tasks of a
class that finish at the same moment may lose one of their values as a peer.
A task may rarely count twice, if it is delivered twice at the same moment,
or again after its note wasn't kept (an error, or its owner's
[limit](#limits-per-owner)), or not at all, if its peer couldn't be stored
after its note.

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

Each task of a class in the store keeps a note of at most about 1 KB for a day
(up to 1000 per owner and day; none if over `max_grades_per_owner`), and each
class up to `max_entry_size` bytes (4096 by default, about 200 peers; more are
cut to the newest half, so keep `min_peers` well below that). Size the plugin's
namespace (`max_namespace_size`, 16 MiB by default) for the expected tasks per
day and classes, with
`plugins.available."tes.metrics.energy-label".store.max_namespace_size`. If it
is full, tasks whose class or grade can't be counted get no label until entries
expire, and the plugin or the gateway logs messages that contain `Plugin store
namespace full`.

### Limits per owner

All users share the plugin's part of the store, and tool tags are free text,
so what one owner can add is limited:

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
(`plugins.available."tes.metrics.energy-label".store.enabled: false`), each
process (in proTES, each process of the Celery workers) keeps its own peers,
notes and counts. An owner then gets up to `max_grades_per_owner` grades of a
class per process and day, and up to `max_classes_per_owner` classes per
process; a task delivered again to another process is graded again; and classes
take longer to get enough peers. Give FOCA a database and leave the store on,
unless the gateway runs the hook in a single process.

## Configuration

For proTES, with accounting and its footprints, which the grades need. Grades
of the CO2e also need the carbon intensity of the TES instances, here by their
label `carbon.zone` (see "Energy and emissions" in [proTES' configuration
docs](https://github.com/elixir-cloud-aai/proTES/blob/dev/docs/configuration.md#energy-and-emissions));
without it, notes grade the requested energy only:

```yaml
custom:
  accounting:
    enabled: true
    footprint:
      enabled: true
      # gCO2e/kWh per grid zone: examples, set current values
      intensities:
        SE: 25
        DE: 340
    reports:
      # trusted namespaces: only tasks of these images get labels
      images:
        - library
        - biocontainers
        - quay.io/biocontainers
      # tags whose identifiers make classes
      tags: [biotools_id, rrid]
  tes:
    backends:
      - type: ga4gh-tes
        url: https://tes.example.org
        auth: none
        labels: {carbon.zone: SE}
      - type: ga4gh-tes
        url: https://tes.example.com
        auth: none
        labels: {carbon.zone: DE}

plugins:
  available:
    tes.metrics.energy-label:
      distribution: foca-plugin-tes-metrics-energy-label
      config:
        min_peers: 20
        min_owners: 5
        window: 100
        max_peers_per_owner: 4
        max_classes_per_owner: 200
        max_grades_per_owner: 20
```

Set the store's key secret in the environment
(`FOCA_PLUGINS_STORE_KEY_SECRET`), not in the file, for the app and the
Celery worker.

The plugin needs no pipeline step and no preset: proTES calls the hook of
every plugin of `plugins.available` that defines it, for every finished
task. A preset with the plugin would change nothing, so clients can't turn
labels on or off for their tasks.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `min_peers` | integer, 5 to 1000 | `20` | Fewest earlier tasks of a class that a value is graded against; keep it at least `custom.accounting.min_aggregate_tasks` of proTES. As the number of peers in a note is rounded down to a multiple of 5, it may be below `min_peers` |
| `min_owners` | integer, 1 to `min_peers` | `5` | Fewest owners of those tasks other than the task's own owner; lower values let users learn more about other users' tasks |
| `window` | integer, 5 to 1000, at least `min_peers` | `100` | Earlier tasks of a class that are kept as peers, the most recent ones |
| `max_peers_per_owner` | integer, 1 to `window` | `4` | Most earlier tasks of one owner that a class keeps and that count for a grade, their newest; a task of an owner at the cap replaces their oldest peer. Keep it at most `min_peers / min_owners`: higher values let one owner weigh more in other users' grades |
| `max_classes_per_owner` | integer, 1 to 100000 | `200` | Most classes that one owner may add to the store within the store's `max_ttl` (30 days by default), see [Limits per owner](#limits-per-owner); raise it if a service client submits the tasks of many users |
| `max_grades_per_owner` | integer, 1 to 1000 | `20` | Most tasks per class and day that one owner gets grades for (per process without a shared store, see [Limits per owner](#limits-per-owner)); further ones get no note, but count as peers. Higher values let users find out faster how other users' tasks spread over the steps (see [Privacy](#privacy)); raise it if a service client submits the tasks of many users |

The plugin has no parameters. The peers of a class expire after the store's
`max_ttl` (30 days by default) without new tasks of the class.

## Gateway contract

The plugin reads these attributes of proTES' event `TaskFinished`:

- `task_id`: string;
- `user_id`: string, the owner; tasks without one are graded but are no
  peers;
- `state`: only `COMPLETE` is graded;
- `tool`: mapping with `identifiers`, a sequence of IRIs (starting with
  `https://bio.tools/`, `https://identifiers.org/RRID/` or `docker://`;
  others are ignored), and `version`, a string or null; or null;
- `footprint`: mapping with `estimate`, `energy_kwh`, `g_co2e` and
  `parameters.pue`; or null.

The answer is `None` or a JSON object of less than 1024 bytes, within the
default of `custom.task_events.max_note_size` (2048); don't set that below
1024, or proTES drops long notes. Tasks whose class takes more than 512
bytes as JSON (UTF-8) get no note; those of the tools that proTES derives
are shorter. `tool` and the notes of `on_task_finished` come
with [proTES#639](https://github.com/elixir-cloud-aai/proTES/issues/639),
which no proTES release has yet.

## Installation

```bash
pip install foca-plugin-tes-metrics-energy-label
```

## Development

From the repository root, after `uv sync` (see [Writing a
plugin](https://foca-plugins.readthedocs.io/en/latest/writing-plugins/#tests-and-checks)):

```bash
uv run ruff check plugins/tes/metrics/energy-label
uv run python -m scripts.packages mypy plugins/tes/metrics/energy-label
uv run coverage run --source plugins/tes/metrics/energy-label/src \
  -m pytest plugins/tes/metrics/energy-label
uv run coverage report
```

`grading.py` is shared with `generic.metrics.energy-label`: change both
copies together (`tests/test_shared_modules.py` checks that they are the
same), and their `tests/test_grading.py` too, which differ in the import
path only.

## Changelog

See
[`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/metrics/energy-label/CHANGELOG.md).
