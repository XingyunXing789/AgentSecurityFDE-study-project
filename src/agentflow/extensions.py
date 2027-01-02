"""Enterprise extension points: interfaces only, no implementation.

Layer 1 (leaf): protocols a future commercial or self-hosted deployment
can implement and wire in. Nothing in the runtime requires them yet —
they exist so the integration points are agreed upon before any such
code is written, instead of being bolted on later.

Scope guard
-----------
The public repository deliberately contains NO SSO, billing, tenant
backend, or auth server logic. Commercial core development happens
outside this repository (see README, "Commercial use and licensing").

Contracts
---------
AuditEvent          who / when / what / how long — one structured record
                    of engine activity, suitable for an audit trail
AuditSink.observe   receives AuditEvent records; an implementation may
                    persist, forward or drop them
Authenticator       verify a caller's credential into a Principal
Authorizer          check whether a Principal may perform an action on
                    a resource
TenantResolver      resolve execution context into a Tenant so state and
                    checkpoints can be isolated per tenant

Wiring status: AuditSink is wired into CompiledGraph — pass
``compile(audit_sink=...)`` and the engine emits run_start / node_end /
run_end events. Authenticator, Authorizer and TenantResolver remain pure
contracts until a server/session layer lands; attaching them is a
deliberate, separately reviewed change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol


@dataclass(frozen=True)
class AuditEvent:
    """One structured record of engine activity.

    ``actor`` names who triggered the run (empty for anonymous local
    use), ``action`` says what happened (for example "invoke", "resume",
    "checkpoint_save"), ``duration_ms`` carries measured wall time, and
    ``details`` holds structured context (thread id, node names, step
    numbers). Never put secrets or raw prompts into ``details``.
    """

    actor: str
    action: str
    when_epoch_s: float
    duration_ms: float | None = None
    details: Mapping[str, Any] = field(default_factory=dict)


class AuditSink(Protocol):
    """Where audit events go. Implementations must not raise into the run."""

    def observe(self, event: AuditEvent) -> None: ...


@dataclass(frozen=True)
class Principal:
    """An authenticated caller identity."""

    subject: str
    display_name: str = ""
    groups: tuple[str, ...] = ()


@dataclass(frozen=True)
class Tenant:
    """A tenant boundary for state and checkpoint isolation."""

    id: str


class Authenticator(Protocol):
    """Verify a raw credential into a Principal, or return None."""

    def authenticate(self, credential: str) -> Principal | None: ...


class Authorizer(Protocol):
    """Decide whether a principal may act on a resource."""

    def authorize(self, principal: Principal, action: str, resource: str) -> bool: ...


class TenantResolver(Protocol):
    """Resolve execution context into a tenant, or return None."""

    def resolve(self, context: Mapping[str, Any]) -> Tenant | None: ...
