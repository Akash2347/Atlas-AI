from auth.user_store import AuthError, UserStore
from config import AMD_MODEL, SQL_PROVIDER_MODELS


def test_sql_provider_selection_is_allowlisted_and_persistent(tmp_path):
    store = UserStore(tmp_path / "accounts.db")
    user, _ = store.create_user("Analyst", "analyst@example.test", "StrongPassword42!")
    assert store.sql_selection(user["id"]) == {"provider": "amd", "model": AMD_MODEL}

    gemini_model = SQL_PROVIDER_MODELS["gemini"]
    if gemini_model:
        saved = store.set_sql_selection(user["id"], "gemini", gemini_model)
        assert saved == {"provider": "gemini", "model": gemini_model}
        assert store.sql_selection(user["id"]) == saved

    for bad_provider, bad_model in (("nvidia", "z-ai/glm-5.3"), ("openai", "gpt-5"), ("amd", "arbitrary-model")):
        try:
            store.set_sql_selection(user["id"], bad_provider, bad_model)
        except AuthError:
            pass
        else:
            raise AssertionError(f"unallowlisted provider/model must be rejected: {bad_provider}/{bad_model}")
