"""Errors that reach the UI in the shape the contract promises."""


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, suggestions: list[str] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.suggestions = suggestions or []


def location_not_set() -> ApiError:
    return ApiError(
        503,
        "location_not_set",
        "Your location is missing. Fill in latitude and longitude in config.toml, "
        "then restart the engine.",
    )
