"""Domain/service errors translated to HTTP responses by API controllers."""


class ServiceError(Exception):
    """A business-rule failure with a client-safe message and error code."""

    def __init__(self, message, status=400, code=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
