# Changelog of `foca-plugin-wes-workflow-git`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-wes-workflow-git-v<version>`. Each version lists its
changes in the sections of the release notes (Breaking changes, Features,
Security, Fixes, Documentation, Maintenance; empty ones left out), each
entry with its issue and pull request numbers (see "Releasing" in the
docs).

## Unreleased

### Features

- Add the plugin `wes.workflow.git`: run WES workflows from public Git
  repositories of GitHub, GitLab and Bitbucket (#88, #91).

### Documentation

- Link the changelog by absolute URL in the README, so that the link
  works on PyPI (#146, #147).

### Maintenance

- Support FOCA 0.24 (`foca>=0.22.1.dev0,<0.25`), tested against FOCA 0.24.0
  (#136, #137).
