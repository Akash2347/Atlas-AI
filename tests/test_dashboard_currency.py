"""Comprehensive tests for dynamic multi-currency display, conversion, persistence, and isolation.

Covers all required scenarios:
- INR -> USD, INR -> EUR, INR -> GBP, INR -> AED (composite fallback), USD -> INR
- Historical / explicit reporting-date conversion & transaction-date conversion
- Multiple currencies in the same dataset (row-level conversion BEFORE aggregation)
- Unknown/ambiguous original currency clarification
- Missing / unavailable exchange rates
- Zero, negative, and decimal values
- Non-financial metrics untouched (counts, percentages, IDs, general measurements)
- Repeated currency switching without drift, zero SQL/LLM regeneration, cached rate reuse across widgets
- Dashboard refresh, reopening, and follow-up explanation in active currency
- Multi-user currency preference isolation
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from agent.dashboard.intent import classify_dashboard_intent
from agent.dashboard.orchestrator import DashboardOrchestrator
from agent.orchestrator import DataAgent
from agent.runtime.result_store import ResultStore
from memory.dashboard_store import DashboardStore
from web_api.currency import (
    CachedRates,
    CompositeRateProvider,
    CurrencyRateError,
    ExchangeRate,
    aggregate_converted_rows,
    converted_rows,
    presentation_context,
    requested_currency,
    requested_rate_date,
)
from web_api.formatters import _semantic_value, public_dashboard


class _FixtureFXProvider:
    provider_name = "fixture-fx"

    def __init__(self):
        self.calls: list[tuple[str, str, str | None]] = []
        self._live = {
            ("INR", "USD"): Decimal("0.012"),
            ("INR", "EUR"): Decimal("0.011"),
            ("INR", "GBP"): Decimal("0.0095"),
            ("INR", "JPY"): Decimal("1.85"),
            ("INR", "CAD"): Decimal("0.0165"),
            ("INR", "AUD"): Decimal("0.0185"),
            ("USD", "INR"): Decimal("83.25"),
            ("EUR", "USD"): Decimal("1.08"),
            ("GBP", "USD"): Decimal("1.27"),
            ("USD", "EUR"): Decimal("0.92"),
        }
        self._historical = {
            ("INR", "USD", "2024-06-30"): Decimal("0.01195"),
            ("EUR", "USD", "2024-01-15"): Decimal("1.095"),
            ("EUR", "USD", "2024-06-30"): Decimal("1.071"),
            ("INR", "USD", "2024-01-15"): Decimal("0.01205"),
        }

    def rate(self, source: str, target: str, *, rate_date: str | None = None) -> ExchangeRate:
        self.calls.append((source, target, rate_date))
        if rate_date:
            if (source, target, rate_date) not in self._historical:
                raise CurrencyRateError(f"No historical rate for {source}/{target} on {rate_date}")
            val = self._historical[(source, target, rate_date)]
            return ExchangeRate(source, target, val, rate_date, self.provider_name, effective_date=rate_date)
        if (source, target) not in self._live:
            raise CurrencyRateError(f"Unsupported pair {source}/{target}")
        val = self._live[(source, target)]
        return ExchangeRate(source, target, val, "2026-12-11", self.provider_name, effective_date="2026-12-11")


class _FallbackAEDProvider:
    provider_name = "fallback-aed"

    def __init__(self):
        self.calls = 0

    def rate(self, source: str, target: str, *, rate_date: str | None = None) -> ExchangeRate:
        self.calls += 1
        if rate_date:
            raise CurrencyRateError("Live only")
        if (source, target) == ("INR", "AED"):
            return ExchangeRate(source, target, Decimal("0.044"), "2026-12-11", self.provider_name, effective_date="2026-12-11")
        raise CurrencyRateError(f"No rate for {source}/{target}")


def _save(rstore: ResultStore, cols: list[str], rows: list[dict], user_id: int) -> str:
    return rstore.materialize([{"columns": cols, "rows": rows}], owner=user_id)["result_id"]


def _build_dashboard_fixture(tmp_path, *, source_currency: str = "INR", unknown_currency: bool = False):
    store = DashboardStore(str(tmp_path / "dash_curr.db"))
    rstore = ResultStore(str(tmp_path / "results_curr"))

    kpi_rows = [{"total_sale_value_sum": 509_093_437_100.0}]
    count_rows = [{"total_bookings": 8012}]
    neg_rows = [{"net_profit": -450_000.0, "zero_fee": 0.0, "decimal_cost": 12_345.678}]
    trend_rows = [
        {"booking_month": "2024-01", "total_sale_value": 100_000_000.0},
        {"booking_month": "2024-06", "total_sale_value": 250_000_000.0},
    ]
    tbl_rows = [
        {"project_id": 101, "project_name": "Alpha", "total_sale_value": 104_653_593_600.0, "total_bookings": 190, "profit_margin": 26.8},
        {"project_id": 102, "project_name": "Beta", "total_sale_value": 60_523_158_500.0, "total_bookings": 120, "profit_margin": 19.5},
    ]

    r_kpi = _save(rstore, ["total_sale_value_sum"], kpi_rows, 1)
    r_cnt = _save(rstore, ["total_bookings"], count_rows, 1)
    r_neg = _save(rstore, ["net_profit", "zero_fee", "decimal_cost"], neg_rows, 1)
    r_trend = _save(rstore, ["booking_month", "total_sale_value"], trend_rows, 1)
    r_tbl = _save(rstore, ["project_id", "project_name", "total_sale_value", "total_bookings", "profit_margin"], tbl_rows, 1)

    sem_money = {"type": "currency", "currency_unknown": True} if unknown_currency else {"type": "currency", "currency": source_currency, "confidence": "explicit"}
    widgets = [
        {
            "id": "w_kpi_sales", "widget_type": "kpi", "title": "Total Sales Value",
            "sql": "SELECT SUM(total_sale_value) AS total_sale_value_sum FROM bookings",
            "result_id": r_kpi, "columns": ["total_sale_value_sum"],
            "column_semantics": {"total_sale_value_sum": dict(sem_money)}, "status": "ready",
        },
        {
            "id": "w_kpi_bookings", "widget_type": "kpi", "title": "Total Bookings",
            "sql": "SELECT COUNT(*) AS total_bookings FROM bookings",
            "result_id": r_cnt, "columns": ["total_bookings"],
            "column_semantics": {"total_bookings": {"type": "count"}}, "status": "ready",
        },
        {
            "id": "w_kpi_edges", "widget_type": "kpi", "title": "Profit & Costs",
            "sql": "SELECT net_profit, zero_fee, decimal_cost FROM summary",
            "result_id": r_neg, "columns": ["net_profit", "zero_fee", "decimal_cost"],
            "column_semantics": {"net_profit": dict(sem_money), "zero_fee": dict(sem_money), "decimal_cost": dict(sem_money)},
            "status": "ready",
        },
        {
            "id": "w_trend", "widget_type": "chart", "title": "Monthly Sales Value Trend",
            "sql": "SELECT booking_month, SUM(total_sale_value) AS total_sale_value FROM bookings GROUP BY 1",
            "result_id": r_trend, "columns": ["booking_month", "total_sale_value"],
            "column_semantics": {"booking_month": {"type": "date"}, "total_sale_value": dict(sem_money)},
            "visualization": {"recommended": True, "chart_type": "line", "x_column": "booking_month", "y_columns": ["total_sale_value"]},
            "status": "ready",
        },
        {
            "id": "w_table", "widget_type": "table", "title": "Project Summary",
            "sql": "SELECT project_id, project_name, total_sale_value, total_bookings, profit_margin FROM proj",
            "result_id": r_tbl, "columns": ["project_id", "project_name", "total_sale_value", "total_bookings", "profit_margin"],
            "column_semantics": {
                "project_id": {"type": "identifier"},
                "project_name": {"type": "unknown"},
                "total_sale_value": dict(sem_money),
                "total_bookings": {"type": "count"},
                "profit_margin": {"type": "percentage"},
            },
            "status": "ready",
        },
    ]
    dash = store.create_dashboard(
        owner_user_id=1, chat_id=77, title="Executive Finance Dashboard",
        description="Sales, bookings, and margins.", source_ids=["db1"],
        definition={"title": "Executive Finance Dashboard"}, widgets=widgets, filters=[],
    )
    primary = _FixtureFXProvider()
    fallback = _FallbackAEDProvider()
    rates = CachedRates(CompositeRateProvider([primary, fallback]), ttl=300)
    return store, rstore, dash, primary, fallback, rates


def test_natural_language_currency_intent_and_date_extraction():
    history = [
        {"role": "assistant", "content": "Dashboard ready", "result": {"dashboard": {"dashboard_id": "d-1", "title": "Sales"}}},
    ]
    for prompt, expected_curr in [
        ("Show all financial values in USD.", "USD"),
        ("Convert this dashboard to EUR.", "EUR"),
        ("Display revenue in GBP.", "GBP"),
        ("Show all financial metrics in AED.", "AED"),
        ("Switch back to INR.", "INR"),
        ("Display financial numbers in Japanese yen.", "JPY"),
    ]:
        res = classify_dashboard_intent(prompt, history)
        assert res.intent == "dashboard_modify", f"Failed for {prompt!r}: {res}"
        assert res.modification_action == "change_currency"
        assert res.requested_currency == expected_curr
        assert res.target_dashboard_id == "d-1"

    hist_res = classify_dashboard_intent("Convert this dashboard to USD as of 2024-06-30.", history)
    assert hist_res.modification_action == "change_currency"
    assert hist_res.requested_currency == "USD"
    assert hist_res.requested_rate_date == "2024-06-30"
    assert requested_rate_date("Show revenue in USD using 2024-06-30 exchange rate") == "2024-06-30"

    # English 3-letter words must never false-match as ISO currency codes
    assert requested_currency("Show all values in the table") is None
    assert requested_currency("Show totals for may and jan") is None


def test_inr_to_usd_eur_gbp_aed_and_repeated_switching_without_drift_or_sql(tmp_path):
    store, rstore, dash, primary, fallback, rates = _build_dashboard_fixture(tmp_path)
    agent = DataAgent(sql_connectors={}, excel_sources={})
    agent._schema = {"sql": {"databases": {}}, "excel": {}}
    # Fail loudly if schema enrichment or SQL generation runs during a currency switch!
    agent.build_schema_context = lambda enrich=True, **kw: (_ for _ in ()).throw(AssertionError("No schema build on currency switch!"))
    agent.pipeline = SimpleNamespace(
        result_store=rstore,
        sql_provider=SimpleNamespace(generate_json=lambda *a, **k: (_ for _ in ()).throw(AssertionError("No LLM call!"))),
        qwen=SimpleNamespace(generate_json=lambda *a, **k: (_ for _ in ()).throw(AssertionError("No Qwen call!"))),
    )
    history = [{"role": "assistant", "content": "Created dashboard", "result": {"dashboard": dash}}]

    def ask(q):
        return agent.ask(q, history=history, authorization="1", chat_id=77, dashboard_store=store, result_store=rstore, rates=rates)

    # 1. Switch INR -> USD
    plan_usd, res_usd, timing_usd = ask("Show all financial values in USD.")
    d_usd = public_dashboard(res_usd["dashboard"])
    assert timing_usd["model_calls"] == 0 and timing_usd["sql_queries"] == 0
    assert d_usd["display_currency"] == "USD"
    assert "billion" in plan_usd.answer.lower()
    w_kpi = next(w for w in d_usd["widgets"] if w["id"] == "w_kpi_sales")
    # Original DB value is completely untouched!
    assert w_kpi["rows"][0]["total_sale_value_sum"] == 509_093_437_100.0
    assert w_kpi["display_rows"][0]["total_sale_value_sum"] == pytest.approx(509_093_437_100.0 * 0.012)
    assert w_kpi["column_semantics"]["total_sale_value_sum"]["currency"] == "USD"
    # Cached rate reused across all 4 monetary widgets -> ONLY 1 INR->USD provider call!
    assert primary.calls.count(("INR", "USD", None)) == 1

    # Non-financial widgets and columns are NEVER converted!
    w_cnt = next(w for w in d_usd["widgets"] if w["id"] == "w_kpi_bookings")
    assert w_cnt["rows"][0]["total_bookings"] == 8012
    assert w_cnt["display_rows"] is None
    w_tbl = next(w for w in d_usd["widgets"] if w["id"] == "w_table")
    assert w_tbl["display_rows"][0]["project_id"] == 101
    assert w_tbl["display_rows"][0]["total_bookings"] == 190
    assert w_tbl["display_rows"][0]["profit_margin"] == 26.8
    assert w_tbl["display_rows"][0]["total_sale_value"] == pytest.approx(104_653_593_600.0 * 0.012)

    # Zero, negative, and decimal values convert accurately
    w_edges = next(w for w in d_usd["widgets"] if w["id"] == "w_kpi_edges")
    assert w_edges["display_rows"][0]["net_profit"] == pytest.approx(-450_000.0 * 0.012)
    assert w_edges["display_rows"][0]["zero_fee"] == 0.0
    assert w_edges["display_rows"][0]["decimal_cost"] == pytest.approx(12_345.678 * 0.012)

    # 2. Switch to EUR, GBP, AED (uses fallback provider!), and back to INR
    _, res_eur, _ = ask("Convert this dashboard to EUR.")
    w_eur = next(w for w in res_eur["dashboard"]["widgets"] if w["id"] == "w_kpi_sales")
    assert w_eur["display_rows"][0]["total_sale_value_sum"] == pytest.approx(509_093_437_100.0 * 0.011)

    _, res_gbp, _ = ask("Display revenue in GBP.")
    w_gbp = next(w for w in res_gbp["dashboard"]["widgets"] if w["id"] == "w_kpi_sales")
    assert w_gbp["display_rows"][0]["total_sale_value_sum"] == pytest.approx(509_093_437_100.0 * 0.0095)

    _, res_aed, _ = ask("Show all financial metrics in AED.")
    w_aed = next(w for w in res_aed["dashboard"]["widgets"] if w["id"] == "w_kpi_sales")
    assert w_aed["display_rows"][0]["total_sale_value_sum"] == pytest.approx(509_093_437_100.0 * 0.044)
    assert fallback.calls == 1  # Cached across all widgets!

    # 3. Switch back to INR -> exact original value, zero drift!
    plan_inr, res_inr, _ = ask("Switch back to INR.")
    w_inr = next(w for w in res_inr["dashboard"]["widgets"] if w["id"] == "w_kpi_sales")
    assert w_inr["rows"][0]["total_sale_value_sum"] == 509_093_437_100.0
    assert w_inr["display_rows"] is None
    assert "₹50,909.34 crore" in plan_inr.answer


def test_usd_to_inr_and_historical_reporting_date_conversion(tmp_path):
    store, rstore, dash, primary, _, rates = _build_dashboard_fixture(tmp_path, source_currency="USD")
    orch = DashboardOrchestrator(None, store=store, result_store=rstore, rates=rates)
    hydrated = orch.hydrate_dashboard(dash, 1)

    # USD -> INR conversion
    in_inr = orch.apply_dashboard_currency(hydrated, "INR")
    w_kpi = next(w for w in in_inr["widgets"] if w["id"] == "w_kpi_sales")
    assert w_kpi["rows"][0]["total_sale_value_sum"] == 509_093_437_100.0
    assert w_kpi["display_rows"][0]["total_sale_value_sum"] == pytest.approx(509_093_437_100.0 * 83.25)
    assert w_kpi["column_semantics"]["total_sale_value_sum"]["currency"] == "INR"

    # Historical reporting-date conversion (INR -> USD as of 2024-06-30)
    _, rstore2, dash2, primary2, _, rates2 = _build_dashboard_fixture(tmp_path / "hist", source_currency="INR")
    orch2 = DashboardOrchestrator(None, store=DashboardStore(str(tmp_path / "hist" / "dash_curr.db")), result_store=rstore2, rates=rates2)
    h2 = orch2.hydrate_dashboard(dash2, 1)
    hist_usd = orch2.apply_dashboard_currency(h2, "USD", rate_date="2024-06-30")
    w_hist = next(w for w in hist_usd["widgets"] if w["id"] == "w_kpi_sales")
    assert w_hist["display_rows"][0]["total_sale_value_sum"] == pytest.approx(509_093_437_100.0 * 0.01195)
    assert hist_usd["currency_conversion"]["effective_date"] == "2024-06-30"
    assert ("INR", "USD", "2024-06-30") in primary2.calls


def test_multi_currency_dataset_converts_each_row_before_aggregation_with_transaction_dates():
    primary = _FixtureFXProvider()
    rates = CachedRates(primary, ttl=300)
    mixed_rows = [
        {"tx_date": "2024-01-15", "region": "US", "currency": "USD", "revenue": Decimal("1000")},
        {"tx_date": "2024-01-15", "region": "EU", "currency": "EUR", "revenue": Decimal("2000")},  # 2000 * 1.095 = 2190 USD
        {"tx_date": "2024-06-30", "region": "EU", "currency": "EUR", "revenue": Decimal("1000")},  # 1000 * 1.071 = 1071 USD
        {"tx_date": "2024-01-15", "region": "IN", "currency": "INR", "revenue": Decimal("100000")},  # 100000 * 0.01205 = 1205 USD
    ]
    res = {"columns": ["tx_date", "region", "currency", "revenue"], "rows": mixed_rows}

    # 1. Transaction-date conversion BEFORE aggregation
    ctx_tx, limits = presentation_context(res, "Show revenue in USD", rates=rates, target_currency="USD", use_transaction_dates=True)
    assert not limits
    assert ctx_tx["mixed_row_currencies"] is True
    total_usd_tx = aggregate_converted_rows(mixed_rows, "revenue", ctx_tx, rates=rates)
    assert total_usd_tx == Decimal("1000") + Decimal("2190") + Decimal("1071") + Decimal("1205")

    # 2. Consistent explicit reporting-date rate (2024-06-30) across all rows
    ctx_rep, limits2 = presentation_context(res, "Show revenue in USD as of 2024-06-30", rates=rates, target_currency="USD", rate_date="2024-06-30")
    assert not limits2
    total_usd_rep = aggregate_converted_rows(mixed_rows, "revenue", ctx_rep, rates=rates)
    # EUR on 2024-06-30 = 1.071, INR on 2024-06-30 = 0.01195 -> 1000 + 3000*1.071 + 100000*0.01195 = 5408.00
    assert total_usd_rep == Decimal("1000") + Decimal("3213") + Decimal("1195")

    # Raw input rows were NEVER mutated
    assert mixed_rows[1]["revenue"] == Decimal("2000")


def test_unknown_currency_requests_clarification_and_missing_rate_falls_back_safely(tmp_path):
    # 1. Unknown original currency asks for clarification rather than guessing INR
    store_u, rstore_u, dash_u, _, _, rates_u = _build_dashboard_fixture(tmp_path / "unk", unknown_currency=True)
    orch_u = DashboardOrchestrator(None, store=store_u, result_store=rstore_u, rates=rates_u)
    intent_u = classify_dashboard_intent("Convert this dashboard to USD.", active_dashboard=dash_u)
    plan_u, res_u, _ = orch_u.handle_request(intent_u, "Convert this dashboard to USD.", {}, owner="1", chat_id=77)
    assert res_u.get("clarification") is not None
    assert "unknown or ambiguous" in plan_u.answer.lower()

    # 2. Missing / unavailable exchange rate retains original INR cleanly
    class _OfflineFX:
        provider_name = "offline"
        def rate(self, source, target, *, rate_date=None):
            raise CurrencyRateError("Provider offline")

    store_f, rstore_f, dash_f, _, _, _ = _build_dashboard_fixture(tmp_path / "off")
    orch_f = DashboardOrchestrator(None, store=store_f, result_store=rstore_f, rates=CachedRates(_OfflineFX(), 60))
    hydrated_f = orch_f.hydrate_dashboard(dash_f, 1)
    failed = orch_f.apply_dashboard_currency(hydrated_f, "USD")
    w_kpi = next(w for w in failed["widgets"] if w["id"] == "w_kpi_sales")
    assert w_kpi["column_semantics"]["total_sale_value_sum"]["currency"] == "INR"
    assert w_kpi["display_rows"] is None
    assert failed["currency_conversion"]["limitations"]


def test_persistence_reopening_followup_explain_and_multi_user_isolation(tmp_path):
    store, rstore, dash, _, _, rates = _build_dashboard_fixture(tmp_path)
    # Grant viewer access to user 2 on user 1's dashboard
    store.grant_permission(dash["dashboard_id"], acting_user_id=1, target_user_id=2, role="viewer")

    orch = DashboardOrchestrator(None, store=store, result_store=rstore, rates=rates)
    # User 1 sets USD preference
    store.set_user_currency_preference(dash["dashboard_id"], 1, "USD")

    # Reopening dashboard for User 1 automatically restores USD!
    reopened_u1 = orch.hydrate_dashboard(store.get_dashboard(dash["dashboard_id"], 1), 1)
    assert reopened_u1["display_currency"] == "USD"
    w1 = next(w for w in reopened_u1["widgets"] if w["id"] == "w_kpi_sales")
    assert w1["column_semantics"]["total_sale_value_sum"]["currency"] == "USD"
    assert w1["display_rows"][0]["total_sale_value_sum"] == pytest.approx(509_093_437_100.0 * 0.012)

    # Follow-up explanation for User 1 speaks in USD ($), NOT INR!
    explain_intent = classify_dashboard_intent("Explain the key trend in this dashboard.", active_dashboard=reopened_u1)
    plan_exp, _, _ = orch.handle_request(explain_intent, "Explain the key trend in this dashboard.", {}, owner="1", chat_id=77)
    assert "$" in plan_exp.answer and "₹" not in plan_exp.answer
    assert "million" in plan_exp.answer.lower()

    # User 2 is completely isolated — User 2 still sees default INR!
    reopened_u2 = orch.hydrate_dashboard(store.get_dashboard(dash["dashboard_id"], 2), 2)
    assert reopened_u2["display_currency"] == "INR"
    assert store.get_user_currency_preference(dash["dashboard_id"], 2)["display_currency"] is None


def test_locale_aware_backend_formatting_never_uses_lakh_crore_for_usd_eur_gbp_aed():
    assert _semantic_value(509_093_437_100, {"type": "currency", "currency": "INR"}) == "₹50,909.34 crore"
    assert _semantic_value(6_109_121_245.2, {"type": "currency", "currency": "USD"}) == "$6.11 billion"
    assert _semantic_value(12_500_000, {"type": "currency", "currency": "EUR"}) == "€12.5 million"
    assert _semantic_value(4_200_000, {"type": "currency", "currency": "GBP"}) == "£4.2 million"
    assert _semantic_value(18_400_000, {"type": "currency", "currency": "AED"}) == "AED 18.4 million"
    assert _semantic_value(75_000, {"type": "currency", "currency": "USD"}) == "$75,000"
    assert _semantic_value(8012, {"type": "count"}) == "8,012"


def test_exact_scaling_regression_tests_a_b_c_and_single_conversion_contract(tmp_path):
    """Exact acceptance criteria regression guard:
    - Test A: 509,093,400,000 INR * 0.0100 EUR/INR = 5,090,934,000 EUR -> €5.09 billion (NEVER €509.09 billion!)
    - Test B: 509,093,400,000 INR * 0.0080 GBP/INR = 4,072,747,200 GBP -> £4.07 billion
    - Test C: 509,093,400,000 INR * 1.0 = 509,093,400,000 INR -> ₹50,909.34 crore
    - Inverse rate normalization: 1 EUR = 100 INR -> 0.0100 EUR per INR
    - Polluted persisted target semantics on `_inr` column NEVER skip conversion
    """
    from web_api.currency import normalize_exchange_rate, strip_currency_instructions

    assert normalize_exchange_rate("INR", "EUR", "0.0100", is_inverse=False) == Decimal("0.0100")
    assert normalize_exchange_rate("INR", "EUR", "100", is_inverse=True) == Decimal("0.01")
    assert normalize_exchange_rate("INR", "INR", "99") == Decimal("1")
    assert "euro" not in strip_currency_instructions("Build a sales dashboard. Must be in Euro Pound").casefold()

    class ExactRateProvider:
        provider_name = "exact-test"
        def rate(self, src, tgt, *, rate_date=None):
            table = {
                ("INR", "EUR"): Decimal("0.0100"),
                ("INR", "GBP"): Decimal("0.0080"),
                ("INR", "USD"): Decimal("0.0116"),
                ("EUR", "INR"): Decimal("100.0"),
            }
            return ExchangeRate(src, tgt, table[(src, tgt)], "2026-12-11", self.provider_name, effective_date="2026-12-11")

    store = DashboardStore(str(tmp_path / "exact_scale.db"))
    rstore = ResultStore(str(tmp_path / "exact_scale_res"))
    rid = _save(rstore, ["total_sale_value_inr"], [{"total_sale_value_inr": 509_093_400_000}], 1)
    # Deliberately simulate the exact polluted persisted state where target currency 'EUR' leaked onto '_inr'
    dash = store.create_dashboard(
        owner_user_id=1,
        chat_id=88,
        title="Exact Scaling Guard",
        source_ids=["db1"],
        definition={"title": "Exact Scaling Guard"},
        widgets=[
            {
                "id": "kpi_total_sales",
                "widget_type": "kpi",
                "title": "Total Sales Value (EUR / GBP)",
                "sql": "SELECT SUM(total_sale_value) AS total_sale_value_inr FROM booking",
                "result_id": rid,
                "columns": ["total_sale_value_inr"],
                "column_semantics": {
                    "total_sale_value_inr": {"type": "currency", "currency": "EUR", "confidence": "explicit"},
                },
                "status": "ready",
            }
        ],
        filters=[],
    )
    orch = DashboardOrchestrator(None, store=store, result_store=rstore, rates=CachedRates(ExactRateProvider(), 300))
    hydrated = orch.hydrate_dashboard(dash, 1)

    # Test A: INR -> EUR @ 0.0100 -> 5,090,934,000 EUR -> €5.09 billion (NEVER €509.09 billion!)
    res_eur = public_dashboard(orch.apply_dashboard_currency(hydrated, "EUR"))
    w_eur = res_eur["widgets"][0]
    assert w_eur["rows"][0]["total_sale_value_inr"] == 509_093_400_000
    assert w_eur["display_rows"][0]["total_sale_value_inr"] == pytest.approx(5_090_934_000.0)
    disp_eur = _semantic_value(w_eur["display_rows"][0]["total_sale_value_inr"], w_eur["column_semantics"]["total_sale_value_inr"])
    assert disp_eur == "€5.09 billion"
    assert disp_eur != "€509.09 billion"

    # Calling apply_dashboard_currency('EUR') a SECOND time must NEVER double-convert!
    res_eur_2 = public_dashboard(orch.apply_dashboard_currency(res_eur, "EUR"))
    assert res_eur_2["widgets"][0]["display_rows"][0]["total_sale_value_inr"] == pytest.approx(5_090_934_000.0)

    # Test B: INR -> GBP @ 0.0080 -> 4,072,747,200 GBP -> £4.07 billion
    res_gbp = public_dashboard(orch.apply_dashboard_currency(res_eur_2, "GBP"))
    w_gbp = res_gbp["widgets"][0]
    assert w_gbp["rows"][0]["total_sale_value_inr"] == 509_093_400_000
    assert w_gbp["display_rows"][0]["total_sale_value_inr"] == pytest.approx(4_072_747_200.0)
    assert _semantic_value(w_gbp["display_rows"][0]["total_sale_value_inr"], w_gbp["column_semantics"]["total_sale_value_inr"]) == "£4.07 billion"

    # Test C: Back to INR (rate = 1.0) -> exact original 509,093,400,000 -> ₹50,909.34 crore
    res_inr = public_dashboard(orch.apply_dashboard_currency(res_gbp, "INR"))
    w_inr = res_inr["widgets"][0]
    assert w_inr["rows"][0]["total_sale_value_inr"] == 509_093_400_000
    assert w_inr["display_rows"] is None
    assert _semantic_value(w_inr["rows"][0]["total_sale_value_inr"], w_inr["column_semantics"]["total_sale_value_inr"]) == "₹50,909.34 crore"

