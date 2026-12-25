"""Synthetic Test Data Agent — generates valid, invalid, boundary, and combinational test data.

Covers all Test Data Agent capabilities:
- Understand schema & rules (generic JSON/dict schema OR ProfilingAgent profile_report)
- Synthetic valid data (realistic, rule-compliant)
- Invalid data (negative cases breaking format, type, range, and nullability rules)
- Boundary data (min/max/empty/1-char/max_length/max_length+1/date edges)
- Combinational data (multi-field combinations across enum/boolean dimensions)
- Preserves cross-table relationships (topological FK ordering, 0 orphan rows)
- Format-preserving PII masking (name, email, phone, card, SSN)
- Deterministic reproducibility via optional seed
"""

from __future__ import annotations

import itertools
import random
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from agents.base_agent import AgentResult, AgentStatus, BaseAgent

try:
    from faker import Faker as _Faker
except ImportError:  # pragma: no cover - optional fallback for minimal environments
    _Faker = None


_FIRST_NAMES = [
    "Alex", "Priya", "Liam", "Noah", "Maya", "Sofia", "Ethan", "Zoe",
    "Arjun", "Elena", "Marcus", "Hana", "David", "Nadia", "Lucas", "Aria",
]
_LAST_NAMES = [
    "Kumar", "Patel", "Smith", "Lee", "Garcia", "Chen", "Wilson", "Brown",
    "Singh", "Kim", "Davis", "Miller", "Sharma", "Clark", "Lopez", "Hall",
]
_DOMAINS = ["example.com", "test.com", "sample.org"]
_STREETS = ["123 Main St", "456 Oak Ave", "789 Pine Rd", "42 Market Blvd", "88 Cedar Ln"]
_CITIES = ["Austin", "Seattle", "Denver", "Portland", "Chicago", "Boston"]
_STATES = ["TX", "WA", "CO", "OR", "IL", "MA"]

_PII_NAME_HINTS = ("name", "_nm", "first_name", "last_name", "full_name")
_PII_EMAIL_HINTS = ("email", "e_mail")
_PII_PHONE_HINTS = ("phone", "tel", "mobile")
_PII_CARD_HINTS = ("card", "credit_card", "cc_num", "card_number")
_PII_SSN_HINTS = ("ssn", "social_security", "tax_id")


def mask_sensitive_value(value: Any, kind: str | None = None, field_name: str = "") -> Any:
    """Apply format-preserving masking to sensitive PII values.

    Examples:
        - name:  "John Doe" -> "J*** D**"
        - email: "john.doe@example.com" -> "j***@example.com"
        - phone: "+1 415 555 2671" -> "+1 *** *** 2671"
        - card:  "4111 1111 1111 1111" -> "4111 **** **** 1111"
        - ssn:   "123-45-6789" -> "***-**-6789"
    """
    if value is None:
        return None
    text = str(value)
    if not text.strip():
        return text

    detected = (kind or detect_pii_kind(field_name) or "").lower()

    if detected == "email" and "@" in text:
        local, domain = text.split("@", 1)
        prefix = local[0] if local else "*"
        return f"{prefix}***@{domain}"

    if detected == "phone":
        digits = re.sub(r"\D", "", text)
        if len(digits) >= 4:
            last4 = digits[-4:]
            cc = "+1 " if text.strip().startswith("+1") else ""
            return f"{cc}*** *** {last4}"
        return "***"

    if detected == "card":
        digits = re.sub(r"\D", "", text)
        if len(digits) >= 8:
            return f"{digits[:4]} **** **** {digits[-4:]}"
        return "****"

    if detected == "ssn":
        digits = re.sub(r"\D", "", text)
        if len(digits) >= 4:
            return f"***-**-{digits[-4:]}"
        return "***-**-****"

    if detected == "name":
        parts = text.split()
        return " ".join(
            (p[0] + "*" * max(2, len(p) - 1)) if len(p) > 1 else "*"
            for p in parts
        )

    # Generic fallback preserving length loosely
    if len(text) <= 2:
        return "**"
    return f"{text[0]}{'*' * min(len(text) - 1, 6)}"


def detect_pii_kind(field_name: str) -> str | None:
    """Infer sensitive PII kind from field name."""
    name = field_name.lower()
    if any(h in name for h in _PII_EMAIL_HINTS):
        return "email"
    if any(h in name for h in _PII_CARD_HINTS):
        return "card"
    if any(h in name for h in _PII_SSN_HINTS):
        return "ssn"
    if any(h in name for h in _PII_PHONE_HINTS):
        return "phone"
    if any(h in name for h in _PII_NAME_HINTS):
        return "name"
    return None


@dataclass
class _FieldSpec:
    name: str
    data_type: str = "string"
    nullable: bool = True
    primary_key: bool = False
    foreign_key: str | None = None  # "parent_table.parent_column"
    min_value: float | None = None
    max_value: float | None = None
    min_length: int | None = None
    max_length: int | None = None
    enum: list[Any] | None = None
    pii: str | None = None
    fmt: str | None = None
    prefix: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def _normalize_schema(schema: dict[str, Any]) -> dict[str, list[_FieldSpec]]:
    """Convert user schema dict into normalized table -> [_FieldSpec] mapping."""
    tables: dict[str, list[_FieldSpec]] = {}
    for table_name, table_def in schema.items():
        fields_raw = table_def.get("fields", table_def) if isinstance(table_def, dict) else table_def
        specs: list[_FieldSpec] = []
        if isinstance(fields_raw, dict):
            for fname, fmeta in fields_raw.items():
                meta = fmeta if isinstance(fmeta, dict) else {"type": str(fmeta)}
                specs.append(_build_field_spec(fname, meta))
        elif isinstance(fields_raw, list):
            for fmeta in fields_raw:
                if isinstance(fmeta, dict) and fmeta.get("name"):
                    specs.append(_build_field_spec(fmeta["name"], fmeta))
        tables[table_name] = specs
    return tables


def _build_field_spec(name: str, meta: dict[str, Any]) -> _FieldSpec:
    raw_type = str(meta.get("type", "string")).lower()
    if raw_type in ("int", "integer", "bigint", "smallint"):
        dtype = "integer"
    elif raw_type in ("float", "double", "decimal", "number", "numeric"):
        dtype = "float"
    elif raw_type in ("bool", "boolean"):
        dtype = "boolean"
    elif raw_type in ("date", "datetime", "timestamp"):
        dtype = "date"
    else:
        dtype = "string"

    fmt = meta.get("format")
    pii = meta.get("pii")
    if pii is True:
        pii = detect_pii_kind(name) or "generic"
    elif pii is False:
        pii = None
    elif pii is None:
        pii = detect_pii_kind(name)

    if not fmt and pii in ("email", "phone", "ssn", "card", "name"):
        fmt = pii
    if not fmt and "address" in name.lower():
        fmt = "address"
    if not fmt and "city" in name.lower():
        fmt = "city"
    if not fmt and "state" in name.lower():
        fmt = "state"

    return _FieldSpec(
        name=name,
        data_type=dtype,
        nullable=bool(meta.get("nullable", not meta.get("required", False))),
        primary_key=bool(meta.get("primary_key", False)),
        foreign_key=meta.get("foreign_key"),
        min_value=meta.get("min"),
        max_value=meta.get("max"),
        min_length=meta.get("min_length"),
        max_length=meta.get("max_length"),
        enum=list(meta["enum"]) if meta.get("enum") else None,
        pii=pii,
        fmt=fmt,
        prefix=str(meta.get("prefix", "")),
        raw=meta,
    )


def schema_from_profile_report(profile_report: dict[str, Any]) -> dict[str, Any]:
    """Convert a ProfilingAgent profile_report into a SyntheticDataAgent schema dict."""
    table_profiles = profile_report.get("table_profiles", {})
    relationships = profile_report.get("relationships", [])

    fk_map: dict[tuple[str, str], str] = {}
    for rel in relationships:
        child = rel.get("to_table") or rel.get("child_table")
        child_col = rel.get("to_column") or rel.get("column") or rel.get("join_key")
        parent = rel.get("from_table") or rel.get("parent_table")
        parent_col = rel.get("from_column") or rel.get("column") or rel.get("join_key")
        if child and child_col and parent and parent_col and child != parent:
            fk_map[(child.upper(), child_col.lower())] = f"{parent}.{parent_col}"

    schema: dict[str, Any] = {}
    for table_name, prof in table_profiles.items():
        fields: dict[str, Any] = {}
        pk_cols = {c.lower() for c in prof.get("primary_index", {}).get("columns", [])}
        pii_names = {p["name"].lower(): p.get("pii_type") for p in prof.get("pii_fields", [])}
        for f in prof.get("fields", []):
            fname = f["name"]
            raw_t = str(f.get("teradata_type") or f.get("type") or "string").lower()
            if any(k in raw_t for k in ("int", "bigint", "byteint", "smallint")):
                ftype = "integer"
            elif any(k in raw_t for k in ("decimal", "float", "numeric", "double")):
                ftype = "float"
            elif "date" in raw_t or "time" in raw_t:
                ftype = "date"
            else:
                ftype = "string"

            meta: dict[str, Any] = {
                "type": ftype,
                "nullable": bool(f.get("nullable", True)),
                "primary_key": fname.lower() in pk_cols,
            }
            if f.get("max_length"):
                meta["max_length"] = int(f["max_length"])
            fk = fk_map.get((table_name.upper(), fname.lower()))
            if fk:
                meta["foreign_key"] = fk
            if fname.lower() in pii_names:
                meta["pii"] = True
            fields[fname] = meta
        schema[table_name] = {"fields": fields}
    return schema


def _topological_order(tables: dict[str, list[_FieldSpec]]) -> list[str]:
    """Order tables so parent tables (referenced by foreign_key) come before children."""
    in_degree: dict[str, int] = {t: 0 for t in tables}
    children: dict[str, list[str]] = defaultdict(list)

    for table_name, specs in tables.items():
        seen_parents: set[str] = set()
        for spec in specs:
            if spec.foreign_key and "." in spec.foreign_key:
                parent_table = spec.foreign_key.split(".", 1)[0]
                if parent_table in tables and parent_table != table_name and parent_table not in seen_parents:
                    children[parent_table].append(table_name)
                    in_degree[table_name] += 1
                    seen_parents.add(parent_table)

    queue = deque([t for t, deg in in_degree.items() if deg == 0])
    order: list[str] = []
    while queue:
        current = queue.popleft()
        order.append(current)
        for child in children[current]:
            in_degree[child] -= 1
            if in_degree[child] == 0:
                queue.append(child)

    # Append any cyclic leftovers safely
    for t in tables:
        if t not in order:
            order.append(t)
    return order


class SyntheticDataAgent(BaseAgent):
    """Generates valid, invalid, boundary, and combinational synthetic test data with PII masking."""

    def __init__(self, seed: int | None = None):
        super().__init__("Synthetic Test Data Agent")
        self._default_seed = seed

    def execute(self, context: dict) -> AgentResult:
        """Execute synthetic data generation.

        Expected context keys:
            - schema: dict mapping table_name -> {"fields": {...}} (optional if profile_report provided)
            - profile_report: ProfilingAgent output (used if schema omitted)
            - record_count: int valid rows per table (default 10)
            - include_valid: bool (default True)
            - include_invalid: bool (default True)
            - include_boundary: bool (default True)
            - include_combinational: bool (default True)
            - mask_pii: bool (default True)
            - max_combinations: int (default 50)
            - seed: int | None (optional deterministic seed)
        """
        raw_schema = context.get("schema")
        if not raw_schema and context.get("profile_report"):
            raw_schema = schema_from_profile_report(context["profile_report"])

        if not raw_schema:
            return AgentResult(
                agent_name=self.name,
                status=AgentStatus.FAILED,
                errors=["No schema or profile_report provided for synthetic data generation"],
                summary="Synthetic generation failed — no schema provided",
            )

        record_count = max(1, min(int(context.get("record_count", 10)), 10000))
        include_valid = bool(context.get("include_valid", True))
        include_invalid = bool(context.get("include_invalid", True))
        include_boundary = bool(context.get("include_boundary", True))
        include_combinational = bool(context.get("include_combinational", True))
        mask_pii = bool(context.get("mask_pii", True))
        max_combinations = max(1, min(int(context.get("max_combinations", 50)), 500))
        seed = context.get("seed", self._default_seed)

        rng = random.Random(seed)
        faker = _Faker() if _Faker is not None else None
        if faker is not None and seed is not None:
            faker.seed_instance(seed)

        tables = _normalize_schema(raw_schema)
        order = _topological_order(tables)

        valid_data: dict[str, dict[str, Any]] = {}
        invalid_data: dict[str, list[dict[str, Any]]] = {}
        boundary_data: dict[str, list[dict[str, Any]]] = {}
        combinational_data: dict[str, list[dict[str, Any]]] = {}
        pk_pool: dict[tuple[str, str], list[Any]] = defaultdict(list)

        masked_fields_count = 0
        total_valid_rows = 0
        total_invalid_rows = 0
        total_boundary_rows = 0
        total_combinational_rows = 0

        for table_name in order:
            specs = tables[table_name]
            columns = [s.name for s in specs]

            # 1. Valid synthetic rows (preserving FK relationships)
            rows_valid: list[dict[str, Any]] = []
            if include_valid:
                for idx in range(record_count):
                    row: dict[str, Any] = {}
                    for spec in specs:
                        if spec.foreign_key and "." in spec.foreign_key:
                            p_table, p_col = spec.foreign_key.split(".", 1)
                            pool = pk_pool.get((p_table, p_col), [])
                            val = pool[idx % len(pool)] if pool else self._gen_valid_value(spec, idx, rng, faker)
                        else:
                            val = self._gen_valid_value(spec, idx, rng, faker)

                        if spec.primary_key:
                            pk_pool[(table_name, spec.name)].append(val)

                        if mask_pii and spec.pii and not spec.primary_key and not spec.foreign_key:
                            val = mask_sensitive_value(val, kind=spec.pii, field_name=spec.name)
                            masked_fields_count += 1

                        row[spec.name] = val
                    rows_valid.append(row)

            valid_data[table_name] = {
                "columns": columns,
                "row_count": len(rows_valid),
                "data": rows_valid,
            }
            total_valid_rows += len(rows_valid)

            # 2. Invalid data (negative test cases)
            rows_invalid: list[dict[str, Any]] = []
            if include_invalid:
                base_row = rows_valid[0].copy() if rows_valid else {
                    s.name: self._gen_valid_value(s, 0, rng, faker) for s in specs
                }
                for spec in specs:
                    for reason, bad_val in self._gen_invalid_values(spec):
                        bad_row = base_row.copy()
                        bad_row[spec.name] = bad_val
                        rows_invalid.append({
                            "field": spec.name,
                            "reason": reason,
                            "record": bad_row,
                        })
            invalid_data[table_name] = rows_invalid
            total_invalid_rows += len(rows_invalid)

            # 3. Boundary data (edge cases)
            rows_boundary: list[dict[str, Any]] = []
            if include_boundary:
                base_row = rows_valid[0].copy() if rows_valid else {
                    s.name: self._gen_valid_value(s, 0, rng, faker) for s in specs
                }
                for spec in specs:
                    for label, b_val in self._gen_boundary_values(spec):
                        b_row = base_row.copy()
                        b_row[spec.name] = b_val
                        rows_boundary.append({
                            "field": spec.name,
                            "boundary": label,
                            "value": b_val,
                            "record": b_row,
                        })
            boundary_data[table_name] = rows_boundary
            total_boundary_rows += len(rows_boundary)

            # 4. Combinational data (cartesian across enum/boolean fields)
            rows_combo: list[dict[str, Any]] = []
            if include_combinational:
                rows_combo = self._gen_combinational_rows(specs, max_combinations)
            combinational_data[table_name] = rows_combo
            total_combinational_rows += len(rows_combo)

        integrity_report = self._validate_relationships(valid_data, tables)

        result_data = {
            "generation_order": order,
            "mask_pii": mask_pii,
            "seed": seed,
            "valid_data": valid_data,
            "invalid_data": invalid_data,
            "boundary_data": boundary_data,
            "combinational_data": combinational_data,
            "integrity_report": integrity_report,
            "summary": {
                "tables": len(tables),
                "valid_rows": total_valid_rows,
                "invalid_cases": total_invalid_rows,
                "boundary_cases": total_boundary_rows,
                "combinational_cases": total_combinational_rows,
                "pii_values_masked": masked_fields_count,
                "referential_integrity": integrity_report["status"],
            },
        }

        return AgentResult(
            agent_name=self.name,
            status=AgentStatus.COMPLETED,
            data=result_data,
            summary=(
                f"Generated {total_valid_rows} valid, {total_invalid_rows} invalid, "
                f"{total_boundary_rows} boundary, and {total_combinational_rows} combinational "
                f"test records across {len(tables)} table(s). "
                f"PII masked: {masked_fields_count} value(s). "
                f"Integrity: {integrity_report['status']}."
            ),
        )

    def _gen_valid_value(self, spec: _FieldSpec, idx: int, rng: random.Random, faker: Any) -> Any:
        if spec.enum:
            return spec.enum[idx % len(spec.enum)]

        if spec.primary_key and spec.data_type == "string":
            prefix = spec.prefix or spec.name[0].upper()
            return f"{prefix}{idx + 1:03d}"

        if spec.primary_key and spec.data_type == "integer":
            return idx + 1

        if spec.data_type == "boolean":
            return idx % 2 == 0

        if spec.data_type == "integer":
            lo = int(spec.min_value) if spec.min_value is not None else 18 if "age" in spec.name.lower() else 1
            hi = int(spec.max_value) if spec.max_value is not None else 85 if "age" in spec.name.lower() else 1000
            return rng.randint(lo, max(lo, hi))

        if spec.data_type == "float":
            lo = float(spec.min_value) if spec.min_value is not None else 1.0
            hi = float(spec.max_value) if spec.max_value is not None else 999.99
            return round(rng.uniform(lo, max(lo, hi)), 2)

        if spec.data_type == "date":
            base = date(2025, 1, 1)
            return (base + timedelta(days=idx % 364)).isoformat()

        # String formats
        fmt = (spec.fmt or "").lower()
        if fmt == "email":
            first = _FIRST_NAMES[idx % len(_FIRST_NAMES)].lower()
            last = _LAST_NAMES[idx % len(_LAST_NAMES)].lower()
            return f"{first}.{last}@{( _DOMAINS[idx % len(_DOMAINS)] )}"
        if fmt == "name":
            if faker is not None:
                return faker.name()
            return f"{_FIRST_NAMES[idx % len(_FIRST_NAMES)]} {_LAST_NAMES[idx % len(_LAST_NAMES)]}"
        if fmt == "phone":
            return f"+1 415 555 {1000 + (idx % 8999)}"
        if fmt == "card":
            return f"4111 1111 1111 {1000 + (idx % 8999)}"
        if fmt == "ssn":
            return f"{100 + (idx % 899)}-{10 + (idx % 89)}-{1000 + (idx % 8999)}"
        if fmt == "address":
            return _STREETS[idx % len(_STREETS)]
        if fmt == "city":
            return _CITIES[idx % len(_CITIES)]
        if fmt == "state":
            return _STATES[idx % len(_STATES)]

        max_len = spec.max_length or 24
        value = f"{spec.name}_{idx + 1}"
        return value[:max_len]

    def _gen_invalid_values(self, spec: _FieldSpec) -> list[tuple[str, Any]]:
        cases: list[tuple[str, Any]] = []
        if not spec.nullable:
            cases.append(("null_not_allowed", None))

        if spec.enum:
            cases.append(("invalid_enum_value", "__INVALID_ENUM__"))
            return cases

        if spec.data_type == "integer":
            lo = spec.min_value if spec.min_value is not None else 0
            cases.append(("negative_value", int(lo) - 5))
            cases.append(("wrong_type_string", "not-an-integer"))
        elif spec.data_type == "float":
            lo = spec.min_value if spec.min_value is not None else 0.0
            cases.append(("negative_amount", round(float(lo) - 10.5, 2)))
            cases.append(("wrong_type_string", "NaN_value"))
        elif spec.data_type == "boolean":
            cases.append(("invalid_boolean", "maybe"))
        elif spec.data_type == "date":
            cases.append(("invalid_date_format", "2025-13-40"))
        else:
            fmt = (spec.fmt or "").lower()
            if fmt == "email":
                cases.append(("malformed_email", "not-an-email"))
            elif fmt == "phone":
                cases.append(("malformed_phone", "abc-def-ghij"))
            elif fmt == "ssn":
                cases.append(("malformed_ssn", "000-00-0000"))
            else:
                cases.append(("special_chars_only", "!!!"))

        return cases

    def _gen_boundary_values(self, spec: _FieldSpec) -> list[tuple[str, Any]]:
        cases: list[tuple[str, Any]] = []
        if spec.data_type == "integer":
            if spec.min_value is not None or spec.max_value is not None:
                lo = int(spec.min_value) if spec.min_value is not None else 0
                hi = int(spec.max_value) if spec.max_value is not None else 100
                values = [lo - 1, lo, lo + 1, hi - 1, hi, hi + 1]
                for v in dict.fromkeys(values):
                    cases.append((f"int_{v}", v))
            elif "age" in spec.name.lower():
                for v in (0, 1, 17, 18, 120):
                    cases.append((f"age_{v}", v))
            else:
                for v in (0, 1, -1, 2147483647):
                    cases.append((f"int_{v}", v))
        elif spec.data_type == "float":
            lo = float(spec.min_value) if spec.min_value is not None else 0.0
            hi = float(spec.max_value) if spec.max_value is not None else 9999.99
            for v in (lo, 0.01, hi):
                cases.append((f"float_{v}", v))
        elif spec.data_type == "date":
            cases.extend([
                ("year_start", "2025-01-01"),
                ("year_end", "2025-12-31"),
                ("leap_day", "2024-02-29"),
            ])
        elif spec.data_type == "string" and not spec.enum:
            max_len = spec.max_length or 255
            cases.extend([
                ("empty_string", ""),
                ("single_char", "a"),
                ("max_length", "x" * max_len),
                ("over_max_length", "x" * (max_len + 1)),
            ])
        return cases

    def _gen_combinational_rows(
        self, specs: list[_FieldSpec], max_combinations: int
    ) -> list[dict[str, Any]]:
        dimensions: list[tuple[str, list[Any]]] = []
        for spec in specs:
            if spec.enum:
                dimensions.append((spec.name, spec.enum))
            elif spec.data_type == "boolean":
                dimensions.append((spec.name, [True, False]))

        if len(dimensions) < 2:
            return []

        names = [d[0] for d in dimensions]
        value_lists = [d[1] for d in dimensions]
        combos = list(itertools.islice(itertools.product(*value_lists), max_combinations))
        return [dict(zip(names, combo)) for combo in combos]

    def _validate_relationships(
        self,
        valid_data: dict[str, dict[str, Any]],
        tables: dict[str, list[_FieldSpec]],
    ) -> dict[str, Any]:
        orphan_checks: list[dict[str, Any]] = []
        total_orphans = 0
        for table_name, specs in tables.items():
            child_rows = valid_data.get(table_name, {}).get("data", [])
            for spec in specs:
                if not spec.foreign_key or "." not in spec.foreign_key:
                    continue
                p_table, p_col = spec.foreign_key.split(".", 1)
                parent_rows = valid_data.get(p_table, {}).get("data", [])
                if not parent_rows:
                    continue
                parent_keys = {r.get(p_col) for r in parent_rows}
                orphans = sum(
                    1 for r in child_rows
                    if r.get(spec.name) is not None and r.get(spec.name) not in parent_keys
                )
                total_orphans += orphans
                orphan_checks.append({
                    "child_table": table_name,
                    "child_column": spec.name,
                    "parent_table": p_table,
                    "parent_column": p_col,
                    "orphans": orphans,
                    "passed": orphans == 0,
                })
        return {
            "status": "PASSED" if total_orphans == 0 else "FAILED",
            "total_orphans": total_orphans,
            "checks": orphan_checks,
        }
