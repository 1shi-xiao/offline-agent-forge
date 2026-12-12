class BackendError(Exception):
    def __init__(self, kind, message, status=400):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status


class ModelError(BackendError):
    def __init__(self, kind, message, retryable=False):
        super().__init__(kind, message, 502)
        self.retryable = retryable
