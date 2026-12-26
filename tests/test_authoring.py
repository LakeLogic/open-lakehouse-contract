"""A setting a runtime would ignore is refused by name, with the fix."""

import pytest

from olc.authoring import RULES, TYPES, authoring_errors, is_type
from olc.validate import (
    DEFAULT_SCHEMA,
    Draft202012Validator,
    errors_for,
    load_schema,
)

VALIDATOR = Draft202012Validator(load_schema(str(DEFAULT_SCHEMA)))


def _doc(**over):
    return {
        "version": "1.0.0",
        "info": {"title": "t"},
        "model": {"fields": [{"name": "id", "type": "string"}]},
        **over,
    }


def _field(**over):
    return _doc(model={"fields": [{"name": "email", "type": "string", **over}]})


@pytest.mark.parametrize(
    "doc, says",
    [
        (_field(type="strng"), "Did you mean `string`?"),
        (_field(type="money"), "Did you mean `decimal(18,2)`?"),
        (_field(pii=True, masking="scramble"), "nullify, hash, redact"),
        (_field(masking="hash"), "Add `pii: true`"),
        (_doc(materialization={"strategy": "upsurt"}), "append, merge, scd2"),
        (_doc(materialization={"strategy": "scd1"}), "Did you mean `merge`?"),
        (
            _doc(
                source={"type": "table", "path": "x", "watermark_strategy": "lokback"}
            ),
            "`lookback`",
        ),
        (
            _doc(transformations=[{"phase": "before", "sql": "SELECT 1"}]),
            "Did you mean `pre`?",
        ),
        (
            _doc(external_logic={"type": "pyton", "path": "x.py", "engine": "polars"}),
            "Did you mean `python`?",
        ),
        (
            _doc(quality={"row_rules": [{"range": {"field": "a", "minimum": 0}}]}),
            "Did you mean `min`?",
        ),
        (
            _doc(
                quality={"row_rules": [{"regex_match": {"field": "a", "regex": "x"}}]}
            ),
            "Did you mean `pattern`?",
        ),
        (
            _doc(quality={"row_rules": [{"accepted_values": {"status": ["a"]}}]}),
            "needs `field`, `values`",
        ),
        (
            _doc(
                quality={
                    "dataset_rules": [{"null_ratio": {"field": "a", "maximum": 0.1}}]
                }
            ),
            "Did you mean `max`?",
        ),
        (
            _doc(quality={"dataset_rules": [{"row_count_between": {"minimum": 1}}]}),
            "needs `min` or `max`",
        ),
        (
            _doc(transformations=[{"split": {"field": "tag", "seperator": "|"}}]),
            "`seperator` is not a key here",
        ),
        (_doc(service_levels={"freshness": "banana"}), "not a length of time"),
        (
            _doc(
                service_levels={
                    "row_count": {"min_rows": 1, "check_field": "order_date"}
                }
            ),
            "check_field",
        ),
        (_doc(service_levels={"row_count": {"min": 5}}), "Did you mean `min_rows`?"),
    ],
)
def test_an_ignored_setting_is_refused_with_its_fix(doc, says):
    found = "\n".join(errors_for(doc, VALIDATOR))
    assert says in found, found


@pytest.mark.parametrize(
    "doc, says",
    [
        (_doc(materialisation={}), "Did you mean `materialization`?"),
        (
            _doc(source={"type": "landing", "path": "x", "watermark_column": "u"}),
            "Did you mean `watermark_field`?",
        ),
        (_doc(source={"type": "postgres", "path": "x"}), "Did you mean `database`?"),
        (
            _doc(transformations=[{"lookup": {"table": "x", "on": "id"}}]),
            "`reference` is required and missing",
        ),
    ],
)
def test_a_schema_error_names_the_key(doc, says):
    found = "\n".join(errors_for(doc, VALIDATOR))
    assert says in found, found
    assert "given schemas" not in found


@pytest.mark.parametrize(
    "doc",
    [
        _field(type="Decimal(18, 2)"),
        _field(type="struct<a:int,b:string>"),
        _field(pii=True, masking="HASH"),
        _field(sensitive=True, masking="partial"),
        _doc(materialization={"strategy": "scd2"}),
        _doc(
            quality={
                "row_rules": [
                    {"range": {"column": "a", "max": 5, "name": "r", "severity": "low"}}
                ]
            }
        ),
        _doc(quality={"dataset_rules": [{"null_ratio": {"field": "a", "max": 0}}]}),
        _doc(service_levels={"freshness": {"field": "ts", "threshold": "24 hours"}}),
        _doc(service_levels={"freshness": "90m", "row_count": {"min_rows": 1}}),
    ],
)
def test_what_a_runtime_reads_is_accepted(doc):
    assert authoring_errors(doc) == []


def test_every_type_is_a_type_and_nonsense_is_not():
    assert all(is_type(t) for t in TYPES)
    assert not is_type("strng") and not is_type("") and not is_type("decimal(")


def test_a_rule_written_as_text_says_what_it_needs():
    for kind in RULES:
        group = (
            "dataset_rules"
            if kind in ("null_ratio", "row_count_between")
            else "row_rules"
        )
        found = authoring_errors({"quality": {group: [{kind: "amount"}]}})
        assert found and "mapping" in found[0], kind
