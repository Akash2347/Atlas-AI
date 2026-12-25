"""Presentation-only, source-backed multi-currency conversion.

Design guarantees:
- Original database values are never overwritten; conversion always runs from raw
  source values via Decimal arithmetic to prevent double conversion or drift.
- Non-financial columns (counts, percentages, ratios, identifiers, measurements)
  are never converted.
- Exchange rates are fetched via pluggable live/historical providers with zero
  hardcoded conversion factors and cached by (provider, source, target, date).
- Multi-currency row datasets convert each row into the target reporting currency
  before aggregation rather than summing incompatible currencies.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import inspect
import json
import logging
import re
from threading import Event, RLock, Thread
from time import monotonic
from typing import Any, Protocol
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from config import (
    ATLAS_DEFAULT_CURRENCY,
    EXCHANGE_RATE_CACHE_SECONDS,
    EXCHANGE_RATE_STALE_MAX_SECONDS,
    EXCHANGE_RATE_TIMEOUT_SECONDS,
    EXCHANGE_RATE_URL,
)

LOG = logging.getLogger("atlas.currency")

# Recognized ISO 4217 currency codes (prevents matching English 3-letter words like "the", "all", "may", "tax").
ISO_4217_CODES: frozenset[str] = frozenset({
    "INR", "USD", "EUR", "GBP", "AED", "JPY", "CAD", "AUD", "SGD", "CHF",
    "CNY", "HKD", "NZD", "SAR", "QAR", "KWD", "BHD", "OMR", "ZAR", "BRL",
    "MXN", "KRW", "SEK", "NOK", "DKK", "PLN", "TRY", "THB", "MYR", "IDR",
    "PHP", "VND", "PKR", "BDT", "LKR", "NPR", "ILS", "CZK", "HUF", "RON",
})

COMMON_DISPLAY_CURRENCIES: tuple[str, ...] = ("INR", "USD", "EUR", "GBP", "AED", "JPY", "CAD", "AUD")

_CURRENCY_NAMES: dict[str, str] = {
    "indian rupee": "INR", "indian rupees": "INR", "rupee": "INR", "rupees": "INR", "rs": "INR", "₹": "INR",
    "us dollar": "USD", "us dollars": "USD", "american dollar": "USD", "american dollars": "USD",
    "dollar": "USD", "dollars": "USD", "$": "USD",
    "euro": "EUR", "euros": "EUR", "€": "EUR",
    "pound sterling": "GBP", "pounds sterling": "GBP", "british pound": "GBP", "british pounds": "GBP",
    "pound": "GBP", "pounds": "GBP", "£": "GBP",
    "japanese yen": "JPY", "yen": "JPY", "¥": "JPY",
    "uae dirham": "AED", "uae dirhams": "AED", "emirati dirham": "AED", "dirham": "AED", "dirhams": "AED",
    "australian dollar": "AUD", "australian dollars": "AUD",
    "canadian dollar": "CAD", "canadian dollars": "CAD",
    "singapore dollar": "SGD", "singapore dollars": "SGD",
    "swiss franc": "CHF", "swiss francs": "CHF",
}

_CURRENCY_TOKEN_PATTERN = (
    r"(?:Indian\s+rupees?|US\s+dollars?|American\s+dollars?|Australian\s+dollars?|"
    r"Canadian\s+dollars?|Singapore\s+dollars?|British\s+pounds?|pounds?\s+sterling|"
    r"UAE\s+dirhams?|Emirati\s+dirhams?|Japanese\s+yen|Swiss\s+francs?|"
    r"rupees?|dollars?|euros?|pounds?|dirhams?|yen|[A-Z]{3})"
)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


class CurrencyRateError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExchangeRate:
    source: str
    target: str
    value: Decimal
    timestamp: str
    provider: str
    effective_date: str | None = None
    fetched_at: str | None = None
    is_stale: bool = False


class ExchangeRateProvider(Protocol):
    def rate(self, source: str, target: str, *, rate_date: str | None = None) -> ExchangeRate: ...


def _call_provider_rate(provider: Any, source: str, target: str, rate_date: str | None) -> ExchangeRate:
    """Invoke provider.rate with rate_date when supported, preserving compatibility with 2-arg custom providers."""
    fn = provider.rate
    try:
        sig = inspect.signature(fn)
        accepts_date = "rate_date" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_date = False
    if accepts_date:
        return fn(source, target, rate_date=rate_date)
    if rate_date:
        raise CurrencyRateError(f"Exchange-rate provider does not support historical date {rate_date}")
    return fn(source, target)


class FrankfurterRateProvider:
    """Frankfurter ECB reference rate provider supporting both live and historical YYYY-MM-DD rates."""

    provider_name = "frankfurter"

    def __init__(self, url: str = EXCHANGE_RATE_URL, timeout: float = EXCHANGE_RATE_TIMEOUT_SECONDS):
        self.url = url.rstrip("/")
        self.timeout = timeout

    def rate(self, source: str, target: str, *, rate_date: str | None = None) -> ExchangeRate:
        src = source.upper()
        tgt = target.upper()
        endpoint = f"/v1/{quote(rate_date)}" if rate_date else "/v1/latest"
        request = Request(
            f"{self.url}{endpoint}?base={quote(src)}&symbols={quote(tgt)}",
            headers={"Accept": "application/json", "User-Agent": "AtlasAI/1.0"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, URLError, ValueError) as exc:
            raise CurrencyRateError("Exchange-rate provider is unavailable") from exc
        try:
            value = Decimal(str(payload["rates"][tgt]))
            if not value.is_finite() or value <= 0:
                raise InvalidOperation
        except (KeyError, InvalidOperation, ValueError) as exc:
            raise CurrencyRateError(f"Exchange-rate provider has no valid {src}/{tgt} rate") from exc
        now_utc = datetime.now(timezone.utc)
        eff = str(payload.get("date") or rate_date or now_utc.date().isoformat())
        return ExchangeRate(
            src,
            tgt,
            value,
            eff,
            self.provider_name,
            effective_date=eff,
            fetched_at=now_utc.isoformat(),
            is_stale=False,
        )


class OpenERAPIRateProvider:
    """Live fallback exchange-rate provider (open.er-api.com) covering non-ECB ISO 4217 currencies such as AED."""

    provider_name = "open-er-api"

    def __init__(self, url: str = "https://open.er-api.com/v6/latest", timeout: float = EXCHANGE_RATE_TIMEOUT_SECONDS):
        self.url = url.rstrip("/")
        self.timeout = timeout

    def rate(self, source: str, target: str, *, rate_date: str | None = None) -> ExchangeRate:
        if rate_date:
            raise CurrencyRateError(f"{self.provider_name} only supports live rates (requested {rate_date})")
        src = source.upper()
        tgt = target.upper()
        request = Request(
            f"{self.url}/{quote(src)}",
            headers={"Accept": "application/json", "User-Agent": "AtlasAI/1.0"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, URLError, ValueError) as exc:
            raise CurrencyRateError("Fallback exchange-rate provider is unavailable") from exc
        try:
            rates_map = payload.get("rates") or {}
            value = Decimal(str(rates_map[tgt]))
            if not value.is_finite() or value <= 0:
                raise InvalidOperation
        except (KeyError, InvalidOperation, ValueError) as exc:
            raise CurrencyRateError(f"Fallback provider has no valid {src}/{tgt} rate") from exc
        now_utc = datetime.now(timezone.utc)
        ts = str(payload.get("time_last_update_utc") or now_utc.isoformat())
        eff = now_utc.date().isoformat()
        return ExchangeRate(
            src,
            tgt,
            value,
            ts,
            self.provider_name,
            effective_date=eff,
            fetched_at=now_utc.isoformat(),
            is_stale=False,
        )


class CompositeRateProvider:
    """Tries modular exchange-rate providers in order (e.g. Frankfurter ECB first, then OpenERAPI for AED)."""

    def __init__(self, providers: list[ExchangeRateProvider]):
        self.providers = list(providers)
        self.provider_name = "+".join(getattr(p, "provider_name", type(p).__name__) for p in self.providers)

    def rate(self, source: str, target: str, *, rate_date: str | None = None) -> ExchangeRate:
        last_exc: Exception | None = None
        for provider in self.providers:
            try:
                return _call_provider_rate(provider, source, target, rate_date)
            except CurrencyRateError as exc:
                last_exc = exc
        raise CurrencyRateError(str(last_exc or f"No exchange-rate provider available for {source}/{target}"))


class CachedRates:
    """Thread-safe exchange-rate cache keyed by (provider_context, source, target, effective_date).

    - Default TTL is 12 hours (EXCHANGE_RATE_CACHE_SECONDS = 43200s).
    - Supports automatic periodic background refresh without server restart.
    - On live provider failure after TTL expiry, falls back to the last known live
      cached rate (within stale_max_seconds) and explicitly flags `is_stale=True`.
    """

    def __init__(
        self,
        provider: ExchangeRateProvider,
        ttl: int = EXCHANGE_RATE_CACHE_SECONDS,
        *,
        provider_context: str | None = None,
        stale_max_seconds: int = EXCHANGE_RATE_STALE_MAX_SECONDS,
    ):
        self.provider = provider
        self.ttl = ttl
        self.stale_max_seconds = max(ttl, int(stale_max_seconds))
        self.provider_context = provider_context or getattr(provider, "provider_name", type(provider).__name__)
        self._values: dict[tuple[str, str, str, str], tuple[float, ExchangeRate]] = {}
        self._lock = RLock()
        self._stop_event = Event()
        self._refresh_thread: Thread | None = None
        self._last_refresh_at: str | None = None

    def rate(self, source: str, target: str, *, rate_date: str | None = None) -> ExchangeRate:
        src = source.upper()
        tgt = target.upper()
        norm_date = _normalize_iso_date(rate_date) if rate_date else None
        if src == tgt:
            now_utc = datetime.now(timezone.utc)
            eff = norm_date or now_utc.date().isoformat()
            return ExchangeRate(
                src, tgt, Decimal("1"), eff, "identity",
                effective_date=eff, fetched_at=now_utc.isoformat(), is_stale=False,
            )
        key = (self.provider_context, src, tgt, norm_date or "latest")
        cached: tuple[float, ExchangeRate] | None = None
        now_mono = monotonic()
        with self._lock:
            cached = self._values.get(key)
            if cached and now_mono - cached[0] < self.ttl:
                return cached[1]
        try:
            value = _call_provider_rate(self.provider, src, tgt, norm_date)
            if not value.fetched_at or value.is_stale:
                value = replace(
                    value,
                    fetched_at=value.fetched_at or datetime.now(timezone.utc).isoformat(),
                    is_stale=False,
                )
            with self._lock:
                self._values[key] = (monotonic(), value)
            return value
        except CurrencyRateError:
            if cached is not None and (monotonic() - cached[0]) <= self.stale_max_seconds:
                stale_rate = replace(cached[1], is_stale=True)
                LOG.warning(
                    "exchange_rate_stale_fallback pair=%s/%s fetched_at=%s",
                    src, tgt, stale_rate.fetched_at or stale_rate.timestamp,
                )
                return stale_rate
            raise

    def refresh_cached_pairs(self) -> dict[str, int]:
        """Refresh all cached latest pairs from live providers without clearing valid entries on failure."""
        with self._lock:
            pairs = sorted({(s, t) for (_, s, t, d) in self._values.keys() if d == "latest" and s != t})
        if not pairs:
            base = (ATLAS_DEFAULT_CURRENCY or "INR").upper()
            pairs = [(base, tgt) for tgt in COMMON_DISPLAY_CURRENCIES if tgt != base]
        refreshed = 0
        failed = 0
        for src, tgt in pairs:
            if self._stop_event.is_set():
                break
            try:
                value = _call_provider_rate(self.provider, src, tgt, None)
                if not value.fetched_at or value.is_stale:
                    value = replace(
                        value,
                        fetched_at=value.fetched_at or datetime.now(timezone.utc).isoformat(),
                        is_stale=False,
                    )
                key = (self.provider_context, src, tgt, "latest")
                with self._lock:
                    self._values[key] = (monotonic(), value)
                refreshed += 1
            except Exception as exc:
                failed += 1
                LOG.warning("exchange_rate_background_refresh_failed pair=%s/%s error=%s", src, tgt, type(exc).__name__)
        with self._lock:
            self._last_refresh_at = datetime.now(timezone.utc).isoformat()
        return {"refreshed": refreshed, "failed": failed}

    def start_auto_refresh(self, interval_seconds: int | None = None) -> None:
        """Start a daemon background thread that refreshes live rates every 12 hours (configurable)."""
        interval = max(60, int(interval_seconds if interval_seconds is not None else (self.ttl or 43200)))
        with self._lock:
            if self._refresh_thread is not None and self._refresh_thread.is_alive():
                return
            self._stop_event.clear()

            def _loop() -> None:
                while not self._stop_event.wait(interval):
                    try:
                        summary = self.refresh_cached_pairs()
                        LOG.info(
                            "exchange_rate_auto_refresh_completed refreshed=%d failed=%d interval_s=%d",
                            summary["refreshed"], summary["failed"], interval,
                        )
                    except Exception as exc:
                        LOG.warning("exchange_rate_auto_refresh_error error=%s", type(exc).__name__)

            self._refresh_thread = Thread(target=_loop, name="atlas-fx-auto-refresh", daemon=True)
            self._refresh_thread.start()

    def stop_auto_refresh(self) -> None:
        self._stop_event.set()
        with self._lock:
            thread = self._refresh_thread
            self._refresh_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)

    def status(self) -> dict[str, Any]:
        now_mono = monotonic()
        with self._lock:
            stale_count = sum(1 for ts, _ in self._values.values() if now_mono - ts >= self.ttl)
            return {
                "ttl_seconds": self.ttl,
                "stale_max_seconds": self.stale_max_seconds,
                "auto_refresh_active": bool(self._refresh_thread and self._refresh_thread.is_alive()),
                "cached_pairs": len(self._values),
                "stale_pairs": stale_count,
                "last_refresh_at": self._last_refresh_at,
            }

    def invalidate(self, *, source: str | None = None, target: str | None = None, rate_date: str | None = None) -> int:
        with self._lock:
            if source is None and target is None and rate_date is None:
                n = len(self._values)
                self._values.clear()
                return n
            removed = 0
            for k in list(self._values):
                _, s, t, d = k
                if (source is None or s == source.upper()) and (target is None or t == target.upper()) and (rate_date is None or d == rate_date):
                    del self._values[k]
                    removed += 1
            return removed


RATES = CachedRates(CompositeRateProvider([FrankfurterRateProvider(), OpenERAPIRateProvider()]))


def _normalize_iso_date(raw: object) -> str | None:
    if raw is None:
        return None
    m = _ISO_DATE_RE.search(str(raw).strip())
    if not m:
        return None
    text = m.group(1)
    try:
        datetime.strptime(text, "%Y-%m-%d")
        return text
    except ValueError:
        return None


def normalize_exchange_rate(
    source: str,
    target: str,
    raw_rate: Decimal | float | str,
    *,
    is_inverse: bool = False,
) -> Decimal:
    """Normalize an exchange rate strictly to `1 source = rate target` (multiply direction).

    If a provider returns an inverse quote (`1 target = raw_rate source`, e.g. `1 EUR = 100 INR`),
    pass `is_inverse=True` so it normalizes to `1 / raw_rate` (`0.0100 EUR per INR`).
    """
    src = currency_code(source) or str(source).strip().upper()
    tgt = currency_code(target) or str(target).strip().upper()
    if src == tgt:
        return Decimal("1")
    try:
        dec = Decimal(str(raw_rate))
        if not dec.is_finite() or dec <= 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError) as exc:
        raise CurrencyRateError(f"Invalid exchange rate {raw_rate!r} for {src}/{tgt}") from exc
    return (Decimal("1") / dec) if is_inverse else dec


def strip_currency_instructions(text: str) -> str:
    """Strip display-currency clauses before planning/SQL generation so SQL always queries native source amounts."""
    if not text:
        return ""
    cleaned = re.sub(
        rf"(?:[.!?;]\s*)?\b(?:must\s+be|should\s+be|display(?:ed)?|show(?:n)?|convert(?:ed)?|formatted)?\s*"
        rf"(?:in|into|to|as|for)\s+(?:currency\s+)?{_CURRENCY_TOKEN_PATTERN}(?:\s*(?:/|and|or|,)\s*{_CURRENCY_TOKEN_PATTERN})*"
        rf"(?:\s+(?:as\s+of|using|on)\s+[\w\-\s]{{4,24}})?[.!?]*",
        "",
        text,
        flags=re.I,
    )
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;.")
    return cleaned or text


def currency_code(value: object) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    upper = raw.upper()
    if upper in ISO_4217_CODES:
        return upper
    return _CURRENCY_NAMES.get(raw.casefold())


def _extract_currency_from_text(text: str) -> str | None:
    if not text:
        return None
    patterns = (
        rf"\b(?:in|into|to|as|using)\s+(?:currency\s+)?({_CURRENCY_TOKEN_PATTERN})\b",
        rf"\b(?:currency|display\s+currency)\s*(?:to|as|=|:|in)?\s*({_CURRENCY_TOKEN_PATTERN})\b",
        rf"\bswitch(?:\s+back)?\s+to\s+({_CURRENCY_TOKEN_PATTERN})\b",
    )
    for pat in patterns:
        for match in re.finditer(pat, text, re.I):
            token = match.group(1).strip()
            # Reject lowercase 3-letter English words unless they are known currency names or explicit uppercase/recognized codes
            if len(token) == 3 and token.isalpha() and token.upper() not in ISO_4217_CODES:
                continue
            if code := currency_code(token):
                return code
    return None


def requested_currency(question: str, history: list[dict] | None = None) -> str | None:
    """Current explicit request wins; otherwise retain this chat's prior preference."""
    messages = [question] + [str(item.get("content", "")) for item in reversed(history or []) if item.get("role") == "user"]
    for text in messages:
        if code := _extract_currency_from_text(text):
            return code
    return None


def requested_rate_date(question: str) -> str | None:
    """Detect an explicit historical or reporting exchange-rate date (YYYY-MM-DD) in the user's request."""
    if not question:
        return None
    if re.search(r"\b(?:as\s+of|rate\s+(?:on|for|from|date)|exchange\s+rate|historical|reporting\s+date|on)\b", question, re.I):
        return _normalize_iso_date(question)
    return None


def explicit_source_currency(question: str) -> str | None:
    match = re.search(rf"\bfrom\s+({_CURRENCY_TOKEN_PATTERN})\s+(?:to|into)\b", question, re.I)
    return currency_code(match.group(1)) if match else None


def _detect_row_currency_column(rows: list[dict], columns: list[str] | None = None) -> tuple[str | None, set[str], bool]:
    """Inspect rows for a currency-code column; returns (col_name, distinct_valid_codes, has_unknown_values)."""
    if not rows or not all(isinstance(r, dict) for r in rows):
        return None, set(), False
    from web_api.formatters import _is_currency_meta_column, _is_unknown_currency_marker
    cols = columns or list(rows[0].keys())
    for col in cols:
        if not _is_currency_meta_column(col):
            continue
        codes: set[str] = set()
        has_unknown = False
        for r in rows:
            val = r.get(col)
            if _is_unknown_currency_marker(val):
                has_unknown = True
                continue
            c = currency_code(val)
            if c:
                codes.add(c)
            else:
                has_unknown = True
        return col, codes, has_unknown
    return None, set(), False


def _detect_transaction_date_column(rows: list[dict], columns: list[str] | None = None) -> str | None:
    if not rows or not isinstance(rows[0], dict):
        return None
    cols = columns or list(rows[0].keys())
    date_name_re = re.compile(r"(?:date|month|day|timestamp|time|period)", re.I)
    for col in cols:
        if date_name_re.search(str(col)) and any(_normalize_iso_date(r.get(col)) for r in rows[:20]):
            return col
    return None


def presentation_context(
    result: dict,
    question: str,
    history: list[dict] | None = None,
    rates: CachedRates = RATES,
    *,
    target_currency: str | None = None,
    rate_date: str | None = None,
    use_transaction_dates: bool = False,
) -> tuple[dict | None, list[str]]:
    """Build immutable display metadata; raw result values are never changed."""
    from web_api.formatters import column_semantics
    default = currency_code(ATLAS_DEFAULT_CURRENCY) or "INR"
    explicit_req = currency_code(target_currency) or requested_currency(question, history)
    target = explicit_req or default
    effective_rate_date = _normalize_iso_date(rate_date) or requested_rate_date(question)

    rows = [r for r in (result.get("rows") or []) if isinstance(r, dict)]
    columns = result.get("columns") or (list(rows[0].keys()) if rows else [])
    semantics = column_semantics(result, question, history)
    explicit_source = explicit_source_currency(question)

    # Detect mixed-currency row datasets (e.g. a table containing both USD and EUR rows).
    row_curr_col, row_codes, row_has_unknown = _detect_row_currency_column(rows, columns)
    mixed_row_currencies = bool(row_curr_col and len(row_codes) > 1)
    tx_date_col = _detect_transaction_date_column(rows, columns) if (mixed_row_currencies or use_transaction_dates) else None

    conversions: dict[str, dict[str, Any]] = {}
    currency_columns: dict[str, dict[str, Any]] = {}
    limitations: list[str] = []
    needs_clarification = False
    clarification_reason: str | None = None

    if mixed_row_currencies and row_has_unknown:
        needs_clarification = True
        clarification_reason = f"Some rows in '{row_curr_col}' have an unknown or missing currency. Please clarify the original currency before converting to {target}."

    for column, semantic in semantics.items():
        if semantic.get("type") != "currency":
            continue

        # Multi-currency row-level dataset: convert each row using its own currency code before any aggregation!
        if mixed_row_currencies and row_curr_col:
            per_source_rates: dict[str, dict[str, Any]] = {}
            failed_sources: list[str] = []
            for src in sorted(row_codes):
                if src == target:
                    per_source_rates[src] = {
                        "source_currency": src, "target_currency": target, "rate": "1",
                        "timestamp": effective_rate_date, "effective_date": effective_rate_date, "provider": "identity",
                    }
                    continue
                try:
                    r_obj = rates.rate(src, target, rate_date=effective_rate_date)
                    per_source_rates[src] = {
                        "source_currency": src, "target_currency": target, "rate": str(r_obj.value),
                        "timestamp": r_obj.timestamp, "effective_date": r_obj.effective_date or effective_rate_date,
                        "fetched_at": r_obj.fetched_at, "is_stale": bool(r_obj.is_stale),
                        "provider": r_obj.provider,
                    }
                    if r_obj.is_stale:
                        limitations.append(
                            f"{column}: live exchange-rate provider was unavailable; displaying cached {src}/{target} rate from {r_obj.fetched_at or r_obj.timestamp} (stale)."
                        )
                except CurrencyRateError:
                    failed_sources.append(src)
            if failed_sources:
                currency_columns[column] = {
                    "source_currency": "MIXED", "source_currencies": sorted(row_codes),
                    "source_currency_provenance": "row_column", "currency_column": row_curr_col,
                    "target_currency": target, "display_currency": None, "conversion_failed": True,
                }
                limitations.append(
                    f"{column}: conversion from {', '.join(failed_sources)} to {target} could not be completed."
                )
                continue
            conv_entry = {
                "source_currency": "MIXED",
                "source_currencies": sorted(row_codes),
                "source_currency_provenance": "row_column",
                "currency_column": row_curr_col,
                "transaction_date_column": tx_date_col if (use_transaction_dates and not effective_rate_date) else None,
                "target_currency": target,
                "display_currency": target,
                "conversion_required": True,
                "row_level": True,
                "rates_by_source": per_source_rates,
                "rate_date": effective_rate_date,
                "provider": next((v["provider"] for v in per_source_rates.values() if v["provider"] != "identity"), "identity"),
                "timestamp": next((v["timestamp"] for v in per_source_rates.values() if v.get("timestamp")), None),
                "fetched_at": next((v.get("fetched_at") for v in per_source_rates.values() if v.get("fetched_at")), None),
                "is_stale": any(bool(v.get("is_stale")) for v in per_source_rates.values()),
            }
            conversions[column] = conv_entry
            currency_columns[column] = conv_entry
            semantic["currency"] = target
            continue

        if semantic.get("currency_unknown") and not explicit_source:
            currency_columns[column] = {
                "source_currency": None,
                "source_currency_provenance": "unknown",
                "target_currency": target if explicit_req else None,
                "display_currency": None,
                "conversion_required": False,
            }
            if explicit_req:
                needs_clarification = True
                clarification_reason = (
                    f"The original currency for '{column}' is unknown or ambiguous. "
                    f"Please specify the original currency (for example, 'convert from USD to {target}')."
                )
            continue

        configured = currency_code(semantic.get("currency"))
        source = explicit_source or configured or default
        source_provenance = "explicit" if (configured or explicit_source) else "assumed_default"
        semantic["currency"] = source
        column_context: dict[str, Any] = {
            "source_currency": source,
            "source_currency_provenance": source_provenance,
            "target_currency": target,
            "display_currency": source,
            "conversion_required": source != target,
            "rate_date": effective_rate_date,
        }
        if source == target:
            conversions[column] = {
                **column_context,
                "rate": "1",
                "timestamp": effective_rate_date,
                "effective_date": effective_rate_date,
                "provider": "identity",
            }
            currency_columns[column] = conversions[column]
            continue
        try:
            rate = rates.rate(source, target, rate_date=effective_rate_date)
        except CurrencyRateError:
            currency_columns[column] = {**column_context, "conversion_failed": True}
            limitations.append(
                f"{column}: conversion to {target} could not be completed; the original {source} value is shown."
            )
            continue
        if rate.is_stale:
            limitations.append(
                f"{column}: live exchange-rate provider was unavailable; displaying cached {source}/{target} rate from {rate.fetched_at or rate.timestamp} (stale)."
            )
        conversions[column] = {
            **column_context,
            "display_currency": target,
            "rate": str(rate.value),
            "timestamp": rate.timestamp,
            "effective_date": rate.effective_date or effective_rate_date,
            "fetched_at": rate.fetched_at,
            "is_stale": bool(rate.is_stale),
            "provider": rate.provider,
            "transaction_date_column": tx_date_col if (use_transaction_dates and not effective_rate_date) else None,
        }
        currency_columns[column] = conversions[column]
        semantic["currency"] = target

    if not currency_columns:
        return None, list(dict.fromkeys(limitations))
    return (
        {
            "default_currency": default,
            "target_currency": target,
            "explicit_target_currency": explicit_req,
            "rate_date": effective_rate_date,
            "mixed_row_currencies": mixed_row_currencies,
            "needs_clarification": needs_clarification,
            "clarification_reason": clarification_reason,
            "column_semantics": semantics,
            "currency_columns": currency_columns,
            "conversions": conversions,
        },
        list(dict.fromkeys(limitations)),
    )


def converted_rows(
    rows: list[dict],
    context: dict | None,
    *,
    rates: CachedRates = RATES,
) -> list[dict]:
    """Precise Decimal conversion for presentation-only display_rows; never mutates original rows."""
    if not context or not rows:
        return rows
    conversions = context.get("conversions") or {}
    if not conversions:
        return rows
    displayed: list[dict] = []
    for row in rows:
        copy = dict(row)
        for column, metadata in conversions.items():
            value = row.get(column)
            if value is None or isinstance(value, bool):
                continue
            try:
                raw_dec = Decimal(str(value))
            except (InvalidOperation, ValueError):
                continue

            if metadata.get("row_level") and metadata.get("currency_column"):
                row_src = currency_code(row.get(metadata["currency_column"]))
                target = metadata.get("target_currency")
                if not row_src or not target:
                    continue
                tx_col = metadata.get("transaction_date_column")
                tx_date = _normalize_iso_date(row.get(tx_col)) if tx_col else None
                if tx_date and row_src != target:
                    try:
                        rate_val = rates.rate(row_src, target, rate_date=tx_date).value
                    except CurrencyRateError:
                        continue
                else:
                    src_meta = (metadata.get("rates_by_source") or {}).get(row_src)
                    if not src_meta:
                        continue
                    rate_val = Decimal(str(src_meta["rate"]))
            else:
                tx_col = metadata.get("transaction_date_column")
                tx_date = _normalize_iso_date(row.get(tx_col)) if tx_col else None
                src = metadata.get("source_currency")
                target = metadata.get("target_currency")
                if tx_date and src and target and src != target:
                    try:
                        rate_val = rates.rate(src, target, rate_date=tx_date).value
                    except CurrencyRateError:
                        rate_val = Decimal(str(metadata["rate"]))
                else:
                    rate_val = Decimal(str(metadata["rate"]))

            converted = raw_dec * rate_val
            copy[column] = float(converted) if converted.is_finite() else value
        displayed.append(copy)
    return displayed


def aggregate_converted_rows(
    rows: list[dict],
    value_column: str,
    context: dict | None,
    *,
    group_by: str | None = None,
    rates: CachedRates = RATES,
) -> dict[str, Decimal] | Decimal:
    """Convert every row into the common target reporting currency BEFORE summing (exact Decimal)."""
    if context and context.get("needs_clarification"):
        raise CurrencyRateError(context.get("clarification_reason") or "Original currency must be clarified before aggregation.")
    conv = (context or {}).get("conversions", {}).get(value_column)
    if not conv:
        if group_by:
            totals: dict[str, Decimal] = {}
            for r in rows:
                v = r.get(value_column)
                if v is None or isinstance(v, bool):
                    continue
                k = str(r.get(group_by))
                totals[k] = totals.get(k, Decimal(0)) + Decimal(str(v))
            return totals
        total = Decimal(0)
        for r in rows:
            v = r.get(value_column)
            if v is not None and not isinstance(v, bool):
                total += Decimal(str(v))
        return total

    def _row_converted_decimal(r: dict) -> Decimal | None:
        v = r.get(value_column)
        if v is None or isinstance(v, bool):
            return None
        raw = Decimal(str(v))
        if conv.get("row_level") and conv.get("currency_column"):
            row_src = currency_code(r.get(conv["currency_column"]))
            target = conv.get("target_currency")
            if not row_src or not target:
                raise CurrencyRateError(f"Unknown currency in column '{conv['currency_column']}'; cannot aggregate.")
            tx_col = conv.get("transaction_date_column")
            tx_date = _normalize_iso_date(r.get(tx_col)) if tx_col else None
            if tx_date and row_src != target:
                rate_val = rates.rate(row_src, target, rate_date=tx_date).value
            else:
                src_meta = (conv.get("rates_by_source") or {}).get(row_src)
                if not src_meta:
                    raise CurrencyRateError(f"Missing exchange rate for {row_src}->{target}")
                rate_val = Decimal(str(src_meta["rate"]))
            return raw * rate_val
        tx_col = conv.get("transaction_date_column")
        tx_date = _normalize_iso_date(r.get(tx_col)) if tx_col else None
        src, target = conv.get("source_currency"), conv.get("target_currency")
        if tx_date and src and target and src != target:
            rate_val = rates.rate(src, target, rate_date=tx_date).value
        else:
            rate_val = Decimal(str(conv["rate"]))
        return raw * rate_val

    if group_by:
        totals = {}
        for r in rows:
            dec = _row_converted_decimal(r)
            if dec is not None:
                k = str(r.get(group_by))
                totals[k] = totals.get(k, Decimal(0)) + dec
        return totals
    total = Decimal(0)
    for r in rows:
        dec = _row_converted_decimal(r)
        if dec is not None:
            total += dec
    return total
