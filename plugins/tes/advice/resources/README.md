# tes.advice.resources

<!-- --8<-- [start:summary] -->
Advises the owner of a new TES task on the CPU cores and the memory to
request, from the owner's own earlier tasks of the same tool: what they used,
where that is measured, and how long they ran. The advice is in the task's
provenance, for its owner only. The plugin never changes, rejects or routes
tasks, and never uses tasks of other users.
<!-- --8<-- [end:summary] -->

| | |
| --- | --- |
| Plugin ID | `tes.advice.resources` |
| Distribution | `foca-plugin-tes-advice-resources` |
| Import path | `foca_plugins.tes.advice.resources` |
| APIs | `tes` |
| Phases | `request`, `response`; and proTES' hook `on_task_finished` |
| Maturity | experimental |
| Data transfers | none |
| Data stored | per user and tool, requests, run times and usage of their last tasks, under keyed hashes (see [Data stored](#data-stored)) |
| FOCA | 0.24 and 0.25 (`>=0.24.0,<0.26`) |
| Gateway | proTES 0.13.0 (not released yet) or later (see [Gateway](#gateway)) |

Why it works as it does is in the [design
note](https://foca-plugins.readthedocs.io/en/latest/design/right-sizing-advice/).

## What it does

`request`: derives the **tool** of the task and the **user** whose tasks may
be used, reads what is known of both, and records the advice (see
[Annotations](#annotations)). It reads the task as its owner sent it, so its
place in the pipeline doesn't matter.

`response`: once a backend accepted the task, notes under the gateway's task
identifier which user and tool the task belongs to, as keyed hashes.

`on_task_finished` (a hook of proTES, called once the final state of a task is
stored): adds the task to what is known of its user and tool, once per task,
however often the event comes, and deletes the note.

### The tool

Per executor, in order: the image as given, with its tag or digest, and the
program (the last path component of `command[0]`); for programs of the setting
`interpreters`, also the script: the last path component of the first argument
that is neither an option nor the value of one. Other arguments don't count, so
tasks with other inputs are tasks of the same tool.

- Tasks with code given inline or as standard input (for example, `sh -c
  "samtools sort a.bam"`) get no advice (`no_tool`): such code differs with each
  file name, and the interpreter alone would mix the tools that it runs.
- Two subcommands of a program (`samtools sort`, `samtools view`), and scripts
  of one name in different directories, are one tool. So are all steps of a
  workflow that an engine starts with a script of a fixed name, if they use the
  same image. The advice covers the largest of their needs, so it is then too
  high for the smaller ones; and once a rare, larger one is no longer among the
  last `samples` tasks, or is older than `retention`, it is forgotten, and the
  advice is too low for the next one of its kind.
- Tasks whose program starts another one get no advice (`no_tool`), as the
  plugin doesn't look for that other one, and the first alone would mix all
  tools that it starts: `env`, `timeout`, `nice`, `xargs`, `sudo`, `tini`,
  `busybox`, `conda`, `mpirun` and the others of `WRAPPERS` in
  [`tool.py`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/advice/resources/src/foca_plugins/tes/advice/resources/tool.py).
  The list can't be complete: with other such programs, all tasks that use one
  with the same image count as one tool.
- Tasks that `tes.metrics.usage` has wrapped already, for example because you
  send a task again as the gateway served it, count as the tools that you run:
  the collector is left out. Tasks with a command of the collector in any other
  form get no advice (`no_tool`).
- Tasks with an option before the script that the plugin doesn't know get no
  advice (`no_tool`), as the next argument may be the option's value.
- Tasks with an image, program, option or script name of more than 4096
  characters get no advice (`no_tool`).
- A tag such as `latest` can move to an image with other needs; earlier tasks
  then count until they age out (`retention`). Prefer digests.

### Workflow engines

What an engine sends decides whether its steps get advice. As of January 2027,
by their source code:

| Engine | Command of a step | Advice |
| --- | --- | --- |
| Nextflow ([nf-ga4gh](https://github.com/nextflow-io/nf-ga4gh/blob/1.8.0/src/main/groovy/nextflow/ga4gh/tes/executor/TesTaskHandler.groovy#L407-L410) 1.8.0) | `bash -o pipefail -c "..."`: inline code | **none** (`no_tool`) |
| Snakemake ([snakemake-executor-plugin-tes](https://github.com/snakemake/snakemake-executor-plugin-tes/blob/v0.1.3/snakemake_executor_plugin_tes/__init__.py#L309-L325) 0.1.3) | `/bin/bash /tmp/run_snakemake.sh`, in one image for the whole workflow | one for **all rules of all workflows** with that image, so of little use |
| Cromwell ([TES backend](https://github.com/broadinstitute/cromwell/blob/92/supportedBackends/tes/src/main/scala/cromwell/backend/impl/tes/TesTask.scala#L227-L237) 92) | `/bin/bash <call directory>/script`, in the image of the WDL task | one for **all WDL tasks with the same image** |
| miniwdl | it has no TES backend of its own; what a plugin sends varies | none with inline code; else as for Cromwell |

Where several steps count as one tool, don't request less for a step that you
know to be larger than most others. Tasks that you send yourself, with the
program as the command, get the best advice.

### The user

Advice for a user comes from tasks of this user only, never from those of
others, not even as totals or averages:

- For users, the user is the issuer and the subject of their token.
- For service clients that name the user they act for, it is the pair of client
  and named user.
- Tasks of **service clients that name no user** may be of several users, to
  whom the client may give the provenance. They get no advice and don't count
  (`unattributed_client`), unless the client is listed in
  `single_user_clients`. List a client only if you know that it serves a
  single user.
- Callers without identity get no advice (`no_owner`).

These are the limits that proTES sets for such annotations (see "Personal
data in annotations" in [proTES' operations
docs](https://github.com/elixir-cloud-aai/proTES/blob/dev/docs/operations.md#personal-data-in-annotations)).

### The rules

From the last `samples` finished tasks of the user and tool. **Only tasks for
which this plugin ran count:** tasks created through a pipeline or preset
without it, or before it was set up, are unknown to it. And of these, only those
that were also measured show what they used (see
[Configuration](#configuration)).

| Advice | When | Needs |
| --- | --- | --- |
| Fewer cores (`cpu_basis: usage`) | the most cores that a known task used, times `headroom`, rounded up, are at least one core less than requested | measured usage of `min_samples` completed tasks that had at least as many cores as this one requests |
| Fewer cores (`cpu_basis: run_times`) | with fewer cores, the median run time was so close that the requested ones save less than 20% of it; only without enough measured usage, and never fewer cores than a known task used | `min_samples` tasks each with both numbers of cores |
| Less memory (`ram_basis: usage`) | the request is at least 1.5 times, and at least 1 GB more than, the largest memory peak of a known task, times `headroom`, rounded up to 0.5 GB | as for cores |
| More memory (`ram_basis: out_of_memory`) | memory ran out in one of the tasks, and the request isn't above what that task had: twice that, or the largest memory peak of this or any completed task times `headroom` if that is more. Once `min_samples` tasks completed without running out of memory, tasks that had more memory than these, and than requested, don't count here. Not given if a task also failed with as much | measured OOM kills, in one task |

**The largest known need counts,** also that of a single task, of one that had
other resources, or of one that failed. Known are the last `samples` tasks that
ended within `retention`, and, until `retention` ends, a few more that failed:
those described below, and the ones with the largest memory peak and with the
most cores used. What other tasks needed is forgotten.

Only tasks that completed count towards `min_samples`. Tasks that failed
(`EXECUTOR_ERROR`) count as far as they may have lacked memory: less memory is
never advised while a task whose memory ran out is among the last ones, nor as
little as a task had that failed for an unknown reason, or earlier for lack of memory,
if no known task completed with that little (of such tasks, the last one of each of the five
largest amounts of memory is kept, on top of `samples`). Canceled and preempted tasks, and those with
`SYSTEM_ERROR`, don't count.

**What works with which data:**

| Advice | Allocation data only | With measured usage |
| --- | --- | --- |
| Fewer cores | only if you ran the tool with different numbers of cores | yes |
| Less memory | no | yes |
| More memory after it ran out | no | yes, where the backend lets the measurement survive (see [Limits](#limits)) |
| Disk | no | no (nothing measures disk space) |

### Annotations

In the provenance of the task (in proTES, `GET /tasks/{id}/provenance`, for the
owner only), of the call in the phase `request`:

| Annotation | Values |
| --- | --- |
| `advice` | `given` or `none` |
| `cpu_cores` | advised CPU cores, if other than requested |
| `cpu_basis` | `usage` or `run_times` |
| `ram_gb` | advised memory in GB, if other than requested |
| `ram_basis` | `usage` or `out_of_memory` |
| `reason` | why there is no advice; next to advice on cores, only `failed_tasks`: why there is none on memory |

For example, `{"cpu_cores": 2, "cpu_basis": "usage", "advice": "given"}`.

| `reason` | Meaning |
| --- | --- |
| `few_samples` | fewer than `min_samples` completed tasks of the tool are known; only tasks for which this plugin ran are (see [The rules](#the-rules)) |
| `failed_tasks` | there is no advice on memory because tasks of the tool failed, so check yourself how much you need. Either a task ran out of memory, so that less isn't advised, or it isn't known how much it had; or a task failed for an unknown reason with at least as much memory as this one requests, or as would be advised |
| `no_change` | the request fits what is known, or too little of it was measured |
| `no_tool` | the tool isn't known (see [The tool](#the-tool)) |
| `no_owner`, `unattributed_client` | the user isn't known (see [The user](#the-user)) |
| `store_not_shared`, `store_not_keyed` | the plugin's store doesn't meet its [requirements](#data-stored) |
| `store_error` | the store failed |

Of the call in the phase `response`, only if the task won't count later:
`learning`, with `too_many_tasks` (`max_pending`), `store_error` or
`no_task_id`.

An error that the store reports never fails a request: the task is created
without advice. **A store that hangs does, unless the plugin's step has
`on_failure: skip`:** FOCA ends the call after the step's `timeout` (10 seconds
by default), and by default (`on_failure: fail`), the request fails with it. So
always set `skip`, and a short `timeout`, for example 2 seconds: in each of the
two phases, a store that hangs can delay a request by as much.

### Gateway

Use the plugin with **proTES 0.13.0 or later**, which wasn't released yet when
this version of the plugin was: 0.12.0 was the latest.

The plugin needs the hook `on_task_finished` of
[proTES](https://github.com/elixir-cloud-aai/proTES) (see "Finished tasks" in
its plugin docs), and of the event `task_id`, `user_id`, `state`, `end_time`,
`run_seconds` and `resources`, which **proTES 0.11.0** and later pass: enough
for advice from allocation data.

Advice from measured usage also needs the event's field `measured`, which
**proTES 0.13.0** and later pass
([proTES#676](https://github.com/elixir-cloud-aai/proTES/pull/676)). proTES
fills it for tasks that measure themselves, for example with
[`tes.metrics.usage`](https://github.com/elixir-cloud-aai/foca-plugins/tree/dev/plugins/tes/metrics/usage),
if its accounting is on (`custom.accounting.enabled`).

**The rules of proTES 0.11.0 and 0.12.0 don't allow this plugin's advice:**
their operations pages forbid all personal data in annotations, and the
exception for data from the same owner's tasks comes with 0.13.0, too. The
plugin works with them, but to follow proTES' rules, don't use it there.

Leave proTES' `plugins.provenance.record_failed` off (its default), or keep
those records for a short time only: with it, the advice for requests that
gave no task goes to a collection that operators can read, and that isn't
cleaned up with the user's tasks.

### Limits

- **Advice is an estimate** from earlier tasks. The plugin doesn't see how
  large the inputs are: a larger input than before may need more.
- **Measured values are reported by the tasks,** and proTES checks only CPU and
  wall times. Users can mislead only themselves, as their tasks count for
  nobody else.
- **Memory peaks include the page cache,** so they overstate the need: advice
  errs on the safe side.
- **OOM kills may go unseen:** under Kubernetes' defaults, one also ends what
  measures the task, so the task looks like any other that failed. Then there is
  no advice to request more, but advice of as little memory isn't repeated.
- **All measured executors count,** for cores and memory alike: if one of a
  task's has no (checked) values, the largest may be missing, so the task's
  usage doesn't count.
- **The same moment:** if two tasks of one user and tool finish at the same
  moment, one of them may not count, and a new tool may count twice towards
  `max_new_keys`, as the store has no transactions. If the one that doesn't
  count needed the most, advice may be too low until another such task finishes.
- **Failures of the store:** a tool or task whose entry couldn't be written
  still counts towards the owner's limit until the window ends.

## Data stored

In FOCA's plugin store, which must be a database that the gateway's processes
share (`store_not_shared`), as another process learns from finished tasks than
the one that advises, and have a key secret
(`plugins.defaults.store.key_secret`; `store_not_keyed`), so that nobody who can
read the database can find the tasks of guessed users. proTES refuses to start
without the secret, too.

| Entry | Key | Kept |
| --- | --- | --- |
| Per user and tool: of the last `samples` tasks, and of up to seven failed ones, requested CPU cores and memory, run time, end, whether they completed and, where measured, cores used, memory peak and whether memory ran out, each with 16 characters of the keyed hash of the task's identifier | keyed hash of user and tool | `retention` after the end of the last task. Each task counts for `retention` after its end, and is deleted with the next one of the tool that finishes after that, or with the entry: at the latest twice `retention` after its end |
| Per task that hasn't finished: the keys of its user and tool, and of its owner | keyed hash of the task's identifier | until it finishes, at most `pending_ttl` |
| Per owner: the number of tools counted, and of tasks noted | keyed hash of the owner | `retention`, `pending_ttl` |

Times are cut to the store's `max_ttl` (30 days by default) if larger. No names
of users, tools or images are stored in clear. The entries are still personal
data, as the gateway's operator can link them to users with the secret.

The **advice** itself is also personal data. It is kept with the task's
provenance, as long as the task, also after the entries expired.

**Limits per owner** keep one owner from filling the store
(`max_namespace_size`, 16 MiB by default), which all users share. Both count in
fixed windows, so more entries can exist at a time: up to three times as many
tools, and twice as many tasks.

- `max_new_keys` tools within `retention`: tasks of further ones don't count.
  A tool counts with its first finished task, and again with the first one
  after each `retention`, as long as it is in use.
- `max_pending` tasks within `pending_ttl`, also those that have finished:
  further ones give no samples (`too_many_tasks`).

At the defaults, the entries of a tool take up to about 2.5 KB, and a waiting
task about 0.3 KB, so an owner takes up to about 1 MB at a time, and the
default store has room for about 15 such owners. A service client is **one**
owner, whatever users it names: if yours serves many users, raise both limits,
and the store's size with them.

## Before you enable it

**Setting the key secret of the plugin store for the first time makes all
entries of all plugins in the store unreachable,** as it changes their keys. For
example, `tes.data.placement` loses its location index, and running workflows
no longer find their earlier outputs: let them finish first (see its [upgrade
notes](https://github.com/elixir-cloud-aai/foca-plugins/blob/foca-plugin-tes-data-placement-v0.4.0/plugins/tes/data/placement/README.md#from-031)).
With a secret that is set already, nothing changes.

**proTES' worker must be able to load all plugins of `plugins.available`,** not
only this one: it needs their distributions (the same image as the app), the
same key secret, and the files that they check at startup, for example a
database file. If one plugin can't be loaded, the worker still runs, but logs
"Plugins not told" for each finished task, and this plugin never learns: the
advice stays at `few_samples`. Check the worker's log after the first finished
task.

## Configuration

Advice from measured usage needs this plugin and `tes.metrics.usage` **for the
same task**. A preset that a client chooses replaces the default pipeline, so
put both into one preset. With proTES, for example:

```yaml
plugins:
  available:
    tes.advice.resources:
      distribution: foca-plugin-tes-advice-resources
      config:
        min_samples: 5
    tes.metrics.usage:
      distribution: foca-plugin-tes-metrics-usage
      config:
        # the collector image of the installed plugin version, by digest
        image: docker.io/elixircloud/foca-plugin-tes-metrics-usage-collector@sha256:<digest>
    generic.routing.random: {}
  presets:
    advised:
      - id: advice
        on_failure: skip  # a store that hangs must not keep tasks from running
        timeout: 2
        alternatives:
          - plugin: tes.advice.resources
      - id: measure
        on_failure: skip  # if it fails, the task runs unchanged, unmeasured
        alternatives:
          - plugin: tes.metrics.usage
      - id: route
        alternatives:
          - plugin: generic.routing.random
  client_pipelines:
    enabled: true
    allowed: [presets]
  defaults:
    store:
      # or the environment variable FOCA_PLUGINS_STORE_KEY_SECRET
      key_secret: <secret>
custom:
  accounting:
    enabled: true  # proTES reads the measurements only then
```

Owners choose it with the tag `"gateway.pipeline": "advised"`, for the tasks
that the advice is to come from, too: those of another preset with
`tes.metrics.usage` only are measured, but don't count here.

With the plugin in the default `pipeline` only, tasks that choose a preset
aren't known to it, and those that don't aren't measured: then it can only
compare run times. To have it run for all tasks, put its step into the default
pipeline and into `client_pipelines.prepend`, which adds it to every pipeline
that a client chooses.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `min_samples` | integer | `5` | Fewest completed tasks of the same tool and user that advice to request less needs (at least 1, at most `samples`). Advice from run times needs as many for each of two numbers of cores, so it needs `samples` to be at least twice this |
| `samples` | integer | `20` | Most tasks kept per user and tool, those that ended last (1 to 33, so that an entry fits FOCA's default `max_entry_size` of 4 KiB); a lower value applies to new advice at once |
| `headroom` | number | `1.25` | Factor on top of what earlier tasks used (1 to 10) |
| `retention` | number | `2592000` (30 days) | Seconds for which a finished task counts (at least 60) |
| `pending_ttl` | number | `604800` (7 days) | Seconds for which the plugin waits for a task to finish (at least 60); above the longest time that tasks wait and run |
| `max_new_keys` | integer | `50` | Most tools of one owner that count within `retention`: new ones, and ones in use for longer than that (at least 1) |
| `max_pending` | integer | `1000` | Most tasks of one owner that the plugin notes within `pending_ttl`, also those that have finished (at least 1); raise it for owners who run more tasks than that |
| `single_user_clients` | list of objects with `issuer` and `client_id` | `[]` | Service clients that serve a single user each: only their tasks may be used if they name no user they act for (see [The user](#the-user)) |
| `interpreters` | list of strings | `["python", "Rscript", "bash", "sh", "perl", "java", "node"]` | Programs whose script counts as the tool; names without version also match those with one (`python3.13`). For others than the default ones, every argument that starts with `-` is taken as an option without value. Programs that start others (see [The tool](#the-tool)) never count, even if listed here |

The plugin has no parameters. Owners who want no advice can choose a pipeline or
preset without it, if the gateway offers one.

## Installation

```bash
pip install foca-plugin-tes-advice-resources==0.1.0
```

See "Installing" in the docs for release trains and derived images.

## Development

From the repository root, with the development environment set up (see
"Contributing" in the docs):

```bash
uv run ruff check plugins/tes/advice/resources
uv run python -m scripts.packages mypy plugins/tes/advice/resources
uv run coverage run --source plugins/tes/advice/resources/src \
  -m pytest plugins/tes/advice/resources
uv run coverage report
```

The tests use FOCA's plugin test kit (an in-memory store) and made-up users, and
need no network. `stats.py` and `advice.py` know nothing of TES, so that a
plugin of another API can copy them.

## Changelog

See [`CHANGELOG.md`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/plugins/tes/advice/resources/CHANGELOG.md).
