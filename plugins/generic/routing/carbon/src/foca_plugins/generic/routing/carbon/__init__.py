"""Plugin `generic.routing.carbon`: route to the lowest-carbon backends first.

Orders the candidate backends by the estimated emissions of a reference
workload (cores and memory, from the step's parameters) at each of them:
the carbon intensity of the backend's grid, its data centre's power usage
effectiveness (PUE) and its power draw per core and per GB of memory, from
the backend list's labels and the admin settings (static values, e.g.,
yearly averages per country). For requests of any API; the TES variant
`tes.routing.carbon` takes the workload from each task's resources.

The plugin API is documented in FOCA's `docs/plugins.md`
(https://foca.readthedocs.io/en/latest/plugins/).
"""

from foca_plugins.generic.routing.carbon.ranking import (
    CarbonConfig,
    CarbonParams,
    CarbonRouting,
    Workload,
)

__all__ = ["Carbon", "CarbonConfig", "CarbonParams", "Workload"]


class Carbon(CarbonRouting):
    """Route to the backends with the lowest estimated emissions first."""

    apis = frozenset({"*"})
    maturity = "experimental"
    description = (
        "Orders the candidate backends by the estimated emissions of a"
        " reference workload (cores and memory of the step's parameters):"
        " grid carbon intensity x PUE x power draw, from the backends' labels"
        " and static admin settings; backends of unknown carbon intensity"
        " follow in their order."
    )
