"""Backend tests for ERD workspace layout persistence, user isolation, and public_schema metadata."""
from __future__ import annotations

from fastapi.testclient import TestClient

from memory.dashboard_store import DashboardStore
from web_api.formatters import public_schema


def test_public_schema_exposes_verified_unique_constraints_and_verification_status():
    raw_ctx = {
        "sql": {
            "databases": {
                "crm_db": {
                    "label": "CRM",
                    "dialect": "mysql",
                    "tables": {
                        "users": {
                            "columns": {
                                "id": {"type": "INT", "primary_key": True, "nullable": False, "secret_sample": "do_not_expose"},
                                "email": {"type": "VARCHAR(255)", "primary_key": False, "nullable": False},
                            },
                            "unique_constraints": [["email"], ["nonexistent_col"]],
                        },
                        "orders": {
                            "columns": {
                                "id": {"type": "INT", "primary_key": True, "nullable": False},
                                "user_id": {"type": "INT", "primary_key": False, "nullable": False},
                            }
                        },
                    },
                    "relationships": [
                        {"from_table": "orders", "from_columns": ["user_id"], "to_table": "users", "to_columns": ["id"]},
                    ],
                }
            }
        },
        "excel": {},
    }
    pub = public_schema(raw_ctx)
    crm = pub["sql"]["crm_db"]
    assert crm["tables"]["users"]["unique_constraints"] == [["email"]]
    assert "secret_sample" not in crm["tables"]["users"]["columns"]["id"]
    assert crm["relationships"][0]["verification_status"] == "verified"


def test_schema_layout_persistence_and_multi_user_isolation(tmp_path):
    store = DashboardStore(str(tmp_path / "erd_layouts.db"))

    # User 1 saves a layout for 'all' and 'crm_db'
    saved_u1 = store.save_schema_layout(
        1,
        "all",
        {
            "scope_key": "all",
            "positions": {"node_a": {"x": 120.5, "y": 240.0}},
            "viewport": {"x": 10.0, "y": -20.0, "zoom": 0.9},
            "left_open": True,
            "right_open": False,
            "view_mode": "focus",
            "hidden_ids": ["node_z"],
            "collapsed_ids": ["node_a"],
        },
    )
    assert saved_u1["positions"]["node_a"] == {"x": 120.5, "y": 240.0}

    loaded_u1 = store.get_schema_layout(1, "all")
    assert loaded_u1 is not None
    assert loaded_u1["view_mode"] == "focus"
    assert loaded_u1["hidden_ids"] == ["node_z"]
    assert loaded_u1["collapsed_ids"] == ["node_a"]

    # User 2 cannot read User 1's layout!
    assert store.get_schema_layout(2, "all") is None

    # User 2 saves an independent layout for the same scope
    store.save_schema_layout(2, "all", {"scope_key": "all", "positions": {"node_a": {"x": 999.0, "y": 50.0}}})
    assert store.get_schema_layout(1, "all")["positions"]["node_a"] == {"x": 120.5, "y": 240.0}
    assert store.get_schema_layout(2, "all")["positions"]["node_a"] == {"x": 999.0, "y": 50.0}


def test_schema_layout_api_requires_auth_and_persists_per_user(tmp_path, monkeypatch):
    import web_api.server as server

    test_store = DashboardStore(str(tmp_path / "api_erd.db"))
    monkeypatch.setattr(server, "DASHBOARDS", test_store)

    # Unauthenticated requests must be rejected
    client = TestClient(server.app)
    assert client.get("/api/schema/layout?scope_key=all").status_code == 401

    # Authenticated as user 1
    server.app.dependency_overrides[server._current_user] = lambda: {"id": 1, "email": "u1@test.local", "name": "U1"}
    try:
        r_put = client.put(
            "/api/schema/layout",
            json={
                "scope_key": "crm_db",
                "positions": {"crm:CRM:default:orders": {"x": 320.25, "y": 140.5}},
                "viewport": {"x": 0, "y": 0, "zoom": 1.15},
                "left_open": False,
                "right_open": True,
                "view_mode": "overview",
                "hidden_ids": [],
                "collapsed_ids": ["crm:CRM:default:orders"],
            },
        )
        assert r_put.status_code == 200
        r_get = client.get("/api/schema/layout?scope_key=crm_db")
        assert r_get.status_code == 200
        body = r_get.json()
        assert body["positions"]["crm:CRM:default:orders"] == {"x": 320.25, "y": 140.5}
        assert body["view_mode"] == "overview"
        assert body["left_open"] is False

        # Switch to user 2 -> must NOT receive user 1's layout!
        server.app.dependency_overrides[server._current_user] = lambda: {"id": 2, "email": "u2@test.local", "name": "U2"}
        r_u2 = client.get("/api/schema/layout?scope_key=crm_db")
        assert r_u2.status_code == 200
        assert r_u2.json()["positions"] == {}
    finally:
        server.app.dependency_overrides.pop(server._current_user, None)
