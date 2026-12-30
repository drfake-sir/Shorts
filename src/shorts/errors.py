"""Error types used to decide retries, alerts and automatic pausing."""

from __future__ import annotations


class PipelineError(RuntimeError):
    """Base class for expected pipeline failures."""


class ConfigError(PipelineError):
    pass


class LLMError(PipelineError):
    pass


class LLMBudgetError(LLMError):
    pass


class ResearchError(PipelineError):
    pass


class ScriptRejected(PipelineError):
    def __init__(self, reason: str, details: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


class HostingError(PipelineError):
    pass


class PlatformError(PipelineError):
    """A platform call failed. ``transient`` failures can be retried later."""

    def __init__(self, message: str, *, code: str = "", details: dict | None = None, transient: bool = False):
        super().__init__(message)
        self.code = code
        self.details = details or {}
        self.transient = transient


class PolicyError(PlatformError):
    """Platform rejected content for a policy/terms reason. Pause all uploads."""

    def __init__(self, message: str, *, code: str = "", details: dict | None = None):
        super().__init__(message, code=code, details=details, transient=False)


class TokenError(PlatformError):
    """A token is missing, expired or needs re-approval. Alerts the owner."""

    def __init__(self, message: str, *, code: str = "", details: dict | None = None):
        super().__init__(message, code=code, details=details, transient=False)


class RateLimitError(PlatformError):
    """Platform rate limit hit. Retry later; do not auto-pause."""

    def __init__(self, message: str, *, code: str = "", details: dict | None = None):
        super().__init__(message, code=code, details=details, transient=True)
