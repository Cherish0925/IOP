"""Errors with a stable code and the information needed to continue."""
import traceback


def details(error):
    """Preserve the original exception chain for an explicitly requested operation record."""
    result = ''.join(traceback.format_exception(type(error), error, error.__traceback__))
    remote = getattr(error, 'driver_traceback', None)
    return result + '\nDriver process:\n' + remote if isinstance(remote, str) and remote else result


class RequestError(ValueError):
    def __init__(self, code, message, *, status=409, **details):
        super().__init__(message)
        self.code, self.status, self.details = code, status, details

    def response(self):
        return {'error': str(self), 'code': self.code, **self.details}
