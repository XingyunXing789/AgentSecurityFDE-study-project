"""Domain errors for the orchestration core.

Keeping errors in their own leaf module means every layer can raise them
without importing a higher layer.
"""


class GraphError(Exception):
    """Base class for all errors raised by this package."""


class GraphValidationError(GraphError):
    """The graph definition is invalid (raised at build or compile time)."""


class GraphExecutionError(GraphError):
    """The graph failed while it was running."""
