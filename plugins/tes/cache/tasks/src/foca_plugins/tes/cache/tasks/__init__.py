"""Plugin `tes.cache.tasks`: count the tasks of an owner that repeat.

A job cache at the gateway, scoped to the task's owner, that recognises
inputs by their bytes, which the TES service hashes: the gateway never
reads them. This version only **counts** the tasks that could have been
copied from an earlier one; it doesn't stop or copy any.

- `request`: checks that the task can be cached (owner, images by digest,
  an input with an address, no streamed input, no reserved path, no
  declared network use, `cache.mode` not `off`; cf. `key`).
- `forward`: at the backends that the operator lists, computes the task's
  pre-key and adds the hash step (`hashstep.py`, cf. `step`) as the first
  executor, with its request file as an inline input, if the task's memory
  and size allow; notes the step's nonce under the gateway's task
  identifier. If the backend refuses the task with the step, FOCA sends it
  there once more, and the plugin leaves the step out. Later stages of the
  task get no step.
- `response`: records whether the accepted task got the step.
- `on_stage_finished` (a hook of proTES, not of FOCA's plugin engine,
  called before the gateway stores a finished task): reads the step's
  line, hides the step's log from the owner, stores an entry (pre-key and
  hash of the inputs, per owner) and counts whether an earlier task of
  the owner had the same; if the task failed and nothing proves that the
  user's command started, asks the gateway to run it once more without
  the step.

Design and limits: `DESIGN.md` of the plugin. The plugin API is documented
in FOCA's `docs/plugins.md` (https://foca.readthedocs.io/en/latest/plugins/),
the stages in proTES' `docs/plugins.md` ("Finished stages").
"""

from collections.abc import Mapping, Sequence
import copy
from datetime import UTC, datetime
import json
import logging
import math
import secrets
from typing import Any

from foca.plugins import (
    BackendResponse,
    Context,
    InboundRequest,
    OutboundRequest,
    Plugin,
    Principal,
    Store,
    StoreError,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator

from foca_plugins.tes.cache.tasks.key import DIGEST, NotCacheable, pre_key, task_parts
from foca_plugins.tes.cache.tasks.step import (
    COMMAND,
    STEP_VERSION,
    add_step,
    all_logs,
    find_line,
    keep_logs,
    looks_stepped,
    max_entries,
    run_seconds,
    user_started,
)

logger = logging.getLogger(__name__)

ENTRY_KEY = "task"
"""First part of the keys of entries (per owner and pre-key)."""

STEP_KEY = "step"
"""First part of the keys of the steps added to tasks (per task)."""

BUDGET_KEY = "budget"
"""First part of the keys of the owners' daily budgets of tasks."""

MAX_CORES = 10_000
"""Most requested cores that are taken for real: the counters are shared by all
owners and bounded, so one absurd request must not fill or falsify them."""

BUDGET_TTL = 86400.0
"""Seconds that an owner's daily budget is kept (its key names the day)."""

DONE_KEY = "done"
"""First part of the keys of tasks already counted (per task)."""

REPORT_KEY = "report"
"""First part of the keys of the daily counters (all owners)."""

NORMAL_STAGE = "normal"
"""Name of the stage that runs a task once more without the step."""

FAILED_STATES = frozenset({"EXECUTOR_ERROR", "SYSTEM_ERROR"})
"""Final states after which the safety rule may run a task again."""

MODES = frozenset({"off", "refresh"})
"""Values of the tag `<tag_prefix>mode`."""

TES_VERSION_LABEL = "tes.version"
"""Label of backends with their TES version (as proTES reads it)."""


def _digest_image(value: str) -> str:
    """Check that an image of the hash step is pinned by digest.

    Args:
        value: Image reference.

    Returns:
        The reference.

    Raises:
        ValueError: It has no well-formed digest.
    """
    name, _, digest = value.rpartition("@")
    if not name or not DIGEST.fullmatch(digest):
        raise ValueError("the hash step's image must be pinned by digest")
    return value


class StepBackend(BaseModel):
    """Settings of the hash step at one backend.

    Attributes:
        image: Image of the step at this backend (e.g., a mirror), pinned by
            digest; `step_image` if unset.
        max_bytes: Largest total size of a task's inputs that the step
            hashes; larger inputs aren't hashed (`skip=size`).
        max_task_bytes: Largest size of the outgoing task with the step
            (compact JSON); larger tasks get no step.
        default_ram_gb: Memory that the backend gives tasks that request
            none, in GB; such tasks get no step if unset.
    """

    model_config = ConfigDict(extra="forbid")

    image: str | None = Field(default=None, min_length=1, max_length=512)
    max_bytes: int = Field(default=10 * 1024**3, ge=0)
    max_task_bytes: int = Field(default=128 * 1024, ge=1024)
    default_ram_gb: float | None = Field(default=None, gt=0)

    @field_validator("image")
    @classmethod
    def _pinned(cls, value: str | None) -> str | None:
        """Refuse images without digest.

        Args:
            value: Image reference, if any.

        Returns:
            The reference.
        """
        return None if value is None else _digest_image(value)


class TasksConfig(BaseModel):
    """Admin settings (`plugins.available."tes.cache.tasks".config`).

    Attributes:
        step_image: Image of the hash step, pinned by digest (e.g.,
            `docker.io/elixircloud/foca-plugin-tes-cache-tasks-hashstep@sha256:…`).
        backends: Backends whose tasks get the hash step, by identifier,
            with their settings. None by default: no task gets the step, and
            nothing is counted. List only backends that run TES 1.1 or
            later and run executors on the platform of the step's image
            (`linux/amd64` for the published one), after asking their
            operators.
        step_memory_share: Share of a task's memory that the hash step may
            use; it lists only as many files and directories as fit.
        step_entry_bytes: Memory of the hash step per file or directory, in
            bytes (about 1.5 KiB with paths of 500 bytes).
        cache_ttl: Seconds that entries and the steps' nonces are kept; set
            it above the longest run time of tasks.
        entry_tasks: Most tasks kept per owner and pre-key, newest first.
        mutable_image_tags: Image tags that move; images with them (or
            without tag) are not cached.
        require_image_digest: Whether only images pinned by digest are
            cached. On by default: tags can move.
        tag_prefix: Prefix of the plugin's tags (`<prefix>mode`,
            `<prefix>network`); the caller's own tags under it are read, then
            removed from every task. Empty: no tags are read or removed.
        owner_daily_tasks: Most tasks per owner and day (UTC) that get the
            hash step, so that one owner can't fill the plugin's store and
            switch the cache off for all.
    """

    model_config = ConfigDict(extra="forbid")

    step_image: str = Field(min_length=1, max_length=512)
    backends: dict[str, StepBackend] = {}
    step_memory_share: float = Field(default=0.5, gt=0, le=1)
    step_entry_bytes: int = Field(default=2048, ge=512)
    cache_ttl: float = Field(default=7 * 86400, gt=0)
    entry_tasks: int = Field(default=8, ge=1, le=16)
    mutable_image_tags: list[str] = ["latest"]
    require_image_digest: bool = True
    tag_prefix: str = Field(default="cache.", max_length=64)
    owner_daily_tasks: int = Field(default=500, ge=1)

    @field_validator("step_image")
    @classmethod
    def _pinned(cls, value: str) -> str:
        """Refuse images without digest.

        Args:
            value: Image reference.

        Returns:
            The reference.
        """
        return _digest_image(value)


class TasksParams(BaseModel):
    """Parameters of the plugin in a pipeline step: none."""

    model_config = ConfigDict(extra="forbid")


class Tasks(Plugin[TasksConfig, TasksParams]):
    """Count the tasks of an owner that repeat, by a hash of their inputs.

    Attributes:
        settings: Validated admin settings.
    """

    Config = TasksConfig
    Params = TasksParams
    apis = frozenset({"tes"})
    capabilities = frozenset({"task-result-caching"})
    maturity = "experimental"
    description = (
        "Counts the tasks that could have been copied from an identical"
        " earlier task of the same owner: the TES service hashes the inputs"
        " in a first executor, and the gateway compares the hashes. Tasks"
        " are identical if their executors, input and output paths and"
        " input bytes are; only the caller's own tasks are compared."
    )
    data_stored = (
        "Per owner (hashed) and pre-key (a hash of the task's executors and"
        " paths): the hash of the input bytes, identifiers of the tasks at"
        " the gateway, run times and dates, for up to 'cache_ttl'",
        "Per owner (hashed) and day: the number of tasks that got the hash"
        " step, for one day",
        "Per task identifier: the nonce of its hash step, its backend's URL,"
        " the step's image and the key of its entry, and a mark that it was"
        " counted, for up to 'cache_ttl'",
        "Daily counters of all owners: tasks hashed, repeats, run time and"
        " core time that copies would have saved",
    )

    settings: TasksConfig

    def setup(self, config: TasksConfig) -> None:
        """Keep the settings; idempotent.

        Args:
            config: Validated admin settings.
        """
        self.settings = config

    def on_request(self, request: InboundRequest, ctx: Context) -> None:
        """Check whether the task can be cached; strip the plugin's tags.

        Never fails a request for the cache: tasks that can't be cached run
        as they are (annotations `cache: skipped` and `reason`).

        Args:
            request: Inbound request with the task (a copy).
            ctx: Context of the call.
        """
        task = request.payload
        tags: dict[str, str] = {}
        if isinstance(task, dict):
            tags = _strip_tags(task, self.settings.tag_prefix)
        reason = self._skip_reason(task, tags, ctx.principal)
        if reason is None:
            try:
                self._parts(task)
            except NotCacheable as exc:
                reason = exc.reason
        if reason is not None:
            ctx.record("cache", "skipped")
            ctx.record("reason", reason)
            return
        # nothing of the task: gateways store the state for later stages, and
        # refuse states that are large or hold signed URLs (e.g., in commands)
        ctx.state["mode"] = tags.get("mode") or "default"

    def _parts(self, task: Mapping[str, Any]) -> dict[str, Any]:
        """Get a task's parts of the pre-key, with the plugin's settings.

        Args:
            task: TES task.

        Returns:
            The parts (cf. `key.task_parts()`).

        Raises:
            NotCacheable: The task gets no hash step.
        """
        return task_parts(
            task,
            mutable_tags=self.settings.mutable_image_tags,
            require_digest=self.settings.require_image_digest,
        )

    def _skip_reason(
        self, task: Any, tags: Mapping[str, str], principal: Principal
    ) -> str | None:
        """Get why a task can't be cached, before its content is checked.

        Args:
            task: Payload of the request.
            tags: The caller's tags under `tag_prefix`, without the prefix.
            principal: Caller.

        Returns:
            Reason code, or `None` if it may be cached.
        """
        if _owner(principal) is None:
            return "no_owner"
        if principal.subject_type == "client" and not principal.acting_for:
            return "unattributed_client"
        if not isinstance(task, dict):
            return "invalid_task"
        return _tag_reason(tags)

    def on_forward(self, outbound: OutboundRequest, ctx: Context) -> None:
        """Add the hash step for this backend, if it is listed and fits.

        The step's nonce is stored under the gateway's task identifier
        before the task is sent, so that the finished stage can be checked;
        if that fails, the task gets no step. With the step, the plugin asks
        for a retry if the backend refuses the task; the retry, and later
        stages of the task (the safety rule's), get no step.

        Args:
            outbound: Outbound request to a backend (its payload a copy per
                attempt).
            ctx: Context of the call.
        """
        ctx.state.pop("stepped", None)
        ctx.state.pop("step_reason", None)
        if "mode" not in ctx.state or ctx.stage is not None:
            return
        if ctx.refusal_retry:
            self._forget_step(ctx)
            ctx.state["step_reason"] = "refused"
            return
        reason = self._add_step(outbound, ctx)
        if reason is None:
            ctx.state["stepped"] = True
            ctx.retry_on_refusal()
        else:
            ctx.state["step_reason"] = reason

    def _forget_step(self, ctx: Context) -> None:
        """Forget the step of an attempt that the backend refused.

        A store that fails here is no reason to fail the retry: a record that
        remains doesn't make the task one with the step (cf. `_has_step()`).

        Args:
            ctx: Context of the retry; its state is that from before the
                refused attempt, so the owner's budget is marked as used
                again if the attempt had the step.
        """
        if ctx.task_id is None or ctx.store is None:
            return
        try:
            key = ctx.store.key_for(STEP_KEY, ctx.task_id)
            if ctx.store.get(key) is not None:
                ctx.state["budgeted"] = True
                ctx.store.delete(key)
        except (StoreError, ValueError) as exc:
            ctx.log.warning("Refused step not forgotten: %s", type(exc).__name__)

    def _add_step(self, outbound: OutboundRequest, ctx: Context) -> str | None:
        """Add the hash step to an outbound task.

        Args:
            outbound: Outbound request to a backend.
            ctx: Context of the call (state: `mode`, `budgeted`).

        Returns:
            `None` if the step was added; otherwise the reason why not.
        """
        backend = outbound.backend
        settings = self.settings.backends.get(backend.id)
        task = outbound.payload
        if settings is None:
            return "backend_not_listed"
        if _tes_1_0(backend.labels.get(TES_VERSION_LABEL)):
            return "tes_1_0"
        if not isinstance(task, dict):
            return "invalid_task"
        if ctx.task_id is None or ctx.store is None or ctx.store.mode != "shared":
            # without a shared store, the worker that finishes the task
            # wouldn't find the step's record
            unknown = ctx.task_id is None or ctx.store is None
            return "no_task_id" if unknown else "store_not_shared"
        try:
            # of the task as it is now: plugins may have changed it since `request`
            parts = self._parts(task)
        except NotCacheable as exc:
            return exc.reason
        return self._step(outbound, settings, parts, ctx.task_id, ctx.store, ctx)

    def _step(
        self,
        outbound: OutboundRequest,
        settings: StepBackend,
        parts: Mapping[str, Any],
        task_id: str,
        store: Store,
        ctx: Context,
    ) -> str | None:
        """Add the hash step to an outbound task, if it fits.

        Args:
            outbound: Outbound request to a listed backend, with a task.
            settings: The backend's settings of the step.
            parts: The task's parts of the pre-key.
            task_id: Identifier of the task at the gateway.
            store: The plugin's store.
            ctx: Context of the call (state: `mode`, `budgeted`).

        Returns:
            `None` if the step was added; otherwise the reason why not.
        """
        backend = outbound.backend
        task = outbound.payload
        ram = _ram_gb(task)
        if ram is None:
            ram = settings.default_ram_gb
        if ram is None:
            return "no_ram"
        owner = _owner(ctx.principal) or ()
        entries = max_entries(
            ram, self.settings.step_memory_share, self.settings.step_entry_bytes
        )
        if entries < len(parts["inputs"]):
            # the step would run out of the task's memory
            return "step_memory"
        image = settings.image or self.settings.step_image
        nonce = secrets.token_urlsafe(18)
        stepped = copy.deepcopy(task)
        add_step(
            stepped,
            image=image,
            nonce=nonce,
            max_bytes=settings.max_bytes,
            entries=entries,
            inputs=[(item["path"], item["type"]) for item in parts["inputs"]],
        )
        size = len(json.dumps(stepped, separators=(",", ":")).encode())
        if size > settings.max_task_bytes:
            return "task_too_large"
        key = pre_key(parts, backend.id, {"version": STEP_VERSION, "image": image})
        charged = None
        try:
            if not ctx.state.get("budgeted"):
                # once per task, not per attempt
                day = datetime.now(UTC).date().isoformat()
                budget = store.key_for(BUDGET_KEY, *owner, day)
                used = store.increment(
                    budget,
                    ttl=BUDGET_TTL,
                    limit=self.settings.owner_daily_tasks,
                )
                if used is None:
                    return "owner_budget"
                ctx.state["budgeted"] = True
                charged = budget
            store.set(
                store.key_for(STEP_KEY, task_id),
                {
                    "nonce": nonce,
                    "backend": backend.url,
                    "image": image,
                    "entry": store.key_for(ENTRY_KEY, *owner, key),
                    "mode": ctx.state["mode"],
                },
                ttl=self.settings.cache_ttl,
            )
        except (StoreError, ValueError):
            if charged is not None:
                self._give_back(store, charged, ctx)
            return "store_error"
        outbound.payload = stepped
        return None

    def _give_back(self, store: Store, budget: str, ctx: Context) -> None:
        """Give an owner's budget back for a task that got no step after all.

        Args:
            store: The plugin's store.
            budget: Key of the owner's budget, incremented in this call.
            ctx: Context of the call (state: `budgeted`).
        """
        try:
            store.increment(budget, -1, ttl=BUDGET_TTL)
        except (StoreError, ValueError) as exc:
            ctx.log.warning("Budget not given back: %s", type(exc).__name__)
        else:
            del ctx.state["budgeted"]

    def on_response(self, response: BackendResponse, ctx: Context) -> None:
        """Record whether the accepted task got the hash step.

        Args:
            response: Response to the client (left unchanged).
            ctx: Context of the call (state of the accepted attempt).
        """
        if "mode" not in ctx.state:
            return
        if ctx.state.get("stepped"):
            ctx.record("cache", "hashed")
            return
        ctx.record("cache", "skipped")
        ctx.record("reason", ctx.state.get("step_reason", "not_forwarded"))

    def on_stage_finished(self, event: Any, store: Store) -> Any:
        """Read the hash step's line once a task's first stage finished.

        A hook of proTES (`pro_tes.stages.StageFinished`), called before the
        finished task is stored; it may be called more than once for the
        same stage, so it counts each task once.

        Args:
            event: The finished stage: `task_id`, `backend`, `number`,
                `task` (the owner's task), `remote` (the finished remote
                task), `full` (whether `remote` has the view `FULL`).
            store: The plugin's store.

        Returns:
            The owner's task as the stage `normal` if the task has the step,
            failed, and nothing proves that the user's command started (the
            safety rule); otherwise the executor logs that the owner sees
            (all but the step's); for tasks without the step and for later
            stages, cf. `_logs_without_record()`.
        """
        remote = event.remote
        record = _step_record(store, event) if event.number == 0 else None
        if record is None or not _has_step(remote, record):
            return _logs_without_record(event)
        if remote.get("state") in FAILED_STATES and not user_started(remote):
            self._safe_increment(store, event.task_id, ("reruns", 1))
            return {"next_stage": {"name": NORMAL_STAGE, "task": _plain(event.task)}}
        if event.full and user_started(remote):
            try:
                self._count(event, record, store)
            except (StoreError, ValueError) as exc:
                logger.warning(
                    "Task %r not counted: %s", event.task_id, type(exc).__name__
                )
        return {"keep_executor_logs": keep_logs(remote)}

    def _count(self, event: Any, record: Mapping[str, Any], store: Store) -> None:
        """Count a finished task, and store its entry if it completed.

        Args:
            event: The finished stage.
            record: The task's step (cf. `_step_record()`).
            store: The plugin's store.

        Raises:
            StoreError: The store failed.
            ValueError: An entry is too large for the store.
        """
        remote = event.remote
        line = find_line(remote, record["nonce"])
        if line is None:
            # e.g., a log that the TES service couldn't read
            self._increment(store, event.task_id, ("no_line", 1))
            return
        kind, value = line
        if kind == "skip":
            self._increment(store, event.task_id, ("skipped", 1))
            return
        entry_key = record["entry"]
        items = _entry_items(store.get(entry_key))
        earlier = next(
            (
                item
                for item in items
                if item.get("h") == value and item.get("t") != event.task_id
            ),
            None,
        )
        repeat = earlier is not None and record.get("mode") != "refresh"
        seconds = run_seconds(remote)
        cores = _cores(event.task)
        core_seconds = seconds * cores if seconds is not None and cores else None
        counts: list[tuple[str, int]] = [("hashed", 1)]
        if repeat:
            counts.append(("repeats", 1))
            if seconds is not None:
                counts.append(("saved_run_seconds", round(seconds)))
            if core_seconds is not None:
                counts.append(("saved_core_seconds", round(core_seconds)))
        if not self._increment(store, event.task_id, *counts):
            return
        if repeat:
            logger.info(
                "Task %r could have been copied (run time %s s, core-seconds %s)",
                event.task_id,
                seconds,
                core_seconds,
            )
        if remote.get("state") != "COMPLETE":
            return
        item = {
            "h": value,
            "t": event.task_id,
            "s": seconds,
            "c": core_seconds,
            "d": int(datetime.now(UTC).timestamp()),
        }
        kept = [item] + [other for other in items if other.get("h") != value]
        store.set(
            entry_key, kept[: self.settings.entry_tasks], ttl=self.settings.cache_ttl
        )

    def _increment(
        self,
        store: Store,
        task_id: str,
        *counts: tuple[str, int],
    ) -> bool:
        """Count a task once: mark it, then add to the day's counters.

        The mark is an atomic counter with the limit 1, so that a stage seen
        again, also by another process at the same time, is never counted
        twice; a counter that fails then is lost, not doubled.

        Args:
            store: The plugin's store.
            task_id: Identifier of the task at the gateway.
            counts: Counters and increments.

        Returns:
            Whether the task was counted now (not before).

        Raises:
            StoreError: The store failed.
            ValueError: A value is invalid.
        """
        done = store.key_for(DONE_KEY, task_id)
        if store.increment(done, ttl=self.settings.cache_ttl, limit=1) is None:
            return False
        day = datetime.now(UTC).date().isoformat()
        for name, by in counts:
            store.increment(f"{REPORT_KEY}:{day}:{name}", by)
        return True

    def _safe_increment(
        self,
        store: Store,
        task_id: str,
        *counts: tuple[str, int],
    ) -> None:
        """Count a task once, without raising (cf. `_increment()`).

        Args:
            store: The plugin's store.
            task_id: Identifier of the task at the gateway.
            counts: Counters and increments.
        """
        try:
            self._increment(store, task_id, *counts)
        except (StoreError, ValueError) as exc:
            logger.warning("Task %r not counted: %s", task_id, type(exc).__name__)


def _tag_reason(tags: Mapping[str, str]) -> str | None:
    """Get why the caller's tags keep a task from being cached.

    Args:
        tags: The caller's tags under `tag_prefix`, without the prefix.

    Returns:
        `invalid_mode` (fail closed on a mode that the plugin doesn't
        know), `mode_off`, `network` (any value but `false`: the result may
        depend on what the network answers), or `None`.
    """
    mode = tags.get("mode")
    if mode is not None and mode not in MODES:
        return "invalid_mode"
    if mode == "off":
        return "mode_off"
    network = tags.get("network")
    if network is not None and network.lower() != "false":
        return "network"
    return None


def _step_record(store: Store, event: Any) -> dict[str, Any] | None:
    """Get the hash step that the plugin added to a task's first stage.

    Args:
        store: The plugin's store.
        event: The finished stage.

    Returns:
        Nonce, backend URL, image, entry key and mode of the step; `None` if
        the task got none, at this backend, or the store fails.
    """
    try:
        record = store.get(store.key_for(STEP_KEY, event.task_id))
    except (StoreError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("backend") != event.backend:
        return None
    if not all(
        isinstance(record.get(field), str) for field in ("nonce", "image", "entry")
    ):
        return None
    return record


def _logs_without_record(event: Any) -> dict[str, Any] | None:
    """Get the executor logs to show of a task without a step on record.

    Args:
        event: The finished stage.

    Returns:
        All but the step's if the task shows that it has the step (its
        record was lost); `None` for other tasks, also if the remote task
        lists no executors, so that other plugins may answer, but without the
        view `FULL` all executor logs, as proTES would hide them if no plugin
        names them.
    """
    if looks_stepped(event.remote, event.task):
        return {"keep_executor_logs": keep_logs(event.remote)}
    if event.full:
        return None
    return {"keep_executor_logs": all_logs(event.remote)}


def _has_step(remote: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    """Check that a remote task begins with the hash step.

    The record alone doesn't prove it: it may be left of an attempt that the
    backend refused, whose task was then sent without the step.

    Args:
        remote: Finished remote task as JSON.
        record: The task's step (cf. `_step_record()`).

    Returns:
        Whether its first executor runs the step's image, with the step's
        command if it names one (the owner may use the image too); if the
        remote task lists no executors, whether the step's line is in its log.
    """
    executors = remote.get("executors")
    if (
        not isinstance(executors, Sequence)
        or isinstance(executors, str)
        or not executors
    ):
        return find_line(remote, record["nonce"]) is not None
    first = executors[0]
    if not isinstance(first, Mapping) or first.get("image") != record["image"]:
        return False
    command = first.get("command")
    return not command or (isinstance(command, Sequence) and tuple(command) == COMMAND)


def _owner(principal: Principal) -> tuple[str, ...] | None:
    """Get the owner of a request, as parts of store keys.

    Args:
        principal: Caller.

    Returns:
        Issuer, subject type, subject and the user acted for (empty strings
        for none), or `None` for unidentified callers.
    """
    if not principal.subject or principal.subject_type is None:
        return None
    return (
        principal.issuer or "",
        principal.subject_type,
        principal.subject,
        principal.acting_for or "",
    )


def _strip_tags(task: dict[str, Any], prefix: str) -> dict[str, str]:
    """Remove the caller's tags under the plugin's prefix from a task.

    Args:
        task: TES task, changed in place.
        prefix: Prefix of the plugin's tags; empty: nothing is removed.

    Returns:
        The removed tags with string values, without the prefix.
    """
    tags = task.get("tags")
    if not prefix or not isinstance(tags, Mapping):
        return {}
    removed = {
        str(name)[len(prefix) :]: value
        for name, value in tags.items()
        if str(name).startswith(prefix) and isinstance(value, str)
    }
    task["tags"] = {
        name: value for name, value in tags.items() if not str(name).startswith(prefix)
    }
    return removed


def _tes_1_0(label: Any) -> bool:
    """Tell whether a backend's label says that it runs TES 1.0.

    Args:
        label: Value of the label `tes.version`, if any.

    Returns:
        Whether it is `1.0` (also `v1.0` or `1.0.x`).
    """
    if not isinstance(label, str):
        return False
    parts = label.strip().removeprefix("v").split(".")
    return parts[:2] == ["1", "0"]


def _number(value: Any) -> float | None:
    """Get a positive number of a task.

    Args:
        value: Value.

    Returns:
        The value if it is a finite number above 0 (not a Boolean), else
        `None` (JSON parsers read `1e400` as infinity).
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number > 0 else None


def _resources(task: Mapping[str, Any]) -> Mapping[str, Any]:
    """Get the resources of a task.

    Args:
        task: TES task.

    Returns:
        Its resources; empty if none.
    """
    resources = task.get("resources")
    return resources if isinstance(resources, Mapping) else {}


def _ram_gb(task: Mapping[str, Any]) -> float | None:
    """Get the memory that a task requests.

    Args:
        task: TES task.

    Returns:
        GB, or `None` if it requests none.
    """
    return _number(_resources(task).get("ram_gb"))


def _cores(task: Mapping[str, Any]) -> float | None:
    """Get the CPU cores that a task requests.

    Args:
        task: TES task.

    Returns:
        Cores, or `None` if it requests none, or more than `MAX_CORES`.
    """
    cores = _number(_resources(task).get("cpu_cores"))
    return cores if cores is not None and cores <= MAX_CORES else None


def _entry_items(value: Any) -> list[dict[str, Any]]:
    """Get the items of an entry.

    Args:
        value: Stored value of the entry.

    Returns:
        Its items that are mappings; none if it isn't a list.
    """
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _plain(value: Any) -> Any:
    """Get a plain, writable copy of read-only JSON-like data.

    Args:
        value: Data: mappings, sequences and scalars.

    Returns:
        The data, with dictionaries and lists at every level.
    """
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return [_plain(item) for item in value]
    return value
