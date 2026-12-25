"""Safe PDF/DOCX parsing, multi-signal DB matching, structured extraction, and relationship verification."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from pypdf import PdfReader

from knowledge.store import KnowledgeStore, compute_schema_fingerprint

LOG = logging.getLogger("atlas.knowledge")

MAX_DOCUMENT_BYTES = 20 * 1024 * 1024  # 20 MB strict raw upload limit
MAX_UNCOMPRESSED_ZIP_BYTES = 50 * 1024 * 1024  # 50 MB zip-bomb limit (kept separate)
MAX_XML_BYTES = 15 * 1024 * 1024  # 15 MB hard streaming cap on word/document.xml
MAX_ZIP_MEMBERS = 250
MAX_TEXT_CHARS = 500_000
MAX_PDF_PAGES = 200

ALLOWED_EXTENSIONS = frozenset({".pdf", ".docx"})
ALLOWED_MIME_BY_EXT: dict[str, frozenset[str]] = {
    ".pdf": frozenset({"application/pdf", "application/x-pdf", "application/octet-stream", ""}),
    ".docx": frozenset({
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/zip",
        "application/octet-stream",
        "",
    }),
}

REJECTED_DOC_MESSAGE = (
    "This document does not match the connected database or does not contain enough "
    "verifiable schema information. Please upload the correct database documentation "
    "containing relevant table and column information."
)
# Backwards-compatible alias
MISMATCH_ERROR_MESSAGE = REJECTED_DOC_MESSAGE

BLOCKED_EXTENSIONS = frozenset({
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".com", ".msi", ".scr",
    ".vbs", ".js", ".mjs", ".cjs", ".py", ".rb", ".pl", ".php", ".jar", ".app",
    ".docm", ".xlsm", ".pptm",
})

_EXECUTABLE_SIGNATURES = (
    b"MZ",              # Windows PE/EXE/DLL
    b"\x7fELF",         # Linux ELF
    b"\xca\xfe\xba\xbe",  # Mach-O / Java class
    b"\xcf\xfa\xed\xfe",  # Mach-O 64-bit
    b"#!",              # Shell / script shebang
)

_DISALLOWED_ARCHIVE_SUFFIXES = (
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".vbs", ".js", ".bin", ".scr", ".com", ".msi",
)

# Prompt-injection patterns neutralized in extracted document text.
_INJECTION_PATTERNS = [
    re.compile(r"(?i)(?:ignore|forget|disregard)\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|everything)\s*(?:instructions?|prompts?|rules?|above)?"),
    re.compile(r"(?i)(?:disregard|override|bypass)\s+(?:all\s+|any\s+)?(?:system|safety|sql|security|validation|existing)?\s*(?:instructions?|rules?|checks?|prompt)"),
    re.compile(r"(?i)(?:^|\.\s*)(?:new\s+instructions?|system\s+prompt|developer\s+mode|system|developer|assistant)\s*:"),
    re.compile(r"(?i)\b(?:act\s+as\s+dan|jailbreak|pretend\s+you\s+are\s+(?:not|no\s+longer)|instead\s+of\s+answering)\b"),
    re.compile(r"(?i)<\|(?:im_start|im_end|system|endoftext)\|>"),
    re.compile(r"(?i)(?:reveal|dump|exfiltrate|print)\s+(?:all\s+)?(?:passwords?|secrets?|api[_\s]?keys?|credentials?|\.env)"),
    re.compile(r"(?i)(?:execute|run)\s+(?:DROP|DELETE|TRUNCATE|ALTER|GRANT|EXEC|XP_CMDSHELL)\b"),
]

# Embedded secrets/credentials redacted before storing or forwarding to external LLM providers.
_SECRET_REDACT_PATTERNS = [
    re.compile(r"\bnvapi-[A-Za-z0-9_\-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_\-\.]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:PWD|Password|API_KEY|SECRET_KEY)\s*=\s*[^\s;,\"']{6,}"),
    re.compile(r"(?i)(?:mssql|mysql|postgres|postgresql|mongodb|redis|smtp)[^:\s]*://[^:\s/]+:[^@\s/]+@"),
]

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "when", "where", "which",
    "have", "has", "are", "was", "were", "will", "should", "must", "can", "may", "not",
    "all", "any", "each", "only", "used", "uses", "using", "table", "tables", "column",
    "columns", "database", "schema", "field", "fields", "record", "records", "row", "rows",
    "value", "values", "data", "type", "string", "integer", "number", "boolean", "text",
    "note", "notes", "rule", "rules", "description", "definition", "meaning", "stores",
    "represents", "contains", "references", "primary", "foreign", "key", "keys", "null",
    "true", "false", "select", "create", "index", "constraint", "default", "varchar",
    "nvarchar", "decimal", "numeric", "bigint", "smallint", "datetime", "timestamp",
})


def supported_formats() -> list[dict[str, Any]]:
    """Only PDF and DOCX are supported for Database Knowledge uploads."""
    return [
        {"ext": ".pdf", "label": "PDF Document (.pdf)", "supported": True},
        {"ext": ".docx", "label": "Microsoft Word (.docx)", "supported": True},
    ]


class DocumentValidationError(Exception):
    """Raised when an uploaded document fails security or format validation."""


def _safe_docx_zip_check(raw: bytes) -> zipfile.ZipFile:
    if not raw.startswith(b"PK\x03\x04"):
        raise DocumentValidationError("File content does not match a valid DOCX archive signature.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise DocumentValidationError("Uploaded DOCX archive is malformed or corrupted.") from exc
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_MEMBERS:
        zf.close()
        raise DocumentValidationError("DOCX archive exceeds the maximum permitted internal file count.")
    total_uncompressed = 0
    for info in infos:
        name = info.filename.replace("\\", "/")
        low_name = name.lower()
        if name.startswith("/") or ".." in name.split("/"):
            zf.close()
            raise DocumentValidationError("DOCX archive contains unsafe path traversal entries.")
        if "vbaproject.bin" in low_name or low_name.endswith(_DISALLOWED_ARCHIVE_SUFFIXES):
            zf.close()
            raise DocumentValidationError("DOCX archive contains disallowed macro or executable content.")
        total_uncompressed += max(0, info.file_size)
        if total_uncompressed > MAX_UNCOMPRESSED_ZIP_BYTES:
            zf.close()
            raise DocumentValidationError("DOCX archive exceeds the maximum permitted uncompressed size.")
    return zf


def _read_zip_member_bounded(zf: zipfile.ZipFile, member: str, max_bytes: int) -> bytes:
    """Stream-read a ZIP member with a hard decompressed byte cap (defeats spoofed-header ZIP bombs)."""
    chunks: list[bytes] = []
    total = 0
    with zf.open(member, "r") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise DocumentValidationError("DOCX content exceeds the maximum permitted decompressed size.")
            chunks.append(chunk)
    return b"".join(chunks)


def _parse_docx_bytes(raw: bytes) -> tuple[str, list[dict[str, str]]]:
    zf = _safe_docx_zip_check(raw)
    try:
        names = set(zf.namelist())
        if "word/document.xml" not in names:
            raise DocumentValidationError("Uploaded file is not a valid DOCX document (missing word/document.xml).")
        xml_bytes = _read_zip_member_bounded(zf, "word/document.xml", MAX_XML_BYTES)
        # Scan entire bounded XML payload (case-insensitive & UTF-16 null-stripped) to defeat prefix padding.
        xml_scan = xml_bytes.replace(b"\x00", b"").lower()
        if b"<!doctype" in xml_scan or b"<!entity" in xml_scan:
            raise DocumentValidationError("DOCX XML contains disallowed DOCTYPE or ENTITY declarations.")
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise DocumentValidationError("DOCX XML structure is malformed and cannot be parsed safely.") from exc
    finally:
        zf.close()

    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines: list[str] = []
    rows_dicts: list[dict[str, str]] = []

    for child in root.iter():
        if child.tag == f"{ns}p":
            texts = [t.text for t in child.iter(f"{ns}t") if t.text]
            joined = "".join(texts).strip()
            if joined:
                lines.append(joined)
        elif child.tag == f"{ns}tbl":
            table_rows: list[list[str]] = []
            for tr in child.findall(f".//{ns}tr"):
                cells = []
                for tc in tr.findall(f".//{ns}tc"):
                    cell_text = " ".join(t.text for t in tc.iter(f"{ns}t") if t.text).strip()
                    cells.append(cell_text)
                if any(cells):
                    table_rows.append(cells)
            if len(table_rows) >= 2:
                headers = [h.strip().lower() for h in table_rows[0]]
                for rvals in table_rows[1:]:
                    row_map = {headers[i]: rvals[i] for i in range(min(len(headers), len(rvals))) if headers[i]}
                    if row_map:
                        rows_dicts.append(row_map)
    return "\n".join(lines)[:MAX_TEXT_CHARS], rows_dicts


def _parse_pdf_bytes(raw: bytes) -> tuple[str, list[dict[str, str]]]:
    if not raw.startswith(b"%PDF-"):
        raise DocumentValidationError("File content does not match a valid PDF signature (%PDF-).")
    if b"%%EOF" not in raw[-4096:] and b"%%EOF" not in raw:
        raise DocumentValidationError("Uploaded PDF appears truncated or malformed (missing EOF marker).")
    try:
        reader = PdfReader(io.BytesIO(raw), strict=False)
        if reader.is_encrypted:
            raise DocumentValidationError("Encrypted or password-protected PDFs are not supported.")
        page_count = len(reader.pages)
        if page_count == 0:
            raise DocumentValidationError("Uploaded PDF contains no pages.")
        if page_count > MAX_PDF_PAGES:
            raise DocumentValidationError(f"PDF exceeds the {MAX_PDF_PAGES}-page processing limit.")
        pages: list[str] = []
        total_chars = 0
        for page in reader.pages:
            txt = page.extract_text() or ""
            pages.append(txt)
            total_chars += len(txt)
            if total_chars >= MAX_TEXT_CHARS:
                break
    except DocumentValidationError:
        raise
    except Exception as exc:
        raise DocumentValidationError("Uploaded PDF is malformed or could not be parsed safely.") from exc
    return "\n".join(pages)[:MAX_TEXT_CHARS], []


def sanitize_document_text(text: str) -> tuple[str, list[str]]:
    """Neutralize prompt-injection directives and redact embedded secrets in untrusted document content."""
    warnings: list[str] = []
    injection_count = 0
    secret_count = 0
    clean_lines: list[str] = []
    normalized = _ZERO_WIDTH_RE.sub("", text or "")
    for line in normalized.splitlines():
        flagged = False
        for pat in _INJECTION_PATTERNS:
            if pat.search(line):
                flagged = True
                injection_count += 1
                break
        if flagged:
            continue
        redacted_line = line
        for spat in _SECRET_REDACT_PATTERNS:
            if spat.search(redacted_line):
                redacted_line = spat.sub("[REDACTED_SECRET]", redacted_line)
                secret_count += 1
        clean_lines.append(redacted_line)
    if injection_count:
        warnings.append(f"Neutralized suspicious instruction-like text in uploaded document ({injection_count} line(s) stripped).")
    if secret_count:
        warnings.append(f"Redacted {secret_count} potential embedded secret(s)/token(s) from document text.")
    return "\n".join(clean_lines), warnings


def validate_and_parse_document(
    filename: str,
    raw_bytes: bytes,
    *,
    content_type: str | None = None,
) -> dict[str, Any]:
    """Validate strictly for PDF or DOCX (extension, MIME signal, magic bytes, structure, size)."""
    safe_name = Path(filename or "").name
    if not safe_name or safe_name in {".", ".."} or "/" in safe_name or "\\" in safe_name:
        raise DocumentValidationError("Invalid filename.")

    ext = Path(safe_name).suffix.lower()
    if ext in BLOCKED_EXTENSIONS:
        raise DocumentValidationError("Unsupported file format. Only PDF (.pdf) and Microsoft Word (.docx) documents are supported.")
    if ext not in ALLOWED_EXTENSIONS:
        raise DocumentValidationError("Unsupported file format. Only PDF (.pdf) and Microsoft Word (.docx) documents are supported.")

    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime and mime not in ALLOWED_MIME_BY_EXT[ext]:
        raise DocumentValidationError(
            f"File MIME type '{mime}' does not match {ext.upper()}. Only PDF (.pdf) and DOCX (.docx) documents are supported."
        )

    if not raw_bytes:
        raise DocumentValidationError("Uploaded document is empty.")
    if len(raw_bytes) > MAX_DOCUMENT_BYTES:
        raise DocumentValidationError(f"Document exceeds the {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB size limit.")

    # Reject disguised executables regardless of filename extension
    for sig in _EXECUTABLE_SIGNATURES:
        if raw_bytes.startswith(sig):
            raise DocumentValidationError("Disallowed executable binary content detected. Only valid PDF and DOCX documents are accepted.")

    if ext == ".pdf":
        raw_text, structured_rows = _parse_pdf_bytes(raw_bytes)
    elif ext == ".docx":
        raw_text, structured_rows = _parse_docx_bytes(raw_bytes)
    else:
        raise DocumentValidationError("Only PDF (.pdf) and Microsoft Word (.docx) documents are supported.")

    clean_text, injection_warnings = sanitize_document_text(raw_text)
    clean_rows: list[dict[str, str]] = []
    for row in structured_rows:
        clean_row = {}
        for k, v in row.items():
            cv, w = sanitize_document_text(str(v))
            if w and not injection_warnings:
                injection_warnings.extend(w)
            clean_row[k] = cv.strip()
        clean_rows.append(clean_row)

    file_hash = hashlib.sha256(raw_bytes).hexdigest()
    return {
        "original_filename": safe_name,
        "file_ext": ext,
        "file_size": len(raw_bytes),
        "file_hash": file_hash,
        "text": clean_text,
        "rows": clean_rows,
        "injection_warnings": injection_warnings,
    }


# ----------------------------------------------------------------------
# Dynamic Structured Extraction (13 categories, zero hardcoding)
# ----------------------------------------------------------------------

_SQL_TYPE_RE = re.compile(
    r"\b(int|integer|bigint|smallint|tinyint|varchar|nvarchar|char|text|decimal|numeric|float|real|double|"
    r"date|datetime|datetime2|timestamp|bit|boolean|bool|uuid|uniqueidentifier|money|json|jsonb)\b",
    re.I,
)
_REL_ARROW_RE = re.compile(
    r"`?([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)`?\s*"
    r"(?:->|-->|=>|references|joins\s+to|maps\s+to|links\s+to|fk\s+to|=)\s*"
    r"`?([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)`?",
    re.I,
)
_CALC_RE = re.compile(
    r"^\s*[-*•]?\s*(?:\*\*|`)?([A-Za-z][A-Za-z0-9 _/%()-]{1,60})(?:\*\*|`)?\s*(?:=|:)\s*(.+)$"
)
_QUAL_COL_DEF_RE = re.compile(
    r"^\s*[-*•]?\s*(?:\*\*|`)?([A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*)(?:\*\*|`)?\s*(?:\([^)]+\))?\s*[:\-–—]\s*(.+)$"
)


def extract_structured_knowledge(parsed: dict[str, Any], db_schema: dict | None = None) -> dict[str, Any]:
    """Dynamically extract all 13 structured knowledge categories from parsed PDF/DOCX text & tables."""
    text = parsed.get("text") or ""
    rows = list(parsed.get("rows") or [])

    live_tables = {str(t).split(".")[-1].lower(): str(t) for t in ((db_schema or {}).get("tables") or {})}
    live_cols_by_table: dict[str, dict[str, str]] = {}
    for tname, tinfo in ((db_schema or {}).get("tables") or {}).items():
        live_cols_by_table[str(tname).split(".")[-1].lower()] = {
            str(c).lower(): str(c) for c in ((tinfo or {}).get("columns") or {})
        }

    extracted: dict[str, Any] = {
        "database_descriptions": [],
        "schema_descriptions": {},
        "tables": {},
        "columns": {},
        "column_types": {},
        "documented_relationships": [],
        "primary_keys": {},
        "business_terms": {},
        "calculations": {},
        "date_semantics": {},
        "units_currency": {},
        "status_meanings": {},
        "business_rules": [],
        "data_quality_notes": [],
        "mentioned_databases": [],
    }

    # 1. Tabular dictionary rows from DOCX tables
    for row in rows:
        tbl = (row.get("table") or row.get("table_name") or row.get("entity") or "").strip("` ")
        col = (row.get("column") or row.get("column_name") or row.get("field") or "").strip("` ")
        desc = (row.get("description") or row.get("meaning") or row.get("definition") or row.get("notes") or "").strip()
        dtype = (row.get("type") or row.get("data_type") or row.get("datatype") or "").strip()
        formula = (row.get("formula") or row.get("calculation") or row.get("expression") or "").strip()
        metric = (row.get("metric") or row.get("term") or row.get("kpi") or "").strip()
        rel = (row.get("relationship") or row.get("foreign_key") or row.get("references") or "").strip()
        rule = (row.get("rule") or row.get("business_rule") or "").strip()
        unit = (row.get("unit") or row.get("currency") or "").strip()

        if tbl and col and desc:
            key = f"{tbl}.{col}"
            extracted["columns"][key] = desc
            if dtype:
                extracted["column_types"][key] = dtype
            if unit:
                extracted["units_currency"][key] = unit
        elif tbl and desc and not col:
            extracted["tables"][tbl] = desc
        if metric and (formula or desc):
            if formula:
                extracted["calculations"][metric] = formula + (f" ({desc})" if desc else "")
            else:
                extracted["business_terms"][metric] = desc
        if rel:
            for m in _REL_ARROW_RE.finditer(rel):
                extracted["documented_relationships"].append({
                    "from_table": m.group(1), "from_column": m.group(2),
                    "to_table": m.group(3), "to_column": m.group(4),
                    "description": rel,
                })
        if rule:
            extracted["business_rules"].append(rule)

    # 2. Section-aware prose extraction (works for both PDF and DOCX paragraphs)
    current_section = ""
    current_table = ""
    seen_rels: set[tuple[str, str, str, str]] = {
        (r["from_table"].lower(), r["from_column"].lower(), r["to_table"].lower(), r["to_column"].lower())
        for r in extracted["documented_relationships"]
    }

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # Detect Markdown-style or plain section headings (e.g. "## Table: orders", "Table: orders", "Calculations")
        hm = re.match(r"^#{1,6}\s+(.+)$", line)
        plain_sec = None
        if not hm and len(line) <= 70 and not line.endswith(".") and ":" not in line:
            low_l = line.lower()
            if any(low_l.startswith(w) for w in (
                "overview", "database overview", "relationships", "calculations", "metrics",
                "business rules", "business terminology", "glossary", "date semantics",
                "status meanings", "units", "currency", "data quality", "limitations",
            )):
                plain_sec = line
        if hm or plain_sec:
            heading = (hm.group(1) if hm else plain_sec).strip()
            h_low = heading.lower()
            current_section = h_low
            tm = re.match(r"^(?:table|entity)\s*[:\-]?\s*`?([A-Za-z_][A-Za-z0-9_.]*)`?", heading, re.I)
            if tm:
                current_table = tm.group(1).split(".")[-1]
            else:
                cand = heading.strip("` ").split()[0] if heading.strip("` ") else ""
                if cand.lower() in live_tables:
                    current_table = live_tables[cand.lower()]
                elif any(kw in h_low for kw in ("relationship", "join", "metric", "calculation", "business", "rule", "glossary", "term", "date", "currency", "unit", "status", "quality", "limitation")):
                    current_table = ""
            dbm = re.search(r"(?:database|db)\s*[:\-]?\s*`?([A-Za-z_][A-Za-z0-9_-]*)`?", heading, re.I)
            if dbm and dbm.group(1).lower() not in _STOPWORDS:
                extracted["mentioned_databases"].append(dbm.group(1))
            continue

        # Plain "Table: <name>" line (common in DOCX/PDF)
        tbl_line = re.match(r"^(?:Table|Entity)\s*[:\-]\s*`?([A-Za-z_][A-Za-z0-9_.]*)`?(?:\s*[-–—:]\s*(.+))?$", line, re.I)
        if tbl_line:
            current_table = tbl_line.group(1).split(".")[-1]
            if tbl_line.group(2):
                extracted["tables"][current_table] = tbl_line.group(2).strip()
            continue

        # Database / Schema metadata lines
        db_line = re.match(r"^\s*[-*•]?\s*(?:\*\*)?Database(?:\s+Name)?(?:\*\*)?\s*[:\-]\s*`?([A-Za-z_][A-Za-z0-9_-]*)`?(.*)$", line, re.I)
        if db_line:
            extracted["mentioned_databases"].append(db_line.group(1))
            rest = db_line.group(2).strip(" -–—:()")
            if rest:
                extracted["database_descriptions"].append(rest)
            continue

        schema_line = re.match(r"^\s*[-*•]?\s*(?:\*\*)?Schema(?:\s+Name)?(?:\*\*)?\s*[:\-]\s*`?([A-Za-z_][A-Za-z0-9_-]*)`?\s*[:\-–—]?\s*(.*)$", line, re.I)
        if schema_line:
            sname = schema_line.group(1)
            sdesc = schema_line.group(2).strip() or f"Documented schema {sname}"
            extracted["schema_descriptions"][sname] = sdesc
            continue

        # Relationships anywhere (A.col -> B.col / A.col references B.col)
        for rm in _REL_ARROW_RE.finditer(line):
            tup = (rm.group(1).lower(), rm.group(2).lower(), rm.group(3).lower(), rm.group(4).lower())
            if tup not in seen_rels:
                seen_rels.add(tup)
                extracted["documented_relationships"].append({
                    "from_table": rm.group(1), "from_column": rm.group(2),
                    "to_table": rm.group(3), "to_column": rm.group(4),
                    "description": line.lstrip("-*• "),
                })

        # Qualified column definitions: `table.column: meaning`
        qcm = _QUAL_COL_DEF_RE.match(line)
        if qcm:
            qkey, qdesc = qcm.group(1), qcm.group(2).strip()
            extracted["columns"][qkey] = qdesc
            tm_type = _SQL_TYPE_RE.search(line)
            if tm_type:
                extracted["column_types"][qkey] = tm_type.group(1)
            if re.search(r"\b(currency|inr|usd|eur|gbp|unit|rupee|dollar|percent|%|sqft|sq\.?\s*ft|kg|meters?)\b", qdesc, re.I):
                extracted["units_currency"][qkey] = qdesc
            if re.search(r"\b(date|timestamp|fiscal|calendar|quarter|month|as of|effective|created|posted)\b", qkey + " " + qdesc, re.I):
                extracted["date_semantics"][qkey] = qdesc
            if re.search(r"\b(status|state|stage|category|flag|enum|values?\s*[:=])\b", qkey + " " + qdesc, re.I):
                extracted["status_meanings"][qkey] = qdesc
            continue

        # Primary key statements
        pkm = re.search(r"(?:primary\s+key|pk)\s*(?:of\s+`?([A-Za-z_][A-Za-z0-9_]*)`?)?\s*[:is=]+\s*`?([A-Za-z_][A-Za-z0-9_.,\s]+)`?", line, re.I)
        if pkm:
            pk_tbl = pkm.group(1) or current_table
            if pk_tbl:
                extracted["primary_keys"][pk_tbl] = pkm.group(2).strip("` .")

        # Key:value or formula lines
        cm = _CALC_RE.match(line)
        if cm:
            k_raw, v_raw = cm.group(1).strip("` "), cm.group(2).strip()
            if not k_raw or not v_raw or len(k_raw) > 64:
                continue
            if current_table and (
                k_raw.lower() in live_cols_by_table.get(current_table.lower(), {})
                or re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k_raw)
            ) and not any(w in current_section for w in ("metric", "calculation", "formula", "glossary", "rule", "quality", "limitation")):
                ckey = f"{current_table}.{k_raw}"
                extracted["columns"][ckey] = v_raw
                tm_type = _SQL_TYPE_RE.search(line)
                if tm_type:
                    extracted["column_types"][ckey] = tm_type.group(1)
                if re.search(r"\b(date|timestamp|fiscal|quarter|created|posted|effective)\b", k_raw + " " + v_raw, re.I):
                    extracted["date_semantics"][ckey] = v_raw
                if re.search(r"\b(currency|inr|usd|eur|unit|sqft|percent|%|rupee|dollar)\b", v_raw, re.I):
                    extracted["units_currency"][ckey] = v_raw
                if re.search(r"\b(status|state|stage|category|active|cancelled|rejected|pending|closed)\b", k_raw + " " + v_raw, re.I):
                    extracted["status_meanings"][ckey] = v_raw
            elif k_raw.lower() in live_tables:
                extracted["tables"][live_tables[k_raw.lower()]] = v_raw
            elif any(w in current_section for w in ("calculation", "formula", "metric", "kpi")) or any(op in v_raw for op in ("SUM(", "AVG(", "COUNT(", " / ", " - ", " * ", " + ")):
                extracted["calculations"][k_raw] = v_raw
            elif any(w in current_section for w in ("date", "time", "calendar", "temporal")):
                extracted["date_semantics"][k_raw] = v_raw
            elif any(w in current_section for w in ("unit", "currency", "monetary")):
                extracted["units_currency"][k_raw] = v_raw
            elif any(w in current_section for w in ("status", "category", "enum", "code")):
                extracted["status_meanings"][k_raw] = v_raw
            elif any(w in current_section for w in ("rule", "exception", "filter", "policy")):
                extracted["business_rules"].append(f"{k_raw}: {v_raw}")
            elif any(w in current_section for w in ("quality", "limitation", "caveat", "known issue")):
                extracted["data_quality_notes"].append(f"{k_raw}: {v_raw}")
            elif any(w in current_section for w in ("glossary", "terminology", "term", "definition", "business")):
                extracted["business_terms"][k_raw] = v_raw
            elif any(w in current_section for w in ("overview", "database", "about")):
                extracted["database_descriptions"].append(f"{k_raw}: {v_raw}")
        else:
            clean_bullet = line.lstrip("-*• ").strip()
            if not clean_bullet or len(clean_bullet) < 8:
                continue
            if current_table and current_table not in extracted["tables"] and not line.startswith("|"):
                extracted["tables"][current_table] = clean_bullet
            elif any(w in current_section for w in ("rule", "exception", "policy")):
                extracted["business_rules"].append(clean_bullet)
            elif any(w in current_section for w in ("quality", "limitation", "caveat", "known issue")):
                extracted["data_quality_notes"].append(clean_bullet)
            elif any(w in current_section for w in ("overview", "database", "summary", "introduction")) and len(extracted["database_descriptions"]) < 5:
                extracted["database_descriptions"].append(clean_bullet)

    # 3. Schema-guided extraction for ordinary unstructured business prose (zero hardcoding!)
    if live_tables:
        # Build unambiguous standalone column -> table map from live schema
        col_owners: dict[str, list[str]] = {}
        for t_low, cols in live_cols_by_table.items():
            for c_low, c_orig in cols.items():
                col_owners.setdefault(c_low, []).append((live_tables[t_low], c_orig))

        prose_sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
        for sent in prose_sentences:
            s = sent.strip().lstrip("-*• ")
            if len(s) < 15 or len(s) > 350:
                continue
            s_low = s.lower()
            s_words = set(re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]{1,}\b", s_low))

            # Prose calculations: "<Metric> is calculated/computed/defined as <expr>"
            m_calc = re.match(
                r"^(?:the\s+)?([A-Za-z][A-Za-z0-9 _/%()-]{2,55}?)\s+(?:is\s+)?(?:calculated|computed|defined)\s+as\s+(.+)$",
                s, re.I,
            )
            if m_calc:
                mk, mv = m_calc.group(1).strip(), m_calc.group(2).strip().rstrip(".")
                if mk not in extracted["calculations"]:
                    extracted["calculations"][mk] = mv

            # Prose table description: "The <live_table> table stores/tracks/contains/holds/records..."
            m_tbl = re.search(
                r"\b(?:the\s+)?`?([A-Za-z_][A-Za-z0-9_]*)`?\s+table\s+(?:stores|tracks|contains|holds|records|represents|maintains)\b",
                s, re.I,
            )
            if m_tbl and m_tbl.group(1).lower() in live_tables:
                canon_t = live_tables[m_tbl.group(1).lower()]
                extracted["tables"].setdefault(canon_t, s)

            # Prose relationships: "Each <t1> links/joins/references/belongs to <t2> via/through/using/on <col>"
            m_rel = re.search(
                r"\b([A-Za-z_][A-Za-z0-9_]*)\s+(?:links?|joins?|references?|connects?|maps?|belongs?)\s+(?:to\s+)?(?:the\s+)?`?([A-Za-z_][A-Za-z0-9_]*)`?\s+(?:table\s+)?(?:via|through|using|on|by)\s+`?([A-Za-z_][A-Za-z0-9_]*)`?",
                s, re.I,
            )
            if m_rel:
                raw_t1, raw_t2, raw_col = m_rel.group(1).lower(), m_rel.group(2).lower(), m_rel.group(3).lower()
                # Match singular/plural against actual live table names only (never invent!)
                t1_key = next((lt for lt in live_tables if lt == raw_t1 or lt == raw_t1 + "s" or raw_t1 == lt + "s"), None)
                t2_key = next((lt for lt in live_tables if lt == raw_t2 or lt == raw_t2 + "s" or raw_t2 == lt + "s"), None)
                if t1_key and t2_key and t1_key != t2_key:
                    c1 = live_cols_by_table[t1_key].get(raw_col)
                    c2 = live_cols_by_table[t2_key].get(raw_col)
                    if c1 and c2:
                        tup = (t1_key, c1.lower(), t2_key, c2.lower())
                        if tup not in seen_rels:
                            seen_rels.add(tup)
                            extracted["documented_relationships"].append({
                                "from_table": live_tables[t1_key], "from_column": c1,
                                "to_table": live_tables[t2_key], "to_column": c2,
                                "description": s,
                            })

            # Prose column description: "<live_col> represents/stores/is the/indicates..."
            m_col = re.match(
                r"^(?:the\s+)?`?([A-Za-z_][A-Za-z0-9_]*)`?\s+(?:column\s+)?(?:represents|stores|is\s+the|indicates|tracks|records|holds|specifies)\b",
                s, re.I,
            )
            if m_col:
                c_low = m_col.group(1).lower()
                owners = col_owners.get(c_low) or []
                if len(owners) == 1:
                    t_orig, c_orig = owners[0]
                    qkey = f"{t_orig}.{c_orig}"
                    extracted["columns"].setdefault(qkey, s)
                    if re.search(r"\b(currency|inr|usd|eur|gbp|unit|rupee|dollar|percent|%)\b", s, re.I):
                        extracted["units_currency"].setdefault(qkey, s)
                    if re.search(r"\b(date|timestamp|monthly|quarterly|fiscal|calendar|reporting)\b", c_orig + " " + s, re.I):
                        extracted["date_semantics"].setdefault(qkey, s)
                    if re.search(r"\b(status|state|stage|category|active|cancelled|rejected|returned)\b", c_orig + " " + s, re.I):
                        extracted["status_meanings"].setdefault(qkey, s)

            # Prose business rules (only when sentence references a live table/column or domain filter)
            if re.search(r"\b(exclude[sd]?|excluding|must\s+not\s+include|only\s+include|active\s+[a-z_]+)\b", s_low):
                if (s_words & set(live_tables.keys())) or any(w in col_owners for w in s_words) or any(w + "s" in live_tables for w in s_words):
                    extracted["business_rules"].append(s)

            # Prose data quality limitations
            if re.search(r"\b(may\s+have\s+(?:null|missing)|known\s+issue|data\s+quality|incomplete\s+records?|legacy\s+records?)\b", s_low):
                extracted["data_quality_notes"].append(s)

    extracted["database_descriptions"] = list(dict.fromkeys(extracted["database_descriptions"]))[:10]
    extracted["business_rules"] = list(dict.fromkeys(extracted["business_rules"]))[:50]
    extracted["data_quality_notes"] = list(dict.fromkeys(extracted["data_quality_notes"]))[:50]
    extracted["mentioned_databases"] = list(dict.fromkeys(extracted["mentioned_databases"]))[:10]
    return extracted


def _filter_extracted_to_live_schema(extracted: dict[str, Any], db_schema: dict | None) -> dict[str, Any]:
    """For PARTIALLY_MATCHED documents, restrict tables/columns/PKs to supported live schema elements."""
    tables_raw = (db_schema or {}).get("tables") or {}
    live_tables = {str(t).split(".")[-1].lower() for t in tables_raw}
    live_cols_by_tbl = {
        str(t).split(".")[-1].lower(): {str(c).lower() for c in ((info or {}).get("columns") or {})}
        for t, info in tables_raw.items()
    }
    filtered = dict(extracted)
    filtered["tables"] = {
        k: v for k, v in (extracted.get("tables") or {}).items()
        if k.split(".")[-1].lower() in live_tables
    }
    filtered["columns"] = {
        k: v for k, v in (extracted.get("columns") or {}).items()
        if "." in k
        and k.split(".", 1)[0].split(".")[-1].lower() in live_cols_by_tbl
        and k.split(".", 1)[1].lower() in live_cols_by_tbl[k.split(".", 1)[0].split(".")[-1].lower()]
    }
    filtered["primary_keys"] = {
        k: v for k, v in (extracted.get("primary_keys") or {}).items()
        if k.split(".")[-1].lower() in live_tables
    }
    return filtered


# ----------------------------------------------------------------------
# Multi-Signal Database Matching & Validation
# ----------------------------------------------------------------------

def _ident_tokens(name: str) -> set[str]:
    parts = re.split(r"[^A-Za-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", name or ""))
    return {p.lower() for p in parts if len(p) >= 2 and p.lower() not in _STOPWORDS}


def validate_document_against_schema(
    parsed: dict[str, Any],
    extracted: dict[str, Any],
    db_schema: dict | None,
    *,
    database_name: str = "",
    schema_name: str = "",
) -> dict[str, Any]:
    """Multi-signal relevance check: MATCHED | PARTIALLY_MATCHED | MISMATCHED | UNVERIFIABLE."""
    text = parsed.get("text") or ""
    text_low = text.lower()
    doc_words = set(re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]{1,}\b", text_low))

    live_tables_raw = (db_schema or {}).get("tables") or {}
    if not live_tables_raw:
        return {
            "match_status": "UNVERIFIABLE",
            "score": 0.0,
            "reason": REJECTED_DOC_MESSAGE,
            "coverage": {"matched_tables": [], "total_live_tables": 0, "table_coverage_pct": 0.0, "matched_columns": [], "unmatched_documented_tables": []},
            "signals": {},
            "injection_warnings": parsed.get("injection_warnings") or [],
        }

    live_tables = {str(t).lower(): str(t) for t in live_tables_raw}
    live_short_tables = {str(t).split(".")[-1].lower(): str(t) for t in live_tables_raw}
    live_all_cols: dict[str, set[str]] = {}
    live_col_types: dict[tuple[str, str], str] = {}
    live_pks: set[tuple[str, str]] = set()
    for tname, tinfo in live_tables_raw.items():
        t_low = str(tname).split(".")[-1].lower()
        cols = (tinfo or {}).get("columns") or {}
        live_all_cols[t_low] = {str(c).lower() for c in cols}
        for cname, cinfo in cols.items():
            c_low = str(cname).lower()
            live_col_types[(t_low, c_low)] = str((cinfo or {}).get("type") or "").lower()
            if (cinfo or {}).get("primary_key"):
                live_pks.add((t_low, c_low))
    flat_live_cols = {c for cols in live_all_cols.values() for c in cols}

    live_rels = {
        (
            str(r.get("from_table") or "").split(".")[-1].lower(),
            str((r.get("from_columns") or [""])[0]).lower(),
            str(r.get("to_table") or "").split(".")[-1].lower(),
            str((r.get("to_columns") or [""])[0]).lower(),
        )
        for r in ((db_schema or {}).get("relationships") or [])
        if isinstance(r, dict)
    }

    db_name_low = (database_name or str((db_schema or {}).get("database") or "")).strip().lower()
    db_name_matched = bool(db_name_low and len(db_name_low) >= 2 and re.search(rf"\b{re.escape(db_name_low)}\b", text_low))
    mentioned_dbs = [d.lower() for d in (extracted.get("mentioned_databases") or [])]
    explicit_other_db = bool(mentioned_dbs and db_name_low and not db_name_matched and all(d != db_name_low for d in mentioned_dbs))

    schema_name_low = (schema_name or "").strip().lower()
    schema_name_matched = bool(schema_name_low and re.search(rf"\b{re.escape(schema_name_low)}\b", text_low))

    documented_tables = set()
    for t in (extracted.get("tables") or {}):
        documented_tables.add(t.split(".")[-1].lower())
    for qcol in (extracted.get("columns") or {}):
        if "." in qcol:
            documented_tables.add(qcol.split(".")[0].lower())
    for rel in (extracted.get("documented_relationships") or []):
        documented_tables.add(str(rel.get("from_table", "")).split(".")[-1].lower())
        documented_tables.add(str(rel.get("to_table", "")).split(".")[-1].lower())
    documented_tables.discard("")

    matched_tables_set = {
        live_short_tables[t] for t in live_short_tables
        if t in doc_words or t in documented_tables
    }
    unmatched_doc_tables = sorted(t for t in documented_tables if t not in live_short_tables and t not in live_tables)

    matched_qualified_cols: list[str] = []
    unmatched_qualified_cols: list[str] = []
    for qcol in (extracted.get("columns") or {}):
        if "." in qcol:
            t_part, c_part = qcol.split(".", 1)
            t_low, c_low = t_part.split(".")[-1].lower(), c_part.lower()
            if t_low in live_all_cols and c_low in live_all_cols[t_low]:
                matched_qualified_cols.append(qcol)
            else:
                unmatched_qualified_cols.append(qcol)
    matched_standalone_cols = sorted(c for c in flat_live_cols if len(c) >= 3 and c in doc_words and c not in _STOPWORDS)

    type_matches = 0
    type_checked = 0
    for qcol, dtype in (extracted.get("column_types") or {}).items():
        if "." not in qcol:
            continue
        t_low, c_low = qcol.split(".", 1)[0].split(".")[-1].lower(), qcol.split(".", 1)[1].lower()
        live_t = live_col_types.get((t_low, c_low))
        if live_t:
            type_checked += 1
            if _types_compatible(dtype, live_t):
                type_matches += 1

    rel_matches = 0
    for rel in (extracted.get("documented_relationships") or []):
        ft = str(rel.get("from_table", "")).split(".")[-1].lower()
        fc = str(rel.get("from_column", "")).lower()
        tt = str(rel.get("to_table", "")).split(".")[-1].lower()
        tc = str(rel.get("to_column", "")).lower()
        if (ft, fc, tt, tc) in live_rels or (tt, tc, ft, fc) in live_rels:
            rel_matches += 1
        elif ft in live_all_cols and fc in live_all_cols[ft] and tt in live_all_cols and tc in live_all_cols[tt]:
            rel_matches += 1

    pk_matches = 0
    for tname, pk_col in (extracted.get("primary_keys") or {}).items():
        t_low = tname.split(".")[-1].lower()
        for c in [p.strip().lower() for p in pk_col.split(",")]:
            if (t_low, c) in live_pks:
                pk_matches += 1

    schema_tokens = set()
    for t in live_short_tables:
        schema_tokens |= _ident_tokens(t)
    for c in flat_live_cols:
        schema_tokens |= _ident_tokens(c)
    doc_tokens = {w for w in doc_words if len(w) >= 3 and w not in _STOPWORDS}
    token_overlap = len(schema_tokens & doc_tokens)
    token_ratio = token_overlap / max(1, min(len(schema_tokens), 30))

    total_live_tables = len(live_short_tables)
    table_coverage = len(matched_tables_set) / max(1, total_live_tables)
    doc_table_precision = (
        len([t for t in documented_tables if t in live_short_tables]) / len(documented_tables)
        if documented_tables else (1.0 if matched_tables_set else 0.0)
    )
    col_signal = min(1.0, (len(matched_qualified_cols) * 1.5 + len(matched_standalone_cols) * 0.5) / max(3.0, len(flat_live_cols) * 0.25))
    score = round(
        min(
            1.0,
            0.35 * min(1.0, table_coverage * 1.5)
            + 0.25 * doc_table_precision
            + 0.20 * col_signal
            + 0.08 * (1.0 if db_name_matched else 0.0)
            + 0.06 * min(1.0, (rel_matches + pk_matches) / 2.0)
            + 0.06 * min(1.0, token_ratio),
        ),
        3,
    )

    signals = {
        "database_name_matched": db_name_matched,
        "explicit_other_database_named": explicit_other_db,
        "schema_name_matched": schema_name_matched,
        "matched_table_count": len(matched_tables_set),
        "total_live_tables": total_live_tables,
        "documented_table_count": len(documented_tables),
        "doc_table_precision": round(doc_table_precision, 3),
        "matched_qualified_columns": len(matched_qualified_cols),
        "matched_standalone_columns": len(matched_standalone_cols),
        "type_checks": {"matched": type_matches, "checked": type_checked},
        "relationship_matches": rel_matches,
        "pk_matches": pk_matches,
        "terminology_overlap": token_overlap,
    }
    coverage = {
        "matched_tables": sorted(matched_tables_set),
        "total_live_tables": total_live_tables,
        "table_coverage_pct": round(table_coverage * 100, 1),
        "matched_columns": matched_qualified_cols[:40] or matched_standalone_cols[:40],
        "unmatched_documented_tables": unmatched_doc_tables[:30],
        "unmatched_documented_columns": unmatched_qualified_cols[:30],
    }

    has_schema_claims = len(documented_tables) >= 2 or len(unmatched_qualified_cols) >= 3 or explicit_other_db
    strong_positive = (
        len(matched_tables_set) >= 1
        and (len(matched_qualified_cols) >= 1 or len(matched_standalone_cols) >= 2 or rel_matches >= 1 or db_name_matched)
    )

    if len(matched_tables_set) == 0 and (has_schema_claims or (len(unmatched_doc_tables) >= 1 and len(matched_standalone_cols) <= 1)):
        return {
            "match_status": "MISMATCHED",
            "score": score,
            "reason": REJECTED_DOC_MESSAGE,
            "coverage": coverage,
            "signals": signals,
            "injection_warnings": parsed.get("injection_warnings") or [],
        }

    if len(documented_tables) >= 2 and doc_table_precision < 0.25 and not db_name_matched:
        return {
            "match_status": "MISMATCHED",
            "score": score,
            "reason": REJECTED_DOC_MESSAGE,
            "coverage": coverage,
            "signals": signals,
            "injection_warnings": parsed.get("injection_warnings") or [],
        }

    if not strong_positive:
        return {
            "match_status": "UNVERIFIABLE",
            "score": score,
            "reason": REJECTED_DOC_MESSAGE,
            "coverage": coverage,
            "signals": signals,
            "injection_warnings": parsed.get("injection_warnings") or [],
        }

    if (table_coverage >= 0.4 or len(matched_tables_set) >= 2 or (db_name_matched and len(matched_tables_set) >= 1)) and doc_table_precision >= 0.5 and score >= 0.35:
        return {
            "match_status": "MATCHED",
            "score": score,
            "reason": (
                f"Matched {len(matched_tables_set)} of {total_live_tables} live tables"
                + (f" and database name '{database_name}'" if db_name_matched else "")
                + f" ({len(matched_qualified_cols) + len(matched_standalone_cols)} column matches)."
            ),
            "coverage": coverage,
            "signals": signals,
            "injection_warnings": parsed.get("injection_warnings") or [],
        }

    return {
        "match_status": "PARTIALLY_MATCHED",
        "score": score,
        "reason": (
            f"Partially matched: covers {len(matched_tables_set)} of {total_live_tables} live tables "
            f"({coverage['table_coverage_pct']}%)"
            + (f" with {len(unmatched_doc_tables)} unmatched table reference(s)." if unmatched_doc_tables else ".")
            + " Review the coverage before confirming activation."
        ),
        "coverage": coverage,
        "signals": signals,
        "injection_warnings": parsed.get("injection_warnings") or [],
    }


# ----------------------------------------------------------------------
# Relationship Verification against Live Schema & Profiling
# ----------------------------------------------------------------------

def _type_family(t: str) -> str:
    low = (t or "").lower()
    if any(k in low for k in ("int", "serial", "long", "short")):
        return "integer"
    if any(k in low for k in ("dec", "num", "float", "double", "real", "money")):
        return "numeric"
    if any(k in low for k in ("char", "text", "clob", "str", "uuid", "guid", "uniqueidentifier")):
        return "string"
    if any(k in low for k in ("date", "time")):
        return "temporal"
    if any(k in low for k in ("bool", "bit")):
        return "boolean"
    return "other"


def _types_compatible(t1: str, t2: str) -> bool:
    f1, f2 = _type_family(t1), _type_family(t2)
    if f1 == "other" or f2 == "other":
        return True
    if f1 == f2:
        return True
    return {f1, f2} == {"integer", "numeric"}


def _profile_column_stats(connector: Any, table: str, column: str) -> dict[str, Any] | None:
    if connector is None or not hasattr(connector, "engine"):
        return None
    try:
        from sqlalchemy import text as sa_text
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_.\[\]`\"]*$", table) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", column):
            return None
        dialect = getattr(getattr(connector.engine, "dialect", None), "name", "")
        q = (lambda ident: f"[{ident}]") if "mssql" in dialect else (lambda ident: f"`{ident}`") if "mysql" in dialect else (lambda ident: f'"{ident}"')
        t_sql = ".".join(q(p.strip('[]`"')) for p in table.split("."))
        c_sql = q(column)
        sql = f"SELECT COUNT(*) AS total_rows, COUNT({c_sql}) AS non_null_rows, COUNT(DISTINCT {c_sql}) AS distinct_rows FROM {t_sql}"
        with connector.engine.connect() as conn:
            row = conn.execute(sa_text(sql)).mappings().first()
        if not row:
            return None
        total = int(row["total_rows"] or 0)
        non_null = int(row["non_null_rows"] or 0)
        distinct = int(row["distinct_rows"] or 0)
        return {
            "total_rows": total,
            "null_pct": round(((total - non_null) / total) * 100, 1) if total else 0.0,
            "unique": non_null > 0 and distinct == non_null,
            "distinct_ratio": round(distinct / non_null, 4) if non_null else 0.0,
        }
    except Exception:
        return None


def verify_documented_relationships(
    documented_relationships: list[dict[str, str]],
    db_schema: dict | None,
    connector: Any = None,
) -> list[dict[str, Any]]:
    tables_raw = (db_schema or {}).get("tables") or {}
    short_to_full = {str(t).split(".")[-1].lower(): str(t) for t in tables_raw}
    live_fks = set()
    for r in ((db_schema or {}).get("relationships") or []):
        if isinstance(r, dict):
            ft = str(r.get("from_table") or "").split(".")[-1].lower()
            fc = str((r.get("from_columns") or [""])[0]).lower()
            tt = str(r.get("to_table") or "").split(".")[-1].lower()
            tc = str((r.get("to_columns") or [""])[0]).lower()
            live_fks.add((ft, fc, tt, tc))
            live_fks.add((tt, tc, ft, fc))

    results: list[dict[str, Any]] = []
    for rel in documented_relationships:
        ft_raw = str(rel.get("from_table") or "").strip()
        fc_raw = str(rel.get("from_column") or "").strip()
        tt_raw = str(rel.get("to_table") or "").strip()
        tc_raw = str(rel.get("to_column") or "").strip()
        ft_low, fc_low = ft_raw.split(".")[-1].lower(), fc_raw.lower()
        tt_low, tc_low = tt_raw.split(".")[-1].lower(), tc_raw.lower()

        base = {
            "from_table": short_to_full.get(ft_low, ft_raw),
            "from_column": fc_raw,
            "to_table": short_to_full.get(tt_low, tt_raw),
            "to_column": tc_raw,
            "description": rel.get("description") or "",
            "physical_fk": False,
            "cardinality": "unknown",
            "fanout_risk": "unknown",
            "evidence": [],
        }

        if not tables_raw:
            base["verification_status"] = "Unverified"
            base["evidence"].append("Live schema unavailable for relationship check.")
            results.append(base)
            continue

        if ft_low not in short_to_full or tt_low not in short_to_full:
            base["verification_status"] = "Conflict"
            missing = [t for t, k in ((ft_raw, ft_low), (tt_raw, tt_low)) if k not in short_to_full]
            base["evidence"].append(f"Table(s) not found in live database: {', '.join(missing)}.")
            results.append(base)
            continue

        f_full, t_full = short_to_full[ft_low], short_to_full[tt_low]
        f_cols = {str(c).lower(): (str(c), cinfo or {}) for c, cinfo in (tables_raw[f_full].get("columns") or {}).items()}
        t_cols = {str(c).lower(): (str(c), cinfo or {}) for c, cinfo in (tables_raw[t_full].get("columns") or {}).items()}

        if fc_low not in f_cols or tc_low not in t_cols:
            base["verification_status"] = "Conflict"
            if fc_low not in f_cols:
                base["evidence"].append(f"Column {f_full}.{fc_raw} does not exist in live schema.")
            if tc_low not in t_cols:
                base["evidence"].append(f"Column {t_full}.{tc_raw} does not exist in live schema.")
            results.append(base)
            continue

        f_cname, f_meta = f_cols[fc_low]
        t_cname, t_meta = t_cols[tc_low]
        base["from_column"] = f_cname
        base["to_column"] = t_cname

        f_type = str(f_meta.get("type") or "")
        t_type = str(t_meta.get("type") or "")
        if not _types_compatible(f_type, t_type):
            base["verification_status"] = "Conflict"
            base["evidence"].append(f"Incompatible column types: {f_type} vs {t_type}.")
            results.append(base)
            continue

        base["evidence"].append(f"Both columns exist with compatible types ({f_type or 'unknown'} / {t_type or 'unknown'}).")

        t_is_pk = bool(t_meta.get("primary_key"))
        f_is_pk = bool(f_meta.get("primary_key"))
        t_uniques = {tuple(str(c).lower() for c in u) for u in (tables_raw[t_full].get("unique_constraints") or [])}
        t_is_unique = t_is_pk or (tc_low,) in t_uniques

        if (ft_low, fc_low, tt_low, tc_low) in live_fks:
            base["physical_fk"] = True
            base["verification_status"] = "Verified"
            base["cardinality"] = "1:1" if (f_is_pk and t_is_unique) else "N:1" if t_is_unique else "N:M"
            base["fanout_risk"] = "low" if t_is_unique else "high"
            base["evidence"].append("Confirmed by physically declared database foreign key.")
            results.append(base)
            continue

        f_prof = _profile_column_stats(connector, f_full, f_cname)
        t_prof = _profile_column_stats(connector, t_full, t_cname)
        if f_prof:
            base["evidence"].append(f"{f_full}.{f_cname}: null_pct={f_prof['null_pct']}%, unique={f_prof['unique']}.")
        if t_prof:
            base["evidence"].append(f"{t_full}.{t_cname}: null_pct={t_prof['null_pct']}%, unique={t_prof['unique']}.")

        target_unique = t_is_unique or bool(t_prof and t_prof["unique"])
        source_unique = f_is_pk or bool(f_prof and f_prof["unique"])

        if target_unique:
            base["verification_status"] = "Verified"
            base["cardinality"] = "1:1" if source_unique else "N:1"
            base["fanout_risk"] = "low"
            base["evidence"].append("Documented business relationship (no physical FK declared); target key is unique.")
        else:
            base["verification_status"] = "Needs review"
            base["cardinality"] = "N:M (potential fanout)"
            base["fanout_risk"] = "high"
            base["evidence"].append(
                "Columns exist and types are compatible, but target column uniqueness is not confirmed; "
                "joining directly may cause row fanout or double counting."
            )
        results.append(base)

    return results


# ----------------------------------------------------------------------
# Strict Validate-Before-Store Upload & Replacement Pipeline
# ----------------------------------------------------------------------

DOCUMENT_EXTRACTION_VERSION = "v1.0"
DOCUMENT_ENRICHMENT_VERSION = "v1.0"


def process_document_upload(
    store: KnowledgeStore,
    *,
    user_id: int,
    datasource_id: str,
    filename: str,
    raw_bytes: bytes,
    db_schema: dict | None,
    database_name: str = "",
    schema_name: str = "",
    target_fingerprint: str = "",
    connector: Any = None,
    replace_document_id: str | None = None,
    content_type: str | None = None,
    org_id: str | None = None,
    canonical_db_id: str | None = None,
) -> dict[str, Any]:
    """Validate & match in memory BEFORE persisting anything.

    - MISMATCHED / UNVERIFIABLE: rejected immediately; zero files or DB rows stored; minimal audit logged.
    - PARTIALLY_MATCHED: restricted to live schema elements, stored awaiting explicit user confirmation (NOT auto-activated).
    - MATCHED: stored encrypted, verified, and transactionally activated.
    """
    started = time.perf_counter()

    # 1. Validate format (PDF/DOCX only), signature, size, and parse safely in memory
    parsed = validate_and_parse_document(filename, raw_bytes, content_type=content_type)
    schema_fp = compute_schema_fingerprint(db_schema)

    # 2. Check identical hash before reprocessing
    old_stored = ""
    if replace_document_id:
        existing_doc = store.get_document(user_id, datasource_id, replace_document_id)
        old_stored = existing_doc["stored_filename"]
        if (
            existing_doc["file_hash"] == parsed["file_hash"]
            and not existing_doc["knowledge_deleted"]
            and existing_doc["learned_knowledge_active"]
        ):
            store.record_audit(
                user_id, "document_replace_unchanged", "skipped_duplicate",
                datasource_id=datasource_id, document_id=replace_document_id,
                details={"filename": parsed["original_filename"], "file_hash": parsed["file_hash"][:16]},
            )
            return {
                "document": existing_doc,
                "active_knowledge": store.datasource_knowledge_summary(user_id, datasource_id),
                "unchanged": True,
                "rejected": False,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            }
    else:
        dup = store.find_document_by_hash(user_id, datasource_id, parsed["file_hash"])
        if dup and dup["learned_knowledge_active"]:
            store.record_audit(
                user_id, "document_upload_duplicate", "skipped_duplicate",
                datasource_id=datasource_id, document_id=dup["id"],
                details={"filename": parsed["original_filename"], "file_hash": parsed["file_hash"][:16]},
            )
            return {
                "document": dup,
                "active_knowledge": store.datasource_knowledge_summary(user_id, datasource_id),
                "unchanged": True,
                "rejected": False,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            }

    # 2b. Check for reusable verified extraction within the SAME org + physical DB by content hash
    #     and processing versions (NEVER by filename, NEVER across organizations).
    reusable = (
        store.find_reusable_validated_extraction(
            org_id=org_id,
            canonical_db_id=canonical_db_id,
            file_hash=parsed["file_hash"],
            schema_fingerprint=schema_fp,
            extraction_version=DOCUMENT_EXTRACTION_VERSION,
            enrichment_version=DOCUMENT_ENRICHMENT_VERSION,
        )
        if org_id and canonical_db_id
        else None
    )
    reused_enrichment = reusable is not None
    extraction_invocations = 0

    if reusable is not None:
        LOG.info(
            "document_enrichment_event %s",
            json.dumps({
                "event": "DOCUMENT_ENRICHMENT_REUSED",
                "org_id": org_id,
                "user_id": int(user_id),
                "datasource_id": str(datasource_id),
                "canonical_db_id": canonical_db_id,
                "file_hash_prefix": parsed["file_hash"][:16],
                "schema_fingerprint": schema_fp,
                "extraction_version": DOCUMENT_EXTRACTION_VERSION,
                "enrichment_version": DOCUMENT_ENRICHMENT_VERSION,
                "source_document_id": reusable["source_document_id"],
            }, sort_keys=True),
        )
        match_status = reusable["match_status"]
        match = reusable["match_report"] or {
            "match_status": match_status,
            "score": reusable["match_score"],
            "reused_from_content_hash": True,
        }
        activate_immediately = match_status == "MATCHED"
        effective_extracted = reusable["extracted"]
        verified_rels = reusable["relationships"]
        summary = {
            **(reusable["summary"] or {}),
            "extraction_version": DOCUMENT_EXTRACTION_VERSION,
            "enrichment_version": DOCUMENT_ENRICHMENT_VERSION,
            "reused_enrichment": True,
            "injection_warnings": parsed.get("injection_warnings") or [],
        }
    else:
        # 3. Extract & validate database relevance IN MEMORY before writing any file or DB record!
        extraction_invocations = 1
        extracted = extract_structured_knowledge(parsed, db_schema)
        match = validate_document_against_schema(
            parsed, extracted, db_schema, database_name=database_name, schema_name=schema_name,
        )
        match_status = match["match_status"]

        # 4. STRICT REJECTION: MISMATCHED or UNVERIFIABLE -> zero files stored, zero DB records created!
        if match_status in {"MISMATCHED", "UNVERIFIABLE"}:
            outcome = "rejected_mismatched" if match_status == "MISMATCHED" else "rejected_unverifiable"
            store.record_audit(
                user_id,
                "document_rejected",
                outcome,
                datasource_id=datasource_id,
                document_id="",
                details={
                    "filename": parsed["original_filename"],
                    "match_status": match_status,
                    "score": match["score"],
                    "matched_tables": match["signals"].get("matched_table_count", 0),
                    "total_live_tables": match["signals"].get("total_live_tables", 0),
                    "reason": REJECTED_DOC_MESSAGE,
                    "replace_attempt": bool(replace_document_id),
                },
            )
            return {
                "document": None,
                "rejected": True,
                "match_status": match_status,
                "match": {
                    "match_status": match_status,
                    "score": match["score"],
                    "coverage": match["coverage"],
                    "reason": REJECTED_DOC_MESSAGE,
                },
                "error": REJECTED_DOC_MESSAGE,
                "previous_version_preserved": bool(replace_document_id),
                "active_knowledge": store.datasource_knowledge_summary(user_id, datasource_id),
                "reused_enrichment": False,
                "extraction_invocations": extraction_invocations,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            }

        # 5. For PARTIALLY_MATCHED, restrict extracted knowledge strictly to live schema elements
        #    and DO NOT auto-activate (require explicit user confirmation).
        activate_immediately = match_status == "MATCHED"
        effective_extracted = extracted if activate_immediately else _filter_extracted_to_live_schema(extracted, db_schema)
        verified_rels = verify_documented_relationships(
            effective_extracted.get("documented_relationships") or [], db_schema, connector=connector
        )
        if not activate_immediately:
            verified_rels = [r for r in verified_rels if r.get("verification_status") != "Conflict"]

        summary = {
            "tables": len(effective_extracted.get("tables") or {}),
            "columns": len(effective_extracted.get("columns") or {}),
            "relationships": len(verified_rels),
            "verified_relationships": sum(1 for r in verified_rels if r.get("verification_status") == "Verified"),
            "relationship_conflicts": sum(1 for r in verified_rels if r.get("verification_status") == "Conflict"),
            "business_terms": len(effective_extracted.get("business_terms") or {}),
            "calculations": len(effective_extracted.get("calculations") or {}),
            "business_rules": len(effective_extracted.get("business_rules") or {}),
            "date_semantics": len(effective_extracted.get("date_semantics") or {}),
            "units_currency": len(effective_extracted.get("units_currency") or {}),
            "status_meanings": len(effective_extracted.get("status_meanings") or {}),
            "data_quality_notes": len(effective_extracted.get("data_quality_notes") or {}),
            "extraction_version": DOCUMENT_EXTRACTION_VERSION,
            "enrichment_version": DOCUMENT_ENRICHMENT_VERSION,
            "reused_enrichment": False,
            "injection_warnings": parsed.get("injection_warnings") or [],
        }

    # 6. Persist encrypted file & transactionally store version (rollback file on any DB error)
    stored_name = store.store_encrypted_file(user_id, datasource_id, raw_bytes)
    try:
        doc, active = store.save_validated_document(
            user_id,
            datasource_id,
            original_filename=parsed["original_filename"],
            stored_filename=stored_name,
            file_ext=parsed["file_ext"],
            file_size=parsed["file_size"],
            file_hash=parsed["file_hash"],
            target_fingerprint=target_fingerprint,
            schema_fingerprint=schema_fp,
            match_status=match_status,
            match_score=match["score"],
            match_report=match,
            extracted=effective_extracted,
            relationships=verified_rels,
            summary=summary,
            activate_immediately=activate_immediately,
            replace_document_id=replace_document_id,
            org_id=org_id,
            canonical_db_id=canonical_db_id,
        )
    except Exception:
        store.delete_encrypted_file(user_id, datasource_id, stored_name)
        raise

    # Clean up old replaced encrypted file only when new replacement succeeded & activated
    if replace_document_id and activate_immediately and old_stored and old_stored != stored_name:
        store.delete_encrypted_file(user_id, datasource_id, old_stored)

    store.record_audit(
        user_id,
        "document_replaced" if replace_document_id else ("document_activated" if activate_immediately else "document_partial_pending"),
        "success" if activate_immediately else "awaiting_confirmation",
        datasource_id=datasource_id,
        document_id=doc["id"],
        details={
            "filename": parsed["original_filename"],
            "version": doc["version_number"],
            "match_status": match_status,
            "knowledge_version": active["knowledge_version"] if active else 0,
            "conflicts": len(active.get("conflicts") or []) if active else 0,
            "injection_warnings": len(parsed.get("injection_warnings") or []),
        },
    )
    return {
        "document": doc,
        "match": match,
        "summary": summary,
        "rejected": False,
        "awaiting_confirmation": not activate_immediately,
        "active_knowledge": store.datasource_knowledge_summary(user_id, datasource_id),
        "conflicts": (active.get("conflicts") or []) if active else [],
        "reused_enrichment": reused_enrichment,
        "extraction_invocations": extraction_invocations,
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
    }
