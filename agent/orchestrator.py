"""Request orchestration for the dynamic SQL-provider/Qwen workflow."""
from __future__ import annotations

import logging
import json
import re
import time

from agent.cancellation import check_cancelled
from agent.gemini_qwen_pipeline import AtlasPipeline
from security.sql_reference_errors import SQLReferenceError
from sqlalchemy.exc import DBAPIError
from config import LLM_PROVIDER, QWEN_MODEL, SCHEMA_CONTEXT_TTL_SECONDS
from metadata.schema_inspector import compact_schema, inspect_dataframe, inspect_sql_database_cached, invalidate_cached_sql_schema

LOG = logging.getLogger("atlas.performance")


def _retryable_sql_error(exc: Exception, stage: str) -> bool:
    """Compatibility helper: only typed SQL binding/statement errors are repairable."""
    if stage == "validation":
        return isinstance(exc, ValueError) and not isinstance(exc, ImportError)
    if stage != "execution":
        return False
    if isinstance(exc, SQLReferenceError):
        return True
    if not isinstance(exc, DBAPIError) or getattr(exc, "connection_invalidated", False):
        return False
    original = getattr(exc, "orig", None)
    args = getattr(original, "args", ()) or ()
    code = str(args[0]) if args else ""
    if code.startswith(("42", "22", "21", "37")) and not re.search(
        r"permission denied|access denied|not authorized|login failed|authentication failed", str(original), re.I
    ):
        return True
    return bool(re.search(r"no such (?:table|column|function)|syntax error|binder error|catalog error", str(original), re.I))


class DataAgent:
    """Own live source metadata and delegate analysis to AtlasPipeline."""

    def __init__(self, sql_connector=None, sql_connectors=None, excel_sources=None,
                 llm_provider: str | None = None, schema_provider: str | None = None,
                 schema_model: str | None = None, sql_model: str | None = None,
                 authorization_context="local", knowledge_store=None):
        self.sql_connectors = dict(sql_connectors or {})
        if sql_connector is not None:
            self.sql_connectors.setdefault(sql_connector.connection_id, sql_connector)
        self.excel_sources = dict(excel_sources or {})
        if schema_provider not in (None, "ollama", "qwen"):
            raise ValueError("Schema processing is local Qwen only")
        self.llm_provider = (llm_provider or LLM_PROVIDER).lower()
        self.sql_model = sql_model
        self.schema_model = schema_model or QWEN_MODEL
        self.authorization_context = str(authorization_context or "local")
        self.knowledge_store = knowledge_store
        self.schema_understanding_status: dict[str, str] = {}
        self.schema_errors: dict[str, str] = {}
        self._schema = None
        self._sql_generation_schema = None
        self._schema_updated_at = 0.0
        self._schema_enriched = False
        self.schema_resolution_mode = "uninitialized"
        self.activity_callback = None
        self.business_metadata = None  # compatibility only; the new workflow uses physical evidence
        self.pipeline = AtlasPipeline(self.sql_connectors, self.excel_sources,
                                      provider=self.llm_provider, model=self.sql_model,
                                      knowledge_store=self.knowledge_store)

    def _activity(self, component: str, phase: str, detail: str):
        if self.activity_callback:
            self.activity_callback(component, phase, detail)

    def _enrich_cached_schema(self) -> None:
        self._activity("schema", "running", "Qwen is preparing verified schema context")
        self._schema = self.pipeline.schema_builder.build(self._schema)
        self._sql_generation_schema = self.pipeline.build_sql_generation_schema(
            self._schema, authorization_context=self.authorization_context
        )
        self.schema_resolution_mode = getattr(
            self.pipeline.schema_understanding, "last_resolution_mode", "persistent_cache_hit"
        )
        self.schema_understanding_status = dict(self.pipeline.schema_builder.last_status)
        self.schema_errors = {
            source: self.pipeline.schema_builder.last_errors.get(
                source, "Qwen interpretation unavailable; verified physical metadata is still available"
            )
            for source, status in self.schema_understanding_status.items() if status != "ready"
        }
        self._schema_enriched = True

    def build_sql_generation_schema(self, force: bool = False) -> dict:
        """Build or return the distinct backend-only enriched schema for SQL generation."""
        schema = self.build_schema_context(force=force, enrich=True)
        if force or self._sql_generation_schema is None:
            self._sql_generation_schema = self.pipeline.build_sql_generation_schema(
                schema, authorization_context=self.authorization_context
            )
        return self._sql_generation_schema

    def build_schema_context(self, force: bool = False, *, enrich: bool = True) -> dict:
        started = time.perf_counter()
        fresh = (self._schema is not None and not force and
                 time.monotonic() - self._schema_updated_at < SCHEMA_CONTEXT_TTL_SECONDS)
        if fresh and (not enrich or self._schema_enriched):
            self.schema_resolution_mode = "in_memory_snapshot"
        if not fresh:
            self._activity("schema", "running", "Discovering live database structure")
            schema = {"sql": {"databases": {}}, "excel": {}}
            self.schema_understanding_status = {}
            self.schema_errors = {}
            for connection_id, connector in self.sql_connectors.items():
                source_id = str(connection_id)
                try:
                    check_cancelled()
                    raw_schema = inspect_sql_database_cached(connector, sample_size=0)
                    db_schema = compact_schema(raw_schema)
                    engine = getattr(connector, "engine", None)
                    actual_dialect = (getattr(getattr(engine, "dialect", None), "name", None)
                                      or getattr(connector, "dialect", None))
                    if actual_dialect:
                        db_schema["dialect"] = str(actual_dialect).lower()
                    db_schema["host"] = getattr(connector, "host", None)
                    db_schema["port"] = getattr(connector, "port", None)
                    db_schema["parameter_style"] = getattr(connector, "parameter_style", "named")
                    schema["sql"]["databases"][source_id] = db_schema
                except Exception as exc:
                    self.schema_understanding_status[source_id] = "inspection_error"
                    self.schema_errors[source_id] = f"Could not inspect this database ({type(exc).__name__})."
                    self._activity("schema", "failed", f"Could not inspect source {source_id}")
                    continue
                self._activity("schema", "running", f"Discovered {len(db_schema.get('tables', {}))} objects")
            for source_name, dataframe in self.excel_sources.items():
                check_cancelled()
                schema["excel"][source_name] = compact_schema(
                    inspect_dataframe(dataframe, source_name=source_name, sample_size=2)
                )
            self._schema = schema
            self._sql_generation_schema = None
            self._schema_updated_at = time.monotonic()
            self._schema_enriched = False
            LOG.info("schema_inspection duration_s=%.3f sql_sources=%d excel_sources=%d",
                     time.perf_counter() - started, len(schema["sql"]["databases"]), len(schema["excel"]))
        if enrich and not self._schema_enriched:
            self._enrich_cached_schema()
        self._activity("schema", "completed", "Verified schema ready")
        return self._schema

    def refresh_schema(self, *, enrich=True, force_rebuild: bool = False) -> dict:
        for connector in self.sql_connectors.values():
            invalidate_cached_sql_schema(connector)
        self.pipeline.schema_builder._cache.clear()
        self.pipeline.schema_builder.force_refresh = True
        self.pipeline.schema_builder.force_rebuild = bool(force_rebuild)
        self._schema = None
        self._sql_generation_schema = None
        self._schema_updated_at = 0.0
        self._schema_enriched = False
        return self.build_schema_context(force=True, enrich=enrich)

    def ask(self, question: str, history=None, **options):
        check_cancelled()
        auth = str(options.get("authorization", self.authorization_context or "local") or "local")
        if auth != self.authorization_context:
            self.authorization_context = auth
            self._sql_generation_schema = None
            self._schema_enriched = False

        # Strict deterministic-first dashboard intent routing (zero LLM calls for ordinary queries).
        from config import ATLAS_DASHBOARD_ENABLED
        from agent.dashboard.intent import classify_dashboard_intent
        _t_intent = time.perf_counter()
        dashboard_intent = classify_dashboard_intent(
            question,
            history=history or [],
            active_dashboard=options.get("active_dashboard"),
        )
        _intent_ms = round((time.perf_counter() - _t_intent) * 1000, 2)
        if dashboard_intent.intent == "dashboard_discussion":
            from agent.schemas import ChatResponse
            discussion_answer = (
                "A **BI dashboard** is an interactive visual workspace that brings together key performance indicators (KPIs), "
                "charts, summary tables, and filters from your data so you can monitor trends and drill into details at a glance. "
                "Whenever you want me to generate one from your connected data, just ask explicitly — for example, "
                "*\"Build a dashboard for this database\"* or *\"Create a monthly trend dashboard\"*."
            )
            timing = {"dashboard_intent": dashboard_intent.intent, "model_calls": 0, "total_seconds": 0.0}
            return ChatResponse(answer=discussion_answer), {
                "rows": [],
                "columns": [],
                "row_count": 0,
                "answer": discussion_answer,
                "visualization": {"recommended": False},
                "performance": timing,
            }, timing

        if ATLAS_DASHBOARD_ENABLED and dashboard_intent.requires_dashboard_pipeline:
            # Explanation, retrieval, and display-currency switches reuse persisted dashboard & ResultStore data;
            # never trigger expensive schema discovery or Qwen schema enrichment for them!
            if (
                dashboard_intent.intent in {"dashboard_explain", "dashboard_retrieve"}
                or (dashboard_intent.intent == "dashboard_modify" and dashboard_intent.modification_action == "change_currency")
            ):
                schema = self._schema or {"sql": {"databases": {}}, "excel": {}}
            else:
                schema = self.build_schema_context(enrich=True)
            self.pipeline.sql_connectors = self.sql_connectors
            self.pipeline.excel_sources = self.excel_sources
            from agent.dashboard.orchestrator import DashboardOrchestrator
            dash_orchestrator = DashboardOrchestrator(
                self.pipeline,
                store=options.get("dashboard_store"),
                result_store=options.get("result_store") or getattr(self.pipeline, "result_store", None),
                rates=options.get("rates"),
            )
            chat_id_raw = options.get("chat_id", options.get("analysis_scope"))
            try:
                resolved_chat_id = int(chat_id_raw) if chat_id_raw is not None else None
            except (TypeError, ValueError):
                resolved_chat_id = None
            plan, result, timing = dash_orchestrator.handle_request(
                dashboard_intent,
                question,
                schema,
                owner=auth,
                chat_id=resolved_chat_id,
                request_id=options.get("request_id"),
                callback=self._activity,
                conversation=history or [],
                intent_ms=_intent_ms,
            )
            # If the dashboard explainer determined this question needs fresh database data not in any widget,
            # cleanly hand off to the normal verified Atlas SQL pipeline without inventing values!
            if result.get("_fallback_to_normal_pipeline"):
                schema = self.build_schema_context(enrich=True)
                self.pipeline.sql_connectors = self.sql_connectors
                self.pipeline.excel_sources = self.excel_sources
                plan, result, timing = self.pipeline.run(
                    question, schema,
                    owner=auth,
                    scope=options.get("analysis_scope", "local"),
                    callback=self._activity, conversation=history or [],
                    sql_generation_schema=self._sql_generation_schema,
                    schema_resolution_mode=self.schema_resolution_mode,
                )
                result.setdefault("performance", timing)
                return plan, result, timing
            result.setdefault("performance", timing)
            return plan, result, timing

        schema = self.build_schema_context(enrich=True)
        self.pipeline.sql_connectors = self.sql_connectors
        self.pipeline.excel_sources = self.excel_sources
        plan, result, timing = self.pipeline.run(
            question, schema,
            owner=auth,
            scope=options.get("analysis_scope", "local"),
            callback=self._activity, conversation=history or [],
            sql_generation_schema=self._sql_generation_schema,
            schema_resolution_mode=self.schema_resolution_mode,
        )
        feedback = json.dumps((result.get("error") or {}).get("feedback", []), default=str).casefold()
        if "physical schema changed" in feedback or "schema changed" in feedback:
            self._activity("schema", "running", "Physical schema changed; refreshing metadata before retry")
            schema = self.refresh_schema(enrich=True)
            plan, result, retry_timing = self.pipeline.run(
                question, schema,
                owner=auth,
                scope=options.get("analysis_scope", "local"),
                callback=self._activity, conversation=history or [],
                sql_generation_schema=self._sql_generation_schema,
                schema_resolution_mode=self.schema_resolution_mode,
            )
            retry_timing["schema_refresh_retry"] = True
            timing = retry_timing
        result.setdefault("performance", timing)
        return plan, result, timing
