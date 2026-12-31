"""State schema and field reducers.

Layer 1 (leaf): this module knows nothing about graphs, nodes, or execution.

Contracts
---------
Channel.merge(previous, incoming) -> value
    Pure function: given the old field value and an incoming update value,
    return the new field value. Must not mutate its arguments.
StateSchema.apply(state, update) -> new_state
    Pure function: returns a new dict; never changes the input state.
Invariant
---------
An update may only mention fields declared in the schema. Unknown fields
are rejected, so a typo in a node fails loudly instead of silently growing
the state.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping, Protocol

from .errors import GraphValidationError


class Channel(Protocol):
    """How one field combines an old value with a new value."""

    def merge(self, previous: Any, incoming: Any) -> Any: ...


class LastValue:
    """Default reducer: the newest value wins."""

    def merge(self, previous: Any, incoming: Any) -> Any:
        return incoming


class Append:
    """Reducer for list fields: concatenate onto the existing list."""

    def merge(self, previous: Any, incoming: Any) -> list[Any]:
        current = [] if previous is None else list(previous)
        if isinstance(incoming, list):
            return current + incoming
        return current + [incoming]


class MaxValue:
    """Reducer for numeric fields: keep the larger value."""

    def merge(self, previous: Any, incoming: Any) -> Any:
        if previous is None:
            return incoming
        if incoming is None:
            return previous
        return max(previous, incoming)


@dataclass(frozen=True)
class StateSchema:
    """Field name -> reducer. Frozen so a built graph cannot mutate its schema.

    ``fields`` is wrapped in a read-only mapping in ``__post_init__``; a
    frozen dataclass alone would still let callers do ``schema.fields[x] = y``.
    """

    fields: Mapping[str, Channel]

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))

    def apply(self, state: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(update, dict):
            raise GraphValidationError(
                f"node update must be a dict, got {type(update).__name__}"
            )
        unknown = sorted(set(update) - set(self.fields))
        if unknown:
            raise GraphValidationError(
                f"update contains fields not in the schema: {unknown}"
            )
        result = dict(state)
        for key, value in update.items():
            result[key] = self.fields[key].merge(result.get(key), value)
        return result
