"""Plugin `tes.metrics.energy-label`: grade the energy of finished TES tasks.

Grades each completed TES task, for its owner, against earlier tasks of the
same tool or image: the energy it requested (before PUE and grid) and the
CO2e that this became where it ran, both from the gateway's allocation-based
footprint of the task, each as one of seven grades, A (lowest) to G
(highest), with the number of peers (cf.
:py:mod:`foca_plugins.tes.metrics.energy_label.grading`). The TES variant of
`generic.metrics.energy-label`, with the same grading and settings, and the
classes of TES tasks (cf. :py:func:`class_tool`).

The plugin works on proTES' hook `on_task_finished(event, store)`, called
once the usage record of a finished task is written, and answers with a note
that proTES keeps in this record, for the task's owner only. It needs these
attributes of the event (proTES' `TaskFinished`): `task_id`, `user_id`,
`state`, `tool` (`identifiers`, `version`) and `footprint` (`estimate`,
`energy_kwh`, `g_co2e`, `parameters.pue`). In request pipelines, it does
nothing.

The plugin API is documented in FOCA's `docs/plugins.md`
(https://foca.readthedocs.io/en/latest/plugins/).
"""

from collections.abc import Mapping, Sequence
from typing import Any

from foca.plugins import Context, InboundRequest, Plugin, Store
from pydantic import BaseModel, ConfigDict

from foca_plugins.tes.metrics.energy_label.grading import (
    EnergyGrader,
    GradingConfig,
)

__all__ = ["EnergyLabel", "EnergyLabelConfig", "EnergyLabelParams", "class_tool"]

COMPLETE = "COMPLETE"
"""TES state of the tasks that are graded: others may have ended early, so
that their energy says nothing about the tool."""

IMAGE_PREFIX = "docker://"
"""Start of the identifiers of image repositories."""

IDENTIFIER_PREFIXES = (
    "https://bio.tools/",
    "https://identifiers.org/RRID/",
    IMAGE_PREFIX,
)
"""Starts of the identifiers of tools that make classes, the preferred ones
first: from the task tags `biotools_id` and `rrid`, then the repository of
the executor image."""

DOCKER_HUB = "docker.io"
"""Registry of images named without one."""

DOCKER_HUB_ALIASES = frozenset({DOCKER_HUB, "index.docker.io", "registry-1.docker.io"})
"""Names of Docker Hub as registry of images."""


class EnergyLabelConfig(GradingConfig):
    """Admin settings (`plugins.available."tes.metrics.energy-label".config`).

    Attributes:
        min_peers: Fewest earlier tasks of a class that a value is graded
            against (at least 5).
        min_owners: Fewest owners of those tasks other than the task's own
            owner (at least 1, at most `min_peers`).
        window: Earlier tasks of a class that are kept, the most recent
            ones (at least `min_peers`).
        max_peers_per_owner: Most earlier tasks of one owner that a class
            keeps and a value is graded against, their newest (at least 1,
            at most `window`).
        max_classes_per_owner: Most classes that one owner may add within
            the store's `max_ttl` (at least 1).
        max_grades_per_owner: Most tasks per class and day that one owner
            gets grades for (at least 1).
    """


class EnergyLabelParams(BaseModel):
    """Parameters of the plugin in a pipeline step: none."""

    model_config = ConfigDict(extra="forbid")


def canonical_image(repository: str) -> str:
    """Get the canonical name of an image repository.

    As container runtimes (and proTES, for its trusted namespaces) read
    names, so that all spellings of an image make one class.

    Args:
        repository: Image repository, without tag and digest.

    Returns:
        The name with its registry, lowercase (`docker.io` for Docker Hub
        and its aliases), and `library` for Docker Hub's official images,
        e.g., `docker.io/library/ubuntu` for `ubuntu`.
    """
    first, _, rest = repository.partition("/")
    registry = first.lower()
    if rest and registry in DOCKER_HUB_ALIASES:
        repository = rest
    elif rest and ("." in first or ":" in first or first == "localhost"):
        return f"{registry}/{rest}"
    if "/" not in repository:
        repository = f"library/{repository}"
    return f"{DOCKER_HUB}/{repository}"


def class_tool(tool: Any) -> dict[str, Any] | None:
    """Get the identifier and version that make the class of a TES task.

    Args:
        tool: Tool of the task, as proTES derives it: `identifiers`, IRIs
            from the task tags `biotools_id` and `rrid`, if any, and of the
            image repository, and `version`, from the image tag.

    Returns:
        A tool with the version and, as only identifier, the bio.tools one,
        else the RRID, else the image repository (cf.
        :py:func:`canonical_image`); `None` without any of them.
    """
    identifiers = tool.get("identifiers") if isinstance(tool, Mapping) else None
    if isinstance(identifiers, str) or not isinstance(identifiers, Sequence):
        return None
    for prefix in IDENTIFIER_PREFIXES:
        for identifier in identifiers:
            if isinstance(identifier, str) and identifier.startswith(prefix):
                name = identifier.removeprefix(prefix)
                if prefix == IMAGE_PREFIX:
                    name = canonical_image(name)
                return {
                    "identifiers": (f"{prefix}{name}",),
                    "version": tool.get("version"),
                }
    return None


class EnergyLabel(Plugin[EnergyLabelConfig, EnergyLabelParams]):
    """Grade the requested energy and CO2e of finished TES tasks.

    Attributes:
        grader: Grader with the admin settings.
    """

    Config = EnergyLabelConfig
    Params = EnergyLabelParams
    apis = frozenset({"tes"})
    maturity = "experimental"
    description = (
        "Grades each completed TES task, for its owner, against earlier tasks"
        " of the same tool (bio.tools or RRID tag, else the image): the energy"
        " it requested (before PUE and grid) and its CO2e, from the gateway's"
        " allocation-based footprint, A (lowest) to G (highest); on the"
        " gateway's hook for finished tasks, not in request pipelines."
    )
    data_stored = (
        "Per class (tool or image, and version): the requested energy and CO2e,"
        " in steps of a factor of about 1.4, of its last 'window' completed"
        " tasks, at most 'max_peers_per_owner'"
        " per owner, each with a short tag of a hash of its owner (keyed only"
        " with the store's key secret), without task identifiers; for up to"
        " the store's 'max_ttl' after the class's last task",
        "Per completed task, by a hash of its identifier: its note (grades,"
        " number of peers, its own values), for a day",
        "Per owner, by a hash of the owner (keyed only with the store's key"
        " secret): the number of classes that its tasks added, for up to the"
        " store's 'max_ttl', of notes kept and, per class, of tasks graded, for a"
        " day",
    )

    # Set by `setup()`, from the admin settings
    grader: EnergyGrader

    def setup(self, config: EnergyLabelConfig) -> None:
        """Create the grader; idempotent, as `setup()` may run more than once.

        Args:
            config: Validated admin settings.
        """
        self.grader = EnergyGrader(config)

    def on_request(self, request: InboundRequest, ctx: Context) -> None:
        """Leave the request as it is: tasks are graded once they finish.

        FOCA needs a hook of a pipeline phase; in a pipeline, the plugin
        changes and records nothing.

        Args:
            request: Inbound request.
            ctx: Context of the call.
        """

    def on_task_finished(
        self, event: Any, store: Store | None
    ) -> dict[str, Any] | None:
        """Grade a completed task, and keep it as a peer of later tasks.

        Args:
            event: Finished task, as proTES passes it (`TaskFinished`), with
                `task_id`, `user_id`, `state`, `tool` and `footprint`.
            store: The plugin's store; `None` if the gateway passes none.

        Returns:
            The note for the task's usage record (cf.
            :py:meth:`EnergyGrader.label`); `None` without store, for tasks
            that didn't complete, without class or footprint, with too few
            earlier tasks, or if the class is new to the store and the task's
            owner may add no more (`max_classes_per_owner`), or if the owner had
            `max_grades_per_owner` graded tasks of the class within a day.

        Raises:
            foca.plugins.StoreError: The store failed before the note was
                known. The gateway then keeps the task's earlier note, if any,
                which `None` would remove.
        """
        task_id = getattr(event, "task_id", None)
        if store is None or not isinstance(task_id, str) or not task_id:
            return None
        if getattr(event, "state", None) != COMPLETE:
            return None
        return self.grader.label(
            task_id,
            getattr(event, "user_id", None),
            class_tool(getattr(event, "tool", None)),
            getattr(event, "footprint", None),
            store,
        )
