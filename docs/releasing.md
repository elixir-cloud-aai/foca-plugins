# Releasing

!!! warning "Releases can't be changed"

    Tags, published PyPI files and GitHub releases can't be changed
    afterwards, and the workflow never moves published image tags.
    Dry-run changes of the release workflow end to end in a fork, on a test
    tag, before the next release: forks publish to TestPyPI, never to PyPI
    (see [Dry runs in a fork](#dry-runs-in-a-fork)).

Every package is released on its own, from `main`, by pushing its tag; the
release workflow does the rest. There are no manual steps after the tag:
**Re-run failed jobs** completes a partial release, with the distributions
(and the image digest) built by the first attempt. Never use **Re-run all
jobs**: it builds again, and the sdists aren't reproducible (the wheels
are), so PyPI and the GitHub release could get different files (and a
package's image a new digest, whose tagging the workflow refuses). One
exception: if only **Scan release image** failed, on a finding that a
rebuild fixes (e.g., a Debian update published after the build), nothing is
published yet, and **Re-run all jobs** builds and scans a new digest
(re-running the failed jobs would scan the same digest again).

## Versions

- **Plugins:** [Semantic Versioning](https://semver.org/); the version is
  static, in the plugin's `pyproject.toml` (`project.version`). Breaking
  changes of settings, parameters or behaviour bump the major version (the
  minor one before 1.0.0). Releases before 1.0.0 are GitHub pre-releases.
- **All packages:** versions are normalized [PEP 440](https://peps.python.org/pep-0440/)
  versions without epoch or local part, e.g., `1.2.0`, `1.2.0rc1` or
  `1.2.0.dev0` (not `1.2.0-rc1` or `1.2.0RC1`), so that the version, the
  names of the built files and the tag agree; `python -m scripts.checks
  check` refuses others. Dev and post versions (e.g., `1.2.0.dev0`) are
  valid package versions between releases, but can't be released: only
  `MAJOR.MINOR.PATCH` versions, optionally with an `a`, `b` or `rc`
  pre-release (e.g., `1.2.0` or `1.2.0rc1`), pass the release workflow's
  shared check of the tag (`check-release`).
- **Meta distribution `foca-plugins`:** [Semantic
  Versioning](https://semver.org/) as well, like the shared package version
  of [cloud-components](https://github.com/elixir-cloud-aai/cloud-components).
  Each release is a release train: its extras pin plugin versions exactly,
  and its `foca` requirement declares the FOCA minor versions that the train
  was tested with. Its version follows from the changes of the pins since the
  previous train:
    - **major:** a pinned plugin gets a major version bump, or a plugin is
      removed from the train;
    - **minor:** a plugin is added, or a pinned plugin gets a minor version
      bump;
    - **patch:** pinned plugins get only patch version bumps.

    Changes of the metadata count the same way: dropping FOCA versions from
    the `foca` requirement counts as major, adding FOCA versions as minor,
    and moving a plugin between `[experimental]` and `[all]` (a change of
    its maturity) as minor. The highest of these bumps sets the version.

    While the pinned plugins are 0.x, the meta distribution stays 0.x too:
    what would bump its major version (a major bump of a pin, or a removed
    plugin) bumps its minor version instead; e.g., 0.1.0 becomes 0.2.0 when
    a pin goes from 0.1.x to 0.2.0. The release pull request sets the
    version by these rules; no check enforces them. Its releases before
    1.0.0 are GitHub pre-releases, too.

## Changelogs and release notes

Each package has a `CHANGELOG.md`. Changes go under `## Unreleased` in the
pull request that makes them. For a release, that section becomes
`## <version>` (once: the release fails if the changelog has two sections
of the version) with:

1. an intro paragraph saying what the release brings (with a link to
   upgrade notes, if any);
2. the grouped sections, empty ones left out, in this order:
   `### Breaking changes`, `### Features`, `### Security`, `### Fixes`,
   `### Documentation`, `### Maintenance`; each entry ends with its issue and
   pull request numbers.

The release workflow publishes this section as the GitHub release notes, in
the format of all release notes of the organization:

1. the intro paragraph;
2. the grouped sections one level up, as `## Breaking changes` to
   `## Maintenance` (the changelog nests them under `## <version>`; deeper
   headings move up as well, code blocks stay as they are);
3. `## Commits`: GitHub's generated notes since the package's previous tag,
   copied verbatim without their `## What's Changed` header (they credit the
   authors, and list new contributors under `## New Contributors`);
4. last, GitHub's `**Full Changelog**: …` line, which ends the generated
   notes.

`python -m scripts.release notes <tag>` prints items 1 and 2, and refuses a
section without an intro paragraph, with unknown sections or with sections
in another order, with headings of level 1 or 2 (also setext headings: a
line of only `=` or `-` right below paragraph text), with deeper headings
before the first grouped section, or with an unclosed code block (HTML
comments aren't skipped: keep headings out of them).
`python -m scripts.checks check` (pre-commit and CI) checks the section of
each package's current version the same way, so that the release pull
request fails rather than the tag. The previous tag is the
newest tag of the same distribution (`<distribution>-v<version>`, not those
of other packages) among the ancestors of the tagged commit, pre-releases
included (`python -m scripts.release previous`).

GitHub's generated notes ignore paths: a plugin's `## Commits` lists every
pull request of the repository since the plugin's previous tag, also those
of the docs, the meta distribution and other plugins. This is accepted, as
the format copies GitHub's notes verbatim; the changelog section above them
says what changed in the package.

On a package's first release there is no previous tag, and without one
GitHub doesn't start at the beginning of the history, but at the newest
release of any package of the repository (e.g., a plugin released on the
same commit, which leaves the list empty). So `## Commits` of a first
release lists the commits that changed the package's directory instead
(`git log`), ending with a link to its history in place of GitHub's
`**Full Changelog**` line.

## Steps

1. Open a pull request against `dev` that sets the version in the
   package's `pyproject.toml` and turns `## Unreleased` of its changelog into
   `## <version>`. For a plugin, also pin the new version in the meta
   distribution's extras: every released plugin is in its group's and
   subgroup's extras, and in `[all]` if its `maturity` is `stable` or
   `deprecated`, or in `[experimental]` if it is `experimental`;
   `python -m scripts.checks check` fails otherwise, and for pins of
   versions without a changelog section. A pinned plugin also needs the
   entry `<distribution> = { workspace = true }` in `[tool.uv.sources]` of
   `meta/pyproject.toml` (added with its first pin, if it isn't there yet;
   the check fails without it), as uv refuses workspace members as
   dependencies without one. The built distributions keep the exact pins.
   Then re-lock (`uv lock`) and commit `uv.lock`: CI installs with
   `uv sync --locked` and fails on an outdated lock file. For a release
   train, also set `version` in `CITATION.cff` to the meta distribution's
   new version and `date-released` to the planned release date (refresh it
   right before merging if the date moves; if it moves after the merge,
   update it in a pull request of its own and tag that commit instead):
   Zenodo archives each release with the `CITATION.cff` of its commit, and
   GitHub's "Cite this repository" shows it. A plugin released on its own, between trains,
   leaves `CITATION.cff` as it is: the file describes the latest train, and
   the plugin's own version is cited next to it.
2. Merge it, then move `main` forward to that commit (a fast-forward, as the
   rulesets allow). It must stay a fast-forward: the release workflow requires
   a successful CI run for a push of the tagged commit to `dev`, and a commit
   made on `main` has none. If the run is gone (CI runs expire after the
   retention period), re-run CI for the commit on `dev` (`gh run rerun`) or
   release a newer commit.
3. Push the tag `<distribution>-v<version>` on that commit, e.g.,
   `foca-plugin-tes-routing-distance-v1.2.0` or `foca-plugins-v0.2.0`, as
   an annotated tag signed with a key registered with GitHub
   (`git tag -s`): the release fails for lightweight, unsigned or
   unverified tags.
   Push at most 3 tags per `git push`: GitHub creates no workflow events
   for pushes of more tags at once. Each tag gets a run of its own (the
   workflow's concurrency group is per tag), so nothing orders the runs of
   tags pushed together.
4. All tags of a release train, the plugins' and the meta distribution's,
   go on the commit whose `CITATION.cff` has the train's version and date
   (step 1). When a release train pins new plugin versions, push the
   plugin tags first, and the meta distribution's tag only once all its
   pinned plugin versions are on PyPI (their runs are green): a train
   released before its pins can't be installed. The meta distribution's
   build job checks this (`python -m scripts.release pins <tag>`) and fails
   before anything is built if a pinned version isn't on PyPI yet; then
   **Re-run failed jobs** once the plugins are released.

The first release of a distribution needs a pending trusted publisher on
PyPI (owner `elixir-cloud-aai`, repository `foca-plugins`, workflow
`release.yml`, environment `release`). PyPI allows a pending publisher with
these fields for only one project at a time, so first releases happen one
after the other: add the pending publisher for one distribution, push its
tag and let the release finish, then add it for the next one. Once a
project exists, the same publisher can serve any number of projects.

Packages with an image (see [Images](#images)) also need its Docker Hub
repository before their first release with it: the maintainer creates it
(public) in the organization `elixircloud`. The `release` environment
provides the Docker Hub credentials of the organization's other release
workflows (secrets `DOCKERHUB_LOGIN` and `DOCKERHUB_TOKEN`), which must be
allowed to push to it. Enable immutable tags for the repository on Docker
Hub (for version tags, e.g., the pattern `^[0-9]`, so that the signature
and attestation tags of cosign stay writable), so that nobody can move a
version tag by hand either.

Each PyPI project trusts this workflow file (`release.yml`) in the
environment `release`. When the environment or the workflow file is renamed,
update the trusted publisher of every existing project on PyPI (Manage
project > Publishing), and the pending publisher of a distribution not
released yet, before the next tag of each: until then, its **Release
package** job fails (the tag then exists already; fix the publisher and
**Re-run failed jobs**). The rename of the environment from `pypi` to
`release` (2026-10, #25) was done this way for
`foca-plugin-generic-routing-random`, `foca-plugin-tes-routing-distance` and
the pending publisher of `foca-plugins`.

## Images

Some packages have an image: `tes.data.crypt4gh` has the decryption image
of its executor (`plugins/tes/data/crypt4gh/image/Dockerfile`), published
as `docker.io/elixircloud/foca-plugin-tes-data-crypt4gh-decrypt`,
`tes.metrics.usage` the image of its collector
(`plugins/tes/metrics/usage/image/Dockerfile`, a static Go binary),
published as
`docker.io/elixircloud/foca-plugin-tes-metrics-usage-collector` for
`linux/amd64` and `linux/arm64`, and `tes.cache.tasks` the image of its hash
step (`plugins/tes/cache/tasks/image/Dockerfile`), published as
`docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep`.

A package's image is released with the package, from its tag, and tagged
with the package's version only, exactly as on PyPI (e.g., `1.2.0` or
`1.2.0rc1`; there is no `latest`, as the plugin's settings name the image
of the installed version, best by digest). The image is built from
`<package>/image/Dockerfile` with the package's directory as the build
context; `<package>/image/smoke.sh IMAGE`, if it exists, is its smoke test.
CI builds, smoke tests and scans it for every pull request and push
(jobs `smoke`, `smoke-cache` and `smoke-usage`; for the runner's platform
only), and uploads the findings that have a fix
to code scanning: check the open alerts before a release, as the release's
scan fails on the same ones. CI fails on them only if the package is
affected, so that a finding for one image doesn't block the other
packages.

Images are built for `linux/amd64` only, unless `IMAGE_PLATFORMS` in
`scripts/release.py` lists more platforms for the package (as for the
collector of `tes.metrics.usage`); the release workflow sets up no
emulation, so such an image must build on the runner's platform for all of
them (for example, cross-compiled in a build stage with
`--platform=$BUILDPLATFORM`, with nothing run in the stages of the target
platforms). The scan and the
smoke test of the release (job `scan`) run on the runner's platform
(`linux/amd64`) only; for the collector of `tes.metrics.usage`, CI's job
`collector` vets the collector for `linux/arm64` too and checks that it
and its tests build for each platform.

To add an image to a package, add the name of its Docker Hub repository to
`IMAGES` in `scripts/release.py` (the job `prepare` fails for a package
with a Dockerfile but no image name, and the other way round), and its
build, smoke test and scan to CI. Accepted vulnerabilities of all images
are listed in `.trivyignore.yaml`, each with a reason and an expiry date.

Forks publish to the Docker Hub organization of their repository variable
`DOCKERHUB_ORG` (by default `elixircloud`); see
[Dry runs in a fork](#dry-runs-in-a-fork).

## New FOCA versions

Every plugin, the template `generic.example.noop` (new plugins start from
it) and the meta distribution require the same range of FOCA minor
versions, released or not: from the lowest that gateways still need up to
the newest (now 0.24 and 0.25, `foca>=0.24.0,<0.26`). Only a plugin that
needs a newer FOCA has a higher lower bound (now `tes.cache.tasks`,
`foca>=0.25.0,<0.26`; the extras of the meta distribution that contain it
need that FOCA too). CI tests the first releases of
the lowest and the newest minor version, one after the other in the same
jobs (`ci.yml`, job `test`, entries "FOCA releases"), and FOCA's `dev`
branch. Older FOCA versions keep the plugin releases and trains that
supported them (up to 0.4.0: FOCA 0.19 to 0.23).

When FOCA releases a new minor version, in one pull request:

1. Set `FOCA_NEWEST` in `ci.yml` to its first release (for example
   `0.26.0`). Fix what fails.
2. Raise the upper bound of every plugin, of the template and of the meta
   distribution (for example `foca>=0.24.0,<0.27`), and re-lock
   (`uv lock --upgrade-package foca`).
3. Update the FOCA versions in the READMEs, the docs and the comments
   (`git grep -nF -e '<0.26' -e 0.25.0`, with the versions until then), and
   add the new version to the changelogs.
4. Release every released plugin (unreleased ones and the template only
   get the new bounds): a patch bump, if nothing else changed. Then
   release a train that pins them, versioned as in [Versions](#versions)
   (adding FOCA versions counts as minor).

Minor versions between the lowest and the newest aren't tested, so keep the
range short: drop the lowest once no gateway needs it any more, or if a
change of the plugins needs a newer one: set `FOCA_LOWEST` in `ci.yml` to
the first release of the next minor version (if it equals `FOCA_NEWEST`,
CI tests that release once) and raise the lower bounds. This is a breaking
change: a major bump of every released plugin and of the train, the minor
one before 1.0.0.

## What the workflow does

`release.yml` runs for tags `foca-plugin*-v*`, on the pushed commit
(`github.sha`), not on whatever the tag points to later; a tag ruleset
should keep the tags from moving (one that protects `foca-plugin*-v*`, which
covers the meta distribution's `foca-plugins-v*`, from updates and
deletion; the workflow fails if a tag moves during the run, but only the
ruleset stops a tag from pointing at other code than its published
files):

1. **Prepare release** (job `prepare`): first, before anything is installed or built,
   checks that the tag names a package and its version on that commit and
   that the package may be published (the example plugin
   `generic.example.noop` never is); then, with the organization's shared
   action [`check-release`](https://github.com/elixir-cloud-aai/.github/tree/main/actions/check-release),
   that the tag is annotated, signed with a signature that GitHub verified
   and points to the commit, that its version is a release version (see
   [Versions](#versions)), that the commit is on `main`, and that CI
   passed for it (a successful run of `ci.yml` for a push of the commit to
   `dev`; if there is none, or CI is still running, the job fails and says to
   re-run the workflow once CI passed). It determines the package's image,
   if it has one (see [Images](#images)), and checks that the
   conventions hold, the changelog has the version's notes in the format
   above and, for the meta distribution, that its pinned plugin versions are
   on PyPI. It builds
   the wheel and sdist (after making the relative image paths of the
   package's README absolute URLs pinned to the tag, which PyPI needs to show
   them; `scripts/readme_images.py`) with pinned tools (uv by `astral-sh/setup-uv`, pinned
   by commit, which verifies uv's checksum; the build backend pinned with
   `build-constraint-dependencies`) and checks them (only the package's own
   module, its license, its `py.typed`, and `twine check` with twine from
   `uv.lock`).
2. **Attest distributions** (`attest`): GitHub artifact attestations (SLSA build
   provenance).
3. For packages with an image (see [Images](#images); skipped for the
   others), as the release images of the organization's other
   repositories:
    1. **Push release image** (`push`): builds the image of the commit once
       (for the image's platforms, see [Images](#images), with SBOM and
       provenance attestations, the labels of its Dockerfile and the version
       and commit) and pushes it by digest
       only, untagged, with the Docker Hub credentials of the `release`
       environment.
    2. **Scan release image** (`scan`): scans exactly that digest with
       Trivy (the shared action `scan-image` of `elixir-cloud-aai/.github`;
       fails on critical and high vulnerabilities that have a fix, except
       those accepted in `.trivyignore.yaml`) and runs the image's smoke
       test on it, in a job without credentials or signing identity.
    3. **Release image** (`image`): fails if the tag no longer points to the
       built commit, or if the image's version tag exists already for
       another digest (published tags don't move); then attests the
       digest's build provenance (GitHub artifact attestation, also pushed
       to Docker Hub), signs it (Sigstore keyless signing, `cosign`, with
       the workflow's identity) and tags it with the version, once the
       distributions are attested too. Re-runs of failed jobs sign the same
       digest again and leave its tag as it is. A digest that fails
       its scan is never signed or tagged, and the package isn't released;
       it stays on Docker Hub, untagged.
4. **Release package** (`pypi`): only after the package's image, if it has
   one; fails if the tag no longer points to the built
   commit; then trusted publishing (OIDC, no API token) from the
   protected `release` environment, with PEP 740 attestations; already
   uploaded files are skipped, so re-runs of failed jobs complete an upload.
5. **Publish release** (`publish`): checks the tag again; the GitHub release of the
   tag, with the notes above and the distributions as assets, created as a
   draft and published last. A release published already must have exactly
   the built distributions (by SHA-256), or the job fails.

The job IDs and names are those of the release workflows of the
organisation's other repositories where the jobs do the same (`prepare`,
`push`, `scan`, `pypi`, `publish`); `image` (**Release image**) has no
counterpart, as cloud-registry signs and tags its image in `publish`, which
here creates the GitHub release only. The jobs `push`, `image` and `pypi` run
in the `release` environment, so each waits for its approval if the
environment requires one. Renaming the jobs does not affect the required checks
(only `CI passed`), nor PyPI's trusted publishers (they name the workflow
file and the environment, not the jobs).

Renaming the workflow file or the environment `release` breaks publishing
until the trusted publishers are updated on PyPI (see [Steps](#steps)).

## Dry runs in a fork

Changes of the release workflow are tested end to end in a fork, on a test
tag, before the next release. The workflow knows forks by their repository
name (anything but `elixir-cloud-aai/foca-plugins`): they publish to
[TestPyPI](https://test.pypi.org/), never to PyPI, and images to the Docker
Hub organization of their `DOCKERHUB_ORG` variable. Before the test tag, in
the fork:

1. set the repository variable `DOCKERHUB_ORG` (else the images would go
   to `elixircloud`), and create the environment `release` with the
   secrets `DOCKERHUB_LOGIN` and `DOCKERHUB_TOKEN` of that organization (a
   tag deployment policy that allows the test tag);
2. on TestPyPI, add a pending trusted publisher for the tagged package:
   owner and repository of the fork, workflow `release.yml`, environment
   `release` (once the project exists on TestPyPI, a trusted publisher of
   the project);
3. enable the fork's workflows (forks start with them off: the fork's
   Actions tab), move its `main` and `dev` to the commit to test, and wait
   for CI's push run on `dev` to pass (the release requires it);
4. push a signed annotated test tag (signed with a key registered with
   GitHub for the tagger's email), of a package version that isn't on
   TestPyPI yet (TestPyPI keeps files forever as well), preferably of a
   plugin with an image, so that every job runs. Not of the meta
   distribution: its check of the pins (`python -m scripts.release pins`)
   looks them up on PyPI, not on TestPyPI.

Afterwards, delete the test tag, its GitHub release and the test images
from the fork's Docker Hub organization.
