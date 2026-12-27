"""Tests of the grading module of the energy label plugins (`grading.py`)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import json
import logging
import math
from typing import Any
from unittest.mock import MagicMock

from foca.plugins import Store, StoreError, StoreFullError
from foca.plugins.store import MemoryStoreBackend, StoreSettings
from pydantic import ValidationError
import pytest

from foca_plugins.generic.metrics.energy_label.grading import (
    BASIS,
    GRADES,
    MAX_CLASS_SIZE,
    MAX_NOTES_PER_OWNER,
    OWNER_TAG_LENGTH,
    EnergyGrader,
    GradingConfig,
    class_id,
    grade,
    owner_tag,
    peer_class,
    percentile,
    task_values,
)


def make_store(
    backend: Any = None,
    max_entry_size: int = 4096,
    clock: Callable[[], datetime] | None = None,
    max_namespace_size: int = 16 * 1024 * 1024,
) -> Store:
    """Create a plugin store, as the gateway passes it to the hook.

    Args:
        backend: Backend; one in memory if not given.
        max_entry_size: Maximum size of values, in bytes.
        clock: Clock of the store; the real one if not given.
        max_namespace_size: Maximum size of all entries, in bytes.

    Returns:
        Store, without deadline.
    """
    settings = StoreSettings(
        namespace="foca-plugin-test-metrics-energy-label",
        mode="local",
        backend=MemoryStoreBackend() if backend is None else backend,
        max_entry_size=max_entry_size,
        max_ttl=2_592_000,
        max_namespace_size=max_namespace_size,
    )
    return Store(settings) if clock is None else Store(settings, clock=clock)


def make_footprint(
    energy_kwh: Any = 0.2,
    g_co2e: Any = 50.0,
    pue: Any = 2.0,
    estimate: Any = "allocation-based",
) -> dict[str, Any]:
    """Build the footprint of a usage record, as proTES records it.

    Args:
        energy_kwh: Energy, after PUE.
        g_co2e: Operational emissions.
        pue: PUE of the backend.
        estimate: Kind of estimate.

    Returns:
        Footprint.
    """
    return {
        "estimate": estimate,
        "method": "allocation-based estimate: ...",
        "parameters": {"pue": pue, "power_per_core": 10.0, "power_per_gb": 0.4},
        "energy_kwh": energy_kwh,
        "g_co2e": g_co2e,
    }


OWNER = "alice"

TOOL = {
    "name": "samtools",
    "repository": "quay.io/biocontainers/samtools",
    "version": "1.17",
    "package_version": "1.17--h00cdaf9_0",
    "identifiers": [
        "https://bio.tools/samtools",
        "docker://quay.io/biocontainers/samtools",
    ],
}


def grader(**config: Any) -> EnergyGrader:
    """Create a grader.

    Args:
        config: Settings other than the defaults.

    Returns:
        Grader.
    """
    return EnergyGrader(GradingConfig(**{"min_peers": 5, **config}))


def seed(
    store: Store,
    values: list[float],
    g: EnergyGrader,
    co2e: bool = True,
    prefix: str = "seed",
    owner: str | None = None,
) -> None:
    """Grade tasks of the class of `TOOL`, so that they become peers.

    Args:
        store: Store.
        values: Requested energy of each task (kWh, before PUE); the CO2e is
            100 times as much.
        g: Grader.
        co2e: Whether the tasks have emissions.
        prefix: Start of the tasks' identifiers.
        owner: Owner of all tasks; each task has an owner of its own if
            not given.
    """
    for index, value in enumerate(values):
        g.label(
            f"{prefix}-{index}",
            f"{prefix}-owner-{index}" if owner is None else owner,
            TOOL,
            make_footprint(
                energy_kwh=value * 2.0, g_co2e=value * 100.0 if co2e else None
            ),
            store,
        )


# peer classes


def test_peer_class_uses_first_identifier_and_version() -> None:
    """The class is the first identifier, with the version."""
    assert peer_class(TOOL) == "https://bio.tools/samtools@1.17"


def test_peer_class_without_version() -> None:
    """Tools without version get a class of their identifier only."""
    assert peer_class({"identifiers": ["docker://x/y"], "version": None}) == (
        "docker://x/y"
    )


@pytest.mark.parametrize(
    "tool",
    [
        None,
        "samtools",
        {},
        {"identifiers": []},
        {"identifiers": "docker://x"},
        {"identifiers": [1]},
        {"identifiers": [""]},
        {"identifiers": ["x" * MAX_CLASS_SIZE]},
        {"identifiers": ["docker://x"], "version": 1},
        {"identifiers": ["docker://x"], "version": "v" * MAX_CLASS_SIZE},
        {"identifiers": ["\ud800"]},  # not UTF-8
    ],
)
def test_peer_class_needs_valid_tool(tool: Any) -> None:
    """Without a valid identifier (or with an invalid version), no class.

    Args:
        tool: Tool of the task.
    """
    assert peer_class(tool) is None


@pytest.mark.parametrize(
    ("character", "size"),
    [("x", 1), ("\u00e9", 2), ("\U0001f9ec", 4), ('"', 2), ("\n", 2), ("\x01", 6)],
)
def test_class_size_counts_json_bytes(character: str, size: int) -> None:
    """Classes are limited as notes are: by their bytes as compact JSON.

    Args:
        character: Character of the identifier.
        size: Its bytes in JSON (UTF-8, with escapes).
    """
    fits = (MAX_CLASS_SIZE - 2) // size  # without the quotes
    longest = {"identifiers": [character * fits]}
    assert peer_class(longest) == character * fits
    assert peer_class({"identifiers": [character * (fits + 1)]}) is None
    store, g = make_store(), grader()
    for index in range(5):
        g.label(f"peer{index}", f"user{index}", longest, make_footprint(), store)
    note = g.label("t", OWNER, longest, make_footprint(), store)
    assert note is not None
    text = json.dumps(note, separators=(",", ":"), ensure_ascii=False)
    assert len(text.encode()) < 1024


def test_peer_class_reads_read_only_sequences() -> None:
    """Tools come as read-only mappings and tuples from the gateway."""
    assert peer_class({"identifiers": ("docker://x",), "version": "1"}) == (
        "docker://x@1"
    )


# values


def test_task_values_take_energy_before_pue() -> None:
    """Requested energy is the energy divided by the PUE; CO2e as recorded."""
    assert task_values(make_footprint(energy_kwh=0.3, pue=1.5, g_co2e=7.0)) == (
        pytest.approx(0.2),
        7.0,
    )


@pytest.mark.parametrize("g_co2e", [None, -1.0, math.inf, math.nan, "7", True])
def test_task_values_without_valid_co2e(g_co2e: Any) -> None:
    """Emissions that are unknown or invalid are left out.

    Args:
        g_co2e: Recorded emissions.
    """
    assert task_values(make_footprint(g_co2e=g_co2e)) == (pytest.approx(0.1), None)


@pytest.mark.parametrize(
    "footprint",
    [
        None,
        "footprint",
        make_footprint(estimate="measured"),
        make_footprint(estimate=None),
        make_footprint(energy_kwh=None),
        make_footprint(energy_kwh=-0.1),
        make_footprint(energy_kwh=math.inf),
        make_footprint(energy_kwh=True),
        make_footprint(pue=0),
        make_footprint(pue=None),
        make_footprint(pue=math.nan),
        make_footprint(energy_kwh=1e300, pue=1e-300),
        {**make_footprint(), "parameters": None},
    ],
)
def test_task_values_need_allocation_based_energy(footprint: Any) -> None:
    """Without a valid allocation-based estimate of energy, no values.

    Args:
        footprint: Footprint of the usage record.
    """
    assert task_values(footprint) is None


# percentiles, bands, edges


def test_percentile_uses_mid_rank() -> None:
    """Ties count half; the share of lower peers otherwise."""
    assert percentile(5.0, [1.0, 2.0, 5.0, 9.0]) == pytest.approx(0.625)
    assert percentile(0.0, [1.0, 2.0]) == 0.0
    assert percentile(3.0, [1.0, 2.0]) == 1.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0.0, "A"), (0.142, "A"), (0.143, "B"), (0.5, "D"), (0.99, "G"), (1.0, "G")],
)
def test_grade_cuts_seven_bands(value: float, expected: str) -> None:
    """Seven equal bands, A lowest, G highest (including 1).

    Args:
        value: Percentile.
        expected: Grade.
    """
    assert grade(value) == expected
    assert GRADES == "ABCDEFG"


# settings


def test_settings_have_defaults() -> None:
    """At least 20 peers of 5 other owners, out of the last 100 tasks.

    At most 4 peers per owner: 20 peers then always come from at least 5
    owners, and no owner makes up more than a fifth of them.
    """
    config = GradingConfig()
    assert (
        config.min_peers,
        config.min_owners,
        config.window,
        config.max_peers_per_owner,
        config.max_classes_per_owner,
    ) == (20, 5, 100, 4, 200)


@pytest.mark.parametrize(
    "data",
    [
        {"min_peers": 4},
        {"window": 1001},
        {"min_peers": 50, "window": 40},
        {"min_owners": 0},
        {"min_peers": 5, "min_owners": 6},
        {"max_peers_per_owner": 0},
        {"max_classes_per_owner": 0},
        {"min_peers": 5, "window": 5, "max_peers_per_owner": 6},
        {"other": 1},
    ],
)
def test_settings_are_validated(data: dict[str, Any]) -> None:
    """Settings outside their ranges are refused.

    At least 5 peers (as proTES' aggregates), a window that holds them, at
    least one other owner, no more owners than peers, and at least one and
    at most `window` peers per owner.

    Args:
        data: Invalid settings.
    """
    with pytest.raises(ValidationError):
        GradingConfig.model_validate(data)


# labels


def test_label_needs_min_peers() -> None:
    """The first tasks of a class get no label; later ones do."""
    store, g = make_store(), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0], g)
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None
    seed(store, [5.0], g, prefix="more")  # with the task above: 6 peers
    note = g.label(
        "u", OWNER, TOOL, make_footprint(energy_kwh=2.0, g_co2e=100.0), store
    )
    assert note is not None
    assert note["basis"] == BASIS
    assert note["class"] == "https://bio.tools/samtools@1.17"


def test_label_grades_both_values() -> None:
    """Requested energy and CO2e are graded against the peers' values."""
    store, g = make_store(), grader()
    seed(store, [float(v) for v in range(1, 15)], g)
    note = g.label(
        "t", OWNER, TOOL, make_footprint(energy_kwh=2.0, g_co2e=1500.0), store
    )
    assert note is not None
    energy, co2e = note["requested_energy"], note["co2e"]
    assert energy["grade"] == "A"  # 1 kWh before PUE, lowest but one
    assert energy["peers"] == 10  # 14, rounded down to a multiple of 5
    assert energy["value_kwh"] == pytest.approx(1.0)
    assert co2e["grade"] == "G"  # 1500 g, above all peers
    assert co2e["peers"] == 10
    assert co2e["value_g"] == 1500.0
    assert note["scale"].startswith("A (lowest) to G (highest)")


@pytest.mark.parametrize("count", [5, 6, 8, 15, 22])
def test_label_has_no_peer_values_or_owners(count: int) -> None:
    """The note holds the task's own values and aggregates only.

    No band edges or other values that may equal a peer's (e.g., quantiles
    of 8 or 22 peers), no identifiers or owners.

    Args:
        count: Number of peers.
    """
    store, g = make_store(), grader()
    values = [1.111 * (index + 1) for index in range(count)]
    seed(store, values, g)
    note = g.label("t", OWNER, TOOL, make_footprint(energy_kwh=0.5), store)
    assert note is not None
    assert set(note) == {"basis", "class", "scale", "requested_energy", "co2e"}
    assert set(note["requested_energy"]) == {
        "grade",
        "peers",
        "value_kwh",
    }
    assert set(note["co2e"]) == {"grade", "peers", "value_g"}
    text = json.dumps(note)
    assert "seed-" not in text
    assert OWNER not in text


def test_own_tasks_are_no_peers() -> None:
    """A user's own earlier tasks don't make up the peers of a grade.

    Otherwise, a user could grade tasks of their own against a few other
    users' tasks and learn their values.
    """
    store, g = make_store(), grader(min_owners=1)
    seed(store, [100.0] * 15, g, owner=OWNER)
    seed(store, [0.4242, 1.1, 2.2, 3.3], g, prefix="other")
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None
    seed(store, [4.4], g, prefix="more")
    note = g.label("u", OWNER, TOOL, make_footprint(energy_kwh=2.0), store)
    assert note is not None
    assert note["requested_energy"]["peers"] == 5  # without the own peers


def test_label_needs_min_owners() -> None:
    """Peers of too few other owners give no grade."""
    store, g = make_store(), grader(min_peers=6, min_owners=3)
    seed(store, [1.0, 2.0, 3.0], g, owner="bob")
    seed(store, [1.0, 2.0, 3.0], g, owner="carol", prefix="c")
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None
    seed(store, [1.0], g, owner="dave", prefix="d")
    assert g.label("u", OWNER, TOOL, make_footprint(), store) is not None


def test_tasks_without_owner_are_no_peers() -> None:
    """Tasks without owner are graded, but kept as no peers.

    Otherwise, they could make up the peers of a grade.
    """
    store, g = make_store(), grader(min_owners=1)
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    for index in range(5):
        note = g.label(f"x{index}", None, TOOL, make_footprint(), store)
        assert note is not None
        assert note["requested_energy"]["peers"] == 5
    assert len(store.get(store.key_for("class", class_id(TOOL) or ""))) == 5
    store.set(  # kept by an earlier version
        store.key_for("class", class_id(TOOL) or ""),
        [[1.0, 1.0, None]] * 10 + [[2.0, 2.0, "0000000a"]] * 4,
    )
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None
    assert owner_tag(store, None) is None
    assert owner_tag(store, "") is None
    assert len(owner_tag(store, OWNER) or "") == OWNER_TAG_LENGTH


def test_label_without_co2e_grades_energy_only() -> None:
    """Tasks without emissions get only the energy grade."""
    store, g = make_store(), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    note = g.label("t", OWNER, TOOL, make_footprint(g_co2e=None), store)
    assert note is not None
    assert "co2e" not in note
    assert note["requested_energy"]["peers"] == 5


def test_label_counts_co2e_peers_apart() -> None:
    """Peers without emissions don't count for the CO2e grade."""
    store, g = make_store(), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g, co2e=False)
    note = g.label("t", OWNER, TOOL, make_footprint(), store)
    assert note is not None
    assert "co2e" not in note


def test_label_is_kept_for_a_task_delivered_again() -> None:
    """A task delivered again gets its first label and isn't a peer twice."""
    store, g = make_store(), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    first = g.label("t", OWNER, TOOL, make_footprint(), store)
    seed(store, [9.0, 9.0, 9.0], g)  # seed-0 to seed-2 again: no new peers
    again = g.label("t", OWNER, TOOL, make_footprint(energy_kwh=100.0), store)
    assert again == first
    peers = store.get(store.key_for("class", class_id(TOOL) or ""))
    assert len(peers) == 6  # five seeds and "t" once


def test_label_none_is_kept_for_a_task_delivered_again() -> None:
    """A task without label keeps none when delivered again."""
    store, g = make_store(), grader()
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None


@pytest.mark.parametrize(
    ("tool", "footprint"),
    [(None, make_footprint()), (TOOL, None), (TOOL, make_footprint(pue=0))],
)
def test_label_needs_class_and_values(tool: Any, footprint: Any) -> None:
    """Without class or values, nothing is graded or stored.

    Args:
        tool: Tool of the task.
        footprint: Footprint of the task.
    """
    backend = MemoryStoreBackend()
    store, g = make_store(backend), grader()
    assert g.label("t", OWNER, tool, footprint, store) is None
    assert not backend.get(
        store.namespace, store.key_for("task", "t"), datetime.now(UTC), 1.0
    )


def test_label_keeps_window() -> None:
    """Only the last `window` tasks of a class are peers."""
    store, g = make_store(), grader(window=6)
    seed(store, [100.0] * 6 + [1.0] * 6, g)
    note = g.label("t", OWNER, TOOL, make_footprint(energy_kwh=2.0), store)
    assert note is not None
    assert note["requested_energy"]["peers"] == 5  # 6, rounded down
    assert note["requested_energy"]["grade"] == "D"  # ties with all peers


def test_label_shrinks_peers_that_dont_fit() -> None:
    """Peers that exceed the store's entry size are cut to the newest half."""
    store, g = make_store(max_entry_size=400), grader(window=100)
    seed(store, [1.0 + v / 1000 for v in range(40)], g)
    peers = store.get(store.key_for("class", class_id(TOOL) or ""))
    assert 5 <= len(peers) < 40
    assert len(json.dumps(peers, separators=(",", ":"))) <= 400


def test_label_without_room_still_answers(caplog: pytest.LogCaptureFixture) -> None:
    """A full store keeps the label from being stored, not from answering.

    Args:
        caplog: Captured logs.
    """
    store, g = make_store(), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    full = MagicMock(wraps=store)
    full.set.side_effect = StoreFullError("full")
    with caplog.at_level(logging.WARNING):
        note = g.label("t", OWNER, TOOL, make_footprint(), full)
    assert note is not None
    assert "not stored" in caplog.text


def test_label_with_failing_store_answers_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failing store gives no label, logged without task data.

    Args:
        caplog: Captured logs.
    """
    backend = MagicMock(**{"get.side_effect": StoreError("down")})
    with caplog.at_level(logging.WARNING):
        assert (
            grader().label("t", OWNER, TOOL, make_footprint(), make_store(backend))
            is None
        )
    assert "store failed" in caplog.text
    assert "samtools" not in caplog.text


def test_label_ignores_invalid_stored_entries() -> None:
    """Stored entries of another form count as absent."""
    store, g = make_store(), grader()
    store.set(store.key_for("class", class_id(TOOL) or ""), {"not": "a list"})
    store.set(store.key_for("task", "t"), "not a mapping")
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None
    peers = store.get(store.key_for("class", class_id(TOOL) or ""))
    assert peers == [[0.1, 50.0, owner_tag(store, OWNER)]]
    store.set(
        store.key_for("class", class_id(TOOL) or ""),
        [[1.0, 2.0], "x", [-1, 2, None], [1.0, None, "ABCDEFGH"], [1.0, "1", None]],
    )
    assert g.label("u", OWNER, TOOL, make_footprint(), store) is None
    assert store.get(store.key_for("class", class_id(TOOL) or "")) == [
        [0.1, 50.0, owner_tag(store, OWNER)]
    ]


def test_label_without_room_for_one_peer(caplog: pytest.LogCaptureFixture) -> None:
    """A store whose entries can't hold one peer keeps none, logged.

    Args:
        caplog: Captured logs.
    """
    store = make_store(max_entry_size=10)
    with caplog.at_level(logging.WARNING):
        assert grader().label("t", OWNER, TOOL, make_footprint(), store) is None
    assert "not stored as a peer" in caplog.text
    assert store.get(store.key_for("class", class_id(TOOL) or "")) is None


def test_label_of_a_task_is_kept_for_a_day() -> None:
    """After a day, the note of a task is gone (its peers stay)."""
    now = [datetime(2027, 1, 4, tzinfo=UTC)]
    store, g = make_store(clock=lambda: now[0]), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    first = g.label("t", OWNER, TOOL, make_footprint(), store)
    now[0] += timedelta(hours=23)
    assert g.label("t", OWNER, TOOL, make_footprint(energy_kwh=100.0), store) == first
    now[0] += timedelta(hours=2)
    later = g.label("t", OWNER, TOOL, make_footprint(energy_kwh=100.0), store)
    assert later is not None
    assert later["requested_energy"]["grade"] == "G"


def test_class_id_tells_apart_what_names_may_not() -> None:
    """Identifiers with `@` don't share the class of another tool."""
    one = {"identifiers": ["docker://x@a"], "version": "b"}
    two = {"identifiers": ["docker://x"], "version": "a@b"}
    assert peer_class(one) == peer_class(two)
    assert class_id(one) != class_id(two)
    assert class_id({"identifiers": [], "version": None}) is None


def test_values_are_ranked_at_kept_precision() -> None:
    """A value equal to a peer's after rounding ties with it."""
    store, g = make_store(), grader()
    seed(store, [1.0, 1.0, 1.0, 1.0, 1.0], g)
    note = g.label("t", OWNER, TOOL, make_footprint(energy_kwh=2.00002), store)
    assert note is not None
    assert note["requested_energy"]["grade"] == "D"  # ties count half


def test_window_applies_to_peers_kept_before() -> None:
    """Peers beyond a lowered `window` don't count."""
    store, g = make_store(), grader(window=10)
    seed(store, [1.0] * 5, g)
    seed(store, [2.0] * 15, g, prefix="more")
    smaller = grader(min_peers=5, window=5)
    note = smaller.label("t", OWNER, TOOL, make_footprint(), store)
    assert note is not None
    assert note["requested_energy"]["peers"] == 5


def test_huge_integers_are_no_values() -> None:
    """Integers beyond floats are invalid, not an error."""
    assert task_values(make_footprint(g_co2e=10**400)) == (0.1, None)
    assert task_values(make_footprint(energy_kwh=10**400)) is None


# peers per owner


def stored_peers(store: Store) -> list[list[Any]]:
    """Get the stored peers of the class of `TOOL`.

    Args:
        store: Store.

    Returns:
        Stored peers, oldest first.
    """
    peers: list[list[Any]] = store.get(store.key_for("class", class_id(TOOL) or ""))
    return peers


def test_heavy_owner_doesnt_push_others_out() -> None:
    """An owner with many tasks replaces only their own oldest peers."""
    store, g = make_store(), grader(window=10, max_peers_per_owner=2)
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    seed(store, [float(v) for v in range(100, 120)], g, owner="bob", prefix="b")
    peers = stored_peers(store)
    bob = owner_tag(store, "bob")
    assert len(peers) == 7  # five owners, and bob's newest two
    assert [p[0] for p in peers if p[2] == bob] == [118.0, 119.0]
    assert [p[0] for p in peers if p[2] != bob] == [1.0, 2.0, 3.0, 4.0, 5.0]


def test_min_peers_counts_capped_peers() -> None:
    """Peers beyond an owner's cap count for no minimum."""
    store, g = make_store(), grader(min_owners=1, max_peers_per_owner=2)
    seed(store, [1.0] * 10, g, owner="bob", prefix="b")
    seed(store, [2.0] * 10, g, owner="carol", prefix="c")
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None  # 4 peers
    seed(store, [3.0], g, owner="dave", prefix="d")
    note = g.label("u", OWNER, TOOL, make_footprint(), store)
    assert note is not None
    assert note["requested_energy"]["peers"] == 5
    assert note["co2e"]["peers"] == 5


def test_heavy_owner_counts_once_per_cap_in_a_grade() -> None:
    """One owner's many tasks weigh as much as `max_peers_per_owner` tasks.

    Four owners with a low value each and one with twenty high values: with
    a cap of one, the task ranks in the middle of five peers, not near the
    bottom of twenty-four.
    """
    store, g = make_store(), grader(min_owners=1, max_peers_per_owner=1)
    seed(store, [1.0, 1.0, 1.0, 1.0], g)
    seed(store, [9.0] * 20, g, owner="bob", prefix="b")
    note = g.label("t", OWNER, TOOL, make_footprint(energy_kwh=4.0), store)
    assert note is not None  # 2 kWh before PUE
    assert note["requested_energy"]["peers"] == 5
    assert note["requested_energy"]["grade"] == "F"  # percentile 0.8, not B


def test_cap_applies_to_peers_kept_before() -> None:
    """Peers kept by an earlier version are capped too when read."""
    store, g = make_store(), grader(min_owners=1, max_peers_per_owner=1)
    store.set(
        store.key_for("class", class_id(TOOL) or ""),
        [[1.0, 1.0, "0000000a"]] * 10
        + [[2.0, 2.0, "0000000b"], [2.0, 2.0, "0000000c"], [2.0, 2.0, "0000000d"]],
    )
    assert g.label("t", OWNER, TOOL, make_footprint(), store) is None  # 4 peers
    assert len([p for p in stored_peers(store) if p[2] == "0000000a"]) == 1


def test_full_window_keeps_other_owners_peers() -> None:
    """An owner at the cap replaces their own oldest peer, also in a full window.

    Capped first, then cut to the window: cut first, the owner's new task
    would push out another owner's oldest peer.
    """
    store, g = make_store(), grader(window=6, max_peers_per_owner=2)
    seed(store, [1.0, 2.0, 3.0, 4.0], g)
    seed(store, [10.0, 11.0], g, owner="bob", prefix="b")
    assert len(stored_peers(store)) == 6  # full
    seed(store, [12.0], g, owner="bob", prefix="b2")
    peers = stored_peers(store)
    bob = owner_tag(store, "bob")
    assert [p[0] for p in peers if p[2] != bob] == [1.0, 2.0, 3.0, 4.0]
    assert [p[0] for p in peers if p[2] == bob] == [11.0, 12.0]


@pytest.mark.parametrize(("count", "shown"), [(5, 5), (9, 5), (10, 10), (24, 20)])
def test_peer_count_is_rounded_down(count: int, shown: int) -> None:
    """The note shows the number of peers rounded down to a multiple of 5.

    So that the count mostly doesn't tell whether a new peer came from a new
    owner or replaced an owner's oldest one.

    Args:
        count: Number of peers.
        shown: Number in the note.
    """
    store, g = make_store(), grader(window=50)
    seed(store, [1.0 + index for index in range(count)], g)
    note = g.label("t", OWNER, TOOL, make_footprint(), store)
    assert note is not None
    assert note["requested_energy"]["peers"] == shown
    assert note["co2e"]["peers"] == shown


# limits per owner


def tool_of(name: str) -> dict[str, Any]:
    """Build a tool with a class of its own.

    Args:
        name: Name of the tool.

    Returns:
        Tool.
    """
    return {"identifiers": [f"https://bio.tools/{name}"], "version": "1"}


def grade_new_tool(store: Store, g: EnergyGrader) -> dict[str, Any] | None:
    """Let five users and then a sixth one run a tool that is new to the store.

    Args:
        store: Store.
        g: Grader.

    Returns:
        Note of the sixth user's task.
    """
    for index in range(5):
        g.label(f"n{index}", f"user{index}", tool_of("new"), make_footprint(), store)
    return g.label("n5", "user5", tool_of("new"), make_footprint(), store)


def is_kept(store: Store, tool: dict[str, Any]) -> bool:
    """Tell whether the store has peers of a class.

    Args:
        store: Store.
        tool: Tool of the class.

    Returns:
        Whether the class exists.
    """
    return store.get(store.key_for("class", class_id(tool) or "")) is not None


def test_owner_with_ever_new_tools_cant_fill_the_store() -> None:
    """With the default limit, other owners still get grades for new tools."""
    store, g = make_store(max_namespace_size=256 * 1024), grader()
    for index in range(3000):
        tool = tool_of(f"made-up-{index}")
        assert g.label(f"t{index}", OWNER, tool, make_footprint(), store) is None
    assert is_kept(store, tool_of("made-up-199"))
    assert not is_kept(store, tool_of("made-up-200"))
    assert grade_new_tool(store, g) is not None


def test_owner_with_many_tasks_cant_fill_the_store() -> None:
    """Notes of one owner's tasks don't use up the store, nor stop grades."""
    store, g = make_store(max_namespace_size=2 * 1024 * 1024), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    for index in range(MAX_NOTES_PER_OWNER * 3):
        assert g.label(f"t{index}", OWNER, TOOL, make_footprint(), store) is not None
    assert store.get(store.key_for("task", f"t{MAX_NOTES_PER_OWNER - 1}")) is not None
    assert store.get(store.key_for("task", f"t{MAX_NOTES_PER_OWNER}")) is None
    assert grade_new_tool(store, g) is not None


def test_notes_around_the_end_of_the_day_cant_fill_the_store() -> None:
    """Notes of two days in a row, of the largest class, fit into 2 MiB."""
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    store = make_store(clock=lambda: now[0], max_namespace_size=2 * 1024 * 1024)
    g, tool = grader(), {"identifiers": ["x" * (MAX_CLASS_SIZE - 2)]}
    for index in range(5):
        g.label(f"p{index}", f"other{index}", tool, make_footprint(), store)

    def run(day: str, tasks: range) -> None:
        """Grade tasks of one owner.

        Args:
            day: Start of the tasks' identifiers.
            tasks: Numbers of the tasks.
        """
        for index in tasks:
            assert g.label(f"{day}{index}", OWNER, tool, make_footprint(), store)

    run("a", range(1))
    now[0] += timedelta(hours=23, minutes=59)
    run("a", range(1, MAX_NOTES_PER_OWNER + 1))
    assert store.get(store.key_for("task", f"a{MAX_NOTES_PER_OWNER}")) is None
    now[0] += timedelta(minutes=2)
    run("b", range(MAX_NOTES_PER_OWNER))
    # the limit starts again after a day; both days' notes are in the store
    for task in ("a1", f"b{MAX_NOTES_PER_OWNER - 1}"):
        assert store.get(store.key_for("task", task)) is not None
    assert grade_new_tool(store, g) is not None


@pytest.mark.parametrize("error", [StoreFullError("full"), ValueError("large")])
def test_refused_note_doesnt_count(error: Exception) -> None:
    """Notes that the store refuses don't use up the owner's limit.

    Args:
        error: Error of the store.
    """
    store, g = make_store(), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    refusing = MagicMock(wraps=store)
    refusing.set.side_effect = error
    for index in range(3):
        g.label(f"t{index}", OWNER, TOOL, make_footprint(), refusing)
    assert store.get(store.key_for("notes", OWNER)) == 0


def test_task_without_owner_adds_no_class() -> None:
    """A task without owner, of a class that isn't stored, stores nothing."""
    backend = MemoryStoreBackend()
    store = make_store(backend)
    assert grader().label("t", None, TOOL, make_footprint(), store) is None
    assert not backend._entries


def test_tasks_without_owner_share_a_limit_of_notes() -> None:
    """Tasks without owner count as those of one owner for the notes."""
    store, g = make_store(), grader()
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    store.increment(store.key_for("notes", ""), MAX_NOTES_PER_OWNER)
    assert g.label("t", None, TOOL, make_footprint(), store) is not None
    assert store.get(store.key_for("task", "t")) is None


def test_task_over_the_class_limit_stores_nothing() -> None:
    """Over the limit, a new class gets no label, no peers and no note."""
    backend = MemoryStoreBackend()
    store, g = make_store(backend), grader(max_classes_per_owner=2)
    for name in ("a", "b"):
        g.label(name, OWNER, tool_of(name), make_footprint(), store)
    before = len(backend._entries)
    assert g.label("c", OWNER, tool_of("c"), make_footprint(), store) is None
    assert len(backend._entries) == before


def test_existing_classes_work_over_the_class_limit() -> None:
    """An owner over the limit is graded in, and a peer of, existing classes."""
    store, g = make_store(), grader(max_classes_per_owner=1)
    g.label("a", OWNER, tool_of("a"), make_footprint(), store)
    assert g.label("b", OWNER, TOOL, make_footprint(), store) is None
    seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
    assert g.label("c", OWNER, TOOL, make_footprint(), store) is not None
    # also a task that was refused before, delivered again
    assert g.label("b", OWNER, TOOL, make_footprint(), store) is not None
    assert len(store.get(store.key_for("class", class_id(TOOL) or ""))) == 7


def test_only_the_first_task_of_a_class_counts() -> None:
    """More tasks of a class, of whichever owner, use up no limit."""
    store, g = make_store(), grader(max_classes_per_owner=2)
    seed(store, [1.0], g)
    for index in range(5):
        g.label(f"x{index}", OWNER, TOOL, make_footprint(), store)
        g.label(f"a{index}", OWNER, tool_of("a"), make_footprint(), store)
    assert store.get(store.key_for("classes", OWNER)) == 1


def test_class_limit_ends_with_the_store_ttl() -> None:
    """The limit counts the classes that an owner added within `max_ttl`."""
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    store, g = make_store(clock=lambda: now[0]), grader(max_classes_per_owner=1)
    g.label("a", OWNER, tool_of("a"), make_footprint(), store)
    now[0] += timedelta(days=29)
    g.label("b", OWNER, tool_of("b"), make_footprint(), store)
    assert not is_kept(store, tool_of("b"))
    now[0] += timedelta(days=1)
    g.label("c", OWNER, tool_of("c"), make_footprint(), store)
    assert is_kept(store, tool_of("c"))


@pytest.mark.parametrize("error", [StoreFullError("full"), ValueError("large")])
def test_refused_class_doesnt_count(error: Exception) -> None:
    """Classes that the store refuses don't use up the owner's limit.

    Args:
        error: Error of the store.
    """
    store, g = make_store(), grader(max_classes_per_owner=1)
    full = MagicMock(wraps=store)
    full.set.side_effect = error
    for index in range(3):
        g.label(f"t{index}", OWNER, tool_of("a"), make_footprint(), full)
    g.label("u", OWNER, tool_of("a"), make_footprint(), store)
    assert is_kept(store, tool_of("a"))


def test_class_counts_if_the_store_may_have_kept_it() -> None:
    """After an unclear failure, the class counts, rather than being free."""
    store, g = make_store(), grader()
    failing = MagicMock(wraps=store)
    failing.set.side_effect = StoreError("timeout")
    g.label("t", OWNER, tool_of("a"), make_footprint(), failing)
    assert store.get(store.key_for("classes", OWNER)) == 1


def test_failure_to_give_back_a_class_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If the count can't be corrected, the plugin goes on.

    Args:
        caplog: Captured logs.
    """
    store, g = make_store(), grader()

    def increment(key: str, by: int = 1, **options: Any) -> int | None:
        """Fail to decrement.

        Args:
            key: Key.
            by: Increment.
            options: Other arguments.

        Returns:
            New value.
        """
        if by < 0:
            raise StoreError("down")
        return store.increment(key, by, **options)

    failing = MagicMock(wraps=store)
    failing.set.side_effect = StoreFullError("full")
    failing.increment.side_effect = increment
    with caplog.at_level(logging.WARNING):
        assert g.label("t", OWNER, TOOL, make_footprint(), failing) is None
    assert "not corrected" in caplog.text


def test_failing_counters_store_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """Without counting, no class is added and no note kept.

    Args:
        caplog: Captured logs.
    """
    store, g = make_store(), grader()
    failing = MagicMock(wraps=store)
    failing.increment.side_effect = StoreError("down")
    with caplog.at_level(logging.WARNING):
        assert g.label("a", OWNER, tool_of("a"), make_footprint(), failing) is None
        assert not is_kept(store, tool_of("a"))
        seed(store, [1.0, 2.0, 3.0, 4.0, 5.0], g)
        assert g.label("t", OWNER, TOOL, make_footprint(), failing) is not None
    assert store.get(store.key_for("task", "t")) is None
    assert "failed" in caplog.text
    assert OWNER not in caplog.text


def test_owners_are_counted_under_hashes() -> None:
    """The store holds counters per owner, but no identifiers of owners."""
    backend = MemoryStoreBackend()
    store, g = make_store(backend), grader()
    g.label("t", OWNER, TOOL, make_footprint(), store)
    counters = [entry for entry in backend._entries.values() if entry.count is not None]
    assert len(counters) == 2
    assert OWNER not in repr(backend._entries)
