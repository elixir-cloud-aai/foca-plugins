# Changelog of `foca-plugin-tes-advice-resources`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-advice-resources-v<version>`. Each version lists its
changes in the sections of the release notes (Breaking changes, Features,
Security, Fixes, Documentation, Maintenance; empty ones left out), each entry
with its issue and pull request numbers (see "Releasing" in the docs).

## 0.1.0

The first release of the plugin (experimental): it tells the owner of a new
TES task how many CPU cores and how much memory to request, from the owner's
own earlier tasks of the same tool. The advice is in the task's provenance,
for its owner only. The plugin never changes, rejects or routes tasks, and
never uses tasks of other users.

- **Use it from proTES 0.13.0 on, which isn't released yet.** The rules of
  0.11.0 and 0.12.0 don't allow such advice in the provenance, and these
  releases don't pass measured usage to plugins.
- **Most advice needs measured usage,** for example from
  `tes.metrics.usage`, with proTES' accounting on. Without it, the plugin
  only advises fewer cores, and only to owners who ran the tool with
  different numbers of cores.
- **It needs a store in a database, with a key secret:** proTES doesn't start
  without the secret, and without such a store, no task gets advice.
- **The advice is personal data of the owner,** kept with the task's
  provenance, as long as the task (README, "Data stored").

### Features

- Add the plugin `tes.advice.resources`: advises the owner of a new TES task,
  in its provenance, on the CPU cores and memory to request, from the owner's
  own earlier tasks of the same tool (#110, #173, #175, #211, #213).
