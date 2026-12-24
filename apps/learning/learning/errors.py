"""Domain errors carrying only whitelisted, non-sensitive fields."""


class DomainError(Exception):
    def __init__(self, status_code: int, code: str, extra: dict | None = None):
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.extra = dict(extra or {})

    def body(self) -> dict:
        return {"detail": self.code, **self.extra}
