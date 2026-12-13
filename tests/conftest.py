"""Keep synthetic query auditing out of the user's persistent query history."""
import pytest


@pytest.fixture(autouse=True)
def isolated_query_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_QUERY_HISTORY_FILE", str(tmp_path / "query_audit.jsonl"))
    monkeypatch.setenv("ATLAS_RESULT_DIRECTORY", str(tmp_path / "result_snapshots"))
