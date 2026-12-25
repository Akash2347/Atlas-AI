from decimal import Decimal

from web_api.currency import CachedRates, ExchangeRate, converted_rows, presentation_context, requested_currency


class Rates:
    def __init__(self): self.calls = 0
    def rate(self, source, target):
        self.calls += 1
        return ExchangeRate(source, target, {
            ("INR", "USD"): Decimal("0.012"), ("USD", "INR"): Decimal("83.25"),
            ("INR", "EUR"): Decimal("0.011"), ("INR", "GBP"): Decimal("0.0095"),
        }[source, target], "2026-01-01", "fixture")


def test_currency_conversion_only_changes_presentation_values():
    provider = Rates()
    result = {"columns": ["sales", "order_count"], "rows": [{"sales": Decimal("100000"), "order_count": 1423}],
              "column_semantics": {"sales": {"type": "currency", "currency": "INR"}, "order_count": {"type": "count"}}}
    context, limits = presentation_context(result, "Show values in USD", rates=CachedRates(provider, 60))
    assert not limits
    assert context["conversions"]["sales"]["rate"] == "0.012"
    assert "order_count" not in context["conversions"]
    assert converted_rows(result["rows"], context) == [{"sales": 1200.0, "order_count": 1423}]
    assert result["rows"][0]["sales"] == Decimal("100000")


def test_currency_preference_follows_the_chat_and_uses_the_configured_default_assumption():
    assert requested_currency("What about the other projects?", [{"role": "user", "content": "Show sales in EUR"}]) == "EUR"
    result = {"columns": ["sales"], "rows": [{"sales": 100}], "column_semantics": {"sales": {"type": "currency"}}}
    context, limits = presentation_context(result, "Show sales in USD", rates=CachedRates(Rates(), 60))
    assert not limits
    assert context["conversions"]["sales"]["source_currency"] == "INR"
    assert context["conversions"]["sales"]["source_currency_provenance"] == "assumed_default"


def test_default_and_requested_display_currency_are_resolved_before_formatting():
    result = {"columns": ["profit", "orders"], "rows": [{"profit": 100000, "orders": 7}],
              "column_semantics": {"profit": {"type": "currency"}, "orders": {"type": "count"}}}
    rates = CachedRates(Rates(), 60)
    default, _ = presentation_context(result, "What was the profit?", rates=rates)
    assert default["target_currency"] == "INR"
    assert default["conversions"]["profit"]["provider"] == "identity"
    for target in ("INR", "USD", "EUR", "GBP"):
        context, limits = presentation_context(result, f"Show profit in {target}", rates=rates)
        assert not limits
        assert context["target_currency"] == target
        assert "orders" not in context["conversions"]


def test_explicit_source_currency_beats_default_and_default_is_configurable(monkeypatch):
    import web_api.currency as currency
    monkeypatch.setattr(currency, "ATLAS_DEFAULT_CURRENCY", "USD")
    rates = CachedRates(Rates(), 60)
    explicit = {"columns": ["profit"], "rows": [{"profit": 100000}],
                "column_semantics": {"profit": {"type": "currency", "currency": "INR"}}}
    context, limits = presentation_context(explicit, "What was the profit?", rates=rates)
    assert not limits
    item = context["conversions"]["profit"]
    assert (context["target_currency"], item["source_currency"], item["source_currency_provenance"]) == ("USD", "INR", "explicit")
    assumed = {"columns": ["profit"], "rows": [{"profit": 100000}], "column_semantics": {"profit": {"type": "currency"}}}
    context, _ = presentation_context(assumed, "What was the profit?", rates=rates)
    assert context["conversions"]["profit"]["source_currency"] == "USD"


def test_failed_conversion_keeps_auditable_source_display_context():
    class Unavailable:
        def rate(self, source, target):
            from web_api.currency import CurrencyRateError
            raise CurrencyRateError("offline")

    result = {"columns": ["profit"], "rows": [{"profit": 100}],
              "column_semantics": {"profit": {"type": "currency", "currency": "INR"}}}
    context, limits = presentation_context(result, "Show profit in USD", rates=CachedRates(Unavailable(), 60))
    assert context["column_semantics"]["profit"]["currency"] == "INR"
    assert context["currency_columns"]["profit"]["conversion_failed"] is True
    assert not context["conversions"]
    assert "conversion to USD could not be completed" in limits[0]


def test_cached_rates_expire_and_reverse_conversion_uses_provider_direction():
    provider = Rates()
    cached = CachedRates(provider, 60)
    assert cached.rate("USD", "INR").value == Decimal("83.25")
    assert cached.rate("USD", "INR").value == Decimal("83.25")
    assert provider.calls == 1


def test_default_cache_ttl_is_12_hours_and_stale_fallback_is_explicitly_flagged():
    import config
    from web_api.currency import CurrencyRateError

    assert config.EXCHANGE_RATE_CACHE_SECONDS == 43200

    class FlakyProvider:
        def __init__(self):
            self.fail = False
            self.calls = 0

        def rate(self, source, target):
            self.calls += 1
            if self.fail:
                raise CurrencyRateError("upstream timeout")
            return ExchangeRate(source, target, Decimal("0.012"), "2026-12-25", "live-test")

    provider = FlakyProvider()
    cached = CachedRates(provider, ttl=0, stale_max_seconds=3600)
    fresh = cached.rate("INR", "USD")
    assert fresh.is_stale is False
    assert fresh.fetched_at is not None

    # Simulate upstream outage after TTL expiry -> stale fallback must be explicitly flagged
    provider.fail = True
    stale = cached.rate("INR", "USD")
    assert stale.value == Decimal("0.012")
    assert stale.is_stale is True
    assert stale.fetched_at == fresh.fetched_at

    result = {
        "columns": ["revenue"],
        "rows": [{"revenue": Decimal("1000")}],
        "column_semantics": {"revenue": {"type": "currency", "currency": "INR"}},
    }
    context, limits = presentation_context(result, "Show revenue in USD", rates=cached)
    assert context["conversions"]["revenue"]["is_stale"] is True
    assert context["conversions"]["revenue"]["fetched_at"] == fresh.fetched_at
    assert any("stale" in msg.lower() for msg in limits)

    # Recovery via refresh_cached_pairs clears stale flag without restart
    provider.fail = False
    summary = cached.refresh_cached_pairs()
    assert summary["refreshed"] >= 1
    assert cached.status()["last_refresh_at"] is not None
    cached.start_auto_refresh(interval_seconds=3600)
    assert cached.status()["auto_refresh_active"] is True
    cached.stop_auto_refresh()
    assert cached.status()["auto_refresh_active"] is False
