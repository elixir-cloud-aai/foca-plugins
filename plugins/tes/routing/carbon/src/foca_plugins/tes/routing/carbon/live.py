"""Live carbon intensity of grid zones, shared by the carbon routing plugins.

A copy of this module is in each carbon routing plugin
(`generic.routing.carbon`, `tes.routing.carbon`); the copies are identical
(`tests/test_shared_modules.py` of the repository checks it), so change
all of them together.

A provider fetches the current carbon intensity of a grid zone from a data
source; the first is Wattnet (https://wattnet.eu). `LiveIntensities`
refreshes the configured zones in a daemon thread of each process and
keeps the newest value of each zone in memory: routing reads that cache
only and never waits on the network. The interface (`Provider`,
`Reading`, `LiveIntensities`) knows nothing about routing, so that other
components (e.g., footprint reports of a gateway) can use it, and other
sources (e.g., ENTSO-E) can be added.

Credentials come from environment variables or files (e.g., a mounted
Kubernetes Secret), never from the settings, and are never logged.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import logging
import os
from pathlib import Path
import random
import threading
import time
from typing import Annotated, Any, Literal, Protocol
from urllib.parse import urlencode
import weakref

from foca.utils.http import GuardedClient, HttpError, HttpResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

logger = logging.getLogger(__name__)

MAX_INTENSITY = 5000.0
"""Largest carbon intensity accepted, in gCO2e/kWh."""

ZONE_PATTERN = r"^[A-Z0-9][A-Z0-9_-]{0,31}$"
"""Pattern of grid zones (after upper-casing), e.g., `FI` or `SE3`."""

Zone = Annotated[str, StringConstraints(pattern=ZONE_PATTERN)]

MAX_ZONES = 32
"""Most zones that a process refreshes."""

MAX_RETRY_AFTER = 3600.0
"""Longest wait that a provider's `Retry-After` may ask for, in seconds."""

BACKOFF_BASE = 60.0
"""Wait after the first failed refresh round, in seconds; it doubles with
each further failed round, up to the refresh interval."""

TOKEN_MARGIN = 60.0
"""Seconds before its expiry that an access token is renewed."""

CLOCK_MARGIN = 60.0
"""Seconds before now that a query ends: Wattnet's Free level refuses times
in the future, so this allows for a clock that is a little ahead."""

START_DELAY = (1.0, 5.0)
"""Range of the random wait before the first refresh of a process, in
seconds: a process that only checks its plugins and closes them sends
nothing, and processes that start together don't ask all at once."""

JITTER = 0.1
"""Largest random share added to the wait between refreshes."""

DATA_AGE = 3600.0
"""Least age to expect of the newest data, in seconds: ENTSO-E's are due
within an hour after each period."""

ENV_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]{0,127}$"
"""Pattern of the names of environment variables."""

EnvName = Annotated[str, StringConstraints(pattern=ENV_NAME_PATTERN)]

HttpsUrl = Annotated[str, StringConstraints(pattern=r"^https://[^\s]+$")]


def normalize_zone(zone: str) -> str:
    """Normalize a grid zone for comparison.

    Args:
        zone: Grid zone, as written in the settings or a label.

    Returns:
        The zone, stripped and upper-cased.
    """
    return zone.strip().upper()


def refuse_bool(value: object) -> object:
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


@dataclass(frozen=True)
class Reading:
    """Carbon intensity of a grid zone at a time.

    Attributes:
        intensity: Carbon intensity, in gCO2e/kWh.
        time: Time that the value refers to (UTC; for Wattnet, the start of
            a 15-minute interval), not when it was fetched.
        source: Name of the provider, e.g., `wattnet`.
    """

    intensity: float
    time: datetime
    source: str


class ProviderError(Exception):
    """A provider couldn't get a value.

    Attributes:
        retry_after: Seconds to wait before the next request, if the
            provider asked for it (e.g., `Retry-After` of a `429`).
        stop: Whether the error concerns all zones (e.g., a rate limit or
            bad credentials), so that asking for others now is pointless.
    """

    def __init__(
        self, message: str, retry_after: float | None = None, *, stop: bool = False
    ) -> None:
        """Create the error.

        Args:
            message: Description, without credentials.
            retry_after: Seconds to wait before the next request, if known;
                implies `stop`.
            stop: Whether the error concerns all zones.
        """
        super().__init__(message)
        self.retry_after = retry_after
        self.stop = stop or retry_after is not None


class Provider(Protocol):
    """Source of live carbon intensities.

    Attributes:
        name: Name of the source, recorded with each value.
    """

    name: str

    def fetch(self, zone: str) -> Reading:
        """Get the newest carbon intensity of a zone; may block.

        Args:
            zone: Normalized grid zone.

        Returns:
            Newest value.

        Raises:
            ProviderError: No value could be got.
        """
        ...  # pragma: no cover

    def close(self) -> None:
        """Release resources."""
        ...  # pragma: no cover


class WattnetConfig(BaseModel):
    """Settings of the Wattnet provider.

    Attributes:
        api_url: Base URL of the Wattnet API (version 1).
        token_url: Token endpoint of Wattnet's OAuth 2.0 server (client
            credentials grant).
        scope: Scope of the carbon footprint: `life-cycle` (Wattnet's
            default) or `operational` (direct emissions only).
        client_id_env: Environment variable with the client ID.
        client_secret_env: Environment variable with the client secret.
        client_id_file: File with the client ID (e.g., of a mounted
            Secret); takes precedence over `client_id_env`.
        client_secret_file: File with the client secret; takes precedence
            over `client_secret_env`.
        timeout: Seconds per request.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    api_url: HttpsUrl = "https://api.wattnet.eu/v1"
    # A URL, not a password
    token_url: HttpsUrl = (
        "https://auth.wattnet.eu/realms/wattnet/protocol/openid-connect/token"  # noqa: S105
    )
    scope: Literal["life-cycle", "operational"] = "life-cycle"
    client_id_env: EnvName = "WATTNET_CLIENT_ID"
    # The name of the variable, not its value
    client_secret_env: EnvName = "WATTNET_CLIENT_SECRET"  # noqa: S105
    client_id_file: str | None = Field(default=None, min_length=1)
    client_secret_file: str | None = Field(default=None, min_length=1)
    timeout: float = Field(default=10.0, gt=0, le=60)

    _no_bool = field_validator("timeout", mode="before")(refuse_bool)


class LiveConfig(BaseModel):
    """Settings of live carbon intensities.

    Attributes:
        provider: Source of the values.
        zones: Grid zones to refresh, as named in the backends' label
            `carbon.zone` (compared without regard to case), and as the
            provider names them (Wattnet: e.g., `FI`, `SE3`).
        refresh_interval: Seconds between refreshes of all zones (Wattnet's
            data come in 15-minute steps).
        max_age: Seconds after the time that a value refers to up to which
            it is used; older values give way to the static ones. At
            least 1.1 times `refresh_interval` plus 1 hour (`DATA_AGE`) plus
            `request_interval` per zone after the first, so that a value
            lasts until the next refresh.
        request_interval: Least seconds between two requests of a refresh,
            to stay below the provider's rate limits.
        wattnet: Settings of the Wattnet provider.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    provider: Literal["wattnet"] = "wattnet"
    zones: list[Zone] = Field(min_length=1, max_length=MAX_ZONES)
    refresh_interval: float = Field(default=900.0, ge=60, le=86400)
    max_age: float = Field(default=10800.0, ge=2 * DATA_AGE, le=86400)
    request_interval: float = Field(default=1.0, ge=0, le=60)
    wattnet: WattnetConfig = WattnetConfig()

    _no_bool = field_validator(
        "refresh_interval", "max_age", "request_interval", mode="before"
    )(refuse_bool)

    @field_validator("zones", mode="before")
    @classmethod
    def _normalize_zones(cls, value: object) -> object:
        """Upper-case and strip the zones; refuse zones listed twice.

        Args:
            value: Zones, before validation.

        Returns:
            The normalized zones (values of other types are left to the
            validation of the field).

        Raises:
            ValueError: Two zones are the same apart from case or spaces.
        """
        if not isinstance(value, list):
            return value
        normalized = [
            normalize_zone(zone) if isinstance(zone, str) else zone for zone in value
        ]
        if len(set(map(repr, normalized))) < len(normalized):
            raise ValueError("A zone is listed twice")
        return normalized

    @model_validator(mode="after")
    def _check_ages(self) -> "LiveConfig":
        """Refuse values that expire before the next refresh.

        Returns:
            The settings.

        Raises:
            ValueError: `max_age` is too short for `refresh_interval`.
        """
        sweep = (len(self.zones) - 1) * self.request_interval
        least = self.refresh_interval * (1 + JITTER) + DATA_AGE + sweep
        if self.max_age < least:
            raise ValueError(
                f"max_age must be at least {least:g} with these zones and intervals"
            )
        return self


def read_credential(env: str, file: str | None) -> str | None:
    """Read a credential from a file or an environment variable.

    Args:
        env: Name of the environment variable.
        file: Path of the file, if any; takes precedence.

    Returns:
        The credential, stripped, or `None` if it is not set or empty, or
        the file can't be read (logged without its content).
    """
    if file is not None:
        try:
            value = Path(file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            # the path and the type of the error only, never the content
            logger.warning("Can't read %r: %s", file, type(error).__name__)
            return None
    else:
        value = os.environ.get(env, "")
    return value.strip() or None


def _retry_after(response: HttpResponse, now: float) -> float | None:
    """Get the seconds that a response asks to wait.

    Args:
        response: Response.
        now: Current time (POSIX time), for HTTP dates.

    Returns:
        Seconds of `Retry-After` (a number or an HTTP date), from 0 to
        `MAX_RETRY_AFTER`, or `None` if there is none or it is invalid.
    """
    text = response.headers.get("retry-after", "").strip()
    if text.isascii() and text.isdigit():
        return min(float(text), MAX_RETRY_AFTER)
    try:
        at = parsedate_to_datetime(text)
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)  # HTTP dates are in GMT
        return min(max(at.timestamp() - now, 0.0), MAX_RETRY_AFTER)
    except (ValueError, OverflowError):
        return None


def _parse_time(text: object) -> datetime | None:
    """Parse a timestamp of Wattnet.

    Args:
        text: Timestamp, e.g., `2026-07-13T00:15:00Z`.

    Returns:
        The time in UTC, or `None` if it is no timestamp with time zone.
    """
    if not isinstance(text, str):
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return None if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _intensity(value: object) -> float | None:
    """Check a carbon intensity of Wattnet.

    Args:
        value: Value, as in the response.

    Returns:
        The value, or `None` if it is no finite number from 0 to
        `MAX_INTENSITY`.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    # Compared before the conversion, which fails for huge integers
    return float(value) if 0 <= value <= MAX_INTENSITY else None


def parse_footprints(body: Any, zone: str, scope: str, end: datetime) -> Reading:
    """Get the newest carbon intensity from an answer of `GET /footprints`.

    Points of series with `zone_status` `missing` are left out: their values
    are forecasts, not data. Points of `preview` series (some inputs
    estimated) count. Malformed entries and points after `end` are skipped.

    Args:
        body: Parsed JSON of the answer.
        zone: Zone asked for.
        scope: Scope asked for.
        end: End of the time range asked for.

    Returns:
        Newest value.

    Raises:
        ProviderError: The answer has no valid value for the zone.
    """
    newest: tuple[datetime, float] | None = None
    footprints = body if isinstance(body, list) else []
    for footprint in footprints:
        if not isinstance(footprint, dict) or not (
            footprint.get("footprint_type") == "carbon"
            and footprint.get("unit") == "gCO2/kWh"
            and footprint.get("scope") == scope
            and isinstance(footprint.get("zone"), str)
            and normalize_zone(footprint["zone"]) == zone
        ):
            continue
        series_list = footprint.get("series")
        for series in series_list if isinstance(series_list, list) else []:
            # A tuple, as the status may be unhashable in a malformed answer
            if not isinstance(series, dict) or series.get("zone_status") not in (
                "complete",
                "preview",
            ):
                continue
            points = series.get("points")
            for point in points if isinstance(points, list) else []:
                if not isinstance(point, dict):
                    continue
                at = _parse_time(point.get("timestamp"))
                value = _intensity(point.get("value"))
                if (
                    at is not None
                    and at <= end
                    and value is not None
                    and (newest is None or at > newest[0])
                ):
                    newest = (at, value)
    if newest is None:
        raise ProviderError(f"No current carbon intensity of zone {zone}")
    return Reading(intensity=newest[1], time=newest[0], source=WattnetProvider.name)


class WattnetProvider:
    """Carbon intensities from the Wattnet API.

    Gets an access token with the OAuth 2.0 client credentials grant and
    reuses it until shortly before it expires; asks `GET /footprints` for
    the carbon footprint of one zone at a time (as the Free level allows).

    It asks for a time range, not for the latest interval (the answer of
    Wattnet without a range): that interval is a forecast as long as its
    data haven't arrived, with older data before it.

    Attributes:
        name: Name of the source.
        config: Settings.
        lookback: Seconds before now that a query starts.
    """

    name = "wattnet"

    def __init__(
        self,
        config: WattnetConfig,
        lookback: float,
        client: GuardedClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        """Create the provider.

        Args:
            config: Settings.
            lookback: Seconds before now that a query starts (at most 7
                days at the Free level).
            client: HTTP client; by default FOCA's guarded client (public
                addresses and `https` only, no redirects).
            clock: Monotonic clock, for the expiry of tokens.
            wall_clock: Wall clock (POSIX time), for the range of queries.
        """
        self.config = config
        self.lookback = lookback
        self._client = client or GuardedClient(timeout=config.timeout)
        self._clock = clock
        self._wall_clock = wall_clock
        self._token: str | None = None
        self._expires = 0.0

    def _get_token(self) -> str:
        """Get a valid access token, from the cache or the token endpoint.

        Returns:
            Access token.

        Raises:
            ProviderError: Credentials are missing or no token was issued
                (always with `stop`, as no zone can be asked without it).
        """
        if self._token is not None and self._clock() < self._expires:
            return self._token
        config = self.config
        client_id = read_credential(config.client_id_env, config.client_id_file)
        secret = read_credential(config.client_secret_env, config.client_secret_file)
        if client_id is None or secret is None:
            raise ProviderError("Wattnet client ID or secret is not set", stop=True)
        form = urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": secret,
            }
        )
        response = self._request(
            "POST",
            config.token_url,
            stop=True,
            data=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        if response.status != 200:
            raise ProviderError(
                f"Wattnet token request failed: HTTP {response.status}",
                _retry_after(response, self._wall_clock()),
                stop=True,
            )
        body = _json(response, stop=True)
        token = body.get("access_token") if isinstance(body, dict) else None
        lifetime = body.get("expires_in") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            raise ProviderError("Wattnet token response has no access token", stop=True)
        if (
            isinstance(lifetime, bool)
            or not isinstance(lifetime, int | float)
            or not lifetime >= 0  # also NaN
        ):
            lifetime = 300.0
        lifetime = float(min(lifetime, 86400.0))
        self._token = token
        self._expires = self._clock() + max(lifetime - TOKEN_MARGIN, 0.0)
        return token

    def fetch(self, zone: str) -> Reading:
        """Get the newest carbon intensity of a zone.

        Args:
            zone: Normalized grid zone.

        Returns:
            Newest value.

        Raises:
            ProviderError: No value could be got (also on `429`, with the
                time to wait).
        """
        token = self._get_token()
        end = datetime.fromtimestamp(int(self._wall_clock() - CLOCK_MARGIN), UTC)
        start = end - timedelta(seconds=self.lookback)
        response = self._request(
            "GET",
            f"{self.config.api_url.rstrip('/')}/footprints",
            params={
                "zone": zone,
                "footprint_type": "carbon",
                "scope": self.config.scope,
                "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        if response.status == 401:
            self._token = None  # expired or revoked: a new one next time
        if response.status != 200:
            raise ProviderError(
                f"Wattnet footprints of zone {zone}: HTTP {response.status}",
                _retry_after(response, self._wall_clock()),
                stop=response.status in (401, 429),
            )
        return parse_footprints(_json(response), zone, self.config.scope, end)

    def _request(
        self, method: str, url: str, *, stop: bool = False, **kwargs: Any
    ) -> HttpResponse:
        """Send a request.

        Args:
            method: HTTP method.
            url: URL.
            stop: Whether a failure concerns all zones.
            **kwargs: Other arguments of `GuardedClient.request()`.

        Returns:
            Response.

        Raises:
            ProviderError: The request failed (e.g., a timeout).
        """
        try:
            return self._client.request(method, url, **kwargs)
        except HttpError as error:
            raise ProviderError(
                f"Wattnet request failed: {error.reason}", stop=stop
            ) from None

    def close(self) -> None:
        """Close the HTTP client."""
        self._client.close()


def _json(response: HttpResponse, *, stop: bool = False) -> Any:
    """Parse the body of a response as JSON.

    Args:
        response: Response.
        stop: Whether a failure concerns all zones.

    Returns:
        Parsed body.

    Raises:
        ProviderError: The body is no JSON.
    """
    try:
        return response.json()
    except ValueError:
        raise ProviderError("Wattnet response is not JSON", stop=stop) from None


PROVIDERS: dict[str, Callable[[LiveConfig], Provider]] = {
    "wattnet": lambda config: WattnetProvider(config.wattnet, config.max_age),
}
"""Factories of the providers, by name (`LiveConfig.provider`)."""


_INSTANCES: "weakref.WeakSet[LiveIntensities]" = weakref.WeakSet()
"""Caches of this process, to reset after a fork."""


def _reset_after_fork() -> None:
    """Give the caches of a forked process locks and threads of their own."""
    for instance in _INSTANCES:
        instance._reset()


if hasattr(os, "register_at_fork"):  # pragma: no branch (not on Windows)
    os.register_at_fork(after_in_child=_reset_after_fork)


class LiveIntensities:
    """Newest carbon intensities of zones, refreshed in the background.

    A daemon thread of each process refreshes all zones every
    `refresh_interval` (after failures sooner, with backoff, but never
    before a provider's `Retry-After`); `get()` reads the cache only.
    The thread starts with `start()`, and again after a fork (threads
    don't survive it), so callers may call `start()` before each use.

    Attributes:
        zones: Zones refreshed.
        refresh_interval: Seconds between refreshes.
        max_age: Seconds after a value's time up to which it is used.
        request_interval: Least seconds between two requests.
        start_delay: Seconds before the first refresh of a process.
    """

    def __init__(
        self,
        provider: Callable[[], Provider],
        zones: Sequence[str],
        refresh_interval: float,
        max_age: float,
        request_interval: float = 0.0,
        clock: Callable[[], float] = time.time,
        start_delay: float = 0.0,
    ) -> None:
        """Create the cache; nothing is fetched before `start()`.

        Args:
            provider: Factory of the provider, called in the thread.
            zones: Normalized zones to refresh.
            refresh_interval: Seconds between refreshes.
            max_age: Seconds after a value's time up to which it is used.
            request_interval: Least seconds between two requests.
            clock: Wall clock (POSIX time), for the age of values.
            start_delay: Seconds before the first refresh of a process.
        """
        self.zones = tuple(zones)
        self.refresh_interval = refresh_interval
        self.max_age = max_age
        self.request_interval = request_interval
        self.start_delay = start_delay
        self._provider = provider
        self._clock = clock
        self._readings: dict[str, Reading] = {}
        self._closed = False
        self._failed_rounds = 0
        self._next = 0  # index of the zone that the next round starts with
        self._reset()
        _INSTANCES.add(self)

    def _reset(self) -> None:
        """Create the lock and the stop event, without a thread.

        Also after a fork: threads don't survive it, and the lock may have
        been held by one of them.
        """
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_after = 0.0  # monotonic time of the next try to start

    @classmethod
    def from_config(cls, config: LiveConfig) -> "LiveIntensities":
        """Create the cache from settings.

        Args:
            config: Settings.

        Returns:
            Cache, not started.
        """
        factory = PROVIDERS[config.provider]
        return cls(
            lambda: factory(config),
            config.zones,
            config.refresh_interval,
            config.max_age,
            config.request_interval,
            start_delay=random.uniform(*START_DELAY),  # noqa: S311 (no secret)
        )

    def get(self, zone: str) -> Reading | None:
        """Get the newest value of a zone, if it is recent enough.

        Args:
            zone: Normalized zone.

        Returns:
            Value, or `None` if there is none of at most `max_age` (also
            for values dated in the future by more than `max_age`).
        """
        with self._lock:
            reading = self._readings.get(zone)
        if reading is None:
            return None
        age = self._clock() - reading.time.timestamp()
        return reading if abs(age) <= self.max_age else None

    def start(self) -> None:
        """Start the refreshing thread of this process, unless it runs.

        Nothing happens after `close()`, also in processes forked later. If
        no thread can be started, this is logged, and calls try again after
        `BACKOFF_BASE` seconds.
        """
        with self._lock:
            if self._closed or (self._thread is not None and self._thread.is_alive()):
                return
            now = time.monotonic()
            if now < self._start_after:
                return
            thread = threading.Thread(
                target=self._run,
                args=(self._stop,),
                name="carbon-live-intensities",
                daemon=True,
            )
            try:
                thread.start()
            except RuntimeError as error:  # e.g., a limit on threads
                logger.warning("Live carbon intensity: %s", error)
                self._start_after = now + BACKOFF_BASE
                return
            self._thread = thread

    def close(self) -> None:
        """Stop the refreshing thread (it ends after its current request)."""
        self._closed = True
        self._stop.set()

    def _run(self, stop: threading.Event) -> None:
        """Refresh the zones until stopped (in the thread).

        Args:
            stop: Event that stops the thread.
        """
        provider: Provider | None = None
        delay = self.start_delay
        while not stop.wait(delay):
            try:
                provider = provider or self._provider()
            except Exception as error:
                # The type only: the text of unknown errors may hold secrets
                logger.warning("Live carbon intensity: %s", type(error).__name__)
                delay = self._backoff()
            else:
                delay = self.refresh(provider, stop)
            delay *= 1 + random.uniform(0, JITTER)  # noqa: S311 (no secret)
        if provider is not None:
            provider.close()

    def refresh(self, provider: Provider, stop: threading.Event) -> float:
        """Refresh all zones once.

        An error that concerns all zones (`ProviderError.stop`, e.g., a rate
        limit) ends the round, and the next one starts with the zone that
        was refused, or after it if it was the first of its round, so that
        every zone has its turn. Other errors skip their zone.

        Args:
            provider: Provider.
            stop: Event that stops the refresh between requests.

        Returns:
            Seconds to wait before the next round.
        """
        failed = False
        retry_after = 0.0
        first = self._next
        for count in range(len(self.zones)):
            if count and self.request_interval and stop.wait(self.request_interval):
                break
            if stop.is_set():
                break
            index = (first + count) % len(self.zones)
            zone = self.zones[index]
            try:
                self._store(zone, provider.fetch(zone))
            except ProviderError as error:
                logger.warning("Live carbon intensity of zone %s: %s", zone, error)
                failed = True
                if error.stop:
                    self._next = index if count else (index + 1) % len(self.zones)
                    retry_after = error.retry_after or 0.0
                    break
            except Exception as error:
                # The type only: the text of unknown errors may hold secrets
                logger.warning(
                    "Live carbon intensity of zone %s: %s", zone, type(error).__name__
                )
                failed = True
        if failed:
            return max(self._backoff(), retry_after)
        self._failed_rounds = 0
        return self.refresh_interval

    def _store(self, zone: str, reading: Reading) -> None:
        """Keep a value, unless a newer one is known.

        Args:
            zone: Zone.
            reading: Its value.
        """
        with self._lock:
            known = self._readings.get(zone)
            if (
                known is None
                or reading.time >= known.time
                or known.time.timestamp() > self._clock()  # wrong: in the future
            ):
                self._readings[zone] = reading

    def _backoff(self) -> float:
        """Count a failed round.

        Returns:
            Seconds to wait before the next round.
        """
        self._failed_rounds += 1
        return min(
            BACKOFF_BASE * 2 ** min(self._failed_rounds - 1, 16),
            self.refresh_interval,
        )
