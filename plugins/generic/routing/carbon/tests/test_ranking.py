"""Tests of the ranking module shared by the carbon routing plugins.

The same tests are in each carbon routing plugin, for its own copy of
`ranking.py`; only the import path differs.
"""

import logging
import random
import time
from typing import Any

from foca.plugins import Backend, Context, NotApplicable, Principal
from foca.plugins.testing import make_backend
from pydantic import BaseModel, ValidationError
import pytest

from foca_plugins.generic.routing.carbon import ranking
from foca_plugins.generic.routing.carbon.ranking import (
    CarbonConfig,
    CarbonParams,
    CarbonRouting,
    Factors,
    Workload,
    factors,
    rank,
)

PLUGIN_ID = "test.routing.carbon"
CONFIG = CarbonConfig(intensities={"FI": 75.71, "CZ": 480.57, "DE": 333.77})


def backend(name: str, **labels: str) -> Backend:
    """Build a backend with labels.

    Args:
        name: Name of the backend (its host).
        **labels: Labels, with `_` for `.` in their names (`carbon_zone`
            for `carbon.zone`, `energy_pue` for `energy.pue`).

    Returns:
        Backend.
    """
    named = {key.replace("_", ".", 1): value for key, value in labels.items()}
    return make_backend(name, labels=named)


def make_context(params: BaseModel | None = None) -> Context:
    """Build the context of a hook call.

    Args:
        params: Parameters; defaults to `CarbonParams()`.

    Returns:
        Context.
    """
    return Context(
        api="tes",
        plugin_id=PLUGIN_ID,
        principal=Principal(subject="alice"),
        params=CarbonParams() if params is None else params,
        original={"name": "task"},
        deadline=time.monotonic() + 10,
        state={},
        request_id="r1",
    )


def test_config_defaults() -> None:
    """The defaults are those of Green Algorithms, with no intensities."""
    config = CarbonConfig()
    assert config.intensities == {}
    assert (config.pue, config.power_per_core, config.power_per_gb) == (
        1.56,
        12.0,
        0.3725,
    )
    params = CarbonParams()
    assert (params.cores, params.memory_gb, params.tolerance) == (1.0, 4.0, 0.0)


def test_config_normalizes_zones() -> None:
    """Zones are upper-cased and stripped."""
    config = CarbonConfig.model_validate({"intensities": {" fi ": 1, "se-SE3": 2}})
    assert config.intensities == {"FI": 1.0, "SE-SE3": 2.0}


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (CarbonConfig, {"other": 1}),
        (CarbonConfig, {"intensities": {"FI": -1}}),
        (CarbonConfig, {"intensities": {"FI": 5001}}),
        (CarbonConfig, {"intensities": {"F I": 1}}),
        (CarbonConfig, {"intensities": {"": 1}}),
        (CarbonConfig, {"intensities": {"fi": 1, "FI": 2}}),
        (CarbonConfig, {"intensities": {"FI": "high"}}),
        (CarbonConfig, {"intensities": {1: 5}}),
        (CarbonConfig, {"pue": 0.9}),
        (CarbonConfig, {"power_per_core": 0}),
        (CarbonConfig, {"power_per_gb": -1}),
        (CarbonParams, {"other": 1}),
        (CarbonParams, {"cores": 0}),
        (CarbonParams, {"memory_gb": -1}),
        (CarbonParams, {"tolerance": 1.5}),
        (CarbonConfig, {"intensities": {"FI": float("nan")}}),
        (CarbonConfig, {"pue": float("nan")}),
        (CarbonConfig, {"power_per_core": float("inf")}),
        (CarbonConfig, {"power_per_gb": float("nan")}),
        (CarbonParams, {"cores": float("nan")}),
        (CarbonParams, {"memory_gb": float("nan")}),
        (CarbonParams, {"tolerance": float("nan")}),
        (CarbonParams, {"tolerance": "nan"}),
        (CarbonConfig, {"intensities": {"FI": False}}),
        (CarbonConfig, {"pue": True}),
        (CarbonConfig, {"power_per_core": True}),
        (CarbonConfig, {"power_per_gb": False}),
        (CarbonParams, {"cores": True}),
        (CarbonParams, {"memory_gb": False}),
        (CarbonParams, {"tolerance": True}),
    ],
)
def test_settings_are_validated(model: type[BaseModel], data: dict[str, Any]) -> None:
    """Invalid or unknown settings are refused.

    Args:
        model: Settings model.
        data: Invalid settings.
    """
    with pytest.raises(ValidationError):
        model.model_validate(data)


def test_settings_accept_integers() -> None:
    """Integers count as numbers, unlike booleans."""
    assert CarbonConfig.model_validate(
        {"intensities": {"FI": 76}, "pue": 1, "power_per_core": 10}
    ) == CarbonConfig(intensities={"FI": 76.0}, pue=1.0, power_per_core=10.0)
    assert CarbonParams.model_validate({"cores": 2, "tolerance": 0}) == CarbonParams(
        cores=2.0, tolerance=0.0
    )


def test_unique_zones_passes_other_values_to_validation() -> None:
    """Values that are no mapping are left to the field's validation."""
    with pytest.raises(ValidationError):
        CarbonConfig.model_validate({"intensities": ["FI"]})


def test_factors_rate() -> None:
    """The rate follows Green Algorithms' model, per hour."""
    found = Factors(intensity=100, pue=1.5, power_per_core=10, power_per_gb=0.5)
    # (2 x 10 + 4 x 0.5) W x 1.5 x 100 g/kWh / 1000 = 3.3 g/h
    assert found.rate(Workload(cores=2, memory_gb=4)) == pytest.approx(3.3)


def test_factors_from_zone_and_defaults() -> None:
    """A zone label takes the intensity of the table, defaults the rest."""
    assert factors(backend("a", carbon_zone=" fi"), CONFIG) == Factors(
        intensity=75.71, pue=1.56, power_per_core=12.0, power_per_gb=0.3725
    )


def test_factors_from_labels() -> None:
    """Labels override the table and the defaults."""
    found = factors(
        backend(
            "a",
            carbon_zone="CZ",
            carbon_intensity="20",
            energy_pue="1.1",
            energy_power_per_core="5",
            energy_power_per_gb="0",
        ),
        CONFIG,
    )
    assert found == Factors(intensity=20, pue=1.1, power_per_core=5, power_per_gb=0)


@pytest.mark.parametrize(
    "labels",
    [
        {},
        {"carbon_zone": "XX"},
        {"energy_pue": "1.2"},
        {"carbon_zone": "XX", "energy_power_per_core": "5"},
    ],
)
def test_factors_unknown_intensity(labels: dict[str, str]) -> None:
    """Without intensity label or a known zone, the intensity is unknown.

    Args:
        labels: Labels of the backend.
    """
    assert factors(backend("a", **labels), CONFIG) is None


@pytest.mark.parametrize(
    "labels",
    [
        {"carbon_intensity": "high"},
        {"carbon_intensity": "nan"},
        {"carbon_intensity": "-1"},
        {"carbon_intensity": "5001"},
        {"carbon_zone": "FI", "energy_pue": "0.5"},
        {"carbon_zone": "FI", "energy_pue": "inf"},
        {"carbon_zone": "FI", "energy_power_per_core": "0"},
        {"carbon_zone": "FI", "energy_power_per_gb": "101"},
        {"energy_pue": "0.5"},
        {"carbon_zone": "XX", "energy_power_per_core": "0"},
        {"energy_power_per_gb": "x"},
    ],
)
def test_factors_refuse_invalid_labels(labels: dict[str, str]) -> None:
    """Labels that are no finite numbers in range are invalid.

    Energy labels are checked also where the intensity is unknown, so that
    invalid ones are reported for unrated backends too.

    Args:
        labels: Labels of the backend.
    """
    with pytest.raises(ranking.InvalidLabel):
        factors(backend("a", **labels), CONFIG)


def test_rank_orders_by_rate_then_unrated() -> None:
    """Lowest emissions first; unknown and invalid ones follow in order."""
    candidates = [
        backend("unknown"),
        backend("cz", carbon_zone="CZ"),
        backend("invalid", carbon_intensity="x"),
        backend("fi", carbon_zone="FI"),
        backend("de", carbon_zone="DE"),
    ]
    ctx = make_context()
    result = rank(candidates, CONFIG, Workload(cores=1, memory_gb=4), 0, ctx)
    assert [b.id for b in result] == [
        candidates[3].id,
        candidates[4].id,
        candidates[1].id,
        candidates[0].id,
        candidates[2].id,
    ]
    watts = 12 + 4 * 0.3725
    assert ctx.annotations == {
        "cores": 1,
        "memory_gb": 4,
        "from_request": 0,
        "rated": 3,
        "unrated": 2,
        "invalid_labels": 1,
        "rates": [
            round(watts * 1.56 * intensity / 1000, 3)
            for intensity in (75.71, 333.77, 480.57)
        ],
        # the first candidate, the default backend, has no known intensity
        "default_rate_estimate": None,
        "chosen_rate_estimate": round(watts * 1.56 * 75.71 / 1000, 3),
    }


def test_rank_estimates_default_and_chosen_backend() -> None:
    """The estimates at the first candidate and the first ranked differ."""
    candidates = [
        backend("cz", carbon_zone="CZ"),
        backend("de", carbon_zone="DE"),
        backend("fi", carbon_zone="FI"),
    ]
    ctx = make_context()
    result = rank(candidates, CONFIG, Workload(cores=1, memory_gb=0), 0, ctx)
    assert result == [candidates[2], candidates[1], candidates[0]]
    rates = ctx.annotations["rates"]
    assert ctx.annotations["default_rate_estimate"] == rates[2]
    assert ctx.annotations["default_rate_estimate"] == round(
        12 * 1.56 * 480.57 / 1000, 3
    )
    assert ctx.annotations["chosen_rate_estimate"] == rates[0]
    # on failover to the second backend, its estimate is at its position
    assert rates[1] == round(12 * 1.56 * 333.77 / 1000, 3)


def test_rank_estimates_no_saving_if_default_ranks_first() -> None:
    """Both estimates are the same if the first candidate stays first."""
    candidates = [backend("fi", carbon_zone="FI"), backend("cz", carbon_zone="CZ")]
    ctx = make_context()
    result = rank(candidates, CONFIG, Workload(cores=1, memory_gb=4), 0, ctx)
    assert result == candidates
    annotations = ctx.annotations
    assert annotations["default_rate_estimate"] == annotations["chosen_rate_estimate"]


def test_rank_default_estimate_unknown_for_invalid_labels() -> None:
    """A first candidate with an invalid label has no default estimate."""
    candidates = [
        backend("bad", carbon_zone="FI", energy_pue="0.5"),
        backend("cz", carbon_zone="CZ"),
    ]
    ctx = make_context()
    assert rank(candidates, CONFIG, Workload(cores=1, memory_gb=4), 0, ctx) == [
        candidates[1],
        candidates[0],
    ]
    assert ctx.annotations["default_rate_estimate"] is None
    assert ctx.annotations["chosen_rate_estimate"] == ctx.annotations["rates"][0]


def test_rank_logs_invalid_labels(caplog: pytest.LogCaptureFixture) -> None:
    """An invalid label is logged with the backend, not its value.

    Args:
        caplog: Pytest fixture.
    """
    with caplog.at_level(logging.WARNING):
        rank(
            [backend("a", carbon_intensity="secret"), backend("b", carbon_zone="FI")],
            CONFIG,
            Workload(cores=1, memory_gb=0),
            0,
            make_context(),
        )
    assert "carbon.intensity" in caplog.text
    assert "secret" not in caplog.text


def test_rank_counts_invalid_labels_of_unrated_backends() -> None:
    """An invalid energy label counts also where the intensity is unknown."""
    candidates = [backend("bad", energy_pue="0.5"), backend("fi", carbon_zone="FI")]
    ctx = make_context()
    result = rank(candidates, CONFIG, Workload(cores=1, memory_gb=4), 0, ctx)
    assert [b.id for b in result] == [candidates[1].id, candidates[0].id]
    assert (ctx.annotations["unrated"], ctx.annotations["invalid_labels"]) == (1, 1)


def test_rank_efficiency_can_beat_intensity() -> None:
    """A more efficient backend on a dirtier grid can rank first."""
    dirty = backend("dirty", carbon_intensity="200", energy_power_per_core="1")
    clean = backend("clean", carbon_intensity="100", energy_power_per_core="10")
    result = rank(
        [clean, dirty], CONFIG, Workload(cores=8, memory_gb=0), 0, make_context()
    )
    assert result == [dirty, clean]


def test_rank_keeps_order_of_ties() -> None:
    """Equal emissions keep the candidates' order without tolerance."""
    candidates = [backend(name, carbon_zone="FI") for name in "abc"]
    assert (
        rank(candidates, CONFIG, Workload(cores=1, memory_gb=1), 0, make_context())
        == candidates
    )


def test_rank_without_rated_backends_does_not_apply() -> None:
    """No candidate with known intensity: the next alternative routes."""
    ctx = make_context()
    with pytest.raises(NotApplicable):
        rank([backend("a")], CONFIG, Workload(cores=1, memory_gb=1), 0, ctx)
    assert ctx.annotations["rated"] == 0
    for key in ("rates", "default_rate_estimate", "chosen_rate_estimate"):
        assert key not in ctx.annotations


def test_rank_caps_rates_annotation() -> None:
    """At most 16 rates are recorded."""
    candidates = [backend(f"h{i}", carbon_intensity=str(i)) for i in range(20)]
    ctx = make_context()
    result = rank(candidates, CONFIG, Workload(cores=1, memory_gb=0), 0, ctx)
    assert result == candidates
    assert len(ctx.annotations["rates"]) == 16


def test_rank_default_estimate_beyond_rates_annotation() -> None:
    """The default estimate is recorded also if it ranks 17th or later."""
    candidates = [backend(f"h{i}", carbon_intensity=str(20 - i)) for i in range(20)]
    ctx = make_context()
    result = rank(candidates, CONFIG, Workload(cores=1, memory_gb=0), 0, ctx)
    assert result[-1] == candidates[0]
    assert ctx.annotations["default_rate_estimate"] == round(12 * 1.56 * 20 / 1000, 3)
    assert ctx.annotations["chosen_rate_estimate"] == round(12 * 1.56 * 1 / 1000, 3)


def test_rank_spreads_within_tolerance(monkeypatch: pytest.MonkeyPatch) -> None:
    """Groups within the tolerance of their lowest are shuffled.

    Args:
        monkeypatch: Pytest fixture.
    """
    groups: list[list[str]] = []

    def reverse(self: random.Random, items: list[Any]) -> None:
        groups.append([item[1].id for item in items])
        items.reverse()

    monkeypatch.setattr(random.SystemRandom, "shuffle", reverse)
    candidates = [
        backend("a", carbon_intensity="100"),
        backend("b", carbon_intensity="105"),
        backend("c", carbon_intensity="111"),
        backend("d", carbon_intensity="120"),
    ]
    ctx = make_context()
    result = rank(candidates, CONFIG, Workload(cores=1, memory_gb=0), 0.1, ctx)
    # 100 and 105 within 10% of 100; 111 starts a group, 120 within 10% of it
    assert groups == [["a", "b"], ["c", "d"]]
    assert result == [candidates[1], candidates[0], candidates[3], candidates[2]]
    # the chosen backend is the first after shuffling ("b"), the default "a"
    assert (
        ctx.annotations["default_rate_estimate"],
        ctx.annotations["chosen_rate_estimate"],
    ) == (round(12 * 1.56 * 100 / 1000, 3), round(12 * 1.56 * 105 / 1000, 3))


def test_plugin_base_ranks_parameter_workload() -> None:
    """The base class compares the workload of the parameters."""
    plugin = CarbonRouting(PLUGIN_ID, CONFIG)
    params = CarbonParams(cores=2, memory_gb=8)
    ctx = make_context(params)
    assert plugin.workload(params, ctx) == Workload(cores=2, memory_gb=8)
    fi, cz = backend("fi", carbon_zone="FI"), backend("cz", carbon_zone="CZ")
    assert plugin.on_route([cz, fi], ctx) == [fi, cz]
    assert ctx.annotations["cores"] == 2


def test_plugin_refuses_other_params() -> None:
    """Parameters of another model are a programming error."""
    plugin = CarbonRouting(PLUGIN_ID, CONFIG)
    with pytest.raises(TypeError, match="Unexpected parameters"):
        plugin.on_route([], make_context(CarbonConfig()))
