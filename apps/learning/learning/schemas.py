"""Pydantic v2 strict request and whitelist response schemas."""

import re
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

EventId = Annotated[str, Field(strict=True, min_length=1, max_length=128)]
ShortId = Annotated[str, Field(strict=True, min_length=1, max_length=128)]
ReasonStr = Annotated[str, Field(strict=True, min_length=1, max_length=200)]
TextStr = Annotated[str, Field(strict=True, min_length=1, max_length=4000)]
DraftText = Annotated[str, Field(strict=True, max_length=20000)]
RevInt = Annotated[int, Field(strict=True, ge=1)]
DraftRevInt = Annotated[int, Field(strict=True, ge=0)]

SUPPORTED_EVENT_TYPES = frozenset(
    {"ask", "change_goal", "help", "submit", "correct", "pause", "resume", "retry"}
)

EVENT_ID_RE = r"^[^\x00-\x1f\x7f]+$"


def _check_clean(value: str | None, allow_blank: bool = False) -> str | None:
    if value is None:
        return None
    if "\x00" in value:
        raise ValueError("nul byte is not allowed")
    if not allow_blank and not value.strip():
        raise ValueError("value must not be blank")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class GoalCreateIn(StrictModel):
    event_id: EventId
    text: TextStr
    locale: Optional[Annotated[str, Field(strict=True, min_length=2, max_length=35)]] = None

    @field_validator("event_id", "text", "locale")
    @classmethod
    def clean_strings(cls, v):
        return _check_clean(v, allow_blank=False)

    @field_validator("locale")
    @classmethod
    def check_locale(cls, v):
        if v is None:
            return None
        if not re.fullmatch(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*", v):
            raise ValueError("invalid locale")
        return v


class SubmitPayload(StrictModel):
    direction: Literal["up", "down"]
    text: TextStr
    declared_help: Optional[
        Literal[
            "none",
            "hint",
            "example",
            "review",
            "external",
            "external_help",
            "guessed",
            "unknown",
        ]
    ] = None

    @field_validator("text")
    @classmethod
    def clean_text(cls, v):
        return _check_clean(v)


class HelpPayload(StrictModel):
    kind: Literal["hint", "example", "review"]


class TextEventPayload(StrictModel):
    text: TextStr

    @field_validator("text")
    @classmethod
    def clean_text(cls, v):
        return _check_clean(v)


class AskPayload(StrictModel):
    text: TextStr
    intent: Optional[Literal["advance", "recheck"]] = None

    @field_validator("text")
    @classmethod
    def clean_text(cls, v):
        return _check_clean(v)


class CorrectPayload(StrictModel):
    attempt_id: ShortId
    reason: ReasonStr

    @field_validator("attempt_id", "reason")
    @classmethod
    def clean_strings(cls, v):
        return _check_clean(v)


class StopPointPayload(StrictModel):
    checkpoint_ref: Optional[Annotated[str, Field(strict=True, min_length=1, max_length=200)]] = None
    stop_point_ref: Optional[Annotated[str, Field(strict=True, min_length=1, max_length=200)]] = None
    checkpoint_id: Optional[Annotated[str, Field(strict=True, min_length=1, max_length=200)]] = None

    @field_validator("checkpoint_ref", "stop_point_ref", "checkpoint_id")
    @classmethod
    def clean_ref(cls, v):
        return _check_clean(v)

    @model_validator(mode="after")
    def consistent_refs(self):
        refs = [
            r for r in (self.checkpoint_ref, self.stop_point_ref, self.checkpoint_id) if r is not None
        ]
        if refs and len(set(refs)) != 1:
            raise ValueError("conflicting stop point references")
        return self

    def effective_ref(self) -> str | None:
        return self.checkpoint_ref or self.stop_point_ref or self.checkpoint_id


class RetryPayload(StrictModel):
    failed_run_id: ShortId

    @field_validator("failed_run_id")
    @classmethod
    def clean_id(cls, v):
        return _check_clean(v)


PAYLOAD_MODELS = {
    "submit": SubmitPayload,
    "help": HelpPayload,
    "ask": AskPayload,
    "change_goal": TextEventPayload,
    "correct": CorrectPayload,
    "pause": StopPointPayload,
    "resume": StopPointPayload,
    "retry": RetryPayload,
}


class EventIn(StrictModel):
    event_id: EventId
    type: Annotated[str, Field(strict=True, min_length=1, max_length=64)]
    expected_learning_revision: RevInt
    task_id: Optional[ShortId] = None
    task_version: Optional[RevInt] = None
    payload: dict[str, Any] = Field(default_factory=dict)

    _parsed_payload: Any = PrivateAttr(default=None)

    @field_validator("event_id", "type", "task_id")
    @classmethod
    def clean_strings(cls, v):
        return _check_clean(v)

    @model_validator(mode="after")
    def validate_event_shape(self):
        if self.type not in SUPPORTED_EVENT_TYPES:
            raise ValueError("unsupported event type")
        if self.task_version is not None and self.task_id is None:
            raise ValueError("task_version requires task_id")
        if self.type in ("submit", "help"):
            if self.task_id is None or self.task_version is None:
                raise ValueError("activity event requires task_id and task_version")
        model_cls = PAYLOAD_MODELS[self.type]
        self._parsed_payload = model_cls.model_validate(self.payload)
        return self

    def normalized_payload(self) -> dict:
        return self._parsed_payload.model_dump()

    def stop_point_ref(self) -> str | None:
        if isinstance(self._parsed_payload, StopPointPayload):
            return self._parsed_payload.effective_ref()
        return None


class DraftIn(StrictModel):
    event_id: EventId
    task_version: RevInt
    draft_revision: DraftRevInt
    text: DraftText

    @field_validator("event_id")
    @classmethod
    def clean_event_id(cls, v):
        return _check_clean(v)

    @field_validator("text")
    @classmethod
    def clean_text(cls, v):
        return _check_clean(v, allow_blank=True)


class OutModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class GoalAcceptedOut(OutModel):
    goal_id: str
    run_id: str
    revision: int


class EventAcceptedOut(OutModel):
    run_id: str
    revision: int


class RunStatusOut(OutModel):
    run_id: str
    goal_id: str
    kind: str
    status: str
    retryable: bool
    committed_revision: Optional[int] = None
    committed_version: Optional[int] = None
    mode: str = "replay"


class HelpItemOut(OutModel):
    kind: str
    status: str
    text: Optional[str] = None


class CurrentTaskOut(OutModel):
    id: str
    version: int
    kind: str
    prompt: str
    controls: list[str]
    skill: str = "K1"
    task_id: str
    task_version: int
    purpose: str = "initial"
    mode: str = "replay"
    help_state: str = "none"
    helps: list[HelpItemOut] = Field(default_factory=list)
    draft_revision: int = 0
    draft: str = ""


class ProgressItemOut(OutModel):
    skill: str
    state: str
    basis: list[str] = Field(default_factory=list)
    quote: Optional[str] = None


class PendingRunOut(OutModel):
    run_id: str
    status: str
    kind: str


class LatestAttemptOut(OutModel):
    attempt_id: str
    task_id: str
    task_version: int
    text: str
    direction: str
    help_state: str
    corrected: bool


class RetryableRunOut(OutModel):
    run_id: str
    kind: str
    status: str
    retryable: bool


class SnapshotOut(OutModel):
    goal_id: str
    revision: int
    goal: str
    status: str
    mode: str = "replay"
    current_task: Optional[CurrentTaskOut] = None
    latest_attempt: Optional[LatestAttemptOut] = None
    progress: list[ProgressItemOut] = Field(default_factory=list)
    message: str = ""
    pending_runs: list[PendingRunOut] = Field(default_factory=list)
    resume_task_id: Optional[str] = None
    retryable_run: Optional[RetryableRunOut] = None


class DraftOut(OutModel):
    draft_revision: int
    task_version: int
    task_id: str
    goal_id: str
