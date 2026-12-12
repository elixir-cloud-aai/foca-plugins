"""Plugin `tes.routing.carbon`: route TES tasks to the lowest-carbon backends.

Orders the candidate backends by the estimated emissions of each task at
each of them: the task's requested cores and memory (`resources.cpu_cores`,
`resources.ram_gb`, as the client submitted them), the carbon intensity of
the backend's grid, its data centre's power usage effectiveness (PUE) and
its power draw per core and per GB of memory, from the backend list's
labels and the admin settings (static values, e.g., yearly averages per
country). The TES variant of `generic.routing.carbon`, with the same
settings and ranking (`ranking.py`, a copy shared by both).

The plugin API is documented in FOCA's `docs/plugins.md`
(https://foca.readthedocs.io/en/latest/plugins/).
"""

from collections.abc import Mapping
import math

from foca.plugins import Context

from foca_plugins.tes.routing.carbon.ranking import (
    MAX_CORES,
    MAX_MEMORY_GB,
    CarbonConfig,
    CarbonParams,
    CarbonRouting,
    Workload,
)

__all__ = ["Carbon", "CarbonConfig", "CarbonParams", "Workload"]


class Carbon(CarbonRouting):
    """Route TES tasks to the backends with the lowest estimated emissions."""

    apis = frozenset({"tes"})
    maturity = "experimental"
    description = (
        "Orders the candidate TES backends by the estimated emissions of each"
        " task (its requested cores and memory): grid carbon intensity x PUE x"
        " power draw, from the backends' labels and static admin settings;"
        " backends of unknown carbon intensity follow in their order."
    )

    def workload(self, params: CarbonParams, ctx: Context) -> Workload:
        """Get the requested cores and memory of the task.

        Values that are missing, of another type or out of range (also 0
        cores) are replaced by those of the parameters: a request that
        isn't valid says nothing about the workload, so it isn't clamped
        either. Cores may be whole-number floats (e.g., `8.0`), as JSON
        doesn't tell them from integers.

        Args:
            params: Parameters of the call.
            ctx: Context of the call; `ctx.original` is the task as the
                client submitted it.

        Returns:
            Workload of the task.
        """
        task = ctx.original if isinstance(ctx.original, Mapping) else {}
        resources = task.get("resources")
        if not isinstance(resources, Mapping):
            resources = {}
        cores = _number(resources.get("cpu_cores"), MAX_CORES, integer=True)
        memory = _number(resources.get("ram_gb"), MAX_MEMORY_GB, integer=False)
        if cores == 0:
            cores = None
        return Workload(
            cores=params.cores if cores is None else cores,
            memory_gb=params.memory_gb if memory is None else memory,
            from_request=(cores is not None) + (memory is not None),
        )


def _number(value: object, high: float, *, integer: bool) -> float | None:
    """Read a resource value of a task.

    Args:
        value: Value, as submitted.
        high: Highest valid value (the lowest is 0).
        integer: Whether the value must be a whole number (TES
            `cpu_cores`); whole-number floats count.

    Returns:
        Value, or `None` if it is missing, of another type, not finite or
        out of range.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if not 0 <= value <= high:  # before `float()`, which may overflow
            return None
        number = float(value)
    elif isinstance(value, float) and (not integer or value.is_integer()):
        number = value
    else:
        return None
    if not math.isfinite(number) or not 0 <= number <= high:
        return None
    return number
