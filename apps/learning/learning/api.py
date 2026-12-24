"""FastAPI HTTP API: five public endpoints, Bearer auth, whitelist responses."""

import logging
import os
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import db, domain
from .errors import DomainError
from .schemas import (
    DraftIn,
    DraftOut,
    EventAcceptedOut,
    EventIn,
    GoalAcceptedOut,
    GoalCreateIn,
    RunStatusOut,
    SnapshotOut,
)

logger = logging.getLogger("learning.api")

NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _bearer_token(authorization: str | None) -> str:
    if not authorization or len(authorization) > 1024:
        raise DomainError(401, "unauthenticated")
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise DomainError(401, "unauthenticated")
    token = parts[1].strip()
    if not token or any(c.isspace() for c in token):
        raise DomainError(401, "unauthenticated")
    return token


def create_app(database_url: str | None = None) -> FastAPI:
    application = FastAPI(
        title="Study with AI learning API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    application.state.database_url = database_url

    def resolve_dsn(request: Request) -> str:
        dsn = application.state.database_url or os.environ.get("DATABASE_URL")
        if not dsn:
            raise DomainError(503, "service_unavailable")
        return dsn

    def current_owner(
        request: Request, authorization: Annotated[str | None, Header()] = None
    ) -> str:
        token = _bearer_token(authorization)
        with db.reader(resolve_dsn(request)) as conn:
            return domain.authenticate_token(conn, token)

    def owned_goal_id(
        goal_id: Annotated[str, Path(min_length=1, max_length=200)],
        request: Request,
        owner_id: str = Depends(current_owner),
    ) -> str:
        with db.reader(resolve_dsn(request)) as conn:
            domain.get_owned_goal(conn, owner_id, goal_id, lock=False)
        return goal_id

    @application.middleware("http")
    async def private_no_store(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @application.exception_handler(DomainError)
    async def handle_domain_error(request: Request, exc: DomainError):
        headers = dict(NO_STORE_HEADERS)
        if exc.status_code == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return JSONResponse(status_code=exc.status_code, content=exc.body(), headers=headers)

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"detail": "invalid_request"},
            headers=dict(NO_STORE_HEADERS),
        )

    @application.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 401:
            code = "unauthenticated"
        elif exc.status_code == 404:
            code = "not_found"
        elif exc.status_code == 405:
            code = "method_not_allowed"
        else:
            code = "request_error"
        headers = dict(NO_STORE_HEADERS)
        if exc.status_code == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return JSONResponse(status_code=exc.status_code, content={"detail": code}, headers=headers)

    @application.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception):
        logger.error("unhandled error type=%s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": "internal_error"},
            headers=dict(NO_STORE_HEADERS),
        )

    @application.post(
        "/v1/goals",
        status_code=202,
        response_model=GoalAcceptedOut,
    )
    def create_goal(
        body: GoalCreateIn, request: Request, owner_id: str = Depends(current_owner)
    ):
        with db.connect(resolve_dsn(request)) as conn:
            return domain.create_goal(conn, owner_id, body)

    @application.post(
        "/v1/goals/{goal_id}/events",
        status_code=202,
        response_model=EventAcceptedOut,
    )
    def post_event(
        body: EventIn,
        request: Request,
        goal_id: str = Depends(owned_goal_id),
        owner_id: str = Depends(current_owner),
    ):
        with db.connect(resolve_dsn(request)) as conn:
            return domain.accept_event(conn, owner_id, goal_id, body)

    @application.get(
        "/v1/goals/{goal_id}/runs/{run_id}",
        status_code=200,
        response_model=RunStatusOut,
    )
    def get_run(
        request: Request,
        run_id: Annotated[str, Path(min_length=1, max_length=200)],
        goal_id: str = Depends(owned_goal_id),
        owner_id: str = Depends(current_owner),
    ):
        with db.reader(resolve_dsn(request)) as conn:
            return domain.get_run_status(conn, owner_id, goal_id, run_id)

    @application.get(
        "/v1/goals/{goal_id}",
        status_code=200,
        response_model=SnapshotOut,
    )
    def get_goal(
        request: Request,
        goal_id: str = Depends(owned_goal_id),
        owner_id: str = Depends(current_owner),
    ):
        with db.reader(resolve_dsn(request)) as conn:
            return domain.get_snapshot(conn, owner_id, goal_id)

    @application.put(
        "/v1/goals/{goal_id}/tasks/{task_id}/draft",
        status_code=200,
        response_model=DraftOut,
    )
    def put_draft(
        body: DraftIn,
        request: Request,
        task_id: Annotated[str, Path(min_length=1, max_length=200)],
        goal_id: str = Depends(owned_goal_id),
        owner_id: str = Depends(current_owner),
    ):
        with db.connect(resolve_dsn(request)) as conn:
            return domain.put_draft(conn, owner_id, goal_id, task_id, body)

    return application


app = create_app()
