"""Many loads, one answer: what a table holds after a STORY of loads, on every engine.

The case corpus checks one run. The faults that lost and doubled customers' rows (2026-12-25) only
showed over several: old history first, then a new day, the same run again, a late row, a past day
run again, a column that appears. Each story here is those loads in order, with the rows the table
must hold after each step. The same story runs on Polars, DuckDB and Spark.

This file stands alone on purpose (standard library, the runtime and the engine only), so a Fabric
or Databricks notebook can run it as it is: ``run_story(STORIES[name], Place("spark", root, spark))``.

A story is a contract plus steps:
  ("put", rows, ddl, mode)   write the source: ``append`` or ``overwrite``
  ("run", options, rows)     one pipeline run, then the rows the table must hold
  ("crash", options, rows)   a run that dies before it writes
  ("refuse", options, rows)  a run that must fail, and leave the table as it was
  ("contract", patch)        the contract changes between two loads
"""

from __future__ import annotations

import copy
import os
import re
import shutil
from datetime import date, datetime, timedelta, timezone

D = lambda day, month=12, year=2026: date(year, month, day)  # noqa: E731
T = lambda text: datetime.fromisoformat(text)  # noqa: E731
NOW = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _text(v):
    if isinstance(v, datetime):
        if v.tzinfo is not None:
            v = v.astimezone(timezone.utc).replace(tzinfo=None)
        v = v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    if v is None or v != v:
        return None
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+", v):
        return v.rstrip("0")
    if isinstance(v, str) and v in ("true", "false"):
        return v.capitalize()
    # Spark hands numbers back as text: 5.0 and 5 are one value.
    number = (
        v
        if isinstance(v, float)
        else float(v)
        if isinstance(v, str) and re.fullmatch(r"-?\d+\.\d+", v)
        else None
    )
    return str(int(number)) if number is not None and number.is_integer() else str(v)


def _sql(v):
    if v is None or isinstance(v, (int, float)):
        return "NULL" if v is None else str(v)
    return "'" + str(v).replace("'", "\\'") + "'"


def normal(rows):
    return sorted(([_text(v) for v in r] for r in rows), key=str)


class Place:
    """Where a story's source and target live, and how to write and read them without the runtime."""

    def __init__(self, engine, root, spark=None, tables=False):
        self.engine, self.root, self.spark, self.tables = (
            engine,
            str(root).replace("\\", "/"),
            spark,
            tables,
        )

    def ref(self, name):
        return f"table:{self.root}_{name}" if self.tables else f"{self.root}/{name}"

    def put(self, name, rows, ddl, mode):
        if self.spark is not None:
            # SQL, not Python rows: no Python worker to start, which is slow and unreliable on Windows.
            cols = [c.split() for c in ddl.split(", ")]
            picked = ", ".join(
                f"CAST(c{i} AS {t}) AS {c}" for i, (c, t) in enumerate(cols)
            )
            values = ", ".join(
                "(" + ", ".join(_sql(v) for v in row) + ")"
                for row in rows or [[None] * len(cols)]
            )
            names = ", ".join(f"c{i}" for i in range(len(cols)))
            sql = f"SELECT {picked} FROM VALUES {values} AS t({names})" + (
                "" if rows else " WHERE 1 = 0"
            )
            w = (
                self.spark.sql(sql)
                .write.format("delta")
                .mode(mode)
                .option(
                    "mergeSchema" if mode == "append" else "overwriteSchema", "true"
                )
            )
            return (
                w.saveAsTable(self.ref(name)[6:])
                if self.tables
                else w.save(self.ref(name))
            )
        import pyarrow as pa
        from deltalake import write_deltalake

        types = {
            "date": pa.date32(),
            "string": pa.string(),
            "double": pa.float64(),
            "long": pa.int64(),
            "int": pa.int32(),
            "timestamp": pa.timestamp("us", "UTC"),
            "timestamp_ntz": pa.timestamp("us"),
        }
        cols = [c.split() for c in ddl.split(", ")]
        aware = (
            lambda v, t: v.replace(tzinfo=timezone.utc)
            if t == "timestamp" and v is not None and v.tzinfo is None
            else v
        )  # noqa: E731
        table = pa.table(
            {
                c: pa.array([aware(r[i], t) for r in rows], types[t])
                for i, (c, t) in enumerate(cols)
            }
        )
        write_deltalake(
            self.ref(name),
            table,
            mode=mode,
            schema_mode="merge" if mode == "append" else "overwrite",
        )

    def rows(self, name, columns):
        """The columns asked for; one the table does not have reads as ``<no column>``."""
        if self.spark is not None:
            if self.tables:
                if not self.spark.catalog.tableExists(self.ref(name)[6:]):
                    return []
                df = self.spark.table(self.ref(name)[6:])
            else:
                try:
                    df = self.spark.read.format("delta").load(self.ref(name))
                except Exception:  # noqa: BLE001 - nothing written yet
                    return []
            have = set(df.columns)
            # Times as text in UTC: collecting them goes through this machine's time zone.
            got = df.selectExpr(
                *[f"CAST({c} AS STRING) AS {c}" for c in columns if c in have]
            ).collect()
            return [
                [r[c] if c in have else "<no column>" for c in columns] for r in got
            ]
        from deltalake import DeltaTable

        if not os.path.isdir(os.path.join(self.ref(name), "_delta_log")):
            return []
        got = DeltaTable(self.ref(name)).to_pyarrow_table()
        return [
            [r[c] if c in got.column_names else "<no column>" for c in columns]
            for r in got.to_pylist()
        ]


def merge(a, b):
    out = copy.deepcopy(a)
    for k, v in b.items():
        out[k] = (
            merge(out[k], v)
            if isinstance(v, dict) and isinstance(out.get(k), dict)
            else copy.deepcopy(v)
        )
    return out


def contract_of(story, place):
    fields = lambda f: [
        {"name": k, **(v if isinstance(v, dict) else {"type": v})} for k, v in f.items()
    ]  # noqa: E731
    name = story["id"].replace("-", "_")
    doc = {
        "version": "1.0.0",
        "dataset": f"{name}_target",
        "info": {
            "title": name,
            "table_name": f"{name}_target",
            "target_layer": "silver",
        },
        "source": {
            "type": "table",
            "path": place.ref(f"{name}_source"),
            "format": "delta",
        },
        "lineage": {"enabled": False},
        "materialization": {
            "format": "delta",
            "target_path": place.ref(f"{name}_target"),
        },
        "metadata": {"run_log_dir": f"{place.root}/{name}_runs"},
    }
    if place.spark is not None and (place.tables or "://" in place.root):
        doc["metadata"] = {
            "run_log_table": f"ls_{abs(hash(place.root))}_{name}_runs"
            if not place.tables
            else f"{place.root}_{name}_runs",
            "run_log_backend": "spark",
        }
    doc = merge(doc, {k: v for k, v in story["contract"].items() if k != "fields"})
    doc["model"] = {"fields": fields(story["contract"]["fields"])}
    if doc.get("transformations"):
        doc["transformations"] = [
            {"phase": "pre", "sql": t} if isinstance(t, str) else t
            for t in doc["transformations"]
        ]
    return doc


def pipeline(place, doc, write=True, log=True, **options):
    """One run as the pipeline runner does it: read and check, write, then record the run."""
    from lakelogic import DataProcessor
    from lakelogic.core.run_log import write_run_log

    proc = DataProcessor(engine=place.engine, contract=copy.deepcopy(doc))
    result = proc.run_source(**options)
    if write:
        proc.materialize(result[0], result[1])
        if log:
            write_run_log(proc.last_report, proc.contract, engine_name=proc.engine_name)


def run_story(story, place):
    """Every step whose rows were wrong, as ``{step, want, got}``; empty when the story holds."""
    name = story["id"].replace("-", "_")
    if not place.tables and "://" not in place.root:
        shutil.rmtree(place.root, ignore_errors=True)
        os.makedirs(place.root, exist_ok=True)
    doc, columns, wrong = contract_of(story, place), story["columns"], []
    for i, step in enumerate(story["steps"], 1):
        kind = step[0]
        if kind == "put":
            place.put(f"{name}_source", *step[1:])
            continue
        if kind == "contract":
            patch = dict(step[1])
            story = {
                **story,
                "contract": merge(
                    {
                        k: v
                        for k, v in story["contract"].items()
                        if k != "fields" or "fields" not in patch
                    },
                    patch,
                ),
            }
            doc = contract_of(story, place)
            continue
        options, want, error = dict(step[1]), normal(step[2]), None
        try:
            pipeline(
                place,
                doc,
                write=kind != "crash",
                log=not options.pop("no_log", False),
                **options,
            )
        except Exception as exc:  # noqa: BLE001 - reported as the step's result
            error = f"{type(exc).__name__}: {str(exc)[:300]}"
        got = normal(place.rows(f"{name}_target", columns))
        if got != want or (kind == "refuse") != bool(error):
            wrong.append(
                {
                    "step": f"{i} {kind} {step[1] or ''}".strip(),
                    "want": want,
                    "got": got,
                    **({"error": error} if error else {}),
                    **({"refused": False} if kind == "refuse" and not error else {}),
                }
            )
    return wrong


STORIES = {}


def story(id, about, fields, columns, steps, **contract):
    STORIES[id] = {
        "id": id,
        "about": about,
        "contract": {"fields": fields, **contract},
        "columns": columns.split(),
        "steps": steps,
    }


def _by(field, **more):
    return {"load_mode": "incremental", "watermark_field": field, **more}


APPEND, MERGE, OVERWRITE = (
    {"strategy": "append"},
    {"strategy": "merge"},
    {"strategy": "overwrite"},
)
BY_DAY = {"partition_by": ["day"], "reprocess_date_column": "day"}
DAY = "day date, town string, net double"
SALES = {"day": "date", "town": "string", "net": "double"}

# ── append ───────────────────────────────────────────────────────────────────────────────────────
_1 = [(D(1, 3, 2019), "Hull", 1.0), (D(1), "Hull", 5.0)]
_2 = [(D(2), "Hull", 7.0), (D(2), "York", 1.0)]
_3 = [(D(3), "York", 4.0)]
_again = [
    (D(1, 3, 2019), "Hull", 99.0),
    (D(1), "Hull", 99.0),
    (D(2), "Hull", 9.0),
    (D(3), "York", 99.0),
]
story(
    "append-by-day",
    "Old history, a new day, the same run again, then one past day run again",
    SALES,
    "day town net",
    [
        ("put", _1, DAY, "overwrite"),
        ("run", {}, _1),
        ("put", _2, DAY, "append"),
        ("run", {}, _1 + _2),
        ("put", _3, DAY, "append"),
        ("run", {}, _1 + _2 + _3),
        ("run", {}, _1 + _2 + _3),
        ("put", _again, DAY, "overwrite"),
        (
            "run",
            {"reprocess_from": "2026-12-02", "reprocess_to": "2026-12-02"},
            _1 + [(D(2), "Hull", 9.0)] + _3,
        ),
        ("run", {}, _1 + [(D(2), "Hull", 9.0)] + _3),
    ],
    source=_by("day"),
    materialization={**APPEND, **BY_DAY},
)

story(
    "append-reprocess-two-days",
    "Two past days run again; the days either side stay",
    SALES,
    "day town net",
    [
        ("put", _1 + _2 + _3, DAY, "overwrite"),
        ("run", {}, _1 + _2 + _3),
        ("put", _again, DAY, "overwrite"),
        (
            "run",
            {"reprocess_from": "2026-12-01", "reprocess_to": "2026-12-02"},
            [_1[0], (D(1), "Hull", 99.0), (D(2), "Hull", 9.0)] + _3,
        ),
    ],
    source=_by("day"),
    materialization={**APPEND, **BY_DAY},
)

story(
    "append-reprocess-two-partition-columns",
    "A past day run again in a table split by day and town",
    SALES,
    "day town net",
    [
        ("put", _1 + _2 + _3, DAY, "overwrite"),
        ("run", {}, _1 + _2 + _3),
        (
            "put",
            [(D(2), "Hull", 9.0), (D(2), "York", 2.0), (D(3), "York", 99.0)],
            DAY,
            "overwrite",
        ),
        (
            "run",
            {"reprocess_from": "2026-12-02", "reprocess_to": "2026-12-02"},
            _1 + [(D(2), "Hull", 9.0), (D(2), "York", 2.0)] + _3,
        ),
    ],
    source=_by("day"),
    materialization={
        **APPEND,
        "partition_by": ["day", "town"],
        "reprocess_date_column": "day",
    },
)

_late = [(D(1), "Bath", 8.0)]
story(
    "append-late-row",
    "A row for a past day arrives late: a normal run leaves it, running that day again brings it",
    SALES,
    "day town net",
    [
        ("put", _1 + _2, DAY, "overwrite"),
        ("run", {}, _1 + _2),
        ("put", _late, DAY, "append"),
        ("run", {}, _1 + _2),
        (
            "run",
            {"reprocess_from": "2026-12-01", "reprocess_to": "2026-12-01"},
            _1 + _2 + _late,
        ),
    ],
    source=_by("day"),
    materialization={**APPEND, **BY_DAY},
)

EV, EVENTS = "at timestamp, n long", {"at": "timestamp", "n": "long"}
_e1 = [(T("2019-03-01 08:00:00"), 1), (T("2026-12-01 09:30:00"), 2)]
_e2 = [(T("2026-12-01 09:30:00.400000"), 3), (T("2026-12-01 09:30:07"), 4)]
story(
    "append-by-time",
    "By time: the same run twice adds nothing, and a row less than a second later is not lost",
    EVENTS,
    "at n",
    [
        ("put", _e1, EV, "overwrite"),
        ("run", {}, _e1),
        ("run", {}, _e1),
        ("put", _e2, EV, "append"),
        ("run", {}, _e1 + _e2),
        ("run", {}, _e1 + _e2),
    ],
    source=_by("at"),
    materialization=APPEND,
)

_m1 = [(T("2026-12-01 23:30:00"), 1), (T("2026-12-01 23:59:59.900000"), 2)]
_m2 = [
    (T("2026-12-02 00:00:00"), 3),
    (T("2026-12-02 23:59:59.900000"), 4),
    (T("2026-12-03 00:00:00"), 5),
]
story(
    "append-around-midnight",
    "Rows either side of midnight, then the day between run again",
    {"at": "timestamp", "n": "long", "day": "date"},
    "at n day",
    [
        ("put", _m1, EV, "overwrite"),
        ("run", {}, [(*r, r[0].date()) for r in _m1]),
        ("put", _m2, EV, "append"),
        ("run", {}, [(*r, r[0].date()) for r in _m1 + _m2]),
        ("put", [(a, n * 10) for a, n in _m1 + _m2], EV, "overwrite"),
        (
            "run",
            {"reprocess_from": "2026-12-02", "reprocess_to": "2026-12-02"},
            [(a, n * 10 if a.day == 2 else n, a.date()) for a, n in _m1 + _m2],
        ),
    ],
    source=_by("at"),
    transformations=["SELECT at, n, CAST(at AS DATE) AS day FROM source"],
    materialization={**APPEND, "partition_by": ["day"], "reprocess_date_column": "at"},
)

_n = lambda *v: [(i, "x") for i in v]  # noqa: E731
story(
    "append-by-number",
    "By a rising number: 10 comes after 9",
    {"seq": "long", "x": "string"},
    "seq x",
    [
        ("put", _n(8, 9), "seq long, x string", "overwrite"),
        ("run", {}, _n(8, 9)),
        ("put", _n(10, 11), "seq long, x string", "append"),
        ("run", {}, _n(8, 9, 10, 11)),
        ("put", _n(100), "seq long, x string", "append"),
        ("run", {}, _n(8, 9, 10, 11, 100)),
        ("run", {}, _n(8, 9, 10, 11, 100)),
    ],
    source=_by("seq"),
    materialization=APPEND,
)

_s = lambda *v: [(f"2026-12-0{d}T0{h}:00:00Z", d * 10 + h) for d, h in v]  # noqa: E731
story(
    "append-by-text-time",
    "By an ISO time held as text",
    {"at": "string", "n": "long"},
    "at n",
    [
        ("put", _s((1, 8), (1, 9)), "at string, n long", "overwrite"),
        ("run", {}, _s((1, 8), (1, 9))),
        ("run", {}, _s((1, 8), (1, 9))),
        ("put", _s((2, 1)), "at string, n long", "append"),
        ("run", {}, _s((1, 8), (1, 9), (2, 1))),
    ],
    source=_by("at"),
    materialization=APPEND,
)

_f = [(NOW - timedelta(days=5), 1), (NOW + timedelta(days=900), 2)]
_f2 = [(NOW - timedelta(days=2), 3)]
story(
    "append-future-row",
    "One row dated years ahead waits, and does not stop every later row",
    EVENTS,
    "at n",
    [
        ("put", _f, EV, "overwrite"),
        ("run", {}, _f[:1]),
        ("put", _f2, EV, "append"),
        ("run", {}, _f[:1] + _f2),
        ("run", {}, _f[:1] + _f2),
    ],
    source=_by("at"),
    materialization=APPEND,
)

story(
    "append-stopped-halfway",
    "A run dies before writing, another before recording itself; the next one finishes the job once",
    SALES,
    "day town net",
    [
        ("put", _1, DAY, "overwrite"),
        ("crash", {}, []),
        ("run", {"no_log": True}, _1),
        ("run", {}, _1),
        ("put", _2, DAY, "append"),
        ("crash", {}, _1),
        ("run", {}, _1 + _2),
    ],
    source=_by("day"),
    materialization=APPEND,
)

story(
    "append-empty-first",
    "The first load has no rows at all",
    SALES,
    "day town net",
    [
        ("put", [], DAY, "overwrite"),
        ("run", {}, []),
        ("put", _1, DAY, "append"),
        ("run", {}, _1),
        ("run", {}, _1),
    ],
    source=_by("day"),
    materialization=APPEND,
)

story(
    "append-summary-without-the-date",
    "The table does not keep the column that says what is new: never add a day twice",
    {"day": "date", "net": "double"},
    "day net",
    [
        (
            "put",
            [(T("2026-12-01 08:00:00"), 2.0), (T("2026-12-01 09:00:00"), 3.0)],
            "at timestamp, net double",
            "overwrite",
        ),
        ("run", {}, [(D(1), 5.0)]),
        ("run", {}, [(D(1), 5.0)]),
        (
            "put",
            [(T("2026-12-02 08:00:00"), 7.0)],
            "at timestamp, net double",
            "append",
        ),
        ("run", {}, [(D(1), 5.0), (D(2), 7.0)]),
    ],
    source=_by("at"),
    transformations=[
        "SELECT CAST(at AS DATE) AS day, SUM(net) AS net FROM source GROUP BY CAST(at AS DATE)"
    ],
    materialization=APPEND,
)

story(
    "append-by-run-log",
    "What is new comes from the run log",
    EVENTS,
    "at n",
    [
        ("put", _e1, EV, "overwrite"),
        ("run", {}, _e1),
        ("run", {}, _e1),
        ("put", _e2[1:], EV, "append"),
        ("run", {}, _e1 + _e2[1:]),
        ("run", {}, _e1 + _e2[1:]),
    ],
    source=_by("at", watermark_strategy="pipeline_log"),
    materialization=APPEND,
)

_w = [(D(1), "Hull", 1.0), (D(2), "Hull", 2.0), (D(3), "Hull", 3.0)]
story(
    "overwrite-date-range",
    "Only the days named are read, both ends included",
    SALES,
    "day town net",
    [("put", _w, DAY, "overwrite"), ("run", {}, _w[:2])],
    source=_by(
        "day",
        watermark_strategy="date_range",
        from_date="2026-12-01",
        to_date="2026-12-02",
    ),
    materialization=OVERWRITE,
)
_r = [
    (T("2026-12-01 00:00:00"), 1),
    (T("2026-12-02 23:59:59.900000"), 2),
    (T("2026-12-03 00:00:00"), 3),
]
story(
    "overwrite-date-range-by-time",
    "The last day named is read to its last instant",
    EVENTS,
    "at n",
    [("put", _r, EV, "overwrite"), ("run", {}, _r[:2])],
    source=_by(
        "at",
        watermark_strategy="date_range",
        from_date="2026-12-01",
        to_date="2026-12-02",
    ),
    materialization=OVERWRITE,
)

YMD = "year long, month long, day long, n long"
_y1, _y2 = [(2019, 3, 1, 1), (2025, 12, 31, 2)], [(2026, 1, 1, 3)]
story(
    "append-by-year-month-day",
    "The date is held in three columns, across a new year",
    {"year": "long", "month": "long", "day": "long", "n": "long"},
    "year month day n",
    [
        ("put", _y1, YMD, "overwrite"),
        ("run", {}, _y1),
        ("run", {}, _y1),
        ("put", _y2, YMD, "append"),
        ("run", {}, _y1 + _y2),
        ("run", {}, _y1 + _y2),
    ],
    source={
        "load_mode": "incremental",
        "watermark_date_parts": ["year", "month", "day"],
    },
    materialization=APPEND,
)

# ── merge ────────────────────────────────────────────────────────────────────────────────────────
CUST, CUSTOMER = (
    "id long, town string, at timestamp",
    {"id": "long", "town": "string", "at": "timestamp"},
)
_c = lambda i, town, day, h=8, m=12, y=2026: (i, town, datetime(y, m, day, h))  # noqa: E731
story(
    "merge-by-time",
    "Old history, a change, a new key, the same run again",
    CUSTOMER,
    "id town at",
    [
        ("put", [_c(1, "Leeds", 1, m=3, y=2019), _c(2, "York", 1)], CUST, "overwrite"),
        ("run", {}, [_c(1, "Leeds", 1, m=3, y=2019), _c(2, "York", 1)]),
        ("put", [_c(1, "Hull", 2), _c(3, "Bath", 2)], CUST, "append"),
        ("run", {}, [_c(1, "Hull", 2), _c(2, "York", 1), _c(3, "Bath", 2)]),
        ("run", {}, [_c(1, "Hull", 2), _c(2, "York", 1), _c(3, "Bath", 2)]),
    ],
    primary_key=["id"],
    source=_by("at"),
    materialization=MERGE,
)

story(
    "merge-late-row-with-lookback",
    "A rolling window picks up a row that arrived late",
    CUSTOMER,
    "id town",
    [
        (
            "put",
            [
                (1, "Leeds", NOW - timedelta(days=60)),
                (2, "York", NOW - timedelta(days=1)),
            ],
            CUST,
            "overwrite",
        ),
        ("run", {}, [(2, "York")]),
        ("put", [(3, "Bath", NOW - timedelta(days=3))], CUST, "append"),
        ("run", {}, [(2, "York"), (3, "Bath")]),
        ("run", {}, [(2, "York"), (3, "Bath")]),
    ],
    primary_key=["id"],
    source=_by("at", watermark_strategy="lookback", lookback="7d"),
    materialization=MERGE,
)

ORD, ORDER = (
    "id long, day date, net double",
    {"id": "long", "day": "date", "net": "double"},
)
story(
    "merge-key-changes-day",
    "An order moves to another day in a table split by day: still one order",
    ORDER,
    "id day net",
    [
        ("put", [(1, D(1), 5.0), (2, D(1), 6.0)], ORD, "overwrite"),
        ("run", {}, [(1, D(1), 5.0), (2, D(1), 6.0)]),
        ("put", [(1, D(3), 8.0)], ORD, "overwrite"),
        ("run", {}, [(1, D(3), 8.0), (2, D(1), 6.0)]),
    ],
    primary_key=["id"],
    materialization={**MERGE, "partition_by": ["day"]},
)

story(
    "merge-reprocess-day",
    "A past day run again changes only that day's keys",
    ORDER,
    "id day net",
    [
        ("put", [(1, D(1), 1.0), (2, D(2), 2.0), (3, D(3), 3.0)], ORD, "overwrite"),
        ("run", {}, [(1, D(1), 1.0), (2, D(2), 2.0), (3, D(3), 3.0)]),
        ("put", [(1, D(1), 99.0), (2, D(2), 20.0), (3, D(3), 99.0)], ORD, "overwrite"),
        (
            "run",
            {"reprocess_from": "2026-12-02", "reprocess_to": "2026-12-02"},
            [(1, D(1), 1.0), (2, D(2), 20.0), (3, D(3), 3.0)],
        ),
    ],
    primary_key=["id"],
    source=_by("day"),
    materialization={**MERGE, **BY_DAY},
)

OP = "id long, town string, op string, at timestamp"
_o = lambda i, town, op, day: (i, town, op, datetime(2026, 12, day, 8))  # noqa: E731
_cdc = {
    "load_mode": "cdc",
    "cdc_op_field": "op",
    "cdc_delete_values": ["D"],
    "cdc_timestamp_field": "at",
    "watermark_field": "at",
}
_ops = [
    ("put", [_o(1, "Leeds", "I", 1), _o(2, "York", "I", 1)], OP, "overwrite"),
    ("put", [_o(1, "Leeds", "D", 2), _o(3, "Bath", "I", 2)], OP, "append"),
    ("put", [_o(1, "Ripon", "I", 3)], OP, "append"),
]
_live = lambda *rows: [(*row, False) for row in rows]  # noqa: E731
story(
    "merge-deleted-at-source",
    "A delete signal flags the record as deleted; the same key can come back",
    {"id": "long", "town": "string", "op": "string", "at": "timestamp"},
    "id town _lakelogic_is_deleted",
    [
        _ops[0],
        ("run", {}, _live((1, "Leeds"), (2, "York"))),
        _ops[1],
        ("run", {}, [(1, "Leeds", True), *_live((2, "York"), (3, "Bath"))]),
        ("run", {}, [(1, "Leeds", True), *_live((2, "York"), (3, "Bath"))]),
        _ops[2],
        ("run", {}, _live((1, "Ripon"), (2, "York"), (3, "Bath"))),
    ],
    primary_key=["id"],
    source={**_cdc, "watermark_strategy": "max_target"},
    materialization=MERGE,
)

SNAP = {"id": "long", "town": "string", "gone": {"type": "boolean", "required": False}}
_snap = [
    ("put", [(i, "York") for i in range(1, 7)], "id long, town string", "overwrite"),
    ("put", [(i, "York") for i in range(1, 6)], "id long, town string", "overwrite"),
]
_keep = lambda gone=(): [(i, "York", True if i in gone else False) for i in range(1, 7)]  # noqa: E731
story(
    "merge-missing-from-full-file",
    "A key missing from a complete file is flagged, comes back when it returns, and an empty file deletes nothing",
    SNAP,
    "id town gone",
    [
        _snap[0],
        ("run", {}, _keep()),
        _snap[1],
        ("run", {}, _keep([6])),
        ("run", {}, _keep([6])),
        _snap[0],
        ("run", {}, _keep()),
        ("put", [], "id long, town string", "overwrite"),
        ("refuse", {}, _keep()),
    ],
    primary_key=["id"],
    materialization={
        **MERGE,
        "soft_delete_column": "gone",
        "deletion": {"strategy": "snapshot_reconcile"},
    },
)

# ── history (SCD Type 2) ─────────────────────────────────────────────────────────────────────────
HIST, OPEN = {"id": "long", "town": "string", "at": "date"}, "9999-12-31"
_h = lambda i, town, day: (i, town, D(day))  # noqa: E731
_scd2 = {
    "strategy": "scd2",
    "scd2": {
        "timestamp_field": "at",
        "track_columns": ["town"],
        "start_date_default": None,
    },
}
_day = "id long, town string, at date"
_v = lambda i, town, cur: (i, town, cur)  # noqa: E731
_first = [_v(1, "Leeds", True), _v(2, "York", True)]
_second = [
    _v(1, "Leeds", False),
    _v(1, "Hull", True),
    _v(2, "York", True),
    _v(3, "Bath", True),
]
story(
    "history-moves-twice",
    "Two moves, no change, a new key, an empty load and the same file again",
    HIST,
    "id town is_current",
    [
        ("put", [_h(1, "Leeds", 1), _h(2, "York", 1)], _day, "overwrite"),
        ("run", {}, _first),
        (
            "put",
            [_h(1, "Hull", 2), _h(2, "York", 2), _h(3, "Bath", 2)],
            _day,
            "overwrite",
        ),
        ("run", {}, _second),
        ("run", {}, _second),
        ("put", [], _day, "overwrite"),
        ("run", {}, _second),
        ("put", [_h(1, "Ripon", 4)], _day, "overwrite"),
        (
            "run",
            {},
            [
                _v(1, "Leeds", False),
                _v(1, "Hull", False),
                _v(1, "Ripon", True),
                _v(2, "York", True),
                _v(3, "Bath", True),
            ],
        ),
    ],
    primary_key=["id"],
    materialization=_scd2,
)

# ── overwrite ────────────────────────────────────────────────────────────────────────────────────
_o1 = [(D(1), "Hull", 1.0), (D(2), "Hull", 2.0), (D(3), "Hull", 3.0)]
story(
    "overwrite-by-day",
    "One day run again keeps the others; a full load drops a day the source no longer has",
    SALES,
    "day town net",
    [
        ("put", _o1, DAY, "overwrite"),
        ("run", {}, _o1),
        (
            "put",
            [(d, t, 99.0 if d.day != 2 else 20.0) for d, t, _ in _o1],
            DAY,
            "overwrite",
        ),
        (
            "run",
            {"reprocess_from": "2026-12-02", "reprocess_to": "2026-12-02"},
            [_o1[0], (D(2), "Hull", 20.0), _o1[2]],
        ),
        ("put", _o1[:2], DAY, "overwrite"),
        ("run", {}, _o1[:2]),
    ],
    materialization={**OVERWRITE, **BY_DAY},
)

# ── the shape changes between loads ──────────────────────────────────────────────────────────────
WIDE = "id long, town string, tier string"
_new = {
    "fields": {
        "id": "long",
        "town": "string",
        "tier": {"type": "string", "required": False},
    }
}
BASE = {"id": "long", "town": "string"}
_drift = [
    ("put", [(1, "Leeds"), (2, "York")], "id long, town string", "overwrite"),
    ("run", {}, [(1, "Leeds", "<no column>"), (2, "York", "<no column>")]),
]
for _name, _mat, _after in (
    (
        "append",
        APPEND,
        [(1, "Leeds", None), (2, "York", None), (2, "Hull", "gold"), (3, "Bath", None)],
    ),
    ("merge", MERGE, [(1, "Leeds", None), (2, "Hull", "gold"), (3, "Bath", None)]),
    ("overwrite", OVERWRITE, [(2, "Hull", "gold"), (3, "Bath", None)]),
):
    story(
        f"new-column-{_name}",
        f"The source and the contract gain a column ({_name}); older rows read it as empty",
        BASE,
        "id town tier",
        [
            *_drift,
            ("contract", _new),
            ("put", [(2, "Hull", "gold"), (3, "Bath", None)], WIDE, "overwrite"),
            ("run", {}, _after),
        ],
        primary_key=["id"],
        materialization=_mat,
    )
story(
    "new-column-history",
    "A history table gains a column",
    HIST,
    "id town is_current tier",
    [
        ("put", [_h(1, "Leeds", 1)], _day, "overwrite"),
        ("run", {}, [(1, "Leeds", True, "<no column>")]),
        (
            "contract",
            {"fields": {**HIST, "tier": {"type": "string", "required": False}}},
        ),
        ("put", [(1, "Hull", D(2), "gold")], _day + ", tier string", "overwrite"),
        ("run", {}, [(1, "Leeds", False, None), (1, "Hull", True, "gold")]),
    ],
    primary_key=["id"],
    materialization=_scd2,
)

for _name, _unknown, _tier in (
    ("dropped", "drop", ["<no column>"] * 2),
    ("kept", "allow", [None, "gold"]),
):
    story(
        f"undeclared-column-{_name}",
        f"The source gains a column the contract does not have; unknown_fields: {_unknown}",
        BASE,
        "id town tier",
        [
            _drift[0],
            ("run", {}, [(1, "Leeds", "<no column>"), (2, "York", "<no column>")]),
            ("put", [(3, "Bath", "gold")], WIDE, "overwrite"),
            (
                "run",
                {},
                [(1, "Leeds", _tier[0]), (2, "York", _tier[0]), (3, "Bath", _tier[1])],
            ),
        ],
        schema_policy={"evolution": "allow", "unknown_fields": _unknown},
        materialization=APPEND,
    )

story(
    "new-column-refused",
    "evolution: strict refuses the new column and leaves the table as it was",
    BASE,
    "id town tier",
    [
        *_drift,
        ("contract", _new),
        ("put", [(3, "Bath", "gold")], WIDE, "overwrite"),
        ("refuse", {}, _drift[1][2]),
    ],
    schema_policy={"evolution": "strict", "unknown_fields": "allow"},
    materialization=APPEND,
)

OPT = {"id": "long", "town": "string", "tier": {"type": "string", "required": False}}
for _name, _mat, _after in (
    ("append", APPEND, [(1, "Leeds", "gold"), (2, "York", None)]),
    ("merge", MERGE, [(1, "Leeds", "gold"), (2, "York", None)]),
):
    story(
        f"lost-column-{_name}",
        f"The source stops sending an optional column ({_name}); new rows read it as empty",
        OPT,
        "id town tier",
        [
            ("put", [(1, "Leeds", "gold")], WIDE, "overwrite"),
            ("run", {}, [(1, "Leeds", "gold")]),
            ("put", [(2, "York")], "id long, town string", "overwrite"),
            ("run", {}, _after),
        ],
        primary_key=["id"],
        materialization=_mat,
    )

story(
    "columns-in-another-order",
    "The source sends the same columns in another order",
    BASE,
    "id town",
    [
        _drift[0],
        ("run", {}, [(1, "Leeds"), (2, "York")]),
        ("put", [("Bath", 3)], "town string, id long", "overwrite"),
        ("run", {}, [(1, "Leeds"), (2, "York"), (3, "Bath")]),
    ],
    materialization=APPEND,
)

NET = {"id": "long", "net": "double"}
for _name, _mat in (("append", APPEND), ("merge", MERGE)):
    story(
        f"whole-numbers-then-decimals-{_name}",
        f"A number column arrives as whole numbers, then with decimals ({_name})",
        NET,
        "id net",
        [
            ("put", [(1, 5)], "id long, net long", "overwrite"),
            ("run", {}, [(1, 5.0)]),
            ("put", [(2, 5.5)], "id long, net double", "overwrite"),
            ("run", {}, [(1, 5.0), (2, 5.5)]),
        ],
        primary_key=["id"],
        materialization=_mat,
    )
    story(
        f"type-widened-{_name}",
        f"The contract widens a column to decimals ({_name}): refused, because every stored row needs rewriting",
        {"id": "long", "net": "long"},
        "id net",
        [
            ("put", [(1, 5)], "id long, net long", "overwrite"),
            ("run", {}, [(1, 5)]),
            ("contract", {"fields": NET}),
            ("put", [(2, 5.5)], "id long, net double", "overwrite"),
            ("refuse", {}, [(1, 5)]),
        ],
        primary_key=["id"],
        materialization=_mat,
    )

story(
    "text-in-a-number-column",
    "A number column starts arriving as text with one bad value: good rows load, the bad one is held",
    NET,
    "id net",
    [
        ("put", [(1, 5.0)], "id long, net double", "overwrite"),
        ("run", {}, [(1, 5.0)]),
        ("put", [(2, "7.5"), (3, "n/a")], "id long, net string", "overwrite"),
        ("run", {}, [(1, 5.0), (2, 7.5)]),
    ],
    materialization=APPEND,
)
