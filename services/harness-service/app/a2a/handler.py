"""A2A request handler: A2A tasks are runs of one published agent, contexts are threads."""

import uuid
from dataclasses import dataclass
from typing import AsyncGenerator, Optional

from a2a.server.context import ServerCallContext
from a2a.server.request_handlers.request_handler import RequestHandler
from a2a.types import (
    AgentCard,
    CancelTaskRequest,
    DeleteTaskPushNotificationConfigRequest,
    GetExtendedAgentCardRequest,
    GetTaskPushNotificationConfigRequest,
    GetTaskRequest,
    ListTaskPushNotificationConfigsRequest,
    ListTaskPushNotificationConfigsResponse,
    ListTasksRequest,
    ListTasksResponse,
    Message,
    SendMessageRequest,
    SubscribeToTaskRequest,
    Task,
    TaskPushNotificationConfig,
    TaskState,
)
from a2a.utils.errors import (
    A2AError,
    ExtendedAgentCardNotConfiguredError,
    InternalError,
    InvalidParamsError,
    PushNotificationNotSupportedError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from ai4i_core.exceptions import AppError

from app.a2a import mapping
from app.clients import ResolvedAgent
from app.core import errors
from app.core.cursor import decode_cursor, encode_cursor
from app.core.errors import UpstreamUnavailable
from app.dependencies import Runtime
from app.models import TERMINAL_STATUSES
from app.repositories.runs import TERMINAL_EVENTS, Identity
from app.runtime import run_ops
from app.runtime.sse import follow_events

SCOPE_KEY = "ai4i_a2a"
_TOOL_EVENTS = ("step.tool.started", "step.tool.completed")
_RUN_STATUS = {
    TaskState.TASK_STATE_SUBMITTED: "queued",
    TaskState.TASK_STATE_WORKING: "running",
    TaskState.TASK_STATE_COMPLETED: "completed",
    TaskState.TASK_STATE_FAILED: "failed",
    TaskState.TASK_STATE_CANCELED: "cancelled",
}
_CONTEXT_NAMESPACE = uuid.UUID("5d0c1f3e-7a52-4c0b-9b1e-2f6d8a4e9c37")
_DEFAULT_PAGE = 50
_MAX_PAGE = 100


@dataclass(frozen=True)
class A2AScope:
    """The caller and the agent of one A2A request, set by the route before dispatch."""

    runtime: Runtime
    identity: Identity
    agent: ResolvedAgent


def _scope(context: ServerCallContext) -> A2AScope:
    return context.state[SCOPE_KEY]


def _a2a_error(exc: AppError) -> A2AError:
    if isinstance(exc, UpstreamUnavailable):
        return InternalError(exc.message)
    return InvalidParamsError(exc.message, data={"code": exc.code})


def _thread_id(context_id: str, scope: A2AScope) -> Optional[uuid.UUID]:
    """The thread of a contextId, which the client may have generated (LiteLLM sends its
    trace id). One that is not a UUID maps to a stable id private to the caller and agent."""
    if not context_id:
        return None
    try:
        return uuid.UUID(context_id)
    except ValueError:
        identity = scope.identity
        caller = f"key:{identity.api_key_id}" if identity.api_key_id is not None else f"user:{identity.user_id}"
        name = f"{identity.tenant_id}/{caller}/{scope.agent.agent_id}/{context_id}"
        return uuid.uuid5(_CONTEXT_NAMESPACE, name)


class RunsRequestHandler(RequestHandler):
    async def _visible_run(self, scope: A2AScope, task_id: str):
        try:
            run_id = uuid.UUID(task_id)
        except ValueError as exc:
            raise TaskNotFoundError() from exc
        row = await scope.runtime.store.get_run(run_id, scope.identity)
        if row is None or str(row.agent_id) != scope.agent.agent_id:
            raise TaskNotFoundError()
        return row

    async def _start(self, params: SendMessageRequest, context: ServerCallContext):
        scope = _scope(context)
        message = params.message
        if message.task_id:
            raise UnsupportedOperationError(
                "Tasks do not accept messages after they start; send a follow-up with the same contextId and no taskId."
            )
        text = mapping.input_text(message)
        try:
            row = await run_ops.start_run(
                scope.runtime,
                scope.identity,
                agent_id=uuid.UUID(scope.agent.agent_id),
                version=None,
                thread_id=_thread_id(message.context_id, scope),
                input_messages=[{"role": "user", "content": text}],
                create_missing_thread=True,
            )
        except AppError as exc:
            raise _a2a_error(exc) from exc
        request_message = Message()
        request_message.CopyFrom(message)
        request_message.context_id = str(row.thread_id)
        request_message.task_id = str(row.id)
        return row, request_message

    async def _follow(self, scope: A2AScope, row, history: tuple[Message, ...]) -> AsyncGenerator:
        """The task, then its updates until the run ends."""
        rt = scope.runtime
        yield mapping.run_task(row, history)
        async for event in follow_events(
            rt.store, rt.redis, row.id, 0, rt.settings.sse_wait_s, rt.settings.sse_keepalive_s
        ):
            if event is None:
                continue
            if event.type == "run.started":
                yield mapping.working_event(row)
            elif event.type in _TOOL_EVENTS:
                yield mapping.working_event(
                    row,
                    {"event": event.type, "tool": event.data.get("exposed_name"), "status": event.data.get("status")},
                )
            elif event.type in TERMINAL_EVENTS:
                break
        final = await rt.store.get_run(row.id)
        if final.status == "completed" and final.output is not None:
            yield mapping.artifact_event(final)
        yield mapping.status_event(final)

    async def on_message_send(self, params: SendMessageRequest, context: ServerCallContext) -> Task:
        scope = _scope(context)
        row, request_message = await self._start(params, context)
        if not params.configuration.return_immediately:
            rt = scope.runtime
            async for _ in follow_events(
                rt.store, rt.redis, row.id, 0, rt.settings.sse_wait_s, rt.settings.sse_keepalive_s
            ):
                pass  # Only waits for the run to end; its result is read below.
            row = await rt.store.get_run(row.id)
        return mapping.run_task(row, (request_message,))

    async def on_message_send_stream(self, params: SendMessageRequest, context: ServerCallContext) -> AsyncGenerator:
        row, request_message = await self._start(params, context)
        async for event in self._follow(_scope(context), row, (request_message,)):
            yield event

    async def on_subscribe_to_task(self, params: SubscribeToTaskRequest, context: ServerCallContext) -> AsyncGenerator:
        scope = _scope(context)
        row = await self._visible_run(scope, params.id)
        if row.status in TERMINAL_STATUSES:
            raise UnsupportedOperationError(f"Task has already ended ({row.status}); use GetTask.")
        async for event in self._follow(scope, row, ()):
            yield event

    async def on_get_task(self, params: GetTaskRequest, context: ServerCallContext) -> Optional[Task]:
        return mapping.run_task(await self._visible_run(_scope(context), params.id))

    async def on_list_tasks(self, params: ListTasksRequest, context: ServerCallContext) -> ListTasksResponse:
        scope = _scope(context)
        limit = min(params.page_size or _DEFAULT_PAGE, _MAX_PAGE)
        try:
            before = decode_cursor(params.page_token) if params.page_token else None
        except AppError as exc:
            raise InvalidParamsError(exc.message, data={"code": errors.INVALID_CURSOR}) from exc
        rows = await scope.runtime.store.list_runs(
            scope.identity,
            agent_id=uuid.UUID(scope.agent.agent_id),
            thread_id=_thread_id(params.context_id, scope),
            status=_RUN_STATUS.get(params.status) if params.status else None,
            before=before,
            limit=limit + 1,
            include_output=params.include_artifacts,
        )
        page = rows[:limit]
        return ListTasksResponse(
            tasks=[mapping.run_task(r, with_artifacts=params.include_artifacts) for r in page],
            next_page_token=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else "",
            page_size=limit,
            total_size=len(page),
        )

    async def on_cancel_task(self, params: CancelTaskRequest, context: ServerCallContext) -> Optional[Task]:
        scope = _scope(context)
        row = await self._visible_run(scope, params.id)
        try:
            row = await run_ops.cancel_run(scope.runtime, scope.identity, row.id)
        except AppError as exc:
            if exc.code == errors.RUN_NOT_ACTIVE:
                raise TaskNotCancelableError(exc.message) from exc
            raise _a2a_error(exc) from exc
        return mapping.run_task(row)

    async def on_create_task_push_notification_config(
        self, params: TaskPushNotificationConfig, context: ServerCallContext
    ) -> TaskPushNotificationConfig:
        raise PushNotificationNotSupportedError()

    async def on_get_task_push_notification_config(
        self, params: GetTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> TaskPushNotificationConfig:
        raise PushNotificationNotSupportedError()

    async def on_list_task_push_notification_configs(
        self, params: ListTaskPushNotificationConfigsRequest, context: ServerCallContext
    ) -> ListTaskPushNotificationConfigsResponse:
        raise PushNotificationNotSupportedError()

    async def on_delete_task_push_notification_config(
        self, params: DeleteTaskPushNotificationConfigRequest, context: ServerCallContext
    ) -> None:
        raise PushNotificationNotSupportedError()

    async def on_get_extended_agent_card(
        self, params: GetExtendedAgentCardRequest, context: ServerCallContext
    ) -> AgentCard:
        raise ExtendedAgentCardNotConfiguredError()
