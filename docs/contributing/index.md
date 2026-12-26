# Contributing

This project is a community effort and lives off your contributions, be it
bug reports, feature requests, new plugins, discussions, documentation or
code. It follows the [contributing guide of ELIXIR
On-Cloud](https://github.com/elixir-cloud-aai/.github/blob/main/CONTRIBUTING.md),
which covers getting started, issues, branches and pull requests, commit
messages and pull request titles, the code of conduct and the security
policy. This page covers what is specific to this repository; for a new
plugin, see [Writing a plugin](../writing-plugins.md).

## Development

Development needs [uv](https://docs.astral.sh/uv/) (which installs a
suitable Python, 3.11 or later, if needed) and Git. The repository root is a
[uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/): one
environment (`.venv/`) with every package installed in editable mode, plus
the development tools (dependency group `dev`).

```bash
git clone https://github.com/elixir-cloud-aai/foca-plugins.git
cd foca-plugins
uv sync  # all packages and the dev tools, as locked in `uv.lock`
uv run pre-commit install  # run the checks on every commit
uv run pre-commit run --all-files  # ruff, mypy, semgrep, ast-grep, conventions
uv run pre-commit run --all-files --hook-stage manual gitleaks-all  # secrets
uv run pytest  # all tests: the plugins', the scripts' and the docs hooks'
```

Run `pre-commit` in the environment (`uv run`): the mypy, ast-grep and
conventions hooks use the installed packages. The first run sets up the
other hooks, which takes a few minutes.

CI tests each plugin on its own, in an environment with only that plugin and
the dev tools (`uv sync --package <distribution> --group dev`), so that a
plugin can't rely on another's dependencies; the commands of one plugin's
checks are in [Writing a plugin](../writing-plugins.md#tests-and-checks). Its
change detection (`python -m scripts.packages changed <base> <head>`) runs
the tests of the plugins that a pull request affects: changes of a plugin's
directory affect that plugin; those of the meta distribution and of shared
files (the root `pyproject.toml`, `uv.lock`, workflows, scripts, rules)
affect all plugins; those of the docs affect none. The gate `CI passed` is
the only required check. CI runs when a pull request is opened, reopened or
gets new commits, not when its title, description or base branch is
edited (`PR title (renamed)` checks a renamed title, but not as a required
check). After a change of the base branch, or after fixing a title that
failed the job `PR title` of CI, push a commit or close and reopen the
pull request. A run superseded by a newer run for the same commit fails
its gate, until the newer run reports: the newest `CI passed` counts.

When you change dependencies, run `uv lock` (or `uv sync`) and commit
`uv.lock`; CI fails if it is not up to date. Project-specific rules are in
`.semgrep/` (security) and `.ast-grep/` (e.g., no framework imports in
plugins); suppress a false positive with a comment with the reason on its
line: `# noqa: <code>` (ruff), `# type: ignore[<code>]` (mypy),
`# nosemgrep: <rule-id>`, `# ast-grep-ignore: <rule-id>` or
`# gitleaks:allow`.

Dependabot updates the dependencies, the GitHub Actions and the pre-commit
hooks. Update these pinned tools by hand from time to time, as it doesn't:

- the uv version (`UV_VERSION` in `ci.yml` and `release.yml`; Dependabot
  bumps only the action `astral-sh/setup-uv`);
- the build backend (`build-constraint-dependencies` in the root
  `pyproject.toml`);
- cffconvert (`ci.yml`, job `lint`);
- new minor and major versions of FOCA (see [New FOCA
  versions](../releasing.md#new-foca-versions); Dependabot bumps only its
  patch versions);
- crypt4gh (the `dev` group in the root `pyproject.toml`, and
  `plugins/tes/data/crypt4gh/image/requirements.in`, which says how to
  compile the image's `requirements.txt`); versions without wheels for
  Python 3.15 need the separate limit for it in the `dev` group;
- the minor version of Go of the collector of `tes.metrics.usage` (the
  `golang` image of `plugins/tes/metrics/usage/image/Dockerfile`;
  Dependabot bumps only its patch versions).

twine, the release workflow's other tool, is locked in `uv.lock`
(dependency group `release`), so Dependabot updates it.

### End-to-end tests

`tes.data.crypt4gh` changes what a TES backend runs, so it also has an
end-to-end test against a real backend
(`plugins/tes/data/crypt4gh/e2e/check.sh`, see the plugin's README):
proTES, from a release image with the plugin of the checkout installed
(for now with a newer FOCA installed over the image's, see
`plugins/tes/data/crypt4gh/e2e/Dockerfile.protes`),
sends tasks with Crypt4GH inputs, served over HTTP, to Funnel, which runs
their executors as containers through the Docker socket of the host, in
Docker Compose. CI runs it in the job `e2e` ("End-to-end test") whenever the
plugin is affected; it needs no credentials, so it runs for pull requests
from forks, too. To run it locally, you need Docker with Compose, uv, curl
and jq:

```bash
plugins/tes/data/crypt4gh/e2e/check.sh
```

It builds the decryption image and the plugin's wheel, starts the stack,
runs the tasks, and removes the stack, the task containers and its work
directory when it ends, but not the images; if something remains, a test
that passed fails. Only proTES is published (on `127.0.0.1`): the other
services, Funnel's API among them, which has no authentication, are on an
internal Compose network that the host can't reach. Settings (environment
variables):

- `E2E_PORT`: the port of proTES on `127.0.0.1` (default `18080`). It
  also names the Compose project (`foca-plugins-e2e-<port>`), so that
  runs of the same checkout with different ports and work directories can
  run side by side. Runs of different checkouts can't, as they share the
  tags of the images that they build.
- `E2E_WORK_DIR`: the work directory, a normalized absolute path that the
  Docker daemon can mount (default `/tmp/foca-plugins-e2e`). The test
  creates it and removes it at the end. It refuses an existing directory
  that an earlier run didn't create (without its marker file, of another
  user, or a symbolic link), a directory inside the work directory of
  another run, and paths with `.` or `..` components or `:`.
- `E2E_WAIT`: the seconds to wait for each task (default 180).

Pass an image to test it instead of building one (e.g., `check.sh
crypt4gh-decrypt:dev`). With a bad work directory, or without Docker,
Docker Compose, uv, curl or jq, it exits with status 2 before starting
anything.

Dependabot updates the base images of the test's Dockerfiles (proTES, uv,
Funnel, the Docker CLI), and the minor and patch versions of the images of
its `compose.yaml` (MongoDB, RabbitMQ; their major versions by hand). The
image of the tasks' own executors (`alpine`, in `check.sh`) is updated by
hand.

### Documentation

This documentation is built with [MkDocs](https://www.mkdocs.org/) and
[Material for MkDocs](https://squidfunk.github.io/mkdocs-material/), from
`docs/` and `mkdocs.yml`, by Read the Docs (`.readthedocs.yaml`) and in CI;
warnings, e.g., of broken links, fail the build. The home page includes
sections of `README.md`, and the [plugin catalogue](../catalogue.md) is
generated from the plugins' READMEs (`docs/hooks.py`).

```bash
uv sync --group docs
uv run mkdocs build --strict  # into `site/`, ignored by Git
uv run mkdocs serve
```

## Commit messages and pull request titles

- The scope of a change of one plugin is its path below `plugins/`, e.g.,
  `feat(tes/routing/distance): ...`; that of the meta distribution is
  `meta`.

Use `feat`, `fix`, `perf`, `refactor` and `style` only for changes of what
is published: the plugins (`plugins/`) and the meta distribution (`meta/`).

## Citation metadata

The repository is cited with the metadata in
[`CITATION.cff`](https://github.com/elixir-cloud-aai/foca-plugins/blob/dev/CITATION.cff)
([Citation File Format](https://citation-file-format.github.io/)), which
GitHub ("Cite this repository") uses. Its version and release date are
those of the release train, the meta distribution `foca-plugins` (each
distribution has its own version; see [Releasing](../releasing.md)). Its
authors follow the [citation metadata rule of the contributing
guide](https://github.com/elixir-cloud-aai/.github/blob/main/CONTRIBUTING.md#citation-metadata).
CI validates the file (`cffconvert --validate`).

## Python guidelines

Plugins support the Python versions that FOCA supports (3.11 and later;
`requires-python`), which CI tests (3.11, 3.13 and 3.15). Most of the
following is checked by pre-commit and CI; the rest is checked in reviews.

- **Packaging:** each package's metadata and dependencies are in its
  `pyproject.toml`; the tool configuration and the development dependencies
  (dependency groups `dev` and `docs`) are in the root `pyproject.toml`.
  Don't add `setup.py` or requirements files.
- **Formatting and linting:** [ruff](https://docs.astral.sh/ruff/) formats
  the code (`ruff format`, compatible with Black, 88 characters per line) and
  lints it (`ruff check`) with the rule set shared by FOCA and FOCA apps:
  pycodestyle, Pyflakes, isort, flake8-bugbear, flake8-comprehensions,
  flake8-simplify, Pylint, Ruff's own rules, pyupgrade, bandit (security),
  logging format and pydocstyle, also for the tests (root `pyproject.toml`,
  where each ignored rule says why). Prefer explicit checks to suppressions.
- **Docstrings:** Google-style docstrings at all levels: packages, modules,
  classes, methods and functions, also private ones and tests, with a
  one-line summary and, where applicable, the sections `Args`, `Returns` (or
  `Yields`), `Raises` and, for classes, `Attributes`. The first line of a
  plugin class's docstring is its title for clients, the rest its
  description.
- **Type hints:** complete type hints for all functions and methods (also of
  the tests), and generic types with their parameters (e.g.,
  `dict[str, Any]`). [mypy](https://mypy.readthedocs.io/) checks them
  (`disallow_untyped_defs`, `disallow_any_generics`), through
  `python -m scripts.packages mypy`, which puts the plugins' `src/`
  directories on the search path.
- **Tests:** [pytest](https://docs.pytest.org/), with coverage measured by
  [coverage](https://coverage.readthedocs.io/) (branches included): keep it
  at 100% of each plugin's `src/` and of `scripts/` and `docs/hooks.py`,
  which is enforced (`fail_under` in the root `pyproject.toml`, and
  Codecov's checks, `codecov.yml`). Add tests that fail without your change.
- **Further checks:** [ast-grep](https://ast-grep.github.io/) (rules in
  `.ast-grep/`, with tests), [semgrep](https://semgrep.dev/) (security rules
  in `.semgrep/`), [gitleaks](https://github.com/gitleaks/gitleaks)
  (secrets), [actionlint](https://github.com/rhysd/actionlint) (workflows),
  [pip-audit](https://github.com/pypa/pip-audit) (known vulnerabilities of
  each plugin's dependencies, in CI), and the package conventions
  (`python -m scripts.checks check`).

### Go guidelines

The collector of `tes.metrics.usage` (`plugins/tes/metrics/usage/collector/`)
is written in Go, with the standard library only. CI (job `collector`) runs,
in the `golang` image of the plugin's `image/Dockerfile` (the collector's
only Go version; CI reads it from the `FROM` line of the build stage):

```bash
cd plugins/tes/metrics/usage/collector
gofmt -l .        # prints nothing
go vet ./...
go test -race -coverprofile=/tmp/cover.out ./...
go tool cover -func=/tmp/cover.out   # total at 95% or more
```

Coverage must stay at 95% or more of the collector's statements, not 100%
as for Python: a few error paths (of `prctl`, of an interrupted `wait4`, of
reads after a successful open) can't be produced in a test. The collector
reports the plugin's version (`version` in `record.go`): bump both
together (a test of the plugin checks it).
