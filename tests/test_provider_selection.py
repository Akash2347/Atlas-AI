from auth.user_store import AuthError, UserStore
from config import NVIDIA_MODEL, SQL_PROVIDER_MODELS


def test_sql_provider_selection_is_allowlisted_and_persistent(tmp_path):
    store = UserStore(tmp_path / "accounts.db")
    user, _ = store.create_user("Analyst", "analyst@example.test", "StrongPassword42!")
    assert store.sql_selection(user["id"]) == {"provider": "nvidia", "model": NVIDIA_MODEL}

    gemini_model = SQL_PROVIDER_MODELS["gemini"]
    saved = store.set_sql_selection(user["id"], "gemini", gemini_model)
    assert saved == {"provider": "gemini", "model": gemini_model}
    assert store.sql_selection(user["id"]) == saved

    try:
        store.set_sql_selection(user["id"], "nvidia", "arbitrary-model")
    except AuthError:
        pass
    else:
        raise AssertionError("unallowlisted provider/model must be rejected")
