"""Tests for sanitized PostgreSQL startup error handling in db/engine.py."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError as SAOperationalError

from db.engine import DatabaseStartupError, _describe_target_safely, ensure_schema


def test_describe_target_safely_never_leaks_password():
    url = "postgresql+psycopg://atlas_app:SuperSecret99!@localhost:5432/atlas_ai"
    safe = _describe_target_safely(url)
    assert "SuperSecret99!" not in safe
    assert "atlas_app" in safe
    assert "localhost:5432" in safe
    assert "atlas_ai" in safe


def test_ensure_schema_raises_sanitized_database_startup_error_on_auth_failure():
    url = "postgresql+psycopg://atlas_app:TopSecretPass@localhost:5432/atlas_ai"
    fake_err = SAOperationalError(
        "SELECT 1",
        {},
        Exception('FATAL:  password authentication failed for user "atlas_app"'),
    )
    with patch("db.engine.METADATA.create_all", side_effect=fake_err):
        with pytest.raises(DatabaseStartupError) as exc_info:
            ensure_schema(url)
    msg = str(exc_info.value)
    assert "password authentication failed" in msg.lower()
    assert "atlas_app" in msg
    assert "TopSecretPass" not in msg
