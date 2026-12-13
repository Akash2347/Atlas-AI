"""Typed, repairable SQL identifier errors from the read-only AST validator.

A SQLReferenceError indicates a model-generated identifier binding problem,
not a security or database connectivity failure.
"""

class SQLReferenceError(ValueError):
    def __init__(self, message: str, *, kind: str, identifier: str, qualifier: str = ""):
        super().__init__(message)
        self.kind = kind
        self.identifier = identifier
        self.qualifier = qualifier
