"""Failure taxonomy and typed exceptions.

Every exception raised by AgentTrace components carries an ``ErrorCategory`` so that traces
record *what kind* of failure occurred, not just a message. ``classify_exception`` maps
third-party exceptions (HTTPX, Pydantic) into the same taxonomy.
"""

from __future__ import annotations

from enum import StrEnum

import httpx
from pydantic import ValidationError


class ErrorCategory(StrEnum):
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_CONNECTION = "provider_connection"
    PROVIDER_ERROR = "provider_error"
    RATE_LIMITED = "rate_limited"
    INVALID_MODEL_OUTPUT = "invalid_model_output"
    SCHEMA_VALIDATION = "schema_validation"
    TOOL_EXCEPTION = "tool_exception"
    TOOL_TIMEOUT = "tool_timeout"
    TOOL_ARGUMENT_VALIDATION = "tool_argument_validation"
    RETRIEVAL_MISS = "retrieval_miss"
    INCORRECT_RANKING = "incorrect_ranking"
    UNSUPPORTED_ANSWER = "unsupported_answer"
    INVALID_CITATION = "invalid_citation"
    REPEATED_LOOP = "repeated_loop"
    CONTEXT_EXHAUSTION = "context_exhaustion"
    STEP_BUDGET_EXHAUSTED = "step_budget_exhausted"
    INCORRECT_ANSWER = "incorrect_answer"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


ERROR_DESCRIPTIONS: dict[ErrorCategory, str] = {
    ErrorCategory.PROVIDER_TIMEOUT: "The model provider did not respond within the configured timeout.",
    ErrorCategory.PROVIDER_CONNECTION: "The model provider could not be reached.",
    ErrorCategory.PROVIDER_ERROR: "The model provider returned an error response.",
    ErrorCategory.RATE_LIMITED: "The model provider rejected the request with HTTP 429.",
    ErrorCategory.INVALID_MODEL_OUTPUT: "The model returned output that could not be parsed.",
    ErrorCategory.SCHEMA_VALIDATION: "Structured output failed schema validation.",
    ErrorCategory.TOOL_EXCEPTION: "A tool raised an exception or returned a malformed result.",
    ErrorCategory.TOOL_TIMEOUT: "A tool did not complete within its time limit.",
    ErrorCategory.TOOL_ARGUMENT_VALIDATION: "A tool was invoked with invalid arguments.",
    ErrorCategory.RETRIEVAL_MISS: "Retrieval did not surface the relevant evidence.",
    ErrorCategory.INCORRECT_RANKING: "Relevant evidence was retrieved but ranked too low.",
    ErrorCategory.UNSUPPORTED_ANSWER: "The answer is not supported by cited evidence.",
    ErrorCategory.INVALID_CITATION: "The answer cites a passage that does not exist or was not retrieved.",
    ErrorCategory.REPEATED_LOOP: "The agent repeated the same action without progress.",
    ErrorCategory.CONTEXT_EXHAUSTION: "The prompt exceeded or filled the model context window.",
    ErrorCategory.STEP_BUDGET_EXHAUSTED: "The agent exhausted its step, tool or model-call budget.",
    ErrorCategory.INCORRECT_ANSWER: "The final answer did not satisfy the evaluation criteria.",
    ErrorCategory.INTERRUPTED: "Execution was interrupted (e.g. the worker process restarted).",
    ErrorCategory.CANCELLED: "Execution was cancelled.",
    ErrorCategory.UNKNOWN: "The failure could not be classified.",
}


class AgentTraceError(Exception):
    """Base exception carrying a failure category and optional structured details."""

    category: ErrorCategory = ErrorCategory.UNKNOWN

    def __init__(
        self,
        message: str,
        *,
        category: ErrorCategory | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        if category is not None:
            self.category = category
        self.details = details or {}


class ProviderTimeoutError(AgentTraceError):
    category = ErrorCategory.PROVIDER_TIMEOUT


class ProviderConnectionError(AgentTraceError):
    category = ErrorCategory.PROVIDER_CONNECTION


class ProviderResponseError(AgentTraceError):
    category = ErrorCategory.PROVIDER_ERROR


class RateLimitedError(AgentTraceError):
    category = ErrorCategory.RATE_LIMITED


class InvalidModelOutputError(AgentTraceError):
    category = ErrorCategory.INVALID_MODEL_OUTPUT


class ToolError(AgentTraceError):
    category = ErrorCategory.TOOL_EXCEPTION


class ToolTimeoutError(AgentTraceError):
    category = ErrorCategory.TOOL_TIMEOUT


class ToolArgumentError(AgentTraceError):
    category = ErrorCategory.TOOL_ARGUMENT_VALIDATION


class BudgetExhaustedError(AgentTraceError):
    category = ErrorCategory.STEP_BUDGET_EXHAUSTED


class RepeatedLoopError(AgentTraceError):
    category = ErrorCategory.REPEATED_LOOP


class ContextExhaustedError(AgentTraceError):
    category = ErrorCategory.CONTEXT_EXHAUSTION


def classify_exception(exc: BaseException) -> ErrorCategory:
    """Map any exception into the failure taxonomy."""
    if isinstance(exc, AgentTraceError):
        return exc.category
    if isinstance(exc, httpx.TimeoutException):
        return ErrorCategory.PROVIDER_TIMEOUT
    if isinstance(exc, httpx.ConnectError | httpx.TransportError):
        return ErrorCategory.PROVIDER_CONNECTION
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code == 429:
            return ErrorCategory.RATE_LIMITED
        return ErrorCategory.PROVIDER_ERROR
    if isinstance(exc, ValidationError):
        return ErrorCategory.SCHEMA_VALIDATION
    if isinstance(exc, TimeoutError):
        return ErrorCategory.TOOL_TIMEOUT
    if isinstance(exc, KeyboardInterrupt | SystemExit):
        return ErrorCategory.INTERRUPTED
    return ErrorCategory.UNKNOWN
