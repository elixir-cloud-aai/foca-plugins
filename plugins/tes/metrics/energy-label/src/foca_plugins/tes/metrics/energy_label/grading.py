"""Grades of the energy that tasks requested, against earlier tasks.

Shared by the energy label plugins (`generic.metrics.energy-label`,
`tes.metrics.energy-label`); the copies are identical
(`tests/test_shared_modules.py` of the repository), so change both together.

A gateway records, for each finished task, an allocation-based estimate of
its energy and emissions (its footprint): the requested CPU cores and RAM
times the run time times the power figures of the backend, times the PUE
of its data centre, and, for the emissions, times the carbon intensity of
its grid. From the footprint, each task gets two values:

- **requested energy** (kWh): the energy before PUE and grid
  (`energy_kwh / pue`), which reflects what the task asked for, not the
  data centre or the grid that it landed on;
- **CO2e** (g): the operational emissions (`g_co2e`), i.e., what the
  requested energy became where the task ran; none without a carbon
  intensity.

Values are kept and compared only as steps (:py:func:`step`): each step
covers a factor of `STEP_FACTOR` (about 1.4), the task's own value included.
Each value is graded against the same value of earlier tasks of the task's
class (its tool: first identifier and version): the percentile of the task's
step among theirs (mid-rank for ties) is cut into seven equal bands, A (lowest) to G
(highest). A value is graded only against at least `min_peers` earlier
tasks of other owners than the task's own owner, of at least `min_owners`
owners: the owner's own tasks are no peers, so that a single account can't
make up the peers with tasks of its own to learn about a few other users'
tasks.
Each owner counts with at most `max_peers_per_owner` tasks, their newest:
a task of an owner who has as many peers already replaces that owner's
oldest one, so that one busy owner neither outweighs the others in a grade
nor holds more than `max_peers_per_owner` of the window's places, however
many tasks they run, and `min_peers` and `min_owners` count only these
capped peers. The earlier tasks are the last `window` tasks of the class,
kept in the plugin store as the steps of their two values and a short tag of
their owner (part of a hash, cf. :py:meth:`foca.plugins.Store.key_for`: keyed
only if the operator sets the store's `key_secret`, otherwise a plain hash
that anyone who reads the store can match against guessed owners), without
task identifiers. The note of a task holds its own values, its grades and
the number of peers (rounded down to a multiple of `PEERS_STEP`): no
percentiles, band edges or steps of peers.

A user can still find out where the grades change, by varying the requests of
many tasks. As grades depend on nothing but how many peers are in each step,
this ends at the bounds of a step: it tells that some peer's value lies within
that factor of `STEP_FACTOR`, and roughly how the peers spread over the steps,
but no value. The step of the CO2e follows from that of the energy
(:py:func:`steps`), so that both together tell no more of a task's energy than
one step either. They do tell roughly how peers spread over grids, as the two
steps differ by the PUE and the carbon intensity. To slow this down, and
because grades that change over time tell when peers arrive, an owner gets at
most `max_grades_per_owner` graded tasks per class and day. The limit is
counted atomically, so it holds however many tasks finish at once.

Known limit: owners are accounts. Several accounts that cooperate, or several
service clients of one person, count as several owners: they can make up all
peers but a few, and so learn the steps (not the values) of those few tasks,
and each has its own limit of grades. Higher `min_owners` and `min_peers` make
this harder.

Measured usage isn't graded: it is reported by the task, not verified, and
must not be compared between users. The basis of the grades is always
named (:py:data:`BASIS`).

A task delivered again (gateways deliver finished tasks at least once)
gets the note that it got first, and isn't counted again, as long as its
note is kept: for a day, under a key derived from the task identifier, and
only for a limited number of tasks per owner (see below).

Peers are approximate, as the store has neither an atomic append nor
transactions. Two tasks of a class that finish at the same moment may lose
one of their values as a peer. A task may rarely count twice, if it is
delivered twice at the same moment, or again after its note couldn't be
stored; or not at all, if its peer couldn't be stored after its note. The
note is stored first, so that an interruption in between loses a peer
rather than counting it twice. The last and newest tasks are those graded
last: gateways may deliver tasks out of the order in which they finished.

The store has room for a limited size of entries, which all users share, so
what one owner can add is limited, with two counters per owner (small
entries under hashes of the owner, incremented atomically by the store):

- **Classes:** tools are often named by free text (e.g., tags of tasks), so
  an owner may add at most `max_classes_per_owner` classes within the
  store's `max_ttl`, counted from the first one. Tasks over the limit whose
  class nobody added yet get no note and store nothing; existing classes
  work as before. Two tasks that add the same class at the same moment may
  both count.
- **Notes:** each task keeps a note, so at most `MAX_NOTES_PER_OWNER` of an
  owner's tasks per day (`TASK_TTL`, or the store's `max_ttl` if shorter,
  counted from the first one) do. Further ones are graded and counted as
  peers all the same, but not remembered: delivered again, they are graded
  again, and count twice within `max_peers_per_owner`. So do tasks that got no
  grade because of `max_grades_per_owner`, which aren't remembered either.


Entries count before they are stored, and no longer if the store refuses
them, so that a full store uses up no limits. The counters start again at
fixed times, whereas each entry lives from when it was written: around those
times, an owner may have entries of two periods, twice the limit.

The counters of `max_grades_per_owner` are small entries too, one per owner
and class with a graded task, for a day. They need no limit, as only classes
with enough peers of other owners have grades.

Neither limits what several owners add together.

If the store fails before the note is known, the error is raised, not answered
with `None`: gateways take `None` as "no note" and remove the one that the task
may have from an earlier delivery (e.g., proTES), whereas they keep it after an
error.
"""

from collections.abc import Mapping, Sequence
import json
import logging
import math
import re
from typing import Any

from foca.plugins import Store, StoreError, StoreFullError
from pydantic import BaseModel, ConfigDict, Field, model_validator

logger = logging.getLogger(__name__)

BASIS = "allocation-based estimate"
"""Basis of the grades: the footprint's estimate, not measured usage."""

ESTIMATE = "allocation-based"
"""Kind of footprint estimate that is graded (`estimate` of the footprint)."""

GRADES = "ABCDEFG"
"""Grades, from the lowest values to the highest."""

SCALE = (
    "A (lowest) to G (highest): seven equal bands of the percentile among"
    " earlier tasks of the same class"
)
"""Description of the grades, in each note."""

MAX_CLASS_SIZE = 512
"""Largest class (identifier and version), in bytes as JSON (UTF-8, with
quotes and escapes), as gateways measure notes: a note stays below 1024
bytes, whatever the characters of its class."""

SIGNIFICANT_DIGITS = 4
"""Significant digits of the task's own values in its note."""

STEPS_PER_DOUBLING = 2
"""Steps of values per factor of two. Coarser steps hide more of single peers,
but put more different tasks into one grade."""

STEP_FACTOR = 2 ** (1 / STEPS_PER_DOUBLING)
"""Factor between the bounds of a step, about 1.4."""

LOWEST_STEP = -20 * STEPS_PER_DOUBLING
"""Lowest step: all values below about 1e-6 (kWh or g), also 0, so that no
step tells an exact value. With this step of the energy, the CO2e has it, too."""

PEERS_STEP = 5
"""Step to which the number of peers in a note is rounded down: the count
changes only at multiples of it, so it mostly doesn't tell whether a new
peer came from a new owner or replaced an owner's oldest peer."""

OWNER_TAG_LENGTH = 8
"""Hexadecimal digits of the hash of an owner kept with each peer: enough to
tell owners apart; a short pseudonym, which only the store's `key_secret`
keeps from being matched against guessed owners."""

OWNER_TAG = re.compile(rf"[0-9a-f]{{{OWNER_TAG_LENGTH}}}")
"""Form of the owner tags of peers."""

CLASS_KEY = "class"
"""First part of the store keys of the peers of a class."""

OWNER_KEY = "owner"
"""First part of the keyed hashes of owners."""

TASK_KEY = "task"
"""First part of the store keys of the notes of tasks."""

TASK_TTL = 86400.0
"""Seconds that the note of a task is kept, for deliveries of the task
again (at most the store's `max_ttl`): a day, as gateways deliver again
within minutes (e.g., a retried poll), and notes are the largest entries."""


CLASSES_KEY = "classes"
"""First part of the store keys of the counters of classes per owner."""

GRADES_KEY = "grades"
"""First part of the store keys of the counters of graded tasks per owner and
class."""

GRADES_TTL = 86400.0
"""Seconds after which an owner's count of graded tasks of a class starts
again, from the first one (at most the store's `max_ttl`)."""

NOTES_KEY = "notes"
"""First part of the store keys of the counters of notes per owner."""

MAX_NOTES_PER_OWNER = 1000
"""Most notes kept per owner and day (tasks without owner count as those of
one). Those of two days in a row, which may be in the store together, take
less than 2 MiB, also with the largest classes: an eighth of the default size
of a plugin's store. No setting, as grades don't depend on it."""


class GradingConfig(BaseModel):
    """Settings of the grades.

    Attributes:
        min_peers: Fewest earlier tasks of a class that a value is graded
            against; at least 5, as with fewer, a grade says less about the
            class and tells more about single tasks of other users.
        min_owners: Fewest owners of those earlier tasks (the task's own
            owner's tasks are no peers). A grade needs at least
            `max(min_owners, ceil(min_peers / max_peers_per_owner))` other
            owners, so lowering it matters only if that number is below it
            (with a higher `max_peers_per_owner` or a lower `min_peers`);
            then lower values let users learn more about the tasks of
            others.
        window: Earlier tasks of a class that are kept, the most recent
            ones; at least `min_peers`.
        max_peers_per_owner: Most earlier tasks of one owner that a class
            keeps and a value is graded against, their newest; at most
            `window`. The default, 4, makes 20 peers come from at least 5
            owners, each at most a fifth of them.
        max_classes_per_owner: Most classes that one owner may add to the
            store within the store's `max_ttl` (30 days by default). The
            default, 200, is about 40 KB (with the default
            `max_peers_per_owner`), 0.3% of the default size of a plugin's
            store.
        max_grades_per_owner: Most tasks per class and day that one owner
            gets a grade for; further ones get no note, but count as peers.
            Higher values let users find out faster how other users' tasks
            spread over the steps.
    """

    model_config = ConfigDict(extra="forbid")

    min_peers: int = Field(default=20, ge=5, le=1000)
    min_owners: int = Field(default=5, ge=1, le=1000)
    window: int = Field(default=100, ge=5, le=1000)
    max_peers_per_owner: int = Field(default=4, ge=1, le=1000)
    max_classes_per_owner: int = Field(default=200, ge=1, le=100_000)
    max_grades_per_owner: int = Field(default=20, ge=1, le=1000)

    @model_validator(mode="after")
    def _window_holds_peers(self) -> "GradingConfig":
        """Check that the window holds the minimum of peers and owners.

        Returns:
            The settings.

        Raises:
            ValueError: The window is smaller than `min_peers` or than
                `max_peers_per_owner`, or `min_owners` is larger than
                `min_peers`.
        """
        if self.window < self.min_peers:
            raise ValueError("window must be at least min_peers")
        if self.min_owners > self.min_peers:
            raise ValueError("min_owners must be at most min_peers")
        if self.max_peers_per_owner > self.window:
            raise ValueError("max_peers_per_owner must be at most window")
        return self


def _number(value: Any) -> float | None:
    """Get a finite, non-negative number.

    Args:
        value: Value, of any type.

    Returns:
        The value as float; `None` for other values (booleans too).
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:  # integers beyond floats
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _round(value: float) -> float:
    """Round a value to `SIGNIFICANT_DIGITS` significant digits.

    Args:
        value: Finite value.

    Returns:
        Rounded value.
    """
    return float(f"{value:.{SIGNIFICANT_DIGITS}g}")


def step(value: float) -> int:
    """Get the step of a value, the only form in which values are compared.

    Args:
        value: Finite, non-negative value.

    Returns:
        Number of the step: values from `STEP_FACTOR ** n` to below
        `STEP_FACTOR ** (n + 1)` are in step `n`, all lower ones in
        `LOWEST_STEP`.
    """
    if value <= 0:
        return LOWEST_STEP
    return max(math.floor(STEPS_PER_DOUBLING * math.log2(value)), LOWEST_STEP)


def steps(energy: float, co2e: float | None) -> tuple[int, int | None]:
    """Get the steps of a task's two values.

    The bounds of independent steps of energy and CO2e would lie at different
    energies, as the CO2e is the energy times a factor (PUE and carbon
    intensity) that others may know: where the two steps overlap, they would
    narrow the energy down to less than a step. So the CO2e is that of the
    middle of the energy's step, which depends on the energy's step and the
    factor only (and not even on the factor in the lowest step of the energy, or
    an energy of 0 would show).

    The price: tasks with the same step of the CO2e may differ in it by up to a
    factor of 2, and between grids, a task may get a lower step than one with
    less CO2e (up to about 30% less).

    Args:
        energy: Requested energy (kWh).
        co2e: CO2e (g), if known.

    Returns:
        Step of the energy, and of the CO2e if known.
    """
    energy_step = step(energy)
    if co2e is None:
        return energy_step, None
    if energy_step == LOWEST_STEP or co2e <= 0:
        return energy_step, LOWEST_STEP
    middle = (energy_step + 0.5) / STEPS_PER_DOUBLING
    # as logarithms, which can't overflow
    exponent = middle + math.log2(co2e) - math.log2(energy)
    return energy_step, max(math.floor(STEPS_PER_DOUBLING * exponent), LOWEST_STEP)


def _step(value: Any) -> int | None:
    """Get a stored step.

    Args:
        value: Stored value, of any type.

    Returns:
        The step; `None` for anything but integers (booleans too).
    """
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _class_name(identifier: str, version: str | None) -> str:
    """Get the name of a class, as notes show it.

    Args:
        identifier: Identifier of the tool.
        version: Version of the tool, if any.

    Returns:
        The identifier, with `@` and the version if there is one.
    """
    return f"{identifier}@{version}" if version else identifier


def _class_parts(tool: Any) -> tuple[str, str | None] | None:
    """Get the first identifier and the version of a tool.

    Args:
        tool: Tool of the task (cf. :py:func:`peer_class`).

    Returns:
        Identifier and version (`None` if empty); `None` without valid
        identifier, with an invalid version, or if the class would be larger
        than `MAX_CLASS_SIZE` or is no valid Unicode.
    """
    if not isinstance(tool, Mapping):
        return None
    identifiers = tool.get("identifiers")
    if isinstance(identifiers, str | bytes) or not isinstance(identifiers, Sequence):
        return None
    first = identifiers[0] if identifiers else None
    version = tool.get("version")
    if not isinstance(first, str) or not first:
        return None
    if version is not None and not isinstance(version, str):
        return None
    try:
        size = len(json.dumps(_class_name(first, version), ensure_ascii=False).encode())
    except UnicodeEncodeError:  # lone surrogates
        return None
    return (first, version or None) if size <= MAX_CLASS_SIZE else None


def class_id(tool: Any) -> str | None:
    """Get the identity of a task's class, as the store keys it.

    Unlike the class's name (:py:func:`peer_class`), it can't be the same
    for two different pairs of identifier and version (identifiers may
    hold `@`, e.g., image digests).

    Args:
        tool: Tool of the task (cf. :py:func:`peer_class`).

    Returns:
        Identifier and version as a JSON array; `None` as for
        :py:func:`peer_class`.
    """
    parts = _class_parts(tool)
    return None if parts is None else json.dumps(list(parts))


def peer_class(tool: Any) -> str | None:
    """Get the class of a task from its tool.

    Args:
        tool: Tool of the task, as gateways record it (e.g., proTES'
            `tool` of usage records): `identifiers`, a sequence of IRIs
            (tool registries first, then the image), and `version`.

    Returns:
        The first identifier, with `@` and the version if there is one;
        `None` without valid identifier or with an invalid version, or if
        the class would be larger than `MAX_CLASS_SIZE`.
    """
    parts = _class_parts(tool)
    return None if parts is None else _class_name(*parts)


def task_values(footprint: Any) -> tuple[float, float | None] | None:
    """Get the requested energy and the CO2e of a task.

    Args:
        footprint: Footprint of the task, as gateways record it (e.g.,
            proTES' `footprint` of usage records): `estimate`,
            `energy_kwh`, `g_co2e` and `parameters.pue`.

    Returns:
        Requested energy before PUE and grid (kWh), and the operational
        emissions (g CO2e) or `None` if unknown or invalid; `None` if the
        footprint is no allocation-based estimate with valid energy and PUE.
    """
    if not isinstance(footprint, Mapping) or footprint.get("estimate") != ESTIMATE:
        return None
    parameters = footprint.get("parameters")
    if not isinstance(parameters, Mapping):
        return None
    energy = _number(footprint.get("energy_kwh"))
    pue = _number(parameters.get("pue"))
    if energy is None or not pue:
        return None
    requested = energy / pue
    if not math.isfinite(requested):
        return None
    return requested, _number(footprint.get("g_co2e"))


def percentile(value: int, peers: Sequence[int]) -> float:
    """Get the percentile of a step among those of peers, with mid-ranks for ties.

    Args:
        value: Step.
        peers: Steps of the peers; at least one.

    Returns:
        Share of the peers below the step, plus half the share of those
        equal to it, from 0 to 1.
    """
    below = sum(1 for peer in peers if peer < value)
    equal = sum(1 for peer in peers if peer == value)
    return (below + equal / 2) / len(peers)


def grade(share: float) -> str:
    """Get the grade of a percentile.

    Args:
        share: Percentile, from 0 to 1.

    Returns:
        One of `GRADES`: seven equal bands, 1 in the last one.
    """
    return GRADES[min(int(share * len(GRADES)), len(GRADES) - 1)]


def owner_tag(store: Store, owner: Any) -> str | None:
    """Get the tag of an owner that is kept with its tasks as peers.

    Args:
        store: Plugin store, whose keyed hash (`key_for`) gives the tag.
        owner: Owner of a task (e.g., its subject identifier), if known.

    Returns:
        The last `OWNER_TAG_LENGTH` hexadecimal digits of the owner's keyed
        hash; `None` without owner.
    """
    if not isinstance(owner, str) or not owner:
        return None
    return store.key_for(OWNER_KEY, owner)[-OWNER_TAG_LENGTH:]


def _peers(value: Any) -> list[list[Any]]:
    """Get the peers of a class, as stored.

    Args:
        value: Stored value: a list of `[energy, co2e, owner tag]` items,
            energy and CO2e as steps.

    Returns:
        The valid items, in order; none if the value has another form.
    """
    if not isinstance(value, list):
        return []
    peers: list[list[Any]] = []
    for item in value:
        if not isinstance(item, list) or len(item) != 3:
            continue
        energy, co2e, owner = _step(item[0]), _step(item[1]), item[2]
        if energy is None or (item[1] is not None and co2e is None):
            continue
        if owner is not None and not (
            isinstance(owner, str) and OWNER_TAG.fullmatch(owner)
        ):
            continue
        peers.append([energy, co2e, owner])
    return peers


def _capped(peers: list[list[Any]], cap: int) -> list[list[Any]]:
    """Keep the newest `cap` peers of each owner.

    Args:
        peers: Peers, oldest first, as `[energy, co2e, owner tag]` items.
        cap: Most peers per owner tag (tasks without owner count as one).

    Returns:
        The peers kept, in their order.
    """
    counts: dict[str | None, int] = {}
    kept: list[list[Any]] = []
    for peer in reversed(peers):
        count = counts.get(peer[2], 0)
        if count < cap:
            counts[peer[2]] = count + 1
            kept.append(peer)
    kept.reverse()
    return kept


class EnergyGrader:
    """Grade tasks and keep them as peers of later tasks.

    Attributes:
        config: Settings.
    """

    def __init__(self, config: GradingConfig) -> None:
        """Keep the settings.

        Args:
            config: Settings.
        """
        self.config = config

    def _graded(
        self,
        value: float,
        own_step: int,
        peers: list[tuple[int, str | None]],
        unit: str,
    ) -> dict[str, Any] | None:
        """Grade a value against peers.

        Args:
            value: Value of the task, for the note only.
            own_step: Step of the value.
            peers: Steps of the peers, with their owner tags, without the
                tasks of the task's own owner and tasks without owner.
            unit: Suffix of the value's field (`kwh`, `g`).

        Returns:
            Grade, number of peers (rounded down to a multiple of
            `PEERS_STEP`) and the value; `None` with fewer than
            `min_peers` peers or `min_owners` owners.
        """
        owners = {owner for _, owner in peers if owner is not None}
        if len(peers) < self.config.min_peers or len(owners) < self.config.min_owners:
            return None
        share = percentile(own_step, [peer for peer, _ in peers])
        return {
            "grade": grade(share),
            "peers": len(peers) // PEERS_STEP * PEERS_STEP,
            f"value_{unit}": _round(value),
        }

    def _note(
        self,
        name: str,
        values: tuple[float, float | None],
        own_steps: tuple[int, int | None],
        peers: list[list[Any]],
        own: str | None,
    ) -> dict[str, Any] | None:
        """Build the note of a task.

        Args:
            name: Class of the task.
            values: Requested energy and CO2e of the task, for the note only.
            own_steps: Steps of these values.
            peers: Peers of the class.
            own: Tag of the task's owner, if known.

        Returns:
            The note; `None` if no value is graded.
        """
        energy, co2e = values
        energy_step, co2e_step = own_steps
        # the owner's own earlier tasks are no peers: they would let a user
        # make up the peers and learn the ranks of a few other users' tasks;
        # nor are tasks without owner, which nobody could be kept from
        # making up the peers with
        others = [peer for peer in peers if peer[2] is not None and peer[2] != own]
        grades: dict[str, Any] = {}
        graded = self._graded(
            energy, energy_step, [(p[0], p[2]) for p in others], "kwh"
        )
        if graded is not None:
            grades["requested_energy"] = graded
        if co2e is not None and co2e_step is not None:
            emitted = [(p[1], p[2]) for p in others if p[1] is not None]
            graded = self._graded(co2e, co2e_step, emitted, "g")
            if graded is not None:
                grades["co2e"] = graded
        if not grades:
            return None
        return {"basis": BASIS, "class": name, "scale": SCALE, **grades}

    def _window(self, peers: list[list[Any]]) -> list[list[Any]]:
        """Get the peers that count: capped per owner, then the newest.

        Args:
            peers: Peers, oldest first.

        Returns:
            At most `max_peers_per_owner` peers per owner, of them the last
            `window`.
        """
        return _capped(peers, self.config.max_peers_per_owner)[-self.config.window :]

    def _may_add_class(self, store: Store, owner: str) -> bool:
        """Count a class that an owner is about to add, if it may.

        Args:
            store: Plugin store.
            owner: Owner of the task whose class isn't stored yet.

        Returns:
            Whether the owner may add it; `False` over the limit.

        Raises:
            StoreError: The store failed or has no room for the counter.
        """
        count = store.increment(
            store.key_for(CLASSES_KEY, owner),
            limit=self.config.max_classes_per_owner,
        )
        if count is None:
            logger.info("Energy label: owner of a task over max_classes_per_owner")
        return count is not None

    def _may_grade(self, store: Store, owner: str, identity: str) -> bool:
        """Count a graded task of an owner, if the limit allows it.

        The store counts atomically, so tasks that finish at the same moment
        can't get more grades than the limit.

        Args:
            store: Plugin store.
            owner: Owner of the task; empty if there is none.
            identity: Identity of the class (cf. :py:func:`class_id`).

        Returns:
            Whether the task may get its grades.

        Raises:
            StoreError: The store failed or has no room for the counter: no
                grade without counting.
        """
        count = store.increment(
            store.key_for(GRADES_KEY, owner, identity),
            ttl=GRADES_TTL,
            limit=self.config.max_grades_per_owner,
        )
        if count is None:
            logger.info("Energy label: owner of a task over max_grades_per_owner")
        return count is not None

    @staticmethod
    def _uncount(store: Store, counter: str, ttl: float | None = None) -> None:
        """Take back the count of an entry that the store refused.

        Args:
            store: Plugin store.
            counter: Key of the owner's counter.
            ttl: Time to live of the counter, should it have expired since.
        """
        try:
            store.increment(counter, -1, ttl=ttl)
        except StoreError as exc:
            logger.warning("Energy label: count of an owner not corrected: %s", exc)

    def _keep_note(
        self, store: Store, key: str, owner: str, note: dict[str, Any] | None
    ) -> None:
        """Keep the note of a task, unless its owner has too many.

        Errors are logged, not raised.

        Args:
            store: Plugin store.
            key: Key of the note.
            owner: Owner of the task; empty if there is none.
            note: The note.
        """
        counter = store.key_for(NOTES_KEY, owner)
        try:
            count = store.increment(counter, ttl=TASK_TTL, limit=MAX_NOTES_PER_OWNER)
        except StoreError as exc:
            logger.warning("Energy label: note not counted, store failed: %s", exc)
            return
        if count is None:
            return
        try:
            store.set(key, {"note": note}, ttl=TASK_TTL)
        except (StoreError, ValueError) as exc:
            logger.warning("Energy label: note of the task not stored: %s", exc)
            # refused for sure; after other errors, it may have been stored
            if isinstance(exc, StoreFullError | ValueError):
                self._uncount(store, counter, TASK_TTL)

    def _keep_peers(self, store: Store, key: str, peers: list[list[Any]]) -> None:
        """Store the peers of a class, the newest half if they don't fit.

        Args:
            store: Plugin store.
            key: Key of the class.
            peers: Peers, oldest first; at least one.

        Raises:
            StoreError: The store failed or is full.
            ValueError: Not even the newest peer fits into an entry.
        """
        while len(peers) > 1:
            try:
                store.set(key, peers)
                return
            except ValueError:
                # larger than the store's entries may be
                peers = peers[len(peers) // 2 :]
                logger.warning("Energy label: peers cut to the newest half")
        store.set(key, peers)

    def _keep_peer(
        self, store: Store, key: str, peers: list[list[Any]], is_new: bool, owner: str
    ) -> None:
        """Keep a task as the newest peer of its class.

        Errors are logged, not raised.

        Args:
            store: Plugin store.
            key: Key of the class.
            peers: Peers, oldest first; the task is the last one.
            is_new: Whether the task adds the class.
            owner: Owner of the task.
        """
        try:
            self._keep_peers(store, key, self._window(peers))
        except (StoreError, ValueError) as exc:
            logger.warning("Energy label: task not stored as a peer: %s", exc)
            # refused for sure; after other errors, it may have been stored
            if is_new and isinstance(exc, StoreFullError | ValueError):
                self._uncount(store, store.key_for(CLASSES_KEY, owner))

    def label(
        self, task_id: str, owner: Any, tool: Any, footprint: Any, store: Store
    ) -> dict[str, Any] | None:
        """Grade a finished task, and keep it as a peer of later tasks.

        If the store fails before the note is known, the error is raised, so
        that the gateway keeps the note that the task may have from an earlier
        delivery. Later errors are logged, without data of the task: the note
        is given, but not kept.

        Args:
            task_id: Identifier of the task.
            owner: Owner of the task (e.g., its subject identifier), if
                known; tasks without owner are graded but kept as no peer.
            tool: Tool of the task (cf. :py:func:`peer_class`).
            footprint: Footprint of the task (cf. :py:func:`task_values`).
            store: Plugin store.

        Returns:
            The note, as for the first delivery of the task if that note is
            kept; `None` without class or values, if no value has enough
            peers and owners, if the class is new and the task has no owner
            or its owner may add no more, or if the owner had
            `max_grades_per_owner` graded tasks of the class within a day.

        Raises:
            StoreError: The store failed, or is full and can't count the
                task's class or grade.
        """
        name, identity = peer_class(tool), class_id(tool)
        measured = task_values(footprint)
        if name is None or identity is None or measured is None:
            return None
        own_steps = steps(*measured)
        task_key = store.key_for(TASK_KEY, task_id)
        class_key = store.key_for(CLASS_KEY, identity)
        own = owner_tag(store, owner)
        counted = "" if own is None else owner
        # errors are raised: `None` would remove the task's earlier note
        kept = store.get(task_key)
        if isinstance(kept, Mapping) and "note" in kept:
            note = kept["note"]
            return dict(note) if isinstance(note, Mapping) else None
        stored = store.get(class_key)
        is_new = stored is None
        # a new class has no peers to grade against: nothing to store unless
        # the task may add it
        if is_new and (own is None or not self._may_add_class(store, owner)):
            return None
        # capped per owner, then the newest, also if the settings were lowered
        # since they were kept
        peers = self._window(_peers(stored))
        note = self._note(name, measured, own_steps, peers, own)
        uncounted: StoreError | None = None
        refused = False
        if note is not None:
            try:
                if not self._may_grade(store, counted, identity):
                    # unless another delivery of the task got the last grade
                    kept = store.get(task_key)
                    if isinstance(kept, Mapping) and isinstance(
                        kept.get("note"), Mapping
                    ):
                        return dict(kept["note"])
                    refused = True
                    note = None
            except StoreError as exc:
                uncounted = exc  # raised once the task is kept as a peer
        # the note first: a task whose note is kept isn't counted again when it
        # is delivered later; if the note can't be kept (e.g., a full store),
        # the task still counts, or the peers of all classes would go stale;
        # a refusal isn't kept: it must not replace the note of another delivery
        if uncounted is None and not refused:
            self._keep_note(store, task_key, counted, note)
        # tasks without owner aren't graded against
        if own is not None:
            peers.append([*own_steps, own])
            self._keep_peer(store, class_key, peers, is_new, owner)
        if uncounted is not None:
            raise uncounted
        return note
