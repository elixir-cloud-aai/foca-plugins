# TES plugins

Plugins for gateways of the [GA4GH Task Execution Service (TES)
API](https://github.com/ga4gh/task-execution-schemas), such as proTES
(`apis = frozenset({"tes"})`): they read or change TES tasks, e.g., route by
the locations of a task's inputs, decrypt Crypt4GH inputs in an extra
executor, or allow only executor images of listed registries.

Subgroups, with their plugins as `<subgroup>/<name>/`:

- `advice/`: [`resources`](advice/resources/), advice on the CPU cores and
  memory to request, from the owner's own earlier tasks of the same tool;
- `cache/`: [`tasks`](cache/tasks/), counting of an owner's tasks that
  repeat earlier ones, by a hash of their inputs (a job cache);
- `data/`: [`crypt4gh`](data/crypt4gh/), decryption of a task's Crypt4GH
  inputs in an extra executor; [`placement`](data/placement/), a logical
  work dir mapped to each Node's storage, with a location index of
  outputs;
- `metrics/`: [`energy-label`](metrics/energy-label/), grades of the
  energy that completed tasks requested, against earlier tasks of the same
  tool or image; [`usage`](metrics/usage/), the CPU time, peak memory and
  block I/O of a task's executors, measured inside their containers;
- `routing/`: [`distance`](routing/distance/), routing by the distance of
  a task's inputs to the backends; [`carbon`](routing/carbon/), routing
  by the estimated carbon emissions of the task's requested resources.

Planned are, e.g., `policy/allowed-images`.

See [`plugins/README.md`](../README.md) for the groups and subgroups.
