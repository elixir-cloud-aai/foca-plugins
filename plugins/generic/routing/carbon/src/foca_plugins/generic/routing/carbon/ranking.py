"""Carbon-aware ranking of backends, shared by the carbon routing plugins.

A copy of this module is in each carbon routing plugin
(`generic.routing.carbon`, `tes.routing.carbon`); the copies are identical
(`tests/test_shared_modules.py` of the repository checks it), so change
all of them together.

The ranking estimates the emissions per hour of a workload (cores and
memory) at each candidate backend with the model of Green Algorithms
(Lannelongue, Grealey and Inouye 2021, https://doi.org/10.1002/advs.202100707):

    power (W)    = cores x power per core + memory (GB) x power per GB
    energy (kWh) = power x PUE x hours / 1000
    emissions    = energy x carbon intensity of the grid (gCO2e/kWh)

and orders the backends by it, lowest first. The run time is the same at
every backend, so the ranking uses the emissions per hour. The values per
backend come from its labels in the backend list (public in the gateway's
service info) and from the admin settings: static values, e.g., yearly
averages per country; if the operator configures a provider (`live`), live
values of grid zones (`live.py`) take precedence while they are recent.

For an estimate of the savings without a second run, the ranking also
records the estimated emissions per hour at the backend that it ranks
first and at the first candidate it was given (the "default backend": the
backend that the route phase would have tried first without this step).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
import math
import random
from typing import Annotated

from foca.plugins import Backend, Context, NotApplicable, Plugin
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from .live import (
    MAX_INTENSITY,
    ZONE_PATTERN,
    LiveConfig,
    LiveIntensities,
    Zone,
    normalize_zone,
)

__all__ = [
    "MAX_INTENSITY",
    "ZONE_PATTERN",
    "CarbonConfig",
    "CarbonParams",
    "CarbonRouting",
    "Factors",
    "Workload",
    "Zone",
    "factors",
    "normalize_zone",
    "rank",
]

LABEL_ZONE = "carbon.zone"
"""Label with the grid zone of a backend, a key of `intensities`."""

LABEL_INTENSITY = "carbon.intensity"
"""Label with the carbon intensity of a backend's grid, in gCO2e/kWh."""

LABEL_PUE = "energy.pue"
"""Label with the power usage effectiveness of a backend's data centre."""

LABEL_POWER_PER_CORE = "energy.power_per_core"
"""Label with the power draw per core of a backend, in W."""

LABEL_POWER_PER_GB = "energy.power_per_gb"
"""Label with the power draw per GB of memory of a backend, in W/GB."""

MAX_PUE = 10.0
"""Largest power usage effectiveness accepted."""

MAX_POWER_PER_CORE = 1000.0
"""Largest power draw per core accepted, in W."""

MAX_POWER_PER_GB = 100.0
"""Largest power draw per GB of memory accepted, in W/GB."""

MAX_CORES = 100000.0
"""Largest number of cores of a workload."""

MAX_MEMORY_GB = 10000000.0
"""Largest memory of a workload, in GB."""

MAX_RATES = 16
"""Most rates in the annotation `rates` (FOCA's limit of annotation lists)."""

SystemRandom = random.SystemRandom
"""Source of the randomness that spreads load (an alias, so that tests
can replace it here without patching the `random` module)."""


def _refuse_bool(value: object) -> object:
    """Refuse booleans where numbers are expected.

    Pydantic would read `true` as 1 and `false` as 0; integers stay valid.

    Args:
        value: Value of a numeric setting, before validation.

    Returns:
        The value, unchanged.

    Raises:
        ValueError: The value is a boolean.
    """
    if isinstance(value, bool):
        raise ValueError("Input should be a number, not a boolean")
    return value


class CarbonConfig(BaseModel):
    """Admin settings of a carbon routing plugin.

    Attributes:
        intensities: Carbon intensity of the electricity of each grid zone
            (e.g., a country code such as `FI`, or a zone of Electricity
            Maps such as `SE-SE3`), in gCO2e/kWh, e.g., yearly averages;
            backends name their zone in the label `carbon.zone`. Zones are
            compared without regard to case.
        pue: Power usage effectiveness of backends without the label
            `energy.pue`; the default, 1.56, is the global average of the
            Uptime Institute's 2024 survey, as used by Green Algorithms.
        power_per_core: Power draw per core, in W, of backends without the
            label `energy.power_per_core`; the default, 12 W, is Green
            Algorithms' value for an unknown CPU.
        power_per_gb: Power draw per GB of memory, in W/GB, of backends
            without the label `energy.power_per_gb`; the default, 0.3725
            W/GB, is Green Algorithms' value.
        live: Live carbon intensities of grid zones, if any: while
            recent, a zone's live value takes precedence over the label
            `carbon.intensity` and `intensities` for backends in that zone.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    intensities: dict[Zone, Annotated[float, Field(ge=0, le=MAX_INTENSITY)]] = {}
    pue: float = Field(default=1.56, ge=1, le=MAX_PUE)
    power_per_core: float = Field(default=12.0, gt=0, le=MAX_POWER_PER_CORE)
    power_per_gb: float = Field(default=0.3725, ge=0, le=MAX_POWER_PER_GB)
    live: LiveConfig | None = None

    @field_validator("pue", "power_per_core", "power_per_gb", mode="before")
    @classmethod
    def _refuse_bools(cls, value: object) -> object:
        """Refuse booleans as numbers.

        Args:
            value: Value of the setting, before validation.

        Returns:
            The value, unchanged.
        """
        return _refuse_bool(value)

    @field_validator("intensities", mode="before")
    @classmethod
    def _normalize_zones(cls, value: object) -> object:
        """Upper-case and strip the zones; refuse zones listed twice.

        Args:
            value: Intensities, before validation.

        Returns:
            The intensities, with normalized zones (values of other types
            are left to the validation of the field).

        Raises:
            ValueError: Two zones are the same apart from case or spaces,
                or an intensity is a boolean.
        """
        if not isinstance(value, Mapping):
            return value
        normalized: dict[object, object] = {}
        for zone, intensity in value.items():
            key = normalize_zone(zone) if isinstance(zone, str) else zone
            if key in normalized:
                raise ValueError(f"Zone {zone!r} is listed twice")
            normalized[key] = _refuse_bool(intensity)
        return normalized


class CarbonParams(BaseModel):
    """Parameters of a carbon routing plugin in a pipeline step.

    Attributes:
        cores: Cores of the workload whose emissions are compared, if the
            request doesn't say (`generic.routing.carbon`: always).
        memory_gb: Memory of that workload, in GB, likewise.
        tolerance: Relative difference of emissions up to which backends
            count as equal (e.g., `0.1`: within 10% of the lowest of a
            group); equal backends are tried in random order, so that load
            spreads over them. `0` keeps the order of the candidates among
            backends with exactly the same emissions.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    cores: float = Field(default=1.0, gt=0, le=MAX_CORES)
    memory_gb: float = Field(default=4.0, ge=0, le=MAX_MEMORY_GB)
    tolerance: float = Field(default=0.0, ge=0, le=1)

    @field_validator("cores", "memory_gb", "tolerance", mode="before")
    @classmethod
    def _refuse_bools(cls, value: object) -> object:
        """Refuse booleans as numbers.

        Args:
            value: Value of the parameter, before validation.

        Returns:
            The value, unchanged.
        """
        return _refuse_bool(value)


@dataclass(frozen=True)
class Workload:
    """Resources of a workload whose emissions are compared.

    Attributes:
        cores: Cores.
        memory_gb: Memory, in GB.
        from_request: How many of the two values came from the request
            (the others from the parameters).
    """

    cores: float
    memory_gb: float
    from_request: int = 0


@dataclass(frozen=True)
class Factors:
    """Values of a backend that its emissions depend on.

    Attributes:
        intensity: Carbon intensity of the grid, in gCO2e/kWh.
        pue: Power usage effectiveness.
        power_per_core: Power draw per core, in W.
        power_per_gb: Power draw per GB of memory, in W/GB.
        source: Source of the carbon intensity: the name of a live
            provider (e.g., `wattnet`), `label` (`carbon.intensity`) or
            `settings` (`intensities`).
        time: Time that a live intensity refers to; `None` for static
            values.
    """

    intensity: float
    pue: float
    power_per_core: float
    power_per_gb: float
    source: str = "settings"
    time: datetime | None = None

    def rate(self, workload: Workload) -> float:
        """Estimate the emissions of a workload per hour.

        Args:
            workload: Workload.

        Returns:
            Emissions, in gCO2e per hour.
        """
        watts = (
            workload.cores * self.power_per_core
            + workload.memory_gb * self.power_per_gb
        )
        return watts * self.pue * self.intensity / 1000


Rated = tuple[float, Backend, Factors]
"""Estimated emissions per hour of a backend, the backend and its values."""


class InvalidLabel(ValueError):
    """A label of a backend has an invalid value."""


def _label(
    labels: Mapping[str, str], name: str, low: float, high: float, *, strict: bool
) -> float | None:
    """Read a numeric label.

    Args:
        labels: Labels of a backend.
        name: Name of the label.
        low: Lowest valid value.
        high: Highest valid value.
        strict: Whether `low` itself is invalid.

    Returns:
        Value, or `None` if the label is not set.

    Raises:
        InvalidLabel: The value is no finite number in range.
    """
    text = labels.get(name)
    if text is None:
        return None
    try:
        value = float(text)
    except ValueError:
        raise InvalidLabel(f"label {name!r} is not a number") from None
    if (
        not math.isfinite(value)
        or value > high
        or value < low
        or (strict and value == low)
    ):
        raise InvalidLabel(f"label {name!r} is out of range")
    return value


def factors(
    backend: Backend, config: CarbonConfig, live: LiveIntensities | None = None
) -> Factors | None:
    """Get the values of a backend that its emissions depend on.

    The carbon intensity is, in this order: the live value of the
    backend's zone (`carbon.zone`), if recent; the label
    `carbon.intensity`; the zone's value in `intensities`.

    Args:
        backend: Backend.
        config: Admin settings.
        live: Live intensities, if configured.

    Returns:
        Values, or `None` if the carbon intensity of the backend is unknown
        (no live value, neither the label `carbon.intensity` nor a zone of
        `intensities`).

    Raises:
        InvalidLabel: A label has an invalid value, also where the carbon
            intensity is unknown (so that invalid labels are reported for
            unrated backends too).
    """
    labels = backend.labels
    intensity = _label(labels, LABEL_INTENSITY, 0, MAX_INTENSITY, strict=False)
    pue = _label(labels, LABEL_PUE, 1, MAX_PUE, strict=False)
    per_core = _label(labels, LABEL_POWER_PER_CORE, 0, MAX_POWER_PER_CORE, strict=True)
    per_gb = _label(labels, LABEL_POWER_PER_GB, 0, MAX_POWER_PER_GB, strict=False)
    label_zone = labels.get(LABEL_ZONE)
    zone = None if label_zone is None else normalize_zone(label_zone)
    reading = None if live is None or zone is None else live.get(zone)
    source = "label"
    if reading is not None:
        intensity, source = reading.intensity, reading.source
    elif intensity is None:
        if zone is None:
            return None
        intensity, source = config.intensities.get(zone), "settings"
        if intensity is None:
            return None
    return Factors(
        intensity=intensity,
        pue=config.pue if pue is None else pue,
        power_per_core=config.power_per_core if per_core is None else per_core,
        power_per_gb=config.power_per_gb if per_gb is None else per_gb,
        source=source,
        time=None if reading is None else reading.time,
    )


def rank(
    candidates: Sequence[Backend],
    config: CarbonConfig,
    workload: Workload,
    tolerance: float,
    ctx: Context,
    live: LiveIntensities | None = None,
) -> list[Backend]:
    """Order backends by the estimated emissions of a workload.

    Backends with known carbon intensity come first, lowest emissions
    first; groups of backends within `tolerance` of the group's lowest are
    shuffled; ties otherwise keep the candidates' order. Backends with
    unknown intensity or invalid labels follow, in their order.

    Records the estimated emissions per hour at the backend ranked first
    (`chosen_rate_estimate`) and at the first candidate, the default
    backend (`default_rate_estimate`, `None` if its carbon intensity is
    unknown or a label of it is invalid), so that sums over requests give
    an estimate of the savings against the order of the candidates.
    Records, for the first 16 rated backends in the new order and for the
    default backend, the carbon intensity used, its source and, for live
    values, the time it refers to.

    Args:
        candidates: Candidate backends, in order.
        config: Admin settings.
        workload: Workload.
        tolerance: Relative difference up to which emissions count as equal.
        ctx: Context of the call.
        live: Live intensities, if configured.

    Returns:
        All candidates, in the new order (a new list).

    Raises:
        NotApplicable: No candidate has a known carbon intensity.
    """
    rated: list[Rated] = []
    unrated: list[Backend] = []
    invalid = 0
    default: Rated | None = None
    for position, backend in enumerate(candidates):
        try:
            found = factors(backend, config, live)
        except InvalidLabel as error:
            ctx.log.warning("Backend %r: %s", backend.id, error)
            invalid += 1
            found = None
        if found is None:
            unrated.append(backend)
        else:
            item = (found.rate(workload), backend, found)
            rated.append(item)
            if position == 0:
                default = item
    ctx.record("cores", workload.cores)
    ctx.record("memory_gb", workload.memory_gb)
    ctx.record("from_request", workload.from_request)
    ctx.record("rated", len(rated))
    ctx.record("unrated", len(unrated))
    ctx.record("invalid_labels", invalid)
    if not rated:
        raise NotApplicable("No candidate has a known carbon intensity")
    rated.sort(key=lambda item: item[0])
    ordered = _spread(rated, tolerance)
    listed = ordered[:MAX_RATES]
    ctx.record("rates", [_round(rate) for rate, _, _ in listed])
    ctx.record("intensities", [_round(found.intensity) for _, _, found in listed])
    ctx.record("intensity_sources", [found.source for _, _, found in listed])
    ctx.record("intensity_times", [_time(found.time) for _, _, found in listed])
    ctx.record("default_rate_estimate", None if default is None else _round(default[0]))
    ctx.record(
        "default_intensity_source", None if default is None else default[2].source
    )
    ctx.record(
        "default_intensity_time", None if default is None else _time(default[2].time)
    )
    ctx.record("chosen_rate_estimate", _round(ordered[0][0]))
    return [backend for _, backend, _ in ordered] + unrated


def _round(rate: float) -> float:
    """Round an estimate of emissions for the annotations.

    Args:
        rate: Emissions, in gCO2e per hour.

    Returns:
        The emissions, rounded to 3 decimals (mg per hour), the same for
        every annotation, so that equal estimates compare equal.
    """
    return round(rate, 3)


def _time(time: datetime | None) -> str | None:
    """Format the time of a live intensity for the annotations.

    Args:
        time: Time (UTC), if any.

    Returns:
        The time as an RFC 3339 timestamp in UTC (e.g.,
        `2026-12-15T10:00:00Z`), or `None`.
    """
    return None if time is None else time.strftime("%Y-%m-%dT%H:%M:%SZ")


def _spread(rated: list[Rated], tolerance: float) -> list[Rated]:
    """Shuffle groups of backends whose emissions count as equal.

    Args:
        rated: Emissions, backends and their values, lowest emissions first.
        tolerance: Relative difference up to which emissions count as equal;
            `0` changes nothing.

    Returns:
        Emissions and backends, groups shuffled (a new list).
    """
    if tolerance == 0:
        return list(rated)
    rng = SystemRandom()
    result: list[Rated] = []
    group: list[Rated] = []
    for item in rated:
        if group and item[0] > group[0][0] * (1 + tolerance):
            rng.shuffle(group)
            result.extend(group)
            group = []
        group.append(item)
    rng.shuffle(group)
    result.extend(group)
    return result


class CarbonRouting(Plugin[CarbonConfig, CarbonParams]):
    """Route to the backends with the lowest estimated emissions first.

    The base class of the carbon routing plugins: subclasses say which
    workload they compare (`workload()`), e.g., from the resources of a TES
    task.

    Attributes:
        config: Admin settings.
        live: Live intensities of the process, if configured.
    """

    Config = CarbonConfig
    Params = CarbonParams
    capabilities = frozenset({"routing-by-carbon-emissions"})
    # Listed in FOCA's plugin listing
    data_transfers = (
        "Wattnet (api.wattnet.eu, auth.wattnet.eu): the grid zones whose"
        " carbon intensity is refreshed, with the operator's API credentials;"
        " no data of requests; only if the admin configures live intensities",
    )
    # Nothing in the plugin store
    data_stored = ()

    # Set by `setup()`, from the admin settings
    config: CarbonConfig
    live: LiveIntensities | None = None

    def setup(self, config: CarbonConfig) -> None:
        """Keep the admin settings and start live intensities, if any.

        Idempotent, as it may run more than once (e.g., again in each
        worker process): a cache of earlier settings is closed first.

        Args:
            config: Validated admin settings.
        """
        self.config = config
        if self.live is not None:
            self.live.close()
        self.live = None
        if config.live is not None:
            self.live = LiveIntensities.from_config(config.live)
            self.live.start()

    def close(self) -> None:
        """Stop refreshing live intensities, if any."""
        if self.live is not None:
            self.live.close()

    def workload(self, params: CarbonParams, ctx: Context) -> Workload:
        """Get the workload whose emissions are compared.

        Args:
            params: Parameters of the call.
            ctx: Context of the call.

        Returns:
            The workload of the parameters.
        """
        return Workload(cores=params.cores, memory_gb=params.memory_gb)

    def on_route(self, candidates: Sequence[Backend], ctx: Context) -> list[Backend]:
        """Order the candidates by the estimated emissions of the workload.

        Args:
            candidates: Candidate backends, in order.
            ctx: Context of the call.

        Returns:
            All candidates, lowest estimated emissions first, then those
            without known carbon intensity (a new list).
        """
        params = _params(ctx)
        if self.live is not None:
            self.live.start()  # again after a fork; nothing if it runs
        return rank(
            candidates,
            self.config,
            self.workload(params, ctx),
            params.tolerance,
            ctx,
            self.live,
        )


def _params(ctx: Context) -> CarbonParams:
    """Get the parameters of the call, with their type.

    Args:
        ctx: Context of the call; the engine has validated its parameters
            with `CarbonParams`.

    Returns:
        Parameters.

    Raises:
        TypeError: The parameters are of another model.
    """
    if not isinstance(ctx.params, CarbonParams):
        raise TypeError(f"Unexpected parameters: {type(ctx.params).__name__}")
    return ctx.params
