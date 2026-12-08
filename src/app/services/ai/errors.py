class AIError(Exception):
    pass


class AIQuotaExhausted(AIError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class AIRateLimited(AIError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class AIProviderUnavailable(AIError):
    pass


class AITimeout(AIProviderUnavailable):
    pass


class AIInvalidOutput(AIError):
    def __init__(self, reason: str):
        super().__init__(f"Invalid AI output: {reason}")
        self.reason = reason


class AIUnavailable(AIError):
    def __init__(self, attempts: list[tuple[str, str]]):
        summary = ", ".join(f"{name}: {outcome}" for name, outcome in attempts) or "no provider"
        super().__init__(f"No AI provider could answer ({summary})")
        self.attempts = attempts
