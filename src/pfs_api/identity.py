"""Tenants, users, tokens and the tenant scope that stands in for RLS.

Postgres enforces isolation with row-level security on `tenant_id` (`docs/03 §4`). There is no
Postgres in this build, so the same rule is enforced one layer up: **every repository method
takes a `TenantScope` and filters by it**, and nothing in this package can read a row without
one. The SQL policies in `migrations/0002_rls.sql` express the identical predicate, so swapping
the in-memory repositories for real tables does not move the boundary.

Platform invariants are *not* tenant-scoped (`docs/03 §4`, `docs/CLAUDE.md` rule 3) — nothing
here can grant a tenant an exemption from them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from .errors import Forbidden, Unauthorized


class Role(StrEnum):
    """`SUPPORT` exists for one reason: goodwill `adjustment` rows (`docs/06 §5.2`).

    Keeping goodwill out of the billing engine and behind a role is what lets the engine stay a
    pure pass-through while the decision stays human.
    """

    OWNER = "owner"
    MEMBER = "member"
    SUPPORT = "support"


@dataclass(frozen=True)
class Tenant:
    id: str
    name: str
    created_at: datetime


@dataclass(frozen=True)
class User:
    id: str
    tenant_id: str
    email: str
    role: Role = Role.MEMBER


@dataclass(frozen=True)
class ApiToken:
    token: str
    user_id: str
    tenant_id: str
    revoked: bool = False


@dataclass(frozen=True)
class TenantScope:
    """The only key that opens a repository. Equivalent to `SET pfs.tenant_id`."""

    tenant_id: str

    def guard(self, row_tenant_id: str) -> None:
        """Belt to the filter's braces: a row that leaked into a scope is a bug, not a 404."""
        if row_tenant_id != self.tenant_id:
            raise Forbidden(
                f"row belongs to tenant {row_tenant_id!r}, scope is {self.tenant_id!r}"
            )


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. Carries its own scope so a route cannot widen it."""

    tenant_id: str
    user_id: str
    role: Role

    @property
    def scope(self) -> TenantScope:
        return TenantScope(tenant_id=self.tenant_id)

    def require_role(self, *allowed: Role) -> None:
        if self.role not in allowed:
            raise Forbidden(
                f"role {self.role.value!r} may not do this; requires one of "
                f"{sorted(r.value for r in allowed)}"
            )


class TokenStore:
    """Bearer token -> principal. Opaque random tokens in production; seeded in tests.

    Deliberately not a JWT: revocation matters more here than statelessness, and a leaked
    long-lived token that cannot be revoked is the failure mode that hurts.
    """

    def __init__(self) -> None:
        self._tokens: dict[str, ApiToken] = {}
        self._users: dict[str, User] = {}

    def add_user(self, user: User) -> User:
        self._users[user.id] = user
        return user

    def issue(self, token: str, user: User) -> ApiToken:
        self.add_user(user)
        record = ApiToken(token=token, user_id=user.id, tenant_id=user.tenant_id)
        self._tokens[token] = record
        return record

    def revoke(self, token: str) -> None:
        existing = self._tokens.get(token)
        if existing is not None:
            self._tokens[token] = ApiToken(
                token=existing.token,
                user_id=existing.user_id,
                tenant_id=existing.tenant_id,
                revoked=True,
            )

    def user(self, user_id: str) -> User | None:
        return self._users.get(user_id)

    def principal(self, token: str | None) -> Principal:
        if not token:
            raise Unauthorized("missing bearer token")
        record = self._tokens.get(token)
        if record is None or record.revoked:
            raise Unauthorized("unknown or revoked bearer token")
        user = self._users[record.user_id]
        return Principal(tenant_id=user.tenant_id, user_id=user.id, role=user.role)


def bearer_token(authorization: str | None) -> str | None:
    """Parse an `Authorization: Bearer <token>` header. Scheme match is case-insensitive."""
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip() or None
