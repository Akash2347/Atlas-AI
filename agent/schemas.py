from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class IntentResult(BaseModel):
    requires_data: bool


class ChatResponse(BaseModel):
    answer: str


class MetadataQuery(BaseModel):
    source: Literal["metadata"] = "metadata"
    operation: Literal["list_tables", "list_columns", "summarize_sources"]
    database_id: Optional[str] = None
    table: Optional[str] = None


class SQLQuery(BaseModel):
    """LLM-generated read-only SQL request."""
    source: Literal["sql"] = "sql"
    sql: str
    parameters: List[Any] = Field(default_factory=list)
    database_id: Optional[str] = None


class FilterCondition(BaseModel):
    field: str
    operator: str = "="
    value: Any


class QueryPlan(BaseModel):
    """Semantic plan used by the Excel/Pandas path."""
    type: Literal["data"] = "data"
    source: Literal["excel"] = "excel"
    operation: str
    table: Optional[str] = None
    sheet: Optional[str] = None
    columns: List[str] = Field(default_factory=list)
    metric: Optional[str] = None
    metric_expression: Optional[str] = None
    filters: Dict[str, Any] = Field(default_factory=dict)
    group_by: List[str] = Field(default_factory=list)
    sort: Optional[str] = None
    limit: Optional[int] = Field(default=None, ge=1)
    date_column: Optional[str] = None
