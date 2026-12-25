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
from web_api.error_handling import SAFE_MESSAGES, redact_sensitive, sanitize_user_message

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
        self.pipeline = AtlasPipeline(self.sql_connectors, self.excel_sources,
                                      provider=self.llm_provider, model=self.sql_model,
                                      knowledge_store=self.knowledge_store)
        self.pipeline.schema_builder.authorization_context = self.authorization_context

    def _activity(self, component: str, phase: str, detail: str):
        if self.activity_callback:
            self.activity_callback(component, phase, detail)

    def _enrich_cached_schema(self) -> None:
        self._activity("schema", "running", "Qwen is preparing verified schema context")
        self._schema = self.pipeline.schema_builder.build(
            self._schema, authorization_context=self.authorization_context
        )
        self._sql_generation_schema = self.pipeline.build_sql_generation_schema(
            self._schema, authorization_context=self.authorization_context
        )
        # Propagate verified spreadsheet column descriptions into semantic_hints so
        # Schema Explorer displays column hints alongside table descriptions for Excel/CSV.
        for source_name, enriched_sheet in ((self._sql_generation_schema or {}).get("excel") or {}).items():
            target_sheet = (self._schema.get("excel") or {}).get(source_name)
            if not isinstance(target_sheet, dict) or not isinstance(enriched_sheet, dict):
                continue
            hints_bucket = target_sheet.setdefault("semantic_hints", {})
            if isinstance(hints_bucket, dict):
                col_hints = hints_bucket.setdefault("columns", {})
                if isinstance(col_hints, dict):
                    for col_name, col_meta in (enriched_sheet.get("columns") or {}).items():
                        if isinstance(col_meta, dict) and isinstance(col_meta.get("description"), str) and col_meta["description"].strip():
                            col_hints.setdefault(col_name, col_meta["description"].strip())
                if isinstance(enriched_sheet.get("description"), str) and enriched_sheet["description"].strip():
                    tables_bucket = hints_bucket.setdefault("tables", {})
                    if isinstance(tables_bucket, dict):
                        tables_bucket.setdefault(source_name, {})["description"] = enriched_sheet["description"].strip()
        self.schema_resolution_mode = getattr(
            self.pipeline.schema_understanding, "last_resolution_mode", "persistent_cache_hit"
        )
        self.schema_understanding_status = dict(self.pipeline.schema_builder.last_status)
        self.schema_errors = {
            source: sanitize_user_message(
                self.pipeline.schema_builder.last_errors.get(
                    source, "AI interpretation unavailable; verified physical metadata is still available."
                ),
                SAFE_MESSAGES["SCHEMA_ERROR"],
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
                    LOG.warning(
                        "schema_inspection_failed source_id=%s error_type=%s detail=%r",
                        source_id,
                        type(exc).__name__,
                        redact_sensitive(str(exc))[:300],
                    )
                    self.schema_understanding_status[source_id] = "inspection_error"
                    self.schema_errors[source_id] = "Could not inspect this database. Please check the connection and try again."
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
        req_id = str(options.get("request_id") or options.get("correlation_id") or "local")
        _t_intent = time.perf_counter()
        dashboard_intent = classify_dashboard_intent(
            question,
            history=history or [],
            active_dashboard=options.get("active_dashboard"),
            available_dashboards=options.get("available_dashboards"),
        )
        _intent_ms = round((time.perf_counter() - _t_intent) * 1000, 2)
        LOG.info(
            "[ATLAS][REQ:%s][INTENT_CLASSIFICATION] %.3fs intent=%s confidence=%.2f reason=%s target_dashboard_id=%s unresolved_ref=%s",
            req_id,
            _intent_ms / 1000.0,
            dashboard_intent.intent,
            dashboard_intent.confidence,
            dashboard_intent.reason,
            dashboard_intent.target_dashboard_id,
            dashboard_intent.unresolved_dashboard_reference,
        )

        if dashboard_intent.intent == "dashboard_discussion":
            LOG.info(
                "[ATLAS][REQ:%s][INTENT_ROUTING] route=conversational_discussion intent=%s reason=%s",
                req_id,
                dashboard_intent.intent,
                dashboard_intent.reason,
            )
            from agent.schemas import ChatResponse
            discussion_answer = (
                "A **BI dashboard** is an interactive visual workspace that brings together key performance indicators (KPIs), "
                "charts, summary tables, and filters from your data so you can monitor trends and drill into details at a glance. "
                "Whenever you want me to generate one from your connected data, just ask explicitly — for example, "
                "*\"Build a dashboard for this database\"* or *\"Create a monthly trend dashboard\"*."
            )
            timing = {
                "dashboard_intent": dashboard_intent.intent,
                "route": "conversational_discussion",
                "intent_ms": _intent_ms,
                "model_calls": 0,
                "total_seconds": 0.0,
            }
            return ChatResponse(answer=discussion_answer), {
                "rows": [],
                "columns": [],
                "row_count": 0,
                "answer": discussion_answer,
                "visualization": {"recommended": False},
                "follow_up_suggestions": [
                    "Build a dashboard for my connected data",
                    "Summarize the tables and key metrics available in my data",
                    "Show key counts and totals from my connected data",
                ],
                "performance": timing,
            }, timing

        # Analytical question targeting an existing dashboard -> retrieve real dashboard context and route to verified SQL pipeline!
        dashboard_extra_context: dict | None = None
        resolved_dash_meta: dict | None = None
        if dashboard_intent.intent == "dashboard_analysis":
            _t_dctx = time.perf_counter()
            dash_store = options.get("dashboard_store")
            uid_int = int(auth) if str(auth).isdigit() else None
            if dashboard_intent.target_dashboard_id and dash_store is not None and uid_int is not None:
                try:
                    full_dash = dash_store.get_dashboard(dashboard_intent.target_dashboard_id, uid_int)
                    pref = dash_store.get_user_currency_preference(dashboard_intent.target_dashboard_id, uid_int)
                    active_filters = [
                        {
                            "label": f.get("label"),
                            "table": f.get("table"),
                            "column": f.get("column"),
                            "value": f.get("value"),
                        }
                        for f in (full_dash.get("filters") or [])
                        if isinstance(f, dict) and f.get("value") not in (None, "", [])
                    ]
                    widget_summaries = [
                        {
                            "title": w.get("title"),
                            "widget_type": w.get("widget_type"),
                            "columns": (w.get("columns") or [])[:12],
                            "question": w.get("question"),
                        }
                        for w in (full_dash.get("widgets") or [])
                        if isinstance(w, dict)
                    ]
                    display_curr = dashboard_intent.requested_currency or pref.get("display_currency")
                    resolved_dash_meta = {
                        "dashboard_id": full_dash["dashboard_id"],
                        "title": full_dash.get("title"),
                        "source_ids": full_dash.get("source_ids") or [],
                        "display_currency": display_curr,
                        "active_filters": active_filters,
                    }
                    dashboard_extra_context = {
                        "dashboard_context": {
                            **resolved_dash_meta,
                            "widgets": widget_summaries,
                            "instruction": (
                                "The user is asking an analytical question about this existing dashboard. "
                                "Query its connected datasource (`source_ids`), honor any `active_filters`, "
                                "and identify the relevant measures/dimensions from the verified schema to answer with real database figures."
                            ),
                        }
                    }
                except Exception as exc:
                    LOG.warning(
                        "[ATLAS][REQ:%s][DASHBOARD_CONTEXT_RETRIEVAL] status=failed dashboard_id=%s error_type=%s",
                        req_id,
                        dashboard_intent.target_dashboard_id,
                        type(exc).__name__,
                    )
            _dctx_ms = round((time.perf_counter() - _t_dctx) * 1000, 2)
            LOG.info(
                "[ATLAS][REQ:%s][DASHBOARD_CONTEXT_RETRIEVAL] %.3fs found=%s dashboard_id=%s source_ids=%s filters=%d currency=%s",
                req_id,
                _dctx_ms / 1000.0,
                resolved_dash_meta is not None,
                resolved_dash_meta["dashboard_id"] if resolved_dash_meta else dashboard_intent.target_dashboard_id,
                resolved_dash_meta["source_ids"] if resolved_dash_meta else [],
                len(resolved_dash_meta["active_filters"]) if resolved_dash_meta else 0,
                resolved_dash_meta["display_currency"] if resolved_dash_meta else None,
            )

            # If user explicitly named a dashboard that does not exist, ask a helpful clarification rather than fabricating or falling back to a generic explanation.
            if resolved_dash_meta is None and dashboard_intent.unresolved_dashboard_reference:
                from agent.schemas import ChatResponse
                avail_titles = [
                    str(d.get("title")).strip()
                    for d in (options.get("available_dashboards") or [])
                    if isinstance(d, dict) and d.get("title")
                ][:5]
                if avail_titles:
                    choices = ", ".join(f'"{t}"' for t in avail_titles)
                    clar_msg = (
                        f"I couldn't find a saved dashboard matching **{dashboard_intent.unresolved_dashboard_reference}**. "
                        f"Your available dashboards are: {choices}. Which dashboard or data metric would you like me to analyze?"
                    )
                    suggestions = [f"Analyze the top contributors in {t}" for t in avail_titles[:3]]
                else:
                    clar_msg = (
                        f"I couldn't find a saved dashboard matching **{dashboard_intent.unresolved_dashboard_reference}**. "
                        "Would you like me to run this analysis directly against your connected data sources, or build a new dashboard first?"
                    )
                    suggestions = [
                        "Analyze the top contributors across my connected data",
                        "Build a dashboard for my connected data",
                        "Show the key metrics available in my data",
                    ]
                LOG.info(
                    "[ATLAS][REQ:%s][INTENT_ROUTING] route=dashboard_clarification intent=%s unresolved_ref=%s",
                    req_id,
                    dashboard_intent.intent,
                    dashboard_intent.unresolved_dashboard_reference,
                )
                timing = {
                    "dashboard_intent": dashboard_intent.intent,
                    "route": "dashboard_clarification",
                    "intent_ms": _intent_ms,
                    "model_calls": 0,
                    "total_seconds": 0.0,
                }
                return ChatResponse(answer=clar_msg), {
                    "rows": [],
                    "columns": [],
                    "row_count": 0,
                    "answer": clar_msg,
                    "clarification": {"id": req_id, "questions": [clar_msg]},
                    "follow_up_suggestions": suggestions,
                    "visualization": {"recommended": False},
                    "performance": timing,
                }, timing

        if ATLAS_DASHBOARD_ENABLED and dashboard_intent.requires_dashboard_pipeline:
            LOG.info(
                "[ATLAS][REQ:%s][INTENT_ROUTING] route=dashboard_pipeline intent=%s target_dashboard_id=%s",
                req_id,
                dashboard_intent.intent,
                dashboard_intent.target_dashboard_id,
            )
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
                LOG.info(
                    "[ATLAS][REQ:%s][INTENT_ROUTING] route=analytical_sql_pipeline intent=%s handoff_from=dashboard_explain",
                    req_id,
                    dashboard_intent.intent,
                )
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

        LOG.info(
            "[ATLAS][REQ:%s][INTENT_ROUTING] route=analytical_sql_pipeline intent=%s dashboard_context=%s",
            req_id,
            dashboard_intent.intent,
            resolved_dash_meta["dashboard_id"] if resolved_dash_meta else None,
        )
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
            extra_context=dashboard_extra_context,
        )
        if resolved_dash_meta is not None and isinstance(result, dict):
            result.setdefault("analysis_context", {})
            if isinstance(result["analysis_context"], dict):
                result["analysis_context"]["dashboard_id"] = resolved_dash_meta["dashboard_id"]
                result["analysis_context"]["dashboard_title"] = resolved_dash_meta["title"]
            if resolved_dash_meta.get("display_currency"):
                result["requested_display_currency"] = resolved_dash_meta["display_currency"]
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
