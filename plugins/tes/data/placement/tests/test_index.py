"""Tests of the API-independent part of `tes.data.placement` (`index.py`)."""

from typing import Any

from foca.plugins import Principal, StoreError
from foca.plugins.testing import make_outbound
from pydantic import ValidationError
import pytest

from foca_plugins.tes.data.placement import index as index_module
from foca_plugins.tes.data.placement.index import (
    MAX_URL_DEPTH,
    InvalidUrl,
    LocationIndex,
    LocationIndexConfig,
    LocationIndexPlugin,
    LookupBudgetExceeded,
    StorageMap,
    check_prefix,
    enclosing,
    normalize,
    owner,
    redact,
    unsafe_path,
)

NODES = {
    "fi": {"prefix": "s3://fi-work/"},
    "cz": {"prefix": "https://cz.example.org/w"},
}


def make_config(**changes: Any) -> LocationIndexConfig:
    """Build admin settings.

    Args:
        changes: Settings that differ from the defaults of the tests.

    Returns:
        Settings.
    """
    return LocationIndexConfig.model_validate(
        {"prefix": "s3://work/", "nodes": NODES} | changes
    )


class DictStore:
    """Plugin store that keeps its entries in a dict, with readable keys."""

    def __init__(self) -> None:
        """Create the store."""
        self.entries: dict[str, Any] = {}
        self.reads: list[str] = []
        self.ttls: list[float | None] = []

    def key_for(self, *parts: str) -> str:
        """Join the parts.

        Args:
            parts: Parts.

        Returns:
            Key.
        """
        return "|".join(parts)

    def get(self, key: str, default: Any = None) -> Any:
        """Get an entry.

        Args:
            key: Key.
            default: Value if there's no entry.

        Returns:
            Entry, or `default`.
        """
        self.reads.append(key)
        return self.entries.get(key, default)

    def increment(
        self, key: str, by: int = 1, *, ttl: float | None = None, limit: int = 0
    ) -> int | None:
        """Increment a counter up to a limit.

        Args:
            key: Key.
            by: Increment.
            ttl: Time to live.
            limit: Most value.

        Returns:
            New value, or `None` above the limit.
        """
        value = self.entries.get(key, 0) + by
        if value > limit:
            return None
        self.entries[key] = value
        self.ttls.append(ttl)
        return int(value)

    def set(self, key: str, value: Any, *, ttl: float | None = None) -> None:
        """Set an entry.

        Args:
            key: Key.
            value: Value.
            ttl: Time to live.
        """
        self.entries[key] = value
        self.ttls.append(ttl)


OWNER = ("iss", "user", "alice", "")


def test_config_normalizes_prefixes() -> None:
    """Prefixes get lowercase schemes and hosts, and a trailing slash."""
    config = make_config(prefix="S3://Work/Run")
    assert config.prefix == "s3://work/Run/"
    assert config.nodes["cz"].prefix == "https://cz.example.org/w/"
    assert config.default_node is None
    assert config.node_label == "node"
    assert config.ttl is None
    assert config.max_urls == 100
    assert config.max_task_urls == 1000
    assert config.max_lookups == 1000
    assert config.max_writes_per_owner == 1000
    assert config.index_unattributed_clients is False
    assert config.budget_window == 86_400


@pytest.mark.parametrize(
    "prefix",
    [
        "work/",
        "1s3://work/",
        "s3:///path",
        "https://user:secret@host/work/",
        "https://host/work/?sig=1",
        "https://host/work/#frag",
        "https://host/my work/",
        "https://host/a/../b/",
        "https://host/a/%2E%2E/b/",
        "https://host/./b/",
        "https://h%6Fst/work/",
    ],
)
def test_check_prefix_refuses_invalid(prefix: str) -> None:
    """Prefixes need a scheme and host, and no credentials or odd parts.

    Args:
        prefix: Invalid prefix.
    """
    with pytest.raises(ValueError, match="Prefixes"):
        check_prefix(prefix)


def test_unsafe_path_allows_ordinary_names() -> None:
    """Names with dots, semicolons or encoded characters are safe."""
    for path in ("a..b/.c/d.txt", "a;b/c", "a%20b", "", "x/", "%61"):
        assert unsafe_path(path) is ("%" in path)


def test_check_prefix_allows_dots_in_names() -> None:
    """Dots inside names aren't dot segments."""
    assert check_prefix("s3://work/a..b/.c") == "s3://work/a..b/.c/"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"default_node": "de"}, "default_node 'de' is not in nodes"),
        ({"nodes": {}}, "at least 1"),
        ({"nodes": {"FI": {"prefix": "s3://a/"}}}, "Invalid Node name"),
        (
            {"nodes": {"fi": {"prefix": "s3://a/"}, "cz": {"prefix": "s3://a/b/"}}},
            "overlap",
        ),
        (
            {"nodes": {"fi": {"prefix": "s3://a/b/"}, "cz": {"prefix": "s3://a/"}}},
            "overlap",
        ),
        ({"nodes": {"fi": {"prefix": "s3://work/fi/"}}}, "overlaps the logical"),
        ({"nodes": {"fi": {"prefix": "s3://"}}}, "host or bucket"),
        (
            {"prefix": "s3://work/run/", "nodes": {"fi": {"prefix": "s3://work/"}}},
            "overlaps the logical",
        ),
        ({"nodes": {"fi": {"prefix": "s3://a/", "other": 1}}}, "Extra inputs"),
        ({"other": 1}, "Extra inputs"),
        ({"ttl": 0.5}, "greater than or equal to 1"),
        ({"ttl": float("inf")}, "finite number"),
        ({"max_urls": 0}, "greater than or equal to 1"),
        ({"max_task_urls": 0}, "greater than or equal to 1"),
    ],
)
def test_config_refuses_invalid(changes: dict[str, Any], message: str) -> None:
    """Invalid settings fail at startup.

    Args:
        changes: Invalid settings.
        message: Part of the error message.
    """
    with pytest.raises(ValidationError, match=message):
        make_config(**changes)


def test_config_needs_identity_node_as_default() -> None:
    """Unknown objects are at the Node whose prefix is the logical one."""
    nodes = {"cz": {"prefix": "s3://work/"}, "fi": {"prefix": "s3://fi/"}}
    with pytest.raises(ValidationError, match="default_node must be 'cz'"):
        make_config(nodes=nodes, default_node="fi")
    assert make_config(nodes=nodes).default_node is None


def test_config_allows_node_equal_to_logical_prefix() -> None:
    """A Node's prefix may be the logical prefix itself (identity)."""
    config = make_config(
        nodes={"cz": {"prefix": "s3://work"}, "fi": {"prefix": "s3://fi/"}},
        default_node="cz",
    )
    assert config.nodes["cz"].prefix == config.prefix


def test_normalize_keeps_paths() -> None:
    """Only scheme and host are lowercased; other strings stay as they are."""
    assert normalize("HTTPS://Host.Org/Path/A") == "https://host.org/Path/A"
    assert normalize("HTTPS://Host.Org") == "https://host.org"
    assert normalize("no-scheme/Path") == "no-scheme/Path"


def test_normalize_drops_default_ports() -> None:
    """URLs with the default port of HTTP(S) match those without."""
    assert normalize("HTTPS://Host.Org:443/a") == "https://host.org/a"
    assert normalize("http://host.org:80/a") == "http://host.org/a"
    assert normalize("https://host.org:8443/a") == "https://host.org:8443/a"
    assert normalize("s3://bucket:443/a") == "s3://bucket:443/a"
    storage = StorageMap.from_config(make_config(prefix="https://work.org/w/"))
    assert storage.relative("https://work.org:443/w/a") == "a"


def test_normalize_decodes_unreserved_host_characters() -> None:
    """Hosts with percent-encoded letters match their plain spelling."""
    assert normalize("https://wor%6B.Org/a%62") == "https://work.org/a%62"
    assert normalize("https://h%2Fx.org/a") == "https://h%2fx.org/a"
    storage = StorageMap.from_config(make_config(prefix="https://work.org/w/"))
    assert storage.relative("https://wor%6B.org/w/a") == "a"
    assert storage.locate("s3://fi-wor%6b/x") == ("fi", "x")


def test_storage_map_maps_logical_urls() -> None:
    """Logical URLs map to the same path below each Node's prefix."""
    storage = StorageMap.from_config(make_config())
    assert storage.relative("S3://WORK/run/a.txt") == "run/a.txt"
    assert storage.relative("s3://work/") == ""
    assert storage.relative("s3://work") == ""
    assert storage.relative("s3://other/run/a.txt") is None
    assert storage.relative("s3://workshop/a") is None
    assert storage.physical("run/a.txt", "cz") == "https://cz.example.org/w/run/a.txt"
    assert storage.physical("", "fi") == "s3://fi-work/"


@pytest.mark.parametrize(
    "url",
    [
        "s3://work/../secret",
        "s3://work/run/%2e%2e/x",
        "s3://work/run/./x",
        "s3://work/run/..",
        "s3://work/a?b",
        "s3://work/a#b",
        "s3://work/a\\..\\b",
        "s3://work/a b",
        "s3://work/..%2f..%2fother/x",
        "s3://work/a/..%5cx",
        "s3://work/%252e%252e/x",
        "s3://work/a/..;/b",
        "s3://work/a/%3Fx",
        "s3://work/%61",
        "s3://work?x=1",
        "s3://work#x",
    ],
)
def test_storage_map_refuses_unsafe_logical_urls(url: str) -> None:
    """Logical URLs whose physical URL could leave the prefix are refused.

    Args:
        url: Unsafe logical URL.
    """
    storage = StorageMap.from_config(make_config())
    with pytest.raises(InvalidUrl):
        storage.relative(url)


def test_storage_map_locates_physical_urls() -> None:
    """Physical URLs below a Node's prefix give the Node and logical path."""
    storage = StorageMap.from_config(make_config())
    assert storage.locate("s3://fi-work/run/b") == ("fi", "run/b")
    assert storage.locate("https://CZ.example.org/w/run/") == ("cz", "run/")
    assert storage.locate("https://cz.example.org/w") == ("cz", "")
    assert storage.locate("https://cz.example.org/wx/a") is None
    assert storage.locate("s3://work/run/b") is None
    for unsafe in (
        "s3://fi-work/run/../../x",
        "s3://fi-work/run?x=1",
        "s3://fi-work?x=1",
        "s3://fi-work/%61",
    ):
        with pytest.raises(InvalidUrl):
            storage.locate(unsafe)


def test_storage_map_nodes_are_read_only() -> None:
    """The cached prefix hosts can't go stale: the Nodes can't change."""
    nodes = {"fi": "s3://fi-work/"}
    storage = StorageMap(prefix="s3://work/", nodes=nodes)
    nodes["cz"] = "https://cz.example.org/w/"
    assert dict(storage.nodes) == {"fi": "s3://fi-work/"}
    with pytest.raises(TypeError):
        storage.nodes["cz"] = "https://cz.example.org/w/"  # type: ignore[index]


def test_spelling_check_reads_prefix_hosts_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The prefixes' hosts and segments are computed once, not per URL.

    Args:
        monkeypatch: Patches `_client_host` to count its calls.
    """
    nodes = {f"n{i}": {"prefix": f"https://n{i}.example.org/w/"} for i in range(8)}
    storage = StorageMap.from_config(make_config(nodes=nodes))
    storage.check_spelling("https://other.example.org/x")
    calls: list[str] = []
    original = index_module._client_host

    def counting(url: str) -> str | None:
        calls.append(url)
        return original(url)

    monkeypatch.setattr(index_module, "_client_host", counting)
    storage.check_spelling("https://other.example.org/y")
    assert calls == ["https://other.example.org/y"]
    with pytest.raises(InvalidUrl):
        storage.check_spelling("https:n7.example.org/w/x")


def test_enclosing_lists_directories() -> None:
    """Paths come with their enclosing directories, longest first."""
    assert enclosing("run/a/b.txt") == ["run/a/b.txt", "run/a", "run", ""]
    assert enclosing("run/a/") == ["run/a", "run", ""]
    assert enclosing("") == [""]
    deep = "/".join(f"d{i}" for i in range(40))
    assert len(enclosing(deep)) == MAX_URL_DEPTH
    assert enclosing(deep)[0] == deep


def test_owner_needs_identified_caller() -> None:
    """Owners are issuer, type, subject and the user acted for."""
    assert owner(Principal()) is None
    assert owner(Principal(subject="alice")) == ("", "user", "alice", "")
    assert owner(
        Principal(subject="c", subject_type="client", issuer="i", acting_for="bob")
    ) == ("i", "client", "c", "bob")
    client = Principal(subject="c", subject_type="client", issuer="i")
    assert owner(client) is None
    assert owner(client, unattributed_clients=True) == ("i", "client", "c", "")


def test_index_limits_reads() -> None:
    """Reads beyond `max_reads` raise; cached paths take none."""
    store = DictStore()
    index = LocationIndex(store, OWNER, ["fi"], max_reads=3)  # type: ignore[arg-type]
    assert index.node("a/b") is None  # a/b, a, ""
    assert index.reads == 3
    assert index.node("a") is None  # cached
    with pytest.raises(LookupBudgetExceeded):
        index.node("c")


def test_index_reserves_writes() -> None:
    """Writes are taken from the owner's budget, up to its limit."""
    store = DictStore()
    index = LocationIndex(store, OWNER, ["fi"], ttl=60)  # type: ignore[arg-type]
    assert index.reserve(2, 3, 86_400)
    assert not index.reserve(2, 3, 86_400)
    assert index.reserve(1, 3, 86_400)
    assert store.entries["writes|iss|user|alice|"] == 3
    assert store.ttls == [86_400, 86_400]  # the window, not the entries' ttl


def test_index_checks_budget_without_taking_it() -> None:
    """The check reads the owner's budget and leaves it as it was."""
    store = DictStore()
    index = LocationIndex(store, OWNER, ["fi"])  # type: ignore[arg-type]
    assert index.within_budget(3, 3)
    assert not index.within_budget(4, 3)
    assert index.reserve(2, 3, 86_400)
    assert index.within_budget(1, 3)
    assert not index.within_budget(2, 3)
    assert store.entries["writes|iss|user|alice|"] == 2


def test_index_records_and_finds_nodes() -> None:
    """Recorded paths, and paths in recorded directories, are found."""
    store = DictStore()
    index = LocationIndex(store, OWNER, ["fi", "cz"], ttl=60)  # type: ignore[arg-type]
    index.record("run/dir/", "fi")
    index.record("run/dir/b.txt", "cz")
    assert store.entries == {
        "location|iss|user|alice||run/dir": {"node": "fi", "directory": True},
        "location|iss|user|alice||run/dir/b.txt": {"node": "cz"},
    }
    assert store.ttls == [60, 60]
    fresh = LocationIndex(store, OWNER, ["fi", "cz"])  # type: ignore[arg-type]
    assert fresh.node("run/dir/b.txt") == "cz"
    assert fresh.node("run/dir/sub/c.txt") == "fi"
    assert fresh.node("run/other") is None
    reads = len(store.reads)
    assert fresh.node("run/dir/sub/c.txt") == "fi"
    assert len(store.reads) == reads  # cached per index
    assert fresh.stale == 0


def test_file_entries_cover_no_paths_below() -> None:
    """Only directory entries cover the paths below them."""
    store = DictStore()
    index = LocationIndex(store, OWNER, ["fi", "cz"])  # type: ignore[arg-type]
    index.record("run/a", "fi")
    index.record("run", "cz", directory=True)
    assert index.node("run/a") == "fi"
    assert index.node("run/a/b") == "cz"
    assert LocationIndex(store, OWNER, ["fi", "cz"]).node("run/a/b") == "cz"  # type: ignore[arg-type]


def test_index_is_per_owner() -> None:
    """Entries of one owner are invisible to others."""
    store = DictStore()
    LocationIndex(store, OWNER, ["fi"]).record("a", "fi")  # type: ignore[arg-type]
    other = LocationIndex(store, ("iss", "user", "bob", ""), ["fi"])  # type: ignore[arg-type]
    assert other.node("a") is None


@pytest.mark.parametrize("value", [{"node": "de"}, {"node": 1}, ["fi"], "fi"])
def test_index_ignores_stale_entries(value: Any) -> None:
    """Entries of unknown Nodes, or of another shape, count as stale.

    Args:
        value: Stored value.
    """
    store = DictStore()
    store.entries["location|iss|user|alice||a"] = value
    index = LocationIndex(store, OWNER, ["fi"])  # type: ignore[arg-type]
    assert index.node("a") is None
    assert index.stale == 1


def test_index_ignores_extra_fields() -> None:
    """Later versions may add fields to entries."""
    store = DictStore()
    store.entries["location|iss|user|alice||a"] = {"node": "fi", "releasable": True}
    assert LocationIndex(store, OWNER, ["fi"]).node("a") == "fi"  # type: ignore[arg-type]


def test_abstract_plugin_needs_subclass() -> None:
    """The abstract plugin doesn't know where its API's URLs are."""
    plugin = LocationIndexPlugin("x", make_config())
    with pytest.raises(NotImplementedError):
        plugin.inputs({})
    with pytest.raises(NotImplementedError):
        plugin.outputs({})
    with pytest.raises(NotImplementedError):
        plugin._outputs_at_nodes(make_outbound({}).payload)
    assert plugin.is_directory({"type": "DIRECTORY"}) is False


def test_store_errors_propagate_from_index() -> None:
    """The index doesn't hide store failures."""

    class Failing(DictStore):
        """Store whose reads fail."""

        def get(self, key: str, default: Any = None) -> Any:
            """Fail.

            Args:
                key: Key.
                default: Value if there's no entry.

            Raises:
                StoreError: Always.
            """
            raise StoreError("down")

    with pytest.raises(StoreError):
        LocationIndex(Failing(), OWNER, ["fi"]).node("a")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("s3://work/a?X-Amz-Signature=SECRET", "s3://work/a"),
        (
            "https://alice:SECRET@host.org:8443/a/../b?s=SECRET",
            "https://host.org:8443/a/../b",
        ),
        ("https://host.org/a#SECRET?x", "https://host.org/a"),
        ("https://host.org?SECRET", "https://host.org"),
        ("https://[bad/a?SECRET", "https://[bad/a"),
        ("relative/a?SECRET", "relative/a"),
        ("https://a:p#SECRET@host.org/x", "https://host.org/x"),
        ("https://a:p?SECRET@host.org/x", "https://host.org/x"),
        ("https://host.org/w/a%3FX-Amz-Signature%3DSECRET", "https://host.org/w/a"),
        ("s3://work/a\tSECRET", "s3://work/a"),
        ("s3://work/a\\SECRET", "s3://work/a"),
        (" https://host.org/a b", ""),
        ("\n\t s3://work/a?SECRET", ""),
        ("s3://work/a\x01SECRET", "s3://work/a"),
        ("https:u:SECRET@host.org/a", "https://host.org/a"),
        ("HTTPS:///u:SECRET@host.org/a", "HTTPS://host.org/a"),
        ("file:///u:p@x/a", "file:///u:p@x/a"),
        ("file:u:SECRET@x/a", "file:x/a"),
        ("s3:u:SECRET@bucket/a", "s3:bucket/a"),
    ],
)
def test_redact(url: str, shown: str) -> None:
    """URLs in messages lose user info, and all from the first unsafe char.

    Args:
        url: URL.
        shown: Redacted URL.
    """
    assert redact(url) == shown
