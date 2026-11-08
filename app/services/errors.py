"""Service-layer exceptions. Blueprints convert these to flash messages / JSON errors."""


class ServiceError(Exception):
    status_code = 400

    def __init__(self, message, *, code=None, details=None):
        super().__init__(message)
        self.message = message
        self.code = code or self.__class__.__name__
        self.details = details or {}


class ValidationError(ServiceError):
    status_code = 422


class NotFound(ServiceError):
    status_code = 404


class PermissionDenied(ServiceError):
    status_code = 403


class LifecycleError(ServiceError):
    """Raised when a lifecycle transition is not allowed or a guard condition fails."""

    status_code = 409

    def __init__(self, message, *, failed_guards=None, **kw):
        super().__init__(message, **kw)
        self.failed_guards = failed_guards or []
