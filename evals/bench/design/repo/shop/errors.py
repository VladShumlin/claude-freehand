class Refused(Exception):
    """An operation the shop will not do. `code` says why."""

    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code
