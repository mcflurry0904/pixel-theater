"""Semantic exit codes and structured CLI errors."""

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_VALIDATION = 3
EXIT_CONFIG = 4
EXIT_UPSTREAM = 5
EXIT_STATE = 6

EXIT_CODE_MAP = {
    "ok": EXIT_OK,
    "usage": EXIT_USAGE,
    "validation": EXIT_VALIDATION,
    "config": EXIT_CONFIG,
    "upstream": EXIT_UPSTREAM,
    "state": EXIT_STATE,
}


class CLIError(Exception):
    """Structured error safe to serialize in --json envelopes."""

    def __init__(
        self,
        code: str,
        message: str,
        exit_code: int = EXIT_VALIDATION,
        *,
        retryable: bool = False,
        hint: str | None = None,
        details: dict | None = None,
        next_actions: list[dict] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.retryable = retryable
        self.hint = hint
        self.details = details
        self.next_actions = next_actions or []

    def to_dict(self) -> dict:
        data = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.hint:
            data["hint"] = self.hint
        if self.details is not None:
            data["details"] = self.details
        return data
