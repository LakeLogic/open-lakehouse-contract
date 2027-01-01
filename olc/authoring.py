"""Mistakes the JSON Schema cannot see, each reported with the way to fix it.

``masking: scramble``, ``strategy: upsurt`` or ``range: {minimum: 0}`` are well-formed YAML in the
right place, and a runtime that meets one can only ignore it: the check never runs, or the value is
never masked. This module knows the words that mean something, so ``olc validate`` and a runtime
refuse the rest by name. One definition, no dependencies.

``authoring_errors(doc)`` takes a parsed contract and returns ``path: message`` lines.
"""

from __future__ import annotations

import json
import re
from difflib import get_close_matches
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

MASKING = ("nullify", "hash", "redact", "partial", "encrypt")
STRATEGIES = ("append", "merge", "scd2", "overwrite", "replace_partitions", "replace_keys")
PHASES = ("pre", "post")
WATERMARK_STRATEGIES = (
    "max_target",
    "pipeline_log",
    "lookback",
    "date_range",
    "manifest",
    "delta_version",
)
EXTERNAL_LOGIC_TYPES = ("python", "notebook")
SEVERITIES = ("critical", "high", "medium", "low", "error", "warning", "info")
#: Older spellings a runtime still reads. Accepted, never suggested.
_ALSO_READ = ("tokenize", "upsert", "none")

#: Column types with one meaning on every engine. ``decimal(p,s)``, ``varchar(n)`` and nested types
#: (``array<string>``, ``struct<a:int>``, ``map<string,int>``) are read by shape.
TYPES = (
    "array",
    "bigint",
    "binary",
    "bool",
    "boolean",
    "byte",
    "char",
    "date",
    "datetime",
    "decimal",
    "double",
    "float",
    "float32",
    "float64",
    "int",
    "int32",
    "int64",
    "integer",
    "json",
    "long",
    "map",
    "number",
    "numeric",
    "object",
    "real",
    "short",
    "smallint",
    "string",
    "struct",
    "text",
    "timestamp",
    "timestamp_ntz",
    "timestamp_tz",
    "tinyint",
    "varchar",
)

_LABELS = ("name", "severity", "category", "description", "phase")
#: rule -> (needs all of, needs one of, may also have). ``a|b`` is two spellings of one key.
RULES: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...], Tuple[str, ...]]] = {
    "accepted_values": (("field|column", "values"), (), ()),
    "regex_match": (("field|column", "pattern"), (), ()),
    "range": (("field|column",), ("min", "max"), ("inclusive",)),
    "referential_integrity": (("field|column", "reference", "key"), (), ()),
    "lifecycle_window": (
        (
            "event_ts|timestamp_field",
            "event_key|field",
            "reference|dim_table",
            "reference_key|dim_key",
        ),
        (),
        ("start_field", "end_field", "end_default"),
    ),
    "null_ratio": (("field|column", "max|threshold"), (), ()),
    "row_count_between": ((), ("min", "max"), ()),
}
#: Words people reach for that no spelling check would connect.
_MEANT = {
    "minimum": "min",
    "maximum": "max",
    "min_value": "min",
    "max_value": "max",
    "min_rows": "min",
    "max_rows": "max",
    "regex": "pattern",
    "allowed": "values",
    "allowed_values": "values",
    "contract": "reference",
    "table": "reference",
    "ratio": "max",
    "upsert": "merge",
    "scd1": "merge",
    "scd_type_2": "scd2",
    "replace": "overwrite",
    "full": "overwrite",
    "insert_overwrite": "replace_partitions",
    "overwrite_partition": "replace_partitions",
    "overwrite_partitions": "replace_partitions",
    "delete_insert": "replace_keys",
    "delete+insert": "replace_keys",
    "money": "decimal(18,2)",
    "currency": "decimal(18,2)",
    "before": "pre",
    "after": "post",
    "mask": "redact",
    "sha256": "hash",
    "drop": "nullify",
    "postgres": "database",
    "postgresql": "database",
    "mysql": "database",
    "sqlserver": "database",
    "oracle": "database",
    "file": "landing",
    "files": "landing",
    "csv": "landing",
    "kafka": "stream",
}
_DURATION = re.compile(
    r"^\d+(\.\d+)?\s*(s|sec|secs|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?|w|weeks?)?$",
    re.I,
)


def suggest(word: Any, choices: Iterable[str]) -> str:
    """`` Did you mean `x`?`` when one of ``choices`` is close to ``word``, else an empty string."""
    choices = list(choices)
    text = str(word).strip().lower()

    def known(name: Optional[str]) -> Optional[str]:
        ok = name in choices or (name and "(" in name and "string" in choices)
        return name if ok else None

    meant = text if text in choices else known(_MEANT.get(text))
    if meant is None:
        words = choices + [w for w, m in _MEANT.items() if known(m)]
        near = get_close_matches(text, words, n=1, cutoff=0.6)
        near = near or [c for c in choices if len(text) > 2 and c.startswith(text)][:1]
        meant = (near[0] if near[0] in choices else _MEANT[near[0]]) if near else None
    return f" Did you mean `{meant}`?" if meant else ""


def _one_of(value: Any, choices: Tuple[str, ...], where: str) -> Optional[str]:
    if value is None or str(value).strip().lower() in choices + _ALSO_READ:
        return None
    return (
        f"{where}: `{value}` is not a value this key takes. Use one of: {', '.join(choices)}."
        + suggest(value, choices)
    )


def is_type(name: Any) -> bool:
    """Whether ``name`` is a column type with a defined meaning."""
    text = re.sub(r"\s+", " ", str(name or "").strip().lower())
    if text in TYPES or re.match(r"^(array|struct|map)\s*<.+>$", text):
        return True
    return bool(
        re.match(r"^(decimal|numeric|number)\s*\(\s*\d+\s*(,\s*\d+\s*)?\)$", text)
        or re.match(
            r"^(varchar|nvarchar|char|character varying|string|varbinary)\s*\(\s*(\d+|max)\s*\)$",
            text,
        )
        or re.match(r"^(timestamp|datetime|time)\s*\(\s*\d\s*\)$", text)
    )


def _items(value: Any) -> List[Tuple[int, dict]]:
    if not isinstance(value, list):
        return []
    return [(i, v) for i, v in enumerate(value) if isinstance(v, dict)]


def _rule(kind: str, body: Any, where: str) -> List[str]:
    needs, one_of, optional = RULES[kind]
    if not isinstance(body, dict):
        return [
            f"{where}: write this as a mapping, for example "
            f"`{kind}: {{{', '.join(n.split('|')[0] + ': …' for n in needs + one_of)}}}`."
        ]
    known = [k for n in needs + one_of for k in n.split("|")] + list(optional)
    allowed = known + list(_LABELS)
    out = [
        f"{where}: `{k}` is not a key of `{kind}`, so it is ignored. "
        f"Its keys are: {', '.join(n.split('|')[0] for n in needs + one_of + optional)}."
        + suggest(k, known)
        for k in body
        if k not in allowed
    ]
    missing = [
        n.split("|")[0]
        for n in needs
        if all(body.get(k) in (None, "", []) for k in n.split("|"))
    ]
    if missing:
        out.append(
            f"{where}: `{kind}` needs {', '.join(f'`{m}`' for m in missing)}. Without it nothing is checked."
        )
    if one_of and all(body.get(k) is None for k in one_of):
        out.append(
            f"{where}: `{kind}` needs {' or '.join(f'`{k}`' for k in one_of)}. Without one nothing is checked."
        )
    return out


def right_place(where: str, key: str) -> str:
    """Where a key that is real, but not here, belongs."""
    if where in ("", "<root>") and key == "retention":
        return (
            " Name the column that identifies the person in `compliance.erasure.subject_id_column`,"
            " and how long to keep the data in `compliance.retention.period`."
        )
    if where == "source.options" and key not in ("multiLine", "sep", "separator"):
        return (
            " Your engine's own reader settings go under `source.options.engine_options`;"
            " `lakelogic migrate-options` moves them."
        )
    return ""


@lru_cache(maxsize=1)
def _schema() -> dict:
    here = Path(__file__).resolve().parent
    for folder in (here / "_bundled" / "schema", here.parent / "schema"):
        path = folder / "open-lakehouse-contract.schema.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    return {}


def _ignored_keys(
    value: Any, schema: Any, where: str, out: List[str], closed: bool = False
) -> None:
    """Keys in an object whose schema neither lists them nor says anything about other keys: they
    pass the schema and are then dropped. (``additionalProperties: false`` is the schema's own
    error; ``true`` means the object is open.)"""
    defs = _schema().get("$defs", {})
    while isinstance(schema, dict) and "$ref" in schema:
        schema = defs.get(schema["$ref"].split("/")[-1], {})
    if not isinstance(schema, dict):
        return
    branches = schema.get("anyOf") or schema.get("oneOf")
    if branches:
        fits = []
        for b in branches:
            while "$ref" in b:
                b = defs.get(b["$ref"].split("/")[-1], {})
            kind = "object" if "properties" in b else b.get("type")
            if kind == {dict: "object", list: "array"}.get(type(value)):
                fits.append(b)
        if fits:
            keys = set(value) if isinstance(value, dict) else set()
            best = max(
                fits,
                key=lambda b: (
                    len(keys & set(b.get("properties", ()))),
                    -len(b.get("properties", ())),
                ),
            )
            _ignored_keys(value, best, where, out, closed)
        return
    if isinstance(value, dict):
        known = schema.get("properties")
        other = schema.get("additionalProperties")
        for key, item in value.items():
            path = f"{where}.{key}" if where else str(key)
            if known and key in known:
                _ignored_keys(item, known[key], path, out, closed)
            elif isinstance(other, dict):
                _ignored_keys(item, other, path, out, closed)
            elif (
                isinstance(key, str)
                and not key.startswith("_")  # a runtime's own bookkeeping
                and known
                and (other is None or (closed and other is False))
            ):
                out.append(
                    f"{where or '<root>'}: `{key}` is not a key here, so it is ignored."
                    + (
                        right_place(where, key)
                        or suggest(key, known)
                        or (f" Keys: {', '.join(known)}." if len(known) <= 12 else "")
                    )
                )
    elif isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            _ignored_keys(item, schema["items"], f"{where}[{i}]", out, closed)


def authoring_errors(doc: Any, closed: bool = False) -> List[str]:
    """Every setting in ``doc`` (a parsed contract) that a runtime would ignore or misread.

    ``closed`` adds the keys the schema itself refuses, for a caller that does not run the schema."""
    if not isinstance(doc, dict):
        return []
    out: List[Optional[str]] = []
    _ignored_keys(doc, _schema(), "", out, closed)
    model = doc.get("model")
    for i, f in _items(model.get("fields") if isinstance(model, dict) else None):
        where = f"model.fields[{i}] ({f.get('name', '?')})"
        if f.get("type") is not None and not is_type(f["type"]):
            out.append(
                f"{where}.type: `{f['type']}` is not a known type, so the column would be kept as text."
                + suggest(f["type"], TYPES)
            )
        out.append(_one_of(f.get("masking"), MASKING, f"{where}.masking"))
        if f.get("masking") and not (
            f.get("pii") or f.get("phi") or f.get("sensitive")
        ):
            out.append(
                f"{where}.masking: nothing is masked until the field says why it is private. "
                "Add `pii: true`, `phi: true` or `sensitive: true`."
            )
    quality = doc.get("quality")
    if isinstance(quality, dict):
        for group in ("row_rules", "dataset_rules"):
            for i, rule in _items(quality.get(group)):
                where = f"quality.{group}[{i}]"
                out.append(
                    _one_of(rule.get("severity"), SEVERITIES, f"{where}.severity")
                )
                out.append(_one_of(rule.get("phase"), PHASES, f"{where}.phase"))
                for kind in RULES:
                    if kind in rule:
                        out += _rule(kind, rule[kind], f"{where}.{kind}")
    mat = doc.get("materialization")
    if isinstance(mat, dict):
        out.append(_one_of(mat.get("strategy"), STRATEGIES, "materialization.strategy"))
    source = doc.get("source")
    if isinstance(source, dict):
        out.append(
            _one_of(
                source.get("watermark_strategy"),
                WATERMARK_STRATEGIES,
                "source.watermark_strategy",
            )
        )
    for i, step in _items(doc.get("transformations")):
        out.append(_one_of(step.get("phase"), PHASES, f"transformations[{i}].phase"))
    logic = doc.get("external_logic")
    if isinstance(logic, dict):
        out.append(
            _one_of(logic.get("type"), EXTERNAL_LOGIC_TYPES, "external_logic.type")
        )
    levels = doc.get("service_levels")
    if isinstance(levels, dict):
        fresh = levels.get("freshness")
        limit = fresh.get("threshold") if isinstance(fresh, dict) else fresh
        if (
            isinstance(limit, (str, int, float))
            and not isinstance(limit, bool)
            and not _DURATION.match(str(limit).strip())
        ):
            out.append(
                f"service_levels.freshness: `{limit}` is not a length of time. Write it like `24h`, `90m` or `2d`."
            )
        rows = levels.get("row_count")
        if (
            isinstance(rows, dict)
            and rows
            and all(rows.get(k) is None for k in ("min_rows", "max_rows"))
        ):
            keys = ("min_rows", "max_rows")
            hint = next((suggest(k, keys) for k in rows if suggest(k, keys)), "")
            out.append(
                "service_levels.row_count: needs `min_rows` or `max_rows`. Without one nothing is checked."
                + hint
            )
        if isinstance(rows, dict):
            out.append(
                _one_of(
                    rows.get("check_field"),
                    ("counts_good", "counts_bad", "counts_source"),
                    "service_levels.row_count.check_field",
                )
            )
    return [e for e in out if e]
