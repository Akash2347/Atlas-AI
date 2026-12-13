"""Typed lexical evidence and calendar normalization, never a schema/SQL planner.

Unknown roles and incomplete calendar definitions remain explicit. These facts
constrain the existing semantic model and verifier; they do not choose measures.
"""
import calendar
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import re
from zoneinfo import ZoneInfo

NUMBER = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"
_MONTH_NAMES = {name.casefold(): number for number in range(1, 13)
                for name in (calendar.month_name[number], calendar.month_abbr[number])}


def request_now():
    from agent.runtime.execution_budget import active_budget, datetime as request_clock
    budget = active_budget.get()
    return budget.reference_timestamp if budget else request_clock.now().astimezone()


def decimal_value(text):
    value = Decimal(text.replace(",", ""))
    if not value.is_finite():
        raise ValueError("A quantitative literal must be finite")
    return value


@dataclass(frozen=True)
class QuantityFact:
    role: str
    value_type: str
    value: str
    normalized_value: str
    text: str
    span: tuple[int, int]
    operator: str | None = None
    unit: str | None = None
    range_span: tuple[int, int] | None = None


@dataclass(frozen=True)
class TemporalFact:
    kind: str
    text: str
    span: tuple[int, int]
    start: str | None = None
    end: str | None = None
    lower_inclusive: bool = True
    upper_inclusive: bool = False
    unit: str | None = None
    timezone: str | None = None
    issue: str | None = None
    relative: bool = False


def shift_months(value, months):
    ordinal = value.year * 12 + value.month - 1 + months
    year, month = divmod(ordinal, 12)
    result = value.replace(year=year, month=month + 1, day=min(value.day, calendar.monthrange(year, month + 1)[1]))
    if isinstance(result, datetime) and result.tzinfo is not None:
        back = result.astimezone(timezone.utc).astimezone(result.tzinfo)
        if back.replace(tzinfo=None) != result.replace(tzinfo=None):
            raise ValueError("Calendar offset lands in a nonexistent local time; explicit boundary policy required")
    return result


def temporal_bounds(fact, dtype):
    """Normalize boundary membership to the actual source precision."""
    values = {name: fact[name] for name in ("start", "end", "lower_inclusive", "upper_inclusive")}
    if dtype != "date": return values
    if values["start"] and "T" not in values["start"] and not values["lower_inclusive"]:
        values["start"] = (date.fromisoformat(values["start"]) + timedelta(days=1)).isoformat()
        values["lower_inclusive"] = True
    for name in ("start", "end"):
        value = values[name]
        if value is None or "T" not in value: continue
        if fact["kind"] != "rolling_window":
            raise ValueError("Explicit timestamp restriction requires timestamp precision; DATE labels contain no clock time")
        parsed = datetime.fromisoformat(value)
        partial_day = parsed.time().replace(tzinfo=None) != time()
        advance = partial_day or (not values["lower_inclusive"] if name == "start" else values["upper_inclusive"])
        values[name] = (parsed.date() + timedelta(days=int(advance))).isoformat()
        values["lower_inclusive" if name == "start" else "upper_inclusive"] = name == "start"
    return values


def temporal_facts(question, *, reference=None, timezone_name=None, calendar_metadata=None):
    from agent.reasoning.question_operations import _COUNT, _selection_count
    reference = reference or request_now()
    if reference.tzinfo is None:
        raise ValueError("Temporal normalization requires an aware reference timestamp")
    if timezone_name:
        reference = reference.astimezone(ZoneInfo(timezone_name))
    facts = []
    def add(kind, match, start=None, end=None, **options):
        facts.append(TemporalFact(kind, match[0], match.span(), start.isoformat() if start is not None else None,
            end.isoformat() if end is not None else None, timezone=str(reference.tzinfo), **options))
    def free(match):
        return not any(match.start() < f.span[1] and f.span[0] < match.end() for f in facts)
    for m in re.finditer(r"\b(?:between|from)\s+(?:the\s+)?years?\s+(\d{4})\s+(?:and|to|through)\s+(\d{4})\b", question, re.I):
        if 1 <= int(m[1]) <= int(m[2]) < datetime.max.year:
            add("calendar_period", m, date(int(m[1]), 1, 1), date(int(m[2]) + 1, 1, 1), unit="year")
        else: add("unresolved", m, issue="Calendar year range is invalid or outside the supported date range")
    iso = r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?"
    for m in re.finditer(r"\b(?:between|from)\s+(" + iso + r")\s+(?:and|to|through)\s+(" + iso + r")", question, re.I):
        try:
            values = [datetime.fromisoformat(v.replace("Z", "+00:00")) if "T" in v or " " in v else date.fromisoformat(v) for v in (m[1], m[2])]
        except ValueError:
            add("unresolved", m, issue="Date range contains an invalid calendar literal"); continue
        try:
            if values[0] > values[1]:
                add("unresolved", m, issue="Date range ends before it starts"); continue
        except TypeError:
            add("unresolved", m, issue="Range endpoints require compatible temporal precision/timezone"); continue
        end = values[1] + timedelta(days=1) if type(values[1]) is date else values[1]
        add("range", m, values[0], end, upper_inclusive=isinstance(values[1], datetime))
    for m in re.finditer(r"(?<!\w)(" + iso + r")(?!\w)", question):
        if not free(m): continue
        try: value = datetime.fromisoformat(m[1].replace("Z", "+00:00")) if "T" in m[1] or " " in m[1] else date.fromisoformat(m[1])
        except ValueError:
            add("unresolved", m, issue="Invalid calendar date/time literal"); continue
        prefix = question[max(0, m.start() - 20):m.start()].casefold()
        if re.search(r"\b(?:before|prior to)\s*$", prefix): add("range", m, end=value)
        elif re.search(r"\bafter\s*$", prefix):
            add("range", m, start=value, lower_inclusive=False)
        elif re.search(r"\bsince\s*$", prefix): add("range", m, start=value)
        else: add("instant" if isinstance(value, datetime) else "calendar_day", m, value, value if isinstance(value, datetime) else value + timedelta(days=1), upper_inclusive=isinstance(value, datetime))
    for m in re.finditer(r"\b(last|past|previous|rolling|trailing)\s+(" + _COUNT + r")\s+(calendar\s+)?(years?|quarters?|months?|weeks?|days?|hours?|minutes?|seconds?)\b", question, re.I):
        if not free(m): continue
        count, unit = _selection_count(m[2]), m[4].casefold().rstrip("s")
        if count <= 0:
            add("unresolved", m, issue="Temporal window length must be positive"); continue
        if m[3]:
            end = reference.date()
            if unit in {"year", "quarter", "month"}:
                end = end.replace(day=1, month=1 if unit == "year" else (end.month - 1) // 3 * 3 + 1 if unit == "quarter" else end.month)
                start = shift_months(end, -count * {"year": 12, "quarter": 3, "month": 1}[unit])
            elif unit in {"day", "week"}: start = end - timedelta(days=count * (7 if unit == "week" else 1))
            else:
                add("unresolved", m, issue="Calendar sub-day period needs explicit boundary policy"); continue
            add("calendar_period", m, start, end, unit=unit, relative=True)
        else:
            end = reference
            try:
                start = shift_months(end, -count * {"year": 12, "quarter": 3, "month": 1}[unit]) if unit in {"year", "quarter", "month"} else (
                    (end.astimezone(timezone.utc) - timedelta(**{unit + "s": count})).astimezone(end.tzinfo))
            except (ValueError, OverflowError) as exc:
                add("unresolved", m, issue=str(exc)); continue
            add("rolling_window", m, start, end, unit=unit, relative=True)
    for m in re.finditer(r"\b(this|current|previous|last)\s+(?:calendar\s+)?(year|quarter|month|week|day)\b", question, re.I):
        if not free(m): continue
        unit, start = m[2].casefold(), reference.date()
        if unit in {"year", "quarter", "month"}:
            start = start.replace(day=1, month=1 if unit == "year" else (start.month - 1) // 3 * 3 + 1 if unit == "quarter" else start.month)
            months = {"year": 12, "quarter": 3, "month": 1}[unit]
            if m[1].casefold() in {"previous", "last"}: start = shift_months(start, -months)
            end = shift_months(start, months)
        elif unit == "day":
            if m[1].casefold() in {"previous", "last"}: start -= timedelta(days=1)
            end = start + timedelta(days=1)
        else:
            add("unresolved", m, unit=unit, issue="Calendar week requires an established week-start convention"); continue
        add("calendar_period", m, start, end, unit=unit, relative=True)
    for m in re.finditer(r"\b(today|yesterday|tomorrow|year[ -]to[ -]date|YTD)\b", question, re.I):
        if not free(m): continue
        term = m[0].casefold()
        if term in {"today", "yesterday", "tomorrow"}:
            start = reference.date() + timedelta(days={"today": 0, "yesterday": -1, "tomorrow": 1}[term])
            add("calendar_period", m, start, start + timedelta(days=1), unit="day", relative=True)
        else:
            add("range", m, reference.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0), reference, unit="year", relative=True)
    month_names = _MONTH_NAMES
    for m in re.finditer(r"\b(" + "|".join(sorted(month_names, key=len, reverse=True)) + r")\s+(\d{4})\b", question, re.I):
        if free(m):
            try:
                start = date(int(m[2]), month_names[m[1].casefold()], 1)
                add("calendar_period", m, start, shift_months(start, 1), unit="month")
            except ValueError: add("unresolved", m, issue="Calendar month is outside the supported date range")
    for m in re.finditer(r"\b(in|during|since|before|after|from)\s+(\d{4})\b", question, re.I):
        if not free(m): continue
        year, relation = int(m[2]), m[1].casefold()
        if not 1 <= year < datetime.max.year: continue
        start, end = date(year, 1, 1), date(year + 1, 1, 1)
        add("calendar_period" if relation in {"in", "during"} else "range", m,
            start if relation not in {"before", "after"} else end if relation == "after" else None,
            end if relation in {"in", "during"} else start if relation == "before" else None, unit="year")
    for m in re.finditer(r"\b(\d{1,2})(?::(\d{2}))?\s*(AM|PM)\b", question, re.I):
        if free(m):
            hour, minute = int(m[1]), int(m[2] or 0)
            if not 1 <= hour <= 12 or minute >= 60: add("unresolved", m, issue="Invalid clock time"); continue
            clock = time(hour % 12 + (12 if m[3].casefold() == "pm" else 0), minute)
            facts.append(TemporalFact("clock_time", m[0], m.span(), start=clock.isoformat(), timezone=str(reference.tzinfo)))
    for m in re.finditer(r"\b(?:after|before|at)\s+(\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(?![\d.])", question, re.I):
        if not free(m): continue
        try: clock = time.fromisoformat(m[1])
        except ValueError:
            add("unresolved", m, issue="Invalid clock time"); continue
        # Keep the span on the literal so the comparator remains in its prefix.
        facts.append(TemporalFact("clock_time", m[1], m.span(1), start=clock.isoformat(), timezone=str(reference.tzinfo)))
    fiscal = re.search(r"\bfiscal\s+(year|quarter|month)s?(?:\s+(\d{4}))?\b", question, re.I)
    if fiscal:
        settings = calendar_metadata or {}
        month, label = settings.get("fiscal_year_start_month"), settings.get("fiscal_year_label")
        if fiscal[1].lower() == "year" and type(month) is int and 1 <= month <= 12 and label in {"start", "end"}:
            if fiscal[2]:
                year = int(fiscal[2]) - (1 if label == "end" and month != 1 else 0)
            else:
                year = reference.year - (reference.month < month)
                if re.search(r"\b(?:last|previous)\s*$", question[:fiscal.start()], re.I): year -= 1
            start = date(year, month, 1)
            add("calendar_period", fiscal, start, shift_months(start, 12), unit="year", relative=not bool(fiscal[2]))
        else:
            facts.append(TemporalFact("fiscal_period", fiscal[0], fiscal.span(), issue="Fiscal boundaries and year labelling require verified calendar metadata"))
    for m in re.finditer(r"\b(?:in|during|compare|against)\s+(" + "|".join(month_names) + r")(?:\s+(\d{1,2}))?\b", question, re.I):
        if free(m): add("unresolved", m, issue="Named month/day has no established year or recurring-calendar scope")
    return tuple(sorted(facts, key=lambda fact: fact.span))


def quantity_facts(question, schema=None, *, temporal=()):
    if not re.search(r"\d", question): return ()
    from agent.reasoning.question_operations import selection_facts
    limits = {fact.count for fact in selection_facts(question, schema)}
    result = []
    for m in re.finditer(r"\bevery\s+(\d+)(?:st|nd|rd|th)\b", question, re.I):
        result.append(QuantityFact("ordinal", "integer", m[1], m[1], m[0], m.span()))
    ranges = list(re.finditer(r"\bbetween\s+(" + NUMBER + r")\s+and\s+(" + NUMBER + r")", question, re.I))
    for match in re.finditer(r"(?<![\w.])(" + NUMBER + r")(?=\b|%)(?![\w.])", question):
        if any(match.start() < fact.span[1] and fact.span[0] < match.end() for fact in temporal): continue
        value = decimal_value(match[1])
        before, after = question[max(0, match.start() - 45):match.start()], question[match.end():match.end() + 28]
        role, kind, op, unit = "unresolved", "decimal" if value != value.to_integral_value() or "." in match[1] else "integer", None, None
        if re.search(r"\b(?:id|identifier|code|model|number)\s*[=:]?\s*[\"']?$", before, re.I):
            role, kind = "identifier", "identifier"
        elif re.match(r"\s*(?:%|percent\b|percentage points?\b)", after, re.I):
            role, kind, unit = "percentile" if re.search(r"\b(?:top|bottom)\s*$", before, re.I) else "percentage", "percentage", "percentage_point" if re.match(r"\s*percentage points?", after, re.I) else "percent"
        elif re.match(r"\s*(?:decimal places?|digits?)\b", after, re.I): role = "precision"
        elif re.search(r"\b(?:offset|skip)\s*$", before, re.I): role = "offset"
        elif any(r.start(1) == match.start() or r.start(2) == match.start() for r in ranges):
            role = "threshold"
            op = "ge" if any(r.start(1) == match.start() for r in ranges) else "le"
        elif re.search(r"(?:\b(?:more than|less than|at least|at most|above|below|over|under|exactly|equal to)|[<>]=?|=)\s*$", before, re.I):
            role = "threshold"
            from agent.verification.question_constraints import COMPARISONS
            operators = [(phrase, operator) for phrase, operator in COMPARISONS.items()
                         if re.search((r"\b" if phrase[0].isalpha() else "") + re.escape(phrase) + r"\s*$", before, re.I)]
            if operators: op = max(operators, key=lambda item: len(item[0]))[1]
        elif re.search(r"\b(?:top|bottom|first|last)\s*$", before, re.I) or (value in limits and re.match(r"\s+[^?.;]+?\s+with\s+(?:the\s+)?(?:highest|lowest|most|least)\b", after, re.I)): role = "limit"
        elif re.search(r"\bevery\s*$", before, re.I): role = "group_size"
        elif re.match(r"\s*(?:hours?|minutes?|seconds?|days?|weeks?|months?|years?)\b", after, re.I):
            role, unit = "duration", re.match(r"\s*(\w+)", after)[1].lower().rstrip("s")
        elif re.search(r"[+*/=-]\s*$", before): role = "arithmetic"
        elif match[1].startswith("0") and len(match[1]) > 1 and "." not in match[1]: role, kind = "identifier", "identifier"
        elapsed_unit = re.match(r"\s*(seconds?|minutes?|hours?|days?|weeks?)\b", after, re.I)
        if elapsed_unit and role in {"duration", "threshold"}: unit = elapsed_unit[1].casefold().rstrip("s")
        normalized = str(value / 100) if kind == "percentage" and unit == "percent" else str(value)
        group = next((r.span() for r in ranges if r.start(1) == match.start() or r.start(2) == match.start()), None)
        result.append(QuantityFact(role, kind, match[1], match[1] if kind == "identifier" else normalized, match[0], match.span(), op, unit, group))
    return tuple(result)


def quantitative_context(question, schema=None, *, reference=None):
    reference = reference or request_now()
    metadata = (schema or {}).get("temporal_metadata", {})
    temporal = temporal_facts(question, reference=reference, timezone_name=metadata.get("timezone"), calendar_metadata=metadata)
    quantities = quantity_facts(question, schema, temporal=temporal)
    periods = [asdict(value) for value in temporal]
    if not periods and re.search(r"\b(?:recent|recently|soon|near future)\b", question, re.I):
        clarified = [asdict(fact) | {"origin": "clarification"}
            for text in metadata.get("clarification_texts", [])
            for fact in temporal_facts(text, reference=reference, timezone_name=metadata.get("timezone"), calendar_metadata=metadata)
            if not fact.issue]
        if clarified: periods = clarified
    for fact in periods:
        if fact["kind"] == "rolling_window": fact["date_bounds"] = temporal_bounds(fact, "date")
    return {"reference_timestamp": reference.isoformat(),
            "quantities": [asdict(value) for value in quantities], "temporal": periods}


