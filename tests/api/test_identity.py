"""Tenants, users, tokens and the scope that stands in for RLS.

Isolation is asserted at both levels: the repositories filter by scope, and the HTTP layer returns a
404 rather than a 403 for another tenant's project — a 403 would confirm the id exists.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pfs_api.container import Container
from pfs_api.errors import Forbidden, Unauthorized
from pfs_api.identity import Role, TenantScope, TokenStore, User, bearer_token
from pfs_api.records import ProjectStatus

from .conftest import Actor, Seeder


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Bearer abc", "abc"),
        ("bearer abc", "abc"),
        ("BEARER   abc  ", "abc"),
        ("Basic abc", None),
        ("abc", None),
        ("Bearer", None),
        ("Bearer ", None),
        ("", None),
        (None, None),
    ],
)
def test_bearer_header_parsing(header: str | None, expected: str | None) -> None:
    assert bearer_token(header) == expected


def test_an_unknown_token_is_unauthorized() -> None:
    store = TokenStore()
    with pytest.raises(Unauthorized):
        store.principal("nope")


def test_a_missing_token_is_unauthorized() -> None:
    with pytest.raises(Unauthorized):
        TokenStore().principal(None)


def test_a_revoked_token_stops_working() -> None:
    """Revocation is why these are opaque tokens and not JWTs."""
    store = TokenStore()
    store.issue("tok", User(id="u1", tenant_id="t1", email="a@b.c"))
    assert store.principal("tok").user_id == "u1"
    store.revoke("tok")
    with pytest.raises(Unauthorized):
        store.principal("tok")


def test_revoking_an_unknown_token_is_a_no_op() -> None:
    store = TokenStore()
    store.revoke("never-existed")


def test_a_principal_carries_its_own_scope() -> None:
    store = TokenStore()
    store.issue("tok", User(id="u1", tenant_id="t1", email="a@b.c"))
    assert store.principal("tok").scope == TenantScope(tenant_id="t1")


def test_token_store_reads_back_its_users() -> None:
    store = TokenStore()
    user = User(id="u1", tenant_id="t1", email="a@b.c")
    store.issue("tok", user)
    assert store.user("u1") == user
    assert store.user("u404") is None


def test_role_gate_allows_and_refuses() -> None:
    store = TokenStore()
    store.issue("tok", User(id="u1", tenant_id="t1", email="a@b.c", role=Role.SUPPORT))
    principal = store.principal("tok")
    principal.require_role(Role.SUPPORT, Role.OWNER)
    with pytest.raises(Forbidden):
        principal.require_role(Role.OWNER)


def test_scope_guard_refuses_a_row_from_another_tenant() -> None:
    """Belt to the filter's braces: a leaked row is a bug, so it raises rather than being served."""
    with pytest.raises(Forbidden):
        TenantScope(tenant_id="t1").guard("t2")
    TenantScope(tenant_id="t1").guard("t1")


def test_a_request_without_a_token_is_401(client: TestClient) -> None:
    assert client.get("/api/v1/projects").status_code == 401


def test_a_request_with_a_bad_token_is_401(client: TestClient) -> None:
    response = client.get("/api/v1/projects", headers={"Authorization": "Bearer nope"})
    assert response.status_code == 401


def test_user_repo_is_tenant_scoped(container: Container, acme: Actor, rival: Actor) -> None:
    assert container.users.get(acme.scope, acme.user_id) is not None
    assert container.users.get(rival.scope, acme.user_id) is None


def test_a_project_belonging_to_another_tenant_reads_as_absent(
    client: TestClient, seed: Seeder, acme: Actor, rival: Actor
) -> None:
    """404, not 403: a 403 would confirm the id exists, which is itself a leak."""
    project = seed.project(acme)
    assert (
        client.get(f"/api/v1/projects/{project.id}/curation", headers=rival.headers).status_code
        == 404
    )
    listed = client.get("/api/v1/projects", headers=rival.headers).json()
    assert listed == []


def test_provisioning_creates_a_tenant_a_user_and_a_token(container: Container) -> None:
    tenant, user = container.provision(tenant_name="New", email="new@t.test", token="tok-n")
    assert container.tenants.get(tenant.id) is not None
    assert container.tokens.principal("tok-n").user_id == user.id
    assert user.role is Role.OWNER


def test_every_tenant_sees_only_its_own_projects(
    client: TestClient, acme: Actor, rival: Actor
) -> None:
    for actor, name in ((acme, "acme film"), (rival, "rival film")):
        response = client.post(
            "/api/v1/projects",
            json={"name": name, "rights_attested": True},
            headers=actor.headers,
        )
        assert response.status_code == 201

    acme_projects = client.get("/api/v1/projects", headers=acme.headers).json()
    rival_projects = client.get("/api/v1/projects", headers=rival.headers).json()
    assert [p["name"] for p in acme_projects] == ["acme film"]
    assert [p["name"] for p in rival_projects] == ["rival film"]
    assert acme_projects[0]["status"] == ProjectStatus.CREATED.value
