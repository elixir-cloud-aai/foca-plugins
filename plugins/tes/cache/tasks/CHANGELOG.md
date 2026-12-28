# Changelog of `foca-plugin-tes-cache-tasks`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-cache-tasks-v<version>`. Each version lists its
changes in the sections of the release notes (Breaking changes, Features,
Security, Fixes, Documentation, Maintenance; empty ones left out), each
entry with its issue and pull request numbers (see "Releasing" in the
docs).

## Unreleased

### Features

- Add the plugin `tes.cache.tasks`: an owner-scoped job cache that rewrites a
  repeated task into a copy of the earlier outputs, pinned to the backend that
  holds them. It fails closed on inputs whose identity can't be verified:
  images need a well-formed digest by default (`require_image_digest`), outputs
  are reused only in the storage locations that the operator lists
  (`lineage_locations`, none by default), `ETag`s identify files only,
  ambiguous URLs never match `immutable_urls`, and tasks (copies included) are
  not reused once a file that they read by lineage was rewritten, or may have
  been by a task whose backend didn't answer; the remaining trust assumptions
  are documented (#107, #112, #123, #124, #125, #128, #130, #131, #132).
- Add the hash step, a program for a TES task's first executor that hashes
  the inputs that the TES service downloaded and prints one line with their
  combined hash, and its image `foca-plugin-tes-cache-tasks-hashstep`; the
  plugin doesn't use it yet (#138, #140).

### Documentation

- Link the changelog by absolute URL in the README, so that the link
  works on PyPI (#146, #147).
- Say in the README, "Data transfers", that `probe_etags` sends its
  requests to the URLs that the client gave, not to the owner directories
  of `tes.data.placement` 0.2.0, so the two shouldn't be combined (#161,
  #165).
- Name limits of the plugin with others and with several processes:
  `lineage_locations` must not overlap the prefixes of `tes.data.placement`
  while its `owner_qualified_urls` is on, and needs a shared plugin store if
  the gateway has several processes, or overwritten files may be reused; copy
  tasks count as runs of the tool in energy labels unless `copy_image` is
  outside the trusted namespaces (#193, #195).
- Link the design and the Dockerfile by absolute URL in the README, so that
  the links work on PyPI (#193, #195).

### Maintenance

- Update the base image of the hash step image
  (`python:3.13-slim-trixie`, new digest) (#190, #191).
- Require FOCA 0.24 or 0.25 (`foca>=0.24.0,<0.26`), as all plugins do;
  tested against FOCA 0.24.0, FOCA 0.25.0 and FOCA's `dev` branch (#136,
  #137, #148, #149, #180, #181).
