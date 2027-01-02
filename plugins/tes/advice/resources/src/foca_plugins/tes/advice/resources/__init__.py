"""Plugin `tes.advice.resources`: advise owners on the resources of TES tasks.

Tells the owner of a new task how many CPU cores and how much memory their
own earlier tasks of the same tool needed, as annotations in the task's
provenance. It never changes, rejects or routes tasks.

- `request`: derives the task's tool (cf. `tool`) and its scope (the user
  whose tasks may be used), reads the samples of both, and records the
  advice (cf. `advice`).
- `response`: once a backend accepted the task, notes under the gateway's
  task identifier which samples the task belongs to, as hashes.
- `on_task_finished` (a hook of proTES, not of FOCA's plugin engine, called
  once the final state of a task is stored): adds the task to these samples
  (cf. `stats`).

Advice for a user comes from tasks of this user only, never from those of
others, not even as totals. Design: `docs/design/right-sizing-advice.md` of
the repository. The plugin API is documented in FOCA's `docs/plugins.md`
(https://foca.readthedocs.io/en/latest/plugins/).
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

from foca.plugins import (
    BackendResponse,
    Context,
    InboundRequest,
    Plugin,
    Principal,
    Store,
    StoreError,
)
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from foca_plugins.tes.advice.resources.advice import Advice, advise
from foca_plugins.tes.advice.resources.stats import (
    MAX_CORES,
    MAX_RAM_GB,
    MAX_SAMPLES,
    TASK_TAG_LENGTH,
    add_sample,
    make_sample,
    read_samples,
    requested,
)
from foca_plugins.tes.advice.resources.tool import INTERPRETERS, task_tool

__all__ = ["Resources", "ResourcesConfig", "ResourcesParams", "ServiceClient"]

KEYED = "hk:"
"""Start of the store's keys that are hashed with the operator's secret."""

_Name = Annotated[str, StringConstraints(min_length=1, max_length=255)]


class ServiceClient(BaseModel):
    """A service client, as its tokens name it.

    Attributes:
        issuer: Issuer of its tokens.
        client_id: Its client ID.
    """

    model_config = ConfigDict(extra="forbid")

    issuer: _Name
    client_id: _Name


class ResourcesConfig(BaseModel):
    """Admin settings (`plugins.available."tes.advice.resources".config`).

    Attributes:
        min_samples: Fewest completed tasks of the same tool and user that
            advice to request less needs.
        samples: Most tasks kept per tool and user, the latest ones; up to
            seven failed ones come on top.
        headroom: Factor on top of what earlier tasks used.
        retention: Seconds for which a finished task counts; at most the
            store's `max_ttl`.
        pending_ttl: Seconds for which the plugin waits for a task to
            finish; tasks that take longer don't count.
        max_new_keys: Most tools of one owner that count within `retention`:
            new ones, and ones in use for longer than that.
        max_pending: Most tasks of one owner that the plugin notes within
            `pending_ttl`, also those that have finished.
        single_user_clients: Service clients that serve a single user each:
            only their tasks may be used if they name no user they act for.
        interpreters: Programs whose script counts as the tool; names
            without version also match those with one (`python3.13`).
    """

    model_config = ConfigDict(extra="forbid")

    min_samples: int = Field(default=5, ge=1)
    samples: int = Field(default=20, ge=1, le=MAX_SAMPLES)
    headroom: float = Field(default=1.25, ge=1, le=10)
    retention: float = Field(default=30 * 86400, ge=60, allow_inf_nan=False)
    pending_ttl: float = Field(default=7 * 86400, ge=60, allow_inf_nan=False)
    max_new_keys: int = Field(default=50, ge=1)
    max_pending: int = Field(default=1000, ge=1)
    single_user_clients: list[ServiceClient] = []
    interpreters: list[_Name] = list(INTERPRETERS)

    @model_validator(mode="after")
    def _enough_samples(self) -> "ResourcesConfig":
        """Refuse settings with which there would never be advice.

        Returns:
            The settings.

        Raises:
            ValueError: `min_samples` is above `samples`.
        """
        if self.min_samples > self.samples:
            raise ValueError("min_samples must be at most samples")
        return self


class ResourcesParams(BaseModel):
    """Parameters of the plugin in a pipeline step: none."""

    model_config = ConfigDict(extra="forbid")


class Resources(Plugin[ResourcesConfig, ResourcesParams]):
    """Advise owners on the CPU cores and memory that their tasks request.

    Attributes:
        settings: Validated admin settings.
    """

    Config = ResourcesConfig
    Params = ResourcesParams
    apis = frozenset({"tes"})
    maturity = "experimental"
    description = (
        "Advises the owner of a new TES task, in its provenance, on the CPU"
        " cores and memory to request, from the owner's own earlier tasks of"
        " the same tool: what they used, where that is measured, and their run"
        " times. Never changes tasks, and never uses tasks of other users."
    )
    data_stored = (
        "Per user and tool (one keyed hash of both): requested CPU cores and"
        " memory, run time, end and, where measured, cores used, memory peak"
        " and whether memory ran out, of the last 'samples' finished tasks"
        " and up to seven failed ones, each with the start of a keyed hash of"
        " its identifier; a task counts for 'retention' after its end, and is"
        " deleted with the next one that finishes after that, or with the"
        " entry 'retention' after the end of the last one (so at the latest"
        " twice 'retention' after its own end)",
        "Per task that hasn't finished, by a keyed hash of its identifier:"
        " the keyed hashes of its user and tool, and of its owner, for up to"
        " 'pending_ttl'",
        "Per owner (keyed hash): the number of tools counted, for up"
        " to 'retention', and of tasks noted, for up to 'pending_ttl'",
        "Advice in the provenance of the owner's tasks (CPU cores, memory and"
        " what they come from), kept as long as the task",
    )

    settings: ResourcesConfig

    def setup(self, config: ResourcesConfig) -> None:
        """Keep the settings; idempotent.

        Args:
            config: Validated admin settings.
        """
        self.settings = config

    def on_request(self, request: InboundRequest, ctx: Context) -> None:
        """Record the advice for a new task; the task stays as it is.

        Args:
            request: Inbound request (not read: other plugins may have
                changed the task).
            ctx: Context of the call; its `original` has the task as the
                owner sent it.
        """
        task = ctx.original
        reason, advice = self._advise(task, ctx)
        given = "none"
        if advice is not None:
            for name in ("cpu_cores", "cpu_basis", "ram_gb", "ram_basis"):
                value = getattr(advice, name)
                if value is not None:
                    ctx.record(name, value)
                    given, reason = "given", None
            if advice.withheld:
                # also next to advice on cores
                reason = "failed_tasks"
        ctx.record("advice", given)
        if reason:
            ctx.record("reason", reason)

    def _advise(self, task: Any, ctx: Context) -> tuple[str | None, Advice | None]:
        """Get the advice for a task, and note its keys for later phases.

        Args:
            task: Task as the owner sent it.
            ctx: Context of the call; gets the keys in its state.

        Returns:
            Why there is no advice, if there is none, and the advice, if samples could
            be read.
        """
        reason, scope = self._scope(ctx.principal)
        if scope is None:
            return reason, None
        tool = task_tool(task, self.settings.interpreters)
        if tool is None:
            return "no_tool", None
        store = ctx.store
        if store is None or store.mode != "shared":
            # the process that learns from finished tasks is another one
            return "store_not_shared", None
        key = store.key_for("samples", *scope, tool)
        if not key.startswith(KEYED):
            return "store_not_keyed", None
        try:
            samples = (
                read_samples(
                    store,
                    key,
                    self.settings.retention,
                    datetime.now(UTC),
                    limit=self.settings.samples,
                )
                or []
            )
        except StoreError as exc:
            ctx.log.warning("Samples not read: %s", type(exc).__name__)
            reason, samples = "store_error", []
        else:
            completed = sum(sample.completed for sample in samples)
            few = completed < self.settings.min_samples
            reason = "few_samples" if few else "no_change"
        # the user that a client names is the client's word: budgets are per
        # owner, without it, so that naming many users doesn't add room
        ctx.state.update(key=key, owner=store.key_for("owner", *scope[:3]))
        resources = task.get("resources")
        return reason, advise(
            samples,
            cpu_cores=requested(resources, "cpu_cores", MAX_CORES),
            ram_gb=requested(resources, "ram_gb", MAX_RAM_GB),
            min_samples=self.settings.min_samples,
            headroom=self.settings.headroom,
        )

    def _scope(
        self, principal: Principal
    ) -> tuple[str | None, tuple[str, str, str, str] | None]:
        """Get the user whose tasks may be used for a caller's advice.

        Args:
            principal: Caller.

        Returns:
            Why there is none, if so; else issuer, subject type and subject
            of the owner, and the user that a service client acts for (empty
            if it names none, which only `single_user_clients` may).
        """
        if not principal.subject or principal.subject_type is None:
            return "no_owner", None
        issuer, acting_for = principal.issuer or "", principal.acting_for or ""
        if (
            principal.subject_type == "client"
            and not acting_for
            and not any(
                (client.issuer, client.client_id) == (issuer, principal.subject)
                for client in self.settings.single_user_clients
            )
        ):
            return "unattributed_client", None
        return None, (issuer, principal.subject_type, principal.subject, acting_for)

    def on_response(self, response: BackendResponse, ctx: Context) -> None:
        """Note which samples an accepted task belongs to once it finishes.

        Never fails: the task runs already. A task that can't be noted
        doesn't count later (annotation `learning`).

        Args:
            response: Response to the client (left unchanged).
            ctx: Context of the call (state: `key`, `owner`).
        """
        store, task_id = ctx.store, ctx.task_id
        if "key" not in ctx.state or store is None:
            return
        if task_id is None:
            ctx.record("learning", "no_task_id")
            return
        ttl = self.settings.pending_ttl
        owner = ctx.state["owner"]
        try:
            used = store.increment(
                store.key_for("pending", owner),
                ttl=ttl,
                limit=self.settings.max_pending,
            )
            if used is None:
                ctx.record("learning", "too_many_tasks")
                return
            store.set(
                store.key_for("task", task_id),
                {"key": ctx.state["key"], "owner": owner},
                ttl=ttl,
            )
        except (StoreError, ValueError) as exc:
            ctx.log.warning("Task not noted: %s", type(exc).__name__)
            ctx.record("learning", "store_error")

    def on_task_finished(self, event: Any, store: Store | None) -> None:
        """Add a finished task to the samples of its tool and user.

        A hook of proTES (`pro_tes.events.TaskFinished`). Events may come more
        than once: a task counts once. What was noted of the task is deleted
        last, so that an event that comes again after a failure still counts.

        Args:
            event: Finished task: `task_id`, `user_id`, `state`,
                `end_time`, `run_seconds`, `resources` and, from proTES
                versions that pass it, `measured`.
            store: The plugin's store; `None` if the gateway passes none.

        Raises:
            foca.plugins.StoreError: The store failed; the gateway logs it,
                and the task doesn't count.
            ValueError: The samples are larger than the store's
                `max_entry_size`; likewise.
        """
        task_id = getattr(event, "task_id", None)
        if store is None or not isinstance(task_id, str) or not task_id:
            return
        pending = store.key_for("task", task_id)
        noted = store.get(pending)
        if not isinstance(noted, Mapping):
            return
        key, owner = noted.get("key"), noted.get("owner")
        now = datetime.now(UTC)
        sample = make_sample(event, pending[-TASK_TAG_LENGTH:], now)
        if (
            sample is not None
            and getattr(event, "user_id", None)
            and isinstance(key, str)
            and isinstance(owner, str)
        ):
            add_sample(
                store,
                key,
                sample,
                budget=store.key_for("tools", owner),
                max_keys=self.settings.max_new_keys,
                limit=self.settings.samples,
                retention=self.settings.retention,
                now=now,
            )
        store.delete(pending)
