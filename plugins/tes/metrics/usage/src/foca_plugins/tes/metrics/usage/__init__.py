"""Plugin `tes.metrics.usage`: measure TES executors from inside the task.

TES 1.1 says what a task requests, not what it used. This plugin wraps a
task, in the `request` phase, so that each executor reports its own CPU
time, peak memory and more: it adds a volume reserved for it, a setup
executor that copies the collector `tes-usage` (a static Go binary from the
plugin's image, `collector/`) into the volume, runs every executor's command
under the collector, and appends a summary executor. The collector writes
one marker line (`TES-USAGE/1 {...}`) at the end of each executor's
standard error, which reaches the gateway in the executor logs. Its stage
hook `on_stage_finished` (proTES) hides the added executors' logs from the
owner where it can. Opt-in only: operators offer it in a named preset.

Parts:

- :py:mod:`.task`: the wrapped-task predicate and the rewrite of the task;
- `collector/` (not in the Python package): the collector, built into the
  plugin's image (`image/Dockerfile`).

The contract (executors, marker lines, keys) is described in the plugin's
README. The plugin API is documented in FOCA's `docs/plugins.md`
(https://foca.readthedocs.io/en/latest/plugins/).
"""

from collections.abc import Mapping
import re
from typing import Any

from foca.plugins import Context, InboundRequest, NotApplicable, Plugin, Rejected
from foca.plugins.base import EmptyModel
from pydantic import BaseModel, ConfigDict, Field, field_validator

from foca_plugins.tes.metrics.usage.task import (
    PathError,
    Wrapped,
    all_logs,
    check_paths,
    kept_logs,
    malformed,
    normalize,
    rewrite,
    wrapped,
)

DIGEST = re.compile(r"[^\s@]+@sha256:[0-9a-f]{64}")
"""Form of an image reference pinned by digest."""

MAX_LISTED = 16
"""Most wrapped executors whose positions are recorded as a list (FOCA's
limit for annotation lists)."""


class UsageConfig(BaseModel):
    """Admin settings (`plugins.available."tes.metrics.usage".config`).

    Attributes:
        image: Image of the setup and summary executors, the plugin's
            collector image, pinned by digest (`<name>@sha256:<64 hex>`).
        volume: Path of the volume reserved for the plugin; tasks may not
            use it, paths in it or its parents.
        summary: Whether to append the summary executor, which repeats the
            executors' measurements at the end of the task (for executors
            whose own marker is lost, e.g., because their standard error goes
            to a file).
    """

    model_config = ConfigDict(extra="forbid")

    image: str = Field(min_length=1, max_length=512)
    volume: str = Field(default="/vol/usage", max_length=1024)
    summary: bool = True

    @field_validator("image")
    @classmethod
    def _check_image(cls, value: str) -> str:
        """Check that the image is pinned by digest.

        Args:
            value: Image reference.

        Returns:
            The reference.

        Raises:
            ValueError: It has no digest (`@sha256:` and 64 hex digits).
        """
        if not DIGEST.fullmatch(value):
            raise ValueError("must be pinned by digest: <name>@sha256:<64 hex>")
        return value

    @field_validator("volume")
    @classmethod
    def _check_volume(cls, value: str) -> str:
        """Check that the volume is an absolute, normalized path below `/`.

        Args:
            value: Path of the volume.

        Returns:
            The path.

        Raises:
            ValueError: The path is not absolute, not normalized, `/`, or has
                whitespace or a comma (it goes into executor arguments).
        """
        if (
            not value.startswith("/")
            or normalize(value) != value
            or value == "/"
            or re.search(r"[\s,]", value)
        ):
            raise ValueError(
                "must be an absolute, normalized path below /, without"
                " whitespace or commas"
            )
        return value


class Usage(Plugin[UsageConfig, EmptyModel]):
    """Measure TES executors from inside the task.

    Attributes:
        settings: Validated admin settings.
    """

    Config = UsageConfig
    apis = frozenset({"tes"})
    capabilities = frozenset({"usage-measurement"})
    maturity = "experimental"
    description = (
        "Measures CPU time, peak memory and block I/O of each executor from"
        " inside its container. Adds to the task: a volume reserved for the"
        " measurement, a first executor that installs the collector there, a"
        " wrapper around each executor's command, which keeps its streams,"
        " working directory, environment and exit code and prints one marker"
        " line at the end of its standard error, and, unless turned off, a"
        " last executor that repeats the measurements. The task's"
        " executors, as stored and served, list the added executors; the"
        " executor logs hide them where"
        " the gateway can. Values are reported by the task itself, not"
        " verified: advice for the task's owner, never for billing."
    )
    data_transfers = ()
    data_stored = ()

    settings: UsageConfig

    def setup(self, config: UsageConfig) -> None:
        """Keep the settings; idempotent, as `setup()` may run more than once.

        Args:
            config: Validated admin settings.
        """
        self.settings = config

    def predicate(self, task: Any) -> Wrapped | None:
        """Apply the wrapped-task predicate with the plugin's settings.

        Args:
            task: TES task (any value, also a read-only mapping).

        Returns:
            The positions of the executors, or `None` if the task isn't
            wrapped or no mapping.
        """
        if not isinstance(task, Mapping):
            return None
        return wrapped(task, image=self.settings.image, volume=self.settings.volume)

    def on_request(self, request: InboundRequest, ctx: Context) -> None:
        """Wrap the task's executors for measurement.

        Args:
            request: Inbound request (a copy, which the engine keeps).
            ctx: Context of the call.

        Raises:
            NotApplicable: The payload is no task (no JSON object).
            Rejected: With `422`, if the task uses the reserved volume, a
                path in it or one of its parents, has a relative path or one
                with a `..` component, or an executor's work directory or
                stream file is in the volume (see `check_paths`).
        """
        task: Any = request.payload
        if not isinstance(task, dict):
            raise NotApplicable("payload is no task")
        if malformed(task):
            return
        settings = self.settings
        # A task wrapped already (e.g., sent through two gateways with the
        # same settings) is checked, but for its own volume, and kept
        positions = self.predicate(task)
        try:
            check_paths(task, settings.volume, own=positions is not None)
        except PathError as error:
            raise Rejected(str(error), 422) from error
        if positions is None:
            positions = rewrite(
                task,
                image=settings.image,
                volume=settings.volume,
                summary=settings.summary,
            )
        _annotate(ctx, positions)

    def on_stage_finished(self, event: Any, store: Any) -> dict[str, Any] | None:
        """Hide the added executors' logs from the owner (proTES stage hook).

        Best effort: proTES asks plugins in the order of their IDs and takes
        the first answer. If the hook fails or times out, the owner sees all
        executor logs with proTES 0.11.0, and none with later releases. These
        also show none if no plugin answers and proTES didn't get the view
        `FULL`, so the hook then names all logs that it has no reason to
        hide. Called by proTES for each finished stage of a task that this
        plugin ran for.

        Args:
            event: The finished stage (`pro_tes.stages.event.StageFinished`;
                read through its attributes only).
            store: The plugin's store (unused).

        Returns:
            `{"keep_executor_logs": [...]}` for the first stage (number 0) of
            a wrapped task with at least one wrapped executor's log (cf.
            :py:func:`.task.kept_logs`); else all executor logs if `remote`
            isn't in the view `FULL`, and `None` if it is, so that other
            plugins may answer. `None` too without a remote task, and for
            tasks that this plugin didn't run for.
        """
        remote = getattr(event, "remote", None)
        if self.id not in getattr(event, "plugins", ()) or not isinstance(
            remote, Mapping
        ):
            return None
        keep = None
        if getattr(event, "number", None) == 0:
            positions = self.predicate(getattr(event, "task", None))
            keep = None if positions is None else kept_logs(remote, positions)
        if keep is None and not getattr(event, "full", True):
            keep = all_logs(remote)
        return None if keep is None else {"keep_executor_logs": keep}


def _annotate(ctx: Context, positions: Wrapped) -> None:
    """Record the positions of the executors (not sensitive).

    A cross-check for readers only: FOCA drops annotations of oversized
    provenance records. FOCA's annotation lists hold at most 16 values, so
    `wrapped` is recorded only for at most 16 wrapped executors;
    `wrapped_count` always.

    Args:
        ctx: Context of the call.
        positions: Positions of the executors in the wrapped task.
    """
    ctx.record("setup_index", positions.setup_index)
    ctx.record("summary_index", positions.summary_index)
    ctx.record("wrapped_count", len(positions.wrapped))
    if len(positions.wrapped) <= MAX_LISTED:
        ctx.record("wrapped", list(positions.wrapped))
