"""Safe gateway exceptions. Messages never contain keys, prompts, completions or raw provider errors."""


class GatewayError(Exception):
    """Base class for gateway errors."""


class UnknownProviderError(GatewayError):
    pass


class DuplicateAttemptError(GatewayError):
    def __init__(self, attempt_id: str):
        super().__init__(f"attempt_id already reserved: {attempt_id}")
        self.attempt_id = attempt_id


class AttemptAlreadyFinalizedError(GatewayError, ValueError):
    def __init__(self, attempt_id: str):
        super().__init__(f"attempt already finalized: {attempt_id}")
        self.attempt_id = attempt_id


class MissingAPIKeyError(GatewayError):
    def __init__(self, provider: str, attempt_id: str):
        super().__init__(f"API key unavailable for provider {provider}; attempt {attempt_id} failed")
        self.provider = provider
        self.attempt_id = attempt_id


class ProviderUnavailableError(GatewayError):
    """Model/provider disabled by policy; blocked before reservation or network send."""

    def __init__(self, provider: str, attempt_id: str, code: str, reason: str):
        super().__init__(f"provider {provider} unavailable ({code}:{reason}); attempt {attempt_id} blocked")
        self.provider = provider
        self.attempt_id = attempt_id
        self.code = code
        self.reason = reason


class ProviderHTTPError(GatewayError):
    def __init__(self, status_code: int, attempt_id: str):
        super().__init__(f"provider returned HTTP {status_code}; attempt {attempt_id} failed")
        self.status_code = status_code
        self.attempt_id = attempt_id


class ProviderTimeoutError(GatewayError):
    def __init__(self, attempt_id: str):
        super().__init__(f"provider request timed out; attempt {attempt_id} failed")
        self.attempt_id = attempt_id


class TransportError(GatewayError):
    def __init__(self, attempt_id: str):
        super().__init__(f"transport failed; attempt {attempt_id} failed")
        self.attempt_id = attempt_id


class InvalidResponseError(GatewayError):
    def __init__(self, attempt_id: str, reason: str = "invalid_response"):
        super().__init__(f"invalid provider response ({reason}); attempt {attempt_id} failed")
        self.attempt_id = attempt_id
        self.reason = reason


class UsageError(GatewayError):
    """Usage missing or invalid; cost is recorded as NULL (unknown)."""

    def __init__(self, attempt_id: str, reason: str):
        super().__init__(f"usage not billable ({reason}); attempt {attempt_id} cost unknown")
        self.attempt_id = attempt_id
        self.reason = reason


class MissingUsageError(UsageError):
    def __init__(self, attempt_id: str):
        super().__init__(attempt_id, "missing_usage")


class InvalidUsageError(UsageError):
    pass
