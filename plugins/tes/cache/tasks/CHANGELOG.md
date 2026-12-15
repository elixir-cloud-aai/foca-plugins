# Changelog of `foca-plugin-tes-cache-tasks`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-cache-tasks-v<version>`. Each version lists its
changes in the sections of the release notes (Breaking changes, Features,
Security, Fixes, Documentation, Maintenance; empty ones left out), each
entry with its issue and pull request numbers (see "Releasing" in the
docs).

## Unreleased

### Security

- Fail closed on inputs whose identity can't be verified: images need a
  well-formed digest by default (`require_image_digest`), `lineage` is off
  by default (it trusts that only the gateway's tasks write output URLs),
  `ETag`s identify files only, ambiguous URLs never match
  `immutable_urls`, and copies whose copied outputs were rewritten are not
  reused; the remaining trust assumptions are documented (#123).

### Features

- Add the plugin `tes.cache.tasks`: an owner-scoped job cache that
  rewrites a repeated task into a copy of the earlier outputs (#107,
  #112).
