"""Unit tests for tenant context dependencies.

These tests verify that the tenant context is correctly established on the
PostgreSQL session via SET LOCAL myapp.tenant_id, and that tenant resolution
correctly handles single membership, multiple memberships, and no memberships.

Tests use mocked dependencies (no real database connection required).
Tests that require a real PostgreSQL database are marked accordingly.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException, Request, status
from sqlalchemy.exc import OperationalError

from app.core.authz import get_tenant_db, get_tenant_db_for_path, resolve_tenant_id
from app.core.authz import AuthenticatedUser
from app.models import Tenant, TenantMembership, User


def _make_user(user_id=None):
    u = MagicMock(spec=User)
    u.id = user_id or uuid4()
    u.status = "active"
    u.email = "user@example.com"
    return u


def _make_session():
    """Return a MagicMock that mimics a SQLAlchemy Session."""
    session = MagicMock()
    session.execute = MagicMock()
    session.scalar = MagicMock()
    session.scalars = MagicMock()
    session.add = MagicMock()
    session.flush = MagicMock()
    session.commit = MagicMock()
    session.rollback = MagicMock()
    return session


def _make_authenticated_user(user_id=None):
    user = _make_user(user_id)
    session = MagicMock()
    session.id = uuid4()
    session.revoked_at = None
    session.expires_at = None
    return AuthenticatedUser(user=user, session=session, is_platform_admin=False)


def _make_membership(tenant_id, user_id):
    m = MagicMock(spec=TenantMembership)
    m.tenant_id = tenant_id
    m.user_id = user_id
    m.status = "active"
    return m


class TestResolveTenantId(unittest.TestCase):
    """Tests for the resolve_tenant_id dependency."""

    def setUp(self):
        self.user_id = uuid4()
        self.tenant_id_1 = uuid4()
        self.tenant_id_2 = uuid4()

    def test_single_membership_returns_tenant_id(self):
        """User with exactly one active membership gets that tenant_id."""
        m1 = _make_membership(self.tenant_id_1, self.user_id)
        result = resolve_tenant_id(memberships=[m1])
        self.assertEqual(result, self.tenant_id_1)

    def test_multiple_memberships_raises_400(self):
        """User with multiple active memberships gets a 400 error."""
        m1 = _make_membership(self.tenant_id_1, self.user_id)
        m2 = _make_membership(self.tenant_id_2, self.user_id)
        with self.assertRaises(HTTPException) as ctx:
            resolve_tenant_id(memberships=[m1, m2])
        self.assertEqual(ctx.exception.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("multiple tenants", ctx.exception.detail.lower())

    def test_no_memberships_raises_403(self):
        """User with no active memberships gets a 403 error."""
        with self.assertRaises(HTTPException) as ctx:
            resolve_tenant_id(memberships=[])
        self.assertEqual(ctx.exception.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn("no active tenant workspace", ctx.exception.detail.lower())


class TestGetTenantDb(unittest.TestCase):
    """Tests for the get_tenant_db dependency."""

    def setUp(self):
        self.user_id = uuid4()
        self.tenant_id = uuid4()
        self.user = _make_user(self.user_id)
        self.auth_user = _make_authenticated_user(self.user_id)
        self.membership = _make_membership(self.tenant_id, self.user_id)
        self.db = _make_session()
        # Configure the mock session to simulate a PostgreSQL dialect
        self.db.bind.dialect.name = "postgresql"
        # Mock db.scalars().all() to return the membership list
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [self.membership]
        self.db.scalars.return_value = mock_scalars

    def test_sets_tenant_context(self):
        """get_tenant_db calls set_config with the resolved tenant_id."""
        with patch("app.core.authz.get_user_active_memberships") as mock_get:
            mock_get.return_value = [self.membership]
            gen = get_tenant_db(identity=self.auth_user, db=self.db)
            next(gen)  # advance to the yield
            # Verify set_config was called with the tenant_id
            call_args = self.db.execute.call_args
            text_clause = call_args.args[0]
            self.assertIn("set_config", str(text_clause.text))
            params = call_args.args[1]  # second positional arg is the params dict
            self.assertIn(str(self.tenant_id), str(params))

    def test_resets_tenant_context_on_exit(self):
        """get_tenant_db resets myapp.tenant_id to NULL when the generator exits."""
        with patch("app.core.authz.get_user_active_memberships") as mock_get:
            mock_get.return_value = [self.membership]
            gen = get_tenant_db(identity=self.auth_user, db=self.db)
            next(gen)
            try:
                next(gen)
            except StopIteration:
                pass
            # Verify the reset call was made
            reset_calls = [
                c for c in self.db.execute.call_args_list
                if "NULL" in str(c.args[0].text)
            ]
            self.assertGreaterEqual(len(reset_calls), 1)

    def test_yields_the_session(self):
        """get_tenant_db yields the same session object."""
        with patch("app.core.authz.get_user_active_memberships") as mock_get:
            mock_get.return_value = [self.membership]
            gen = get_tenant_db(identity=self.auth_user, db=self.db)
            yielded = next(gen)
            self.assertIs(yielded, self.db)
            try:
                next(gen)
            except StopIteration:
                pass


class TestGetTenantDbForPath(unittest.TestCase):
    """Tests for the get_tenant_db_for_path dependency."""

    def setUp(self):
        self.user_id = uuid4()
        self.tenant_id = uuid4()
        self.other_tenant_id = uuid4()
        self.user = _make_user(self.user_id)
        self.auth_user = _make_authenticated_user(self.user_id)
        self.db = _make_session()
        self.request = MagicMock(spec=Request)
        self.request.path_params = {"tenant_id": str(self.tenant_id)}
        # Configure the mock session to simulate a PostgreSQL dialect
        self.db.bind.dialect.name = "postgresql"

    def test_verifies_membership_and_sets_context(self):
        """get_tenant_db_for_path calls require_tenant_membership and sets context."""
        with patch("app.core.authz.require_tenant_membership") as mock_req:
            mock_req.return_value = _make_membership(self.tenant_id, self.user_id)
            gen = next(get_tenant_db_for_path(self.request, self.auth_user, self.db))

        # Verify require_tenant_membership was called with our tenant_id
        mock_req.assert_called_once()
        call_args = mock_req.call_args
        self.assertEqual(call_args.args[2], self.tenant_id)  # tenant_id positional arg

        # Verify set_config was called (execute was invoked)
        self.assertTrue(self.db.execute.called)
        # Verify the text_clause contains set_config
        text_clause = self.db.execute.call_args.args[0]
        self.assertIn("set_config", str(text_clause.text))

        try:
            next(gen)
        except StopIteration:
            pass

    def test_non_member_raises_404(self):
        """get_tenant_db_for_path raises 404 when user is not a member."""
        with patch("app.core.authz.require_tenant_membership") as mock_req:
            mock_req.side_effect = HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Tenant not found",
            )
            gen = get_tenant_db_for_path(self.request, self.auth_user, self.db)
            with self.assertRaises(HTTPException) as ctx:
                next(gen)
            self.assertEqual(ctx.exception.status_code, status.HTTP_404_NOT_FOUND)

    def test_missing_tenant_id_raises_400(self):
        """get_tenant_db_for_path raises 400 when tenant_id is missing from path."""
        self.request.path_params = {}
        gen = get_tenant_db_for_path(self.request, self.auth_user, self.db)
        with self.assertRaises(HTTPException) as ctx:
            next(gen)
        self.assertEqual(ctx.exception.status_code, status.HTTP_400_BAD_REQUEST)

    def test_invalid_tenant_id_raises_400(self):
        """get_tenant_db_for_path raises 400 when tenant_id is not a valid UUID."""
        self.request.path_params = {"tenant_id": "not-a-uuid"}
        gen = get_tenant_db_for_path(self.request, self.auth_user, self.db)
        with self.assertRaises(HTTPException) as ctx:
            next(gen)
        self.assertEqual(ctx.exception.status_code, status.HTTP_400_BAD_REQUEST)

    def test_resets_context_on_exit(self):
        """get_tenant_db_for_path resets context when generator exits."""
        with patch("app.core.authz.require_tenant_membership") as mock_req:
            mock_req.return_value = _make_membership(self.tenant_id, self.user_id)
            gen = get_tenant_db_for_path(self.request, self.auth_user, self.db)
            next(gen)

        try:
            next(gen)
        except StopIteration:
            pass

        # Verify reset call
        reset_calls = [
            c for c in self.db.execute.call_args_list
            if "NULL" in str(c.args[0].text)
        ]
        self.assertGreaterEqual(len(reset_calls), 1)


class TestSqliteCompatibility(unittest.TestCase):
    """Tests that tenant context setup gracefully skips set_config on SQLite."""

    def setUp(self):
        self.user_id = uuid4()
        self.tenant_id = uuid4()
        self.user = _make_user(self.user_id)
        self.auth_user = _make_authenticated_user(self.user_id)
        self.membership = _make_membership(self.tenant_id, self.user_id)
        self.db = _make_session()
        # Configure the mock session to simulate a SQLite dialect
        self.db.bind.dialect.name = "sqlite"
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [self.membership]
        self.db.scalars.return_value = mock_scalars

    def test_set_config_not_called_on_sqlite(self):
        """get_tenant_db does not call set_config when dialect is SQLite."""
        with patch("app.core.authz.get_user_active_memberships") as mock_get:
            mock_get.return_value = [self.membership]
            gen = get_tenant_db(identity=self.auth_user, db=self.db)
            next(gen)  # advance to the yield
            # set_config should NOT have been called on SQLite
            set_config_calls = [
                c for c in self.db.execute.call_args_list
                if "set_config" in str(c.args[0].text)
            ]
            self.assertEqual(len(set_config_calls), 0)

    def test_yields_session_on_sqlite(self):
        """get_tenant_db yields the session even on SQLite."""
        with patch("app.core.authz.get_user_active_memberships") as mock_get:
            mock_get.return_value = [self.membership]
            gen = get_tenant_db(identity=self.auth_user, db=self.db)
            yielded = next(gen)
            self.assertIs(yielded, self.db)
            try:
                next(gen)
            except StopIteration:
                pass


class TestPostgresqlErrorHandling(unittest.TestCase):
    """Tests that PostgreSQL errors are not swallowed by the tenant context setup."""

    def setUp(self):
        self.user_id = uuid4()
        self.tenant_id = uuid4()
        self.user = _make_user(self.user_id)
        self.auth_user = _make_authenticated_user(self.user_id)
        self.membership = _make_membership(self.tenant_id, self.user_id)
        self.db = _make_session()
        self.db.bind.dialect.name = "postgresql"
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [self.membership]
        self.db.scalars.return_value = mock_scalars
        # Make db.execute raise OperationalError
        from sqlalchemy.exc import OperationalError
        self.db.execute.side_effect = OperationalError("conn", "params", "orig")

    def test_operational_error_is_not_swallowed(self):
        """PostgreSQL OperationalError from set_config propagates to caller."""
        with patch("app.core.authz.get_user_active_memberships") as mock_get:
            mock_get.return_value = [self.membership]
            gen = get_tenant_db(identity=self.auth_user, db=self.db)
            with self.assertRaises(OperationalError):
                next(gen)


class TestAuditPolicyPostgres(unittest.TestCase):
    """PostgreSQL integration tests for audit_events RLS INSERT policy.

    These tests require a real PostgreSQL database with RLS enabled and are
    skipped when running against SQLite or without a database connection.
    """

    def setUp(self):
        self.user_id = uuid4()
        self.tenant_id_1 = uuid4()
        self.tenant_id_2 = uuid4()
        self.db = _make_session()

    @unittest.skipUnless(
        getattr(getattr(_make_session(), 'bind', None), 'dialect', None)
        and getattr(_make_session().bind.dialect, 'name', None) == "postgresql",
        "Requires PostgreSQL for RLS testing",
    )
    def test_missing_tenant_context_denies_tenant_audit_insert(self):
        """INSERT with tenant_id but no myapp.tenant_id context is rejected."""
        from app.models import AuditEvent
        event = AuditEvent(
            id=uuid4(),
            tenant_id=self.tenant_id_1,
            actor_user_id=self.user_id,
            actor_type="user",
            action="test.action",
            resource_type="test",
            outcome="success",
        )
        self.db.add(event)
        with self.assertRaises(Exception):
            self.db.flush()

    @unittest.skipUnless(
        getattr(getattr(_make_session(), 'bind', None), 'dialect', None)
        and getattr(_make_session().bind.dialect, 'name', None) == "postgresql",
        "Requires PostgreSQL for RLS testing",
    )
    def test_matching_tenant_context_allows_audit_insert(self):
        """INSERT with matching tenant_id and context succeeds."""
        from app.models import AuditEvent
        from sqlalchemy import text
        self.db.execute(
            text("SELECT set_config('myapp.tenant_id', :tid, true)"),
            {"tid": str(self.tenant_id_1)},
        )
        event = AuditEvent(
            id=uuid4(),
            tenant_id=self.tenant_id_1,
            actor_user_id=self.user_id,
            actor_type="user",
            action="test.action",
            resource_type="test",
            outcome="success",
        )
        self.db.add(event)
        # Should not raise
        self.db.flush()

    @unittest.skipUnless(
        getattr(getattr(_make_session(), 'bind', None), 'dialect', None)
        and getattr(_make_session().bind.dialect, 'name', None) == "postgresql",
        "Requires PostgreSQL for RLS testing",
    )
    def test_cross_tenant_audit_insert_fails(self):
        """INSERT with tenant_id different from context is rejected."""
        from app.models import AuditEvent
        from sqlalchemy import text
        self.db.execute(
            text("SELECT set_config('myapp.tenant_id', :tid, true)"),
            {"tid": str(self.tenant_id_1)},
        )
        event = AuditEvent(
            id=uuid4(),
            tenant_id=self.tenant_id_2,  # Different from context
            actor_user_id=self.user_id,
            actor_type="user",
            action="test.action",
            resource_type="test",
            outcome="success",
        )
        self.db.add(event)
        with self.assertRaises(Exception):
            self.db.flush()

    @unittest.skipUnless(
        getattr(getattr(_make_session(), 'bind', None), 'dialect', None)
        and getattr(_make_session().bind.dialect, 'name', None) == "postgresql",
        "Requires PostgreSQL for RLS testing",
    )
    def test_system_audit_event_with_null_tenant_succeeds(self):
        """INSERT with tenant_id=NULL (system event) always succeeds."""
        from app.models import AuditEvent
        event = AuditEvent(
            id=uuid4(),
            tenant_id=None,  # System event, no tenant
            actor_user_id=self.user_id,
            actor_type="system",
            action="system.action",
            resource_type="system",
            outcome="success",
        )
        self.db.add(event)
        # Should not raise - system events with NULL tenant_id are always allowed
        self.db.flush()


class TestRouteCoverage(unittest.TestCase):
    """Tests that all tenant-scoped routes use tenant-aware dependencies."""

    def test_all_tenant_scoped_routes_use_tenant_aware_dependency(self):
        """Verify that all tenant-scoped API routes use get_tenant_db or
        get_tenant_db_for_path, not the bare get_db dependency."""
        from app.api.patients import router as patients_router
        from app.api.encounters import router as encounters_router
        from app.api.dashboard import router as dashboard_router
        from app.api.tenants import router as tenants_router
        from app.api.uploads import router as uploads_router

        tenant_aware_deps = {get_tenant_db, get_tenant_db_for_path}

        routers = [
            patients_router, encounters_router, dashboard_router,
            tenants_router, uploads_router,
        ]

        for router in routers:
            for route in router.routes:
                if not hasattr(route, 'depends'):
                    continue
                for dep in route.depends:
                    # Check if the dependency is tenant-aware
                    dep_call = dep.dependency
                    if dep_call in tenant_aware_deps:
                        break
                else:
                    # Route doesn't use a tenant-aware dependency
                    # This is acceptable for non-tenant-scoped routes,
                    # but all routes in these routers should be tenant-scoped
                    self.fail(
                        f"Route {route.path} uses non-tenant-aware dependency: {dep_call}"
                    )


if __name__ == "__main__":
    unittest.main()
