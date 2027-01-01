"""Plugin `tes.data.placement`: logical work dir and location index for TES.

Workflow engines keep one logical work dir (a URL prefix that the admin
configures, e.g., `s3://work/`), while each Node keeps the objects in its
own storage. The plugin maps the logical prefix to the physical storage of
each Node and keeps a location index in FOCA's plugin store: per owner and
logical URL, the Node whose storage holds the object.

`forward` (per attempt): the URL of each logical input (`inputs[].url`) is
rewritten to the physical URL at the Node that the index names (or the
admin's default Node; otherwise the task is rejected); outputs written to a
Node's storage (`outputs[].url` below a Node's physical prefix) are noted.
`response` (the accepted attempt): those outputs are noted in the index,
under their logical URL. `on_task_finished` (a hook of proTES, not of FOCA's
plugin engine): once the task completed, they are recorded as written, so that
the write that ended last wins; those of other tasks are dropped. The task as
stored and returned by the gateway keeps its logical URLs, as `forward`
changes only the copy for the backend.
By default, every URL in the work dir or at a Node is mapped into the
caller's own directory at the Node (`owner_segment()`), tasks without an
owner that use them are refused (403), and other spellings of URLs at a
storage host are refused (400). With `owner_qualified_urls`, URLs may name
the caller's own directory, which then isn't mapped into it again;
`shared_work_dir` keeps one shared layout.

The TES variant of the API-independent part in `index.py` (settings,
mapping, index, abstract plugin). Part of federated data placement
(elixir-cloud-aai/generic-issues#235): outputs stay at the Node that
computed them, and tasks go to their data. The index holds no credentials:
the backends' own storage access is unchanged.

The plugin API is documented in FOCA's `docs/plugins.md`
(https://foca.readthedocs.io/en/latest/plugins/).
"""

from collections.abc import Mapping, MutableMapping
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from foca_plugins.tes.data.placement.index import (
    MAX_URL_DEPTH,
    InvalidUrl,
    LocationIndex,
    LocationIndexConfig,
    LocationIndexPlugin,
    LookupBudgetExceeded,
    NodeStorage,
    StorageMap,
    owner_segment,
    unsafe_path,
)

__all__ = [
    "MAX_URL_DEPTH",
    "InvalidUrl",
    "LocationIndex",
    "LocationIndexConfig",
    "LocationIndexPlugin",
    "LookupBudgetExceeded",
    "NodeStorage",
    "Placement",
    "PlacementConfig",
    "PlacementParams",
    "StorageMap",
    "owner_segment",
    "unsafe_path",
]


class PlacementConfig(LocationIndexConfig):
    """Admin settings (`plugins.available."tes.data.placement".config`).

    The settings of `LocationIndexConfig`.
    """


class PlacementParams(BaseModel):
    """Parameters of the plugin in a pipeline step: none."""

    model_config = ConfigDict(extra="forbid")


class Placement(LocationIndexPlugin):
    """Map the logical work dir to each Node's storage, and index outputs."""

    Config: ClassVar[type[BaseModel]] = PlacementConfig
    Params: ClassVar[type[BaseModel]] = PlacementParams
    apis = frozenset({"tes"})
    maturity = "experimental"
    description = (
        "Maps a logical work dir (a URL prefix) to the storage of each Node:"
        " logical input URLs are rewritten to the Node that holds the object,"
        " by a location index of the caller's earlier outputs at Nodes, or to"
        " a default Node; the task as returned keeps its logical URLs. Each"
        " owner's objects are kept in a directory of its own at each Node;"
        " tasks without an owner that use the work dir are refused (403), as"
        " are other spellings of URLs at a storage host (400)."
    )

    def inputs(self, payload: Any) -> list[MutableMapping[str, Any]]:
        """Get the inputs of a TES task that have URLs.

        Args:
            payload: TES task for the backend.

        Returns:
            Inputs (`inputs[]`) whose `url` is a string; inputs with
            `content` have none.
        """
        return _items(payload, "inputs")

    def outputs(self, payload: Any) -> list[MutableMapping[str, Any]]:
        """Get the outputs of a TES task that have URLs.

        Args:
            payload: TES task for the backend.

        Returns:
            Outputs (`outputs[]`) whose `url` is a string.
        """
        return _items(payload, "outputs")

    def is_directory(self, item: Mapping[str, Any]) -> bool:
        """Check whether a TES output is a directory.

        Args:
            item: Output (`outputs[]`).

        Returns:
            Whether its `type` is `DIRECTORY`.
        """
        return item.get("type") == "DIRECTORY"


def _items(payload: Any, name: str) -> list[MutableMapping[str, Any]]:
    """Get the items of a list of a task that have a string `url`.

    Args:
        payload: TES task, or anything else.
        name: Name of the list, `inputs` or `outputs`.

    Returns:
        Items; none if the payload or the list is of another type.
    """
    items = payload.get(name) if isinstance(payload, MutableMapping) else None
    if not isinstance(items, list):
        return []
    return [
        item
        for item in items
        if isinstance(item, MutableMapping) and isinstance(item.get("url"), str)
    ]
