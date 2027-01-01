# Changelog of `foca-plugin-tes-data-crypt4gh`

The plugin follows [Semantic Versioning](https://semver.org/); releases are
tagged `foca-plugin-tes-data-crypt4gh-v<version>`. Each version lists its
changes in the sections of the release notes (Breaking changes, Features,
Security, Fixes, Documentation, Maintenance; empty ones left out), each
entry with its issue and pull request numbers (see "Releasing" in the docs).

## Unreleased

### Maintenance

- Run the end-to-end test against proTES 0.11.0 with its own FOCA 0.24,
  instead of 0.10.0 with FOCA 0.24 installed over it (#151, #199, #204).

## 0.2.1

Support for FOCA 0.25: the plugin now installs alongside FOCA 0.24 and
0.25; it comes with the decryption image
`elixircloud/foca-plugin-tes-data-crypt4gh-decrypt:0.2.1` on an updated
base image (set the plugin's `image` to its digest to use it); it changes
nothing else.

### Maintenance

- Update the base image of the decryption image
  (`python:3.13-slim-trixie`, new digest) (#190, #191).
- Support FOCA 0.25 (`foca>=0.24.0,<0.26`), tested against FOCA 0.24.0,
  FOCA 0.25.0 and FOCA's `dev` branch (#180, #181).

## 0.2.0

Moves to FOCA 0.24: the plugin now requires FOCA 0.24 and no longer
installs alongside FOCA 0.19 to 0.23 (use 0.1.1 there); it comes with
the decryption image
`elixircloud/foca-plugin-tes-data-crypt4gh-decrypt:0.2.0` on an updated
base image; it changes nothing else.

### Breaking changes

- Require FOCA 0.24 (`foca>=0.24.0,<0.25`): FOCA 0.19 to 0.23 are no
  longer supported (use 0.1.1 there). From release train 0.5.0 on, all
  plugins support the current FOCA minor version only; tested against
  FOCA 0.24.0 and FOCA's `dev` branch (#136, #137, #148, #149).

### Documentation

- Link the changelog, the image's files and the end-to-end test by
  absolute URL in the README, so that the links work on PyPI (#146, #147).

### Maintenance

- Update the base image of the decryption image
  (`python:3.13-slim-trixie`, new digest) (#102).
- Run the end-to-end test on proTES 0.10.0 with FOCA 0.24.0 installed over
  its FOCA 0.23, until a proTES release is on FOCA 0.24 (#148, #149).

## 0.1.1

Support for FOCA 0.23: the plugin now installs alongside FOCA 0.19 to
0.23, with the decryption image
`elixircloud/foca-plugin-tes-data-crypt4gh-decrypt:0.1.1`; it changes
nothing else.

### Maintenance

- Support FOCA 0.23 (`foca>=0.19.0,<0.24`), tested against FOCA 0.23.0
  (#96, #97).

## 0.1.0

The first release of the plugin, the successor of proTES's Crypt4GH
middleware (experimental): it decrypts the Crypt4GH inputs of TES tasks in
an executor of its own, empties the volume of the decrypted files after the
task, and ships its decryption image, scanned, signed and attested, as
`elixircloud/foca-plugin-tes-data-crypt4gh-decrypt:0.1.0`.

### Features

- Add the plugin `tes.data.crypt4gh`, the successor of proTES's Crypt4GH
  middleware: decrypts the Crypt4GH inputs of TES tasks in an executor of
  its own, with the secret keys among the task's inputs, to a volume of its
  own; with the decryption image (`image/Dockerfile`), built and smoke
  tested in CI (#65, #66).
- Add a teardown executor after the task's own executors that empties the
  volume of the decrypted files (setting `teardown`, on by default; the
  decryption script's option `--clear`) (#67, #73).
- Add the setting `teardown_on_error` (off by default), which sets
  `ignore_error` on the task's own executors, so that the teardown runs
  after they fail where the backend supports it (#67, #73).
- Publish the decryption image with each release, on Docker Hub as
  `elixircloud/foca-plugin-tes-data-crypt4gh-decrypt:<version>`: scanned
  and smoke tested, then signed (Sigstore), attested and tagged by the
  release workflow; the image no longer contains pip, which the executor
  doesn't need (#69, #74).

### Maintenance

- Add an end-to-end test (`e2e/check.sh`, CI job `e2e`): proTES with the
  plugin sends tasks with Crypt4GH inputs, served over HTTP, to Funnel, a
  real TES backend; it checks the decrypted content, the teardown, a
  failing decryption and `teardown_on_error` (#68, #76).
