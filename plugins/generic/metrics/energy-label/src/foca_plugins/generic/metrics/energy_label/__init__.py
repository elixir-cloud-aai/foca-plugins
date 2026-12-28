"""Plugin `generic.metrics.energy-label`: grade the energy of finished tasks.

Grades each finished task, for its owner, against earlier tasks of the same
tool: the energy it requested (before PUE and grid) and the CO2e that this
became where it ran, both from the gateway's allocation-based footprint of
the task, each as one of seven grades, A (lowest) to G (highest), with the
number of peers (cf.
:py:mod:`foca_plugins.generic.metrics.energy_label.grading`). For gateways
of any API whose finished tasks (or runs) have a recorded footprint and
tool; for TES gateways, `tes.metrics.energy-label` has the classes of TES
tasks.

The plugin works on the gateway hook `on_task_finished(event, store)`, which
proTES calls once the usage record of a finished task is written, and
answers with a note for the task's usage record. It needs these attributes
of the event: `task_id`, `user_id`, `tool` (`identifiers`, `version`) and
`footprint` (`estimate`, `energy_kwh`, `g_co2e`, `parameters.pue`). proTES
passes `tool` and keeps the answer from the release with
elixir-cloud-aai/proTES#639 on (not released yet); before, the plugin gives
no notes. In request pipelines, it does nothing.

The plugin API is documented in FOCA's `docs/plugins.md`
(https://foca.readthedocs.io/en/latest/plugins/).
"""

from typing import Any

from foca.plugins import Context, InboundRequest, Plugin, Store
from pydantic import BaseModel, ConfigDict

from foca_plugins.generic.metrics.energy_label.grading import (
    EnergyGrader,
    GradingConfig,
)

__all__ = ["EnergyLabel", "EnergyLabelConfig", "EnergyLabelParams"]


class EnergyLabelConfig(GradingConfig):
    """Admin settings (`plugins.available."generic.metrics.energy-label".config`).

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


class EnergyLabel(Plugin[EnergyLabelConfig, EnergyLabelParams]):
    """Grade the requested energy and CO2e of finished tasks.

    Attributes:
        grader: Grader with the admin settings.
    """

    Config = EnergyLabelConfig
    Params = EnergyLabelParams
    apis = frozenset({"*"})
    maturity = "experimental"
    description = (
        "Grades each finished task, for its owner, against earlier tasks of"
        " the same tool: the energy it requested (before PUE and grid) and"
        " its CO2e, from the gateway's allocation-based footprint, A (lowest)"
        " to G (highest); on the gateway's hook for finished tasks, not in"
        " request pipelines."
    )
    data_stored = (
        "Per class (tool and version): the requested energy and CO2e, in steps of"
        " a factor of about 1.4, of its last 'window' finished tasks, at most"
        " 'max_peers_per_owner' per"
        " owner, each with a short tag of a hash of its"
        " owner (keyed only with the store's key secret), without task"
        " identifiers; for up to the store's"
        " 'max_ttl' after the class's last task",
        "Per finished task, by a hash of its identifier: its note (grades,"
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
        """Grade a finished task, and keep it as a peer of later tasks.

        Args:
            event: Finished task, as the gateway passes it (e.g., proTES'
                `TaskFinished`), with `task_id`, `user_id`, `tool` and
                `footprint`.
            store: The plugin's store; `None` if the gateway passes none.

        Returns:
            The note for the task's usage record (cf.
            :py:meth:`EnergyGrader.label`); `None` without store, without
            class or footprint, with too few earlier tasks, or if the class
            is new to the store and the task's owner may add no more
            (`max_classes_per_owner`), or if the owner had
            `max_grades_per_owner` graded tasks of the class within a day.

        Raises:
            foca.plugins.StoreError: The store failed before the note was
                known. The gateway then keeps the task's earlier note, if any,
                which `None` would remove.
        """
        task_id = getattr(event, "task_id", None)
        if store is None or not isinstance(task_id, str) or not task_id:
            return None
        return self.grader.label(
            task_id,
            getattr(event, "user_id", None),
            getattr(event, "tool", None),
            getattr(event, "footprint", None),
            store,
        )
