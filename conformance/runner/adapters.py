"""Runtime adapters: run a conformance case on a specific LakeLogic engine.

An adapter is a thin wrapper over ``lakelogic.DataProcessor`` that turns a
:class:`ConformanceCase` into a normalisable :class:`ExecutionResult`. The core
insight the harness proves: the SAME case, run through different engines, yields
the SAME normalised outcome.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from typing import Optional, Protocol

from .model import ConformanceCase, ExecutionError, ExecutionResult

_RULE_RE = re.compile(r"Rule failed:\s*(\S+)")


class ConformanceAdapter(Protocol):
    name: str
    capabilities: set[str]

    def execute(self, case: ConformanceCase) -> ExecutionResult: ...


def _model_fields(contract: dict) -> list[str]:
    fields = (contract.get("model") or {}).get("fields") or []
    return [f["name"] for f in fields if isinstance(f, dict) and "name" in f]


def _project(rows: list[dict], cols: list[str]) -> list[dict]:
    """Keep only declared model columns (drop lineage/meta like _lakelogic_*)."""
    if not cols:
        return [dict(r) for r in rows]
    return [{c: r.get(c) for c in cols if c in r} for r in rows]


def _failed_rules(bad_rows: list[dict]) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for row in bad_rows:
        errors = row.get("_lakelogic_errors") or []
        if isinstance(errors, str):
            errors = [errors]
        for err in errors:
            for match in _RULE_RE.finditer(str(err)):
                counter[match.group(1)] += 1
    return dict(counter)


class LakeLogicAdapter:
    """Shared implementation; subclasses just pick the engine + capabilities."""

    engine: str = ""
    name: str = ""
    capabilities: set[str] = set()
    # Run cases through the STRICT contract path (gate on OLCContractV1), so a case
    # whose contract isn't a valid canonical OLC contract fails instead of silently
    # slipping through the lenient runtime. The corpus is also strict-checked
    # directly (test_all_case_contracts_are_strict_valid) as a belt-and-braces guard.
    strict: bool = True

    def _make_processor(self, DataProcessor, case: ConformanceCase):
        contract = self._with_iceberg_meta(self._contract_with_references(case))
        return DataProcessor(
            engine=self.engine, contract=dict(contract), strict=self.strict
        )

    _iceberg_meta: Optional[dict] = None
    _iceberg_props: Optional[dict] = None

    def _with_iceberg_meta(self, contract: dict) -> dict:
        """The contract with this case's Iceberg catalog settings in its metadata."""
        if self._iceberg_meta:
            contract = dict(contract)
            contract["metadata"] = {
                **(contract.get("metadata") or {}),
                **self._iceberg_meta,
            }
        return contract

    def _iceberg_catalog_target(self, case: ConformanceCase) -> tuple:
        """A fresh table in a throwaway SQLite catalog that Core's pyiceberg writer loads from
        the contract's metadata. Returns ``(target, metadata)``."""
        root = Path(tempfile.mkdtemp(prefix="olc-iceberg-"))
        (root / "warehouse").mkdir()
        props = {
            "type": "sql",
            "uri": f"sqlite:///{(root / 'catalog.db').as_posix()}",
            "warehouse": (root / "warehouse").as_uri(),
            # pyiceberg's default (pyarrow) file layer cannot open a local Windows path.
            "py-io-impl": "pyiceberg.io.fsspec.FsspecFileIO",
        }
        self._iceberg_props = props
        meta = {
            "iceberg_catalog_type": "sql",
            "iceberg_catalog_uri": props["uri"],
            "iceberg_catalog_warehouse": props["warehouse"],
            "iceberg_catalog_properties": {"py-io-impl": props["py-io-impl"]},
        }
        return f"table:olc.conformance.{_table_name(case)}", meta

    def _read_any_target(self, target: str, fmt: str, cols: list[str]) -> list[dict]:
        if fmt == "iceberg":
            return _project(self._read_iceberg_catalog_table(target).to_dicts(), cols)
        return self._read_target(target, fmt, cols)

    def _read_iceberg_catalog_table(self, target: str):
        """Read back through pyiceberg directly, not through the runtime under test."""
        import polars as pl
        from pyiceberg.catalog import load_catalog

        catalog = load_catalog("olc", **self._iceberg_props)
        identifier = target[len("table:") :].split(".", 1)[1]  # drop the catalog name
        return pl.from_arrow(catalog.load_table(identifier).scan().to_arrow())

    def _contract_with_references(self, case: ConformanceCase) -> dict:
        """Materialise each link's reference data (references/<name>.jsonl -> a temp
        parquet) and point ``link.path`` at it, so join/lookup transforms have a real
        reference table to resolve against — engine-neutral (both read parquet).
        """
        contract = dict(case.contract)

        # external_logic: anchor the script path to the case dir (the runtime gets
        # a dict contract with no _base_path, so a relative path can't resolve), and
        # align the pinned engine with the engine under test — the step runs on the
        # pipeline engine, and the required `engine` field must reflect that.
        ext = contract.get("external_logic")
        if ext:
            ext = dict(ext)
            p = ext.get("path")
            if p and not Path(p).is_absolute():
                ext["path"] = str((case.directory / p).resolve())
            ext["engine"] = self.engine
            contract["external_logic"] = ext

        links = contract.get("links")
        if not links:
            return contract
        import tempfile

        import polars as pl

        ref_dir = case.directory / "references"
        resolved = []
        for link in links:
            link = dict(link)
            name = link.get("name")
            ref_jsonl = ref_dir / f"{name}.jsonl" if name else None
            if ref_jsonl and ref_jsonl.exists():
                rows = _read_jsonl(ref_jsonl)
                tmp = Path(tempfile.mkdtemp()) / f"{name}.parquet"
                pl.DataFrame(rows).write_parquet(tmp)
                link["path"] = str(tmp)
            resolved.append(link)
        contract["links"] = resolved
        return contract

    # ── frame in/out (overridden by non-polars engines like Spark) ────────────
    def _to_frame(self, rows: list[dict]):
        import polars as pl

        return pl.DataFrame(rows) if rows else pl.DataFrame()

    def _to_rows(self, frame) -> list[dict]:
        return frame.to_dicts()

    def _materialise_source(self, case: ConformanceCase) -> str:
        """Write the case input to a real file for ``input_via: source``.

        The read path is where ``source.flatten_nested`` (and anything else applied
        while loading) actually runs. ``run()`` takes an already-loaded frame and so
        skips it entirely — which is why those behaviours were untestable here.

        PARQUET IS THE DEFAULT, and was once the only option: every engine reads it
        natively, so the case measures the runtime rather than a text parser. Values are
        written as authored, so a JSON *string* column stays a string — that is the input
        flatten_nested exists for.

        THAT DISTINCTION TURNED OUT TO BE FALSE FOR JSON, which is why ``source_format``
        now exists. The parser IS the runtime: Spark read a JSON landing zone with
        ``multiLine=true`` (one row per FILE) while polars auto-detected the shape, so ten
        JSON Lines files were 200 rows on one engine and 10 on the other — same contract,
        same bytes, and the local dry run passed. A parquet-only corpus cannot see that
        class of divergence at all.

        Several files, not one, for the text formats: reading a DIRECTORY is where the
        per-file semantics of ``multiLine`` actually bite. A single file hides it.
        """
        import polars as pl

        fmt = (case.source_format or "parquet").lower()
        directory = Path(tempfile.mkdtemp())

        if fmt == "parquet":
            path = directory / "source.parquet"
            pl.DataFrame(case.input_rows).write_parquet(path)
            return str(path)

        if fmt in _FORMAT_WRITERS:
            return _FORMAT_WRITERS[fmt](list(case.input_rows), directory)

        if fmt not in ("json", "jsonl"):
            raise ValueError(f"unsupported source_format {case.source_format!r}")

        rows = list(case.input_rows)
        # Two files, so a reader that takes one value PER FILE is visibly different from one
        # that takes one per line. With a single file the two agree by accident.
        halves = [
            rows[: len(rows) // 2 or len(rows)],
            rows[len(rows) // 2 or len(rows) :],
        ]
        for i, chunk in enumerate(h for h in halves if h):
            body = (
                json.dumps(chunk)
                if fmt == "json"
                else "\n".join(json.dumps(r) for r in chunk)
            )
            (directory / f"part_{i:02d}.json").write_text(body, encoding="utf-8")
        return str(directory / "*.json")

    def execute(self, case: ConformanceCase) -> ExecutionResult:
        import polars as pl
        from lakelogic import DataProcessor

        cols = _model_fields(case.contract)
        # A source case's rows go to a FILE, never a frame: they may not fit one type per
        # column (a number column holding text is the whole point of some cases).
        input_df = None if case.reads_from_source else self._to_frame(case.input_rows)

        try:
            if case.is_materialization:
                return self._execute_materialization(
                    case, input_df, cols, pl, DataProcessor
                )
            if case.second_input_rows:
                return self._execute_two_runs(case, cols, DataProcessor)
            processor = self._make_processor(DataProcessor, case)
            if case.reads_from_source:
                good, bad = processor.run_source(self._materialise_source(case))
            else:
                good, bad = processor.run(input_df)
            good_rows = self._to_rows(good)
            bad_rows = self._to_rows(bad)
            return ExecutionResult(
                accepted=_project(good_rows, cols),
                quarantined=_project(bad_rows, cols),
                run_metadata=self._metadata(
                    processor, good_rows, bad_rows, materialized=False
                ),
            )
        except Exception as exc:  # engine-neutral surface
            return ExecutionResult(
                accepted=[],
                quarantined=[],
                run_metadata={},
                exception=ExecutionError(
                    category="execution_error",
                    code="OLC_EXECUTION_ERROR",
                    message=str(exc)[:200],
                ),
            )

    def _execute_two_runs(self, case, cols, DataProcessor) -> ExecutionResult:
        """Run the source, land a second batch of files, run again; report the SECOND run.

        One contract for both runs, with a run log in a temp directory: the run log is where
        an incremental load remembers how far it got, and a case must not need to name a path.
        """
        import time

        contract = self._contract_with_references(case)
        metadata = dict(contract.get("metadata") or {})
        metadata.setdefault("run_log_dir", tempfile.mkdtemp())
        contract["metadata"] = metadata

        path = self._materialise_source(case)
        first = DataProcessor(
            engine=self.engine, contract=dict(contract), strict=self.strict
        )
        first.run_source(path)
        # The pipeline runner writes the run log after each run; run_source alone does not.
        # Without it no watermark is saved and "incremental" re-reads everything.
        from lakelogic.core.run_log import write_run_log

        write_run_log(first.last_report, first.contract, engine_name=first.engine_name)

        time.sleep(1.1)  # file timestamps are whole seconds on some filesystems
        body = "\n".join(json.dumps(r) for r in case.second_input_rows)
        (Path(path).parent / "part_90.json").write_text(body, encoding="utf-8")

        processor = DataProcessor(
            engine=self.engine, contract=dict(contract), strict=self.strict
        )
        good, bad = processor.run_source(path)
        good_rows, bad_rows = self._to_rows(good), self._to_rows(bad)
        return ExecutionResult(
            accepted=_project(good_rows, cols),
            quarantined=_project(bad_rows, cols),
            run_metadata=self._metadata(
                processor, good_rows, bad_rows, materialized=False
            ),
        )

    def _execute_materialization(
        self, case, input_df, cols, pl, DataProcessor
    ) -> ExecutionResult:
        mat = case.materialization
        tmp = Path(tempfile.mkdtemp()) / case.id.replace(".", "_")
        target = str(tmp)
        self._iceberg_meta = None
        if mat.format == "iceberg":
            # Iceberg is a CATALOG format: the case writes a catalog table, never a path.
            target, self._iceberg_meta = self._iceberg_catalog_target(case)

        # Seed prior target state (if any) so merge/append has something to act on.
        if mat.seed:
            seed_rows = _read_jsonl(case.directory / mat.seed)
            if seed_rows:
                seeder = (
                    DataProcessor(
                        engine=self.engine,
                        contract=self._with_iceberg_meta(dict(mat.seed_contract)),
                        strict=self.strict,
                    )
                    if mat.seed_contract
                    else self._make_processor(DataProcessor, case)
                )
                seeder.run(
                    self._to_frame(seed_rows),
                    materialize=True,
                    materialize_target=target,
                )

        processor = self._make_processor(DataProcessor, case)
        good, bad = processor.run(input_df, materialize=True, materialize_target=target)
        target_rows = self._read_any_target(target, mat.format, cols)

        if mat.idempotent:
            # Re-run the identical merge; the target must not change.
            again = self._make_processor(DataProcessor, case)
            again.run(input_df, materialize=True, materialize_target=target)
            target_rows_2 = self._read_any_target(target, mat.format, cols)
            # Stash the second read so the comparator can assert stability.
            meta_extra = {"idempotent_target_rows": target_rows_2}
        else:
            meta_extra = {}

        meta = self._metadata(
            processor, self._to_rows(good), self._to_rows(bad), materialized=True
        )
        meta.update(meta_extra)
        return ExecutionResult(
            accepted=_project(self._to_rows(good), cols),
            quarantined=_project(self._to_rows(bad), cols),
            run_metadata=meta,
            target_rows=target_rows,
        )

    @staticmethod
    def _read_target(target: str, fmt: str, cols: list[str]) -> list[dict]:
        import polars as pl

        if fmt == "delta":
            from deltalake import DeltaTable

            table = pl.from_arrow(DeltaTable(target).to_pyarrow_table())
        elif fmt == "iceberg":
            table = _read_iceberg_dir(target)
        else:  # parquet / other columnar file
            table = pl.read_parquet(target)
        return _project(table.to_dicts(), cols)

    @staticmethod
    def _metadata(processor, good_rows, bad_rows, *, materialized: bool) -> dict:
        report = getattr(processor, "last_report", None) or {}
        counts = report.get("counts") or {}
        accepted = len(good_rows)
        quarantined = len(bad_rows)
        dataset_failed = [
            r.get("name")
            for r in (report.get("dataset_rules") or [])
            if isinstance(r, dict) and r.get("passed") is False
        ]
        return {
            "contract_version": report.get("contract_version"),
            "status": "completed_with_quarantine" if quarantined else "completed",
            "rows_input": counts.get(
                "source", counts.get("total", accepted + quarantined)
            ),
            "rows_accepted": accepted,
            "rows_quarantined": quarantined,
            "failed_rules": _failed_rules(bad_rows),
            "dataset_rules_failed": dataset_failed,
            "materialized": materialized,
        }


# ── one writer per file format ───────────────────────────────────────────────────────────────
# Each takes the case's rows and a fresh directory and returns the path the contract reads.
# The rows are written AS AUTHORED: a number stays a number in a typed format, which is what
# lets a case ask "the file says number, the contract says text — what happens?". Text formats
# (CSV, XML) have no types to keep, and say so by their nature.


def _halves(rows: list[dict]) -> list[list[dict]]:
    """Two files, not one: reading a DIRECTORY is where per-file behaviour shows up."""
    mid = len(rows) // 2 or len(rows)
    return [h for h in (rows[:mid], rows[mid:]) if h]


def _write_csv(rows: list[dict], directory: Path) -> str:
    import csv

    cols = list(rows[0]) if rows else []
    for i, chunk in enumerate(_halves(rows)):
        with open(
            directory / f"part_{i:02d}.csv", "w", newline="", encoding="utf-8"
        ) as fh:
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            for r in chunk:
                w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in cols})
    return str(directory / "*.csv")


def _typed_frame(rows: list[dict]):
    import polars as pl

    return pl.DataFrame(rows)


def _write_parquet_parts(rows: list[dict], directory: Path) -> str:
    schema = _typed_frame(rows).schema  # one schema for every part: the parts agree
    import polars as pl

    for i, chunk in enumerate(_halves(rows)):
        pl.DataFrame(chunk, schema=schema).write_parquet(
            directory / f"part_{i:02d}.parquet"
        )
    return str(directory / "*.parquet")


def _write_avro(rows: list[dict], directory: Path) -> str:
    path = directory / "source.avro"
    _typed_frame(rows).write_avro(path)
    return str(path)


def _write_tsv(rows: list[dict], directory: Path) -> str:
    import csv

    cols = list(rows[0]) if rows else []
    for i, chunk in enumerate(_halves(rows)):
        with open(
            directory / f"part_{i:02d}.tsv", "w", newline="", encoding="utf-8"
        ) as fh:
            w = csv.DictWriter(fh, fieldnames=cols, delimiter="\t")
            w.writeheader()
            for r in chunk:
                w.writerow({c: ("" if r.get(c) is None else r.get(c)) for c in cols})
    return str(directory / "*.tsv")


#: Every fixed-width column is this wide, so a case's contract can state its ranges
#: ([0, 8], [8, 16], …) without the harness reading the contract.
FIXED_WIDTH = 8


def _write_fixed_width(rows: list[dict], directory: Path) -> str:
    cols = list(rows[0]) if rows else []
    lines = [
        "".join(
            ("" if r.get(c) is None else str(r.get(c))).ljust(FIXED_WIDTH) for c in cols
        )
        for r in rows
    ]
    path = directory / "source.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _write_excel(rows: list[dict], directory: Path) -> str:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    cols = list(rows[0]) if rows else []
    ws.append(cols)
    for r in rows:
        ws.append([r.get(c) for c in cols])
    path = directory / "source.xlsx"
    wb.save(path)
    return str(path)


def _write_xml(rows: list[dict], directory: Path) -> str:
    from xml.sax.saxutils import escape

    body = "".join(
        "  <row>"
        + "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in r.items() if v is not None)
        + "</row>\n"
        for r in rows
    )
    path = directory / "source.xml"
    path.write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<rows>\n{body}</rows>\n',
        encoding="utf-8",
    )
    return str(path)


def _write_delta(rows: list[dict], directory: Path) -> str:
    from deltalake import write_deltalake

    path = directory / "source_delta"
    write_deltalake(str(path), _typed_frame(rows).to_arrow())
    return str(path)


def _write_iceberg(rows: list[dict], directory: Path) -> str:
    """An Iceberg table at a plain directory, written through a throwaway local catalog.

    The contract reads it by PATH (``source.type: iceberg``), with no catalog: the catalog here
    only exists to produce the table's metadata and data files.
    """
    from pyiceberg.catalog.sql import SqlCatalog

    warehouse = directory / "warehouse"
    warehouse.mkdir()
    catalog = SqlCatalog(
        "conformance",
        uri=f"sqlite:///{(directory / 'catalog.db').as_posix()}",
        warehouse=warehouse.as_uri(),
        # pyiceberg's default (pyarrow) file layer cannot open a local Windows path.
        **{"py-io-impl": "pyiceberg.io.fsspec.FsspecFileIO"},
    )
    catalog.create_namespace("conformance")
    data = _typed_frame(rows).to_arrow()
    table = catalog.create_table("conformance.source", schema=data.schema)
    table.append(data)
    from urllib.parse import urlparse
    from urllib.request import url2pathname

    # url2pathname drops the slash before a Windows drive and keeps the root slash on Linux.
    return str(Path(url2pathname(urlparse(table.location()).path)))


def _table_name(case) -> str:
    """A table name unique to this run of ``case`` (a re-run must not find the last one)."""
    import re
    import uuid

    return re.sub(r"[^a-z0-9_]", "_", case.id.lower()) + "_" + uuid.uuid4().hex[:8]


#: The Iceberg runtime for the local Spark (Spark 4.0, Scala 2.13).
ICEBERG_SPARK_RUNTIME = "org.apache.iceberg:iceberg-spark-runtime-4.0_2.13:1.10.0"


def _read_iceberg_dir(path: str):
    """An Iceberg table directory as a Polars frame, through its newest metadata file.

    Read with pyiceberg directly, not through the runtime under test. The fsspec file layer is
    used because pyiceberg's default one cannot open a local Windows path.
    """
    import re

    import polars as pl
    from pyiceberg.table import StaticTable

    meta = Path(path) / "metadata"
    hint = meta / "version-hint.text"
    chosen = None
    if hint.exists():
        v = hint.read_text(encoding="utf-8").strip()
        for name in (f"v{v}.metadata.json", f"{v}.metadata.json"):
            if (meta / name).exists():
                chosen = meta / name
    if chosen is None:
        chosen = max(
            meta.glob("*.metadata.json"),
            key=lambda f: int(m.group(1))
            if (m := re.match(r"v?(\d+)", f.name))
            else -1,
        )
    table = StaticTable.from_metadata(
        chosen.resolve().as_uri(),
        properties={"py-io-impl": "pyiceberg.io.fsspec.FsspecFileIO"},
    )
    return pl.from_arrow(table.scan().to_arrow())


_FORMAT_WRITERS = {
    "csv": _write_csv,
    "parquet_parts": _write_parquet_parts,
    "avro": _write_avro,
    "tsv": _write_tsv,
    "fixed_width": _write_fixed_width,
    "excel": _write_excel,
    "xml": _write_xml,
    "delta": _write_delta,
    "iceberg": _write_iceberg,
}


def _read_jsonl(path: Path) -> list[dict]:
    import json

    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


class DuckDBAdapter(LakeLogicAdapter):
    engine = "duckdb"
    name = "duckdb"
    capabilities = {
        "quality.row.sql",
        "quality.row.regex",
        "quality.row.not_null",
        "quality.row.range",
        "quality.row.accepted_values",
        "quality.row.referential_integrity",
        "quality.row.lifecycle_window",
        "quality.required",
        "quality.dataset.unique",
        "quality.dataset.sql",
        "quality.dataset.null_ratio",
        "quality.dataset.row_count_between",
        "schema_policy.unknown_fields",
        "quarantine.attribution",
        "transformations.pre",
        "transformations.post",
        "quality.phase",  # pre checks before post transforms, post after (lakelogic.core.rule_phases)
        "transformations.filter",
        "transformations.rename",
        "transformations.deduplicate",
        "transformations.deduplicate.blank_keys",
        "transformations.deduplicate_by_latest",  # deprecated shorthand
        "transformations.lower",
        "transformations.upper",
        "transformations.failure",
        "transformations.derive",
        "transformations.sql",
        "transformations.rollup",
        "transformations.pivot",
        "transformations.unpivot",
        "transformations.trim",
        "transformations.cast",
        "transformations.coalesce",
        "transformations.select",
        "transformations.drop",
        "transformations.map_values",
        "transformations.json_extract",
        "transformations.split",
        "transformations.date_diff",
        "transformations.bucket",
        "transformations.lookup",
        "transformations.join",
        "transformations.explode",
        "transformations.date_range_explode",
        "materialization.merge",
        "materialization.append",
        "materialization.overwrite",
        "materialization.replace_partitions",
        "materialization.replace_keys",
        "materialization.format_change",
        "schema_policy.evolution",
        "materialization.scd2",
        "external_logic.multi_frame_links",
        "external_logic.deterministic_extraction",
        "extraction.regex",
        # Nested/complex column types (struct, array) carried through the model.
        "model.nested_types",
        # Read-path JSON-string expansion (source.flatten_nested).
        "source.flatten_nested",
        # Reading a JSON source, whichever shape the files are in — one value per FILE
        # (an array) or one per LINE. An engine declaring this must return the same rows
        # for both: a landing zone's byte layout is not a property of the contract, and an
        # engine that reads one shape and silently truncates the other is not conformant.
        "source.json.shape",
        # One capability per file format a contract can name. Each case reads the SAME rows
        # through the SAME model, so a format an engine reads differently fails here.
        "source.format.csv",
        "source.format.parquet",
        "source.format.avro",
        "source.format.tsv",
        "source.format.fixed_width",
        # Load modes: what a SECOND run reads (incremental), and what a delete marker does (cdc).
        "source.load_mode.incremental",
        "source.load_mode.cdc",
        "source.format.excel",
        "source.format.xml",
        "source.format.delta",
        "source.format.iceberg",
        # A typed file read through a contract whose columns are text (a bronze contract):
        # the file's own types are converted to the contract's, not refused.
        "source.typed_file_as_text",
    }


class PolarsAdapter(LakeLogicAdapter):
    engine = "polars"
    name = "polars"
    capabilities = {
        "quality.row.sql",
        "quality.row.regex",
        "quality.row.not_null",
        "quality.row.range",
        "quality.row.accepted_values",
        "quality.row.referential_integrity",
        "quality.row.lifecycle_window",
        "quality.required",
        "quality.dataset.unique",
        "quality.dataset.sql",
        "quality.dataset.null_ratio",
        "quality.dataset.row_count_between",
        "schema_policy.unknown_fields",
        "quarantine.attribution",
        "transformations.pre",
        "transformations.post",
        "quality.phase",  # pre checks before post transforms, post after (lakelogic.core.rule_phases)
        "transformations.filter",
        "transformations.rename",
        "transformations.deduplicate",
        "transformations.deduplicate.blank_keys",
        "transformations.deduplicate_by_latest",  # deprecated shorthand
        "transformations.lower",
        "transformations.upper",
        "transformations.failure",
        "transformations.derive",
        "transformations.sql",
        "transformations.rollup",
        "transformations.pivot",
        "transformations.unpivot",
        "transformations.trim",
        "transformations.cast",
        "transformations.coalesce",
        "transformations.select",
        "transformations.drop",
        "transformations.map_values",
        "transformations.json_extract",
        "transformations.split",
        "transformations.date_diff",
        "transformations.bucket",
        "transformations.lookup",
        "transformations.join",
        "transformations.explode",
        "transformations.date_range_explode",
        "materialization.merge",
        "materialization.append",
        "materialization.overwrite",
        "materialization.replace_partitions",
        "materialization.replace_keys",
        "materialization.format_change",
        "schema_policy.evolution",
        "materialization.scd2",
        "external_logic.multi_frame_links",
        "external_logic.deterministic_extraction",
        "extraction.regex",
        # Nested/complex column types (struct, array) carried through the model.
        "model.nested_types",
        # Read-path JSON-string expansion (source.flatten_nested).
        "source.flatten_nested",
        # Reading a JSON source, whichever shape the files are in — one value per FILE
        # (an array) or one per LINE. An engine declaring this must return the same rows
        # for both: a landing zone's byte layout is not a property of the contract, and an
        # engine that reads one shape and silently truncates the other is not conformant.
        "source.json.shape",
        # One capability per file format a contract can name. Each case reads the SAME rows
        # through the SAME model, so a format an engine reads differently fails here.
        "source.format.csv",
        "source.format.parquet",
        "source.format.avro",
        "source.format.tsv",
        "source.format.fixed_width",
        # Load modes: what a SECOND run reads (incremental), and what a delete marker does (cdc).
        "source.load_mode.incremental",
        "source.load_mode.cdc",
        "source.format.excel",
        "source.format.xml",
        "source.format.delta",
        "source.format.iceberg",
        # A typed file read through a contract whose columns are text (a bronze contract):
        # the file's own types are converted to the contract's, not refused.
        "source.typed_file_as_text",
    }


class SparkAdapter(LakeLogicAdapter):
    """Optional third engine — opt in via OLC_CONFORMANCE_SPARK=1 or
    OLC_CONFORMANCE_ENGINES=...,spark (Spark's JVM startup makes it slow, so it is
    off by default). Declares the same capability set as the others so the whole
    corpus is exercised on Spark and any divergence is surfaced.
    """

    engine = "spark"
    name = "spark"
    capabilities = set(PolarsAdapter.capabilities)

    _spark = None  # cached session (JVM startup is expensive)
    _iceberg_warehouse = None

    def _make_processor(self, DataProcessor, case: ConformanceCase):
        """Start the Delta-enabled session before Core looks for one. A source case builds no
        frame, so run on its own it left Core to start a plain session that cannot read Delta."""
        self._session()
        return super()._make_processor(DataProcessor, case)

    def _iceberg_catalog_target(self, case: ConformanceCase) -> tuple:
        """Spark writes Iceberg through its session catalog `olc` (a Hadoop warehouse); the
        contract needs no catalog settings."""
        self._session()  # the warehouse is set up with the session
        return f"table:olc.conformance.{_table_name(case)}", None

    def _read_iceberg_catalog_table(self, target: str):
        """A Hadoop-catalog table is the directory <warehouse>/<namespace>/<table>."""
        namespace, table = target[len("table:") :].split(".")[1:]
        return _read_iceberg_dir(str(self._iceberg_warehouse / namespace / table))

    @classmethod
    def _session(cls):
        if cls._spark is None:
            from pyspark.sql import SparkSession

            # Give this PROCESS its own warehouse and Derby metastore.
            #
            # Without it, every local Spark session in the same working directory
            # shares ./spark-warehouse and ./metastore_db — and Derby allows a
            # single writer. Two conformance runs at once (a full sweep plus a
            # targeted -k re-run, say) then fight over the metastore and cases fail
            # for reasons that have nothing to do with the engine or the corpus.
            # That is a nasty failure to debug precisely because it looks like a
            # real regression: the cases that lose the race are the Delta ones
            # (SCD2, merge, materialisation), and they pass again in isolation.
            spark_home = Path(tempfile.mkdtemp(prefix="olc-spark-"))
            derby_home = spark_home / "derby"
            derby_home.mkdir(parents=True, exist_ok=True)

            builder = (
                SparkSession.builder.master("local[2]")
                .appName("olc-conformance")
                .config("spark.sql.warehouse.dir", str(spark_home / "warehouse"))
                .config(
                    "spark.driver.extraJavaOptions",
                    f"-Dderby.system.home={derby_home}",
                )
                # Delta extension so merge/SCD2 materialisation works (as it does on
                # a real Databricks/Delta cluster).
                # Iceberg beside Delta, so Iceberg writes are measured as Delta's are
                # (a Databricks cluster has both). Path tables use Spark's HadoopTables.
                .config(
                    "spark.sql.extensions",
                    "io.delta.sql.DeltaSparkSessionExtension,"
                    "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions",
                )
                .config(
                    "spark.sql.catalog.spark_catalog",
                    "org.apache.spark.sql.delta.catalog.DeltaCatalog",
                )
                # `olc`: an Iceberg catalog for Iceberg cases (Iceberg is a catalog format).
                .config(
                    "spark.sql.catalog.olc", "org.apache.iceberg.spark.SparkCatalog"
                )
                .config("spark.sql.catalog.olc.type", "hadoop")
                .config(
                    "spark.sql.catalog.olc.warehouse", (spark_home / "iceberg").as_uri()
                )
            )
            try:
                from delta import configure_spark_with_delta_pip

                builder = configure_spark_with_delta_pip(
                    builder, extra_packages=[ICEBERG_SPARK_RUNTIME]
                )
            except Exception:  # pragma: no cover - delta-spark not installed
                pass
            cls._iceberg_warehouse = spark_home / "iceberg"
            cls._spark = builder.getOrCreate()
            cls._spark.sparkContext.setLogLevel("ERROR")
            cls._cases_on_session = 0
        return cls._spark

    # Cases served by the current JVM before it is recycled.
    #
    # A single local[2] session used to serve the WHOLE corpus — ~950 Spark stages in
    # one driver over an hour, with each case's temp views never dropped. The driver
    # ran out of headroom and cases began failing with "Python worker failed to
    # connect back" / TaskKilled. The giveaway that it was exhaustion rather than a
    # defect: the failing set MOVED between runs (SCD2-001/T-005/T-006/T-013 one
    # sweep, T-003/T-014 the next) and every one passed in a fresh process.
    #
    # Recycling bounds the accumulation while keeping most of the JVM-startup saving
    # that made the session shared in the first place. DuckDB and Polars need none of
    # this — they are in-process and stateless per case, and have never flaked.
    _MAX_CASES_PER_SESSION = int(os.environ.get("OLC_CONFORMANCE_SPARK_RECYCLE", "25"))
    _cases_on_session = 0

    @classmethod
    def _recycle_session(cls) -> None:
        """Tear the JVM down so the next case starts with a clean driver."""
        spark = cls._spark
        cls._spark = None
        cls._cases_on_session = 0
        if spark is None:
            return
        try:
            spark.stop()
        except Exception:  # pragma: no cover - best effort; a dead JVM is fine too
            pass

    def _isession(self):
        """A per-case Spark session (``newSession``) that shares the JVM/cluster but
        ISOLATES temp views and the SQL catalog. Engine code names temp views by
        ``id(self)``, which Python recycles after GC — so across a long shared-session
        suite run two cases could collide on a view name and, under lazy evaluation,
        read each other's data (the intermittent dedup 3-rows-vs-2 symptom). A fresh
        session per case makes view namespaces disjoint and the run deterministic."""
        s = getattr(self, "_inst_session", None)
        if s is None:
            cls = type(self)
            # One case = one instance session. Recycle BEFORE handing out a new one,
            # so a case never starts on a driver that is already at its limit.
            if (
                cls._spark is not None
                and cls._cases_on_session >= cls._MAX_CASES_PER_SESSION
            ):
                cls._recycle_session()
            s = self._session().newSession()
            cls._cases_on_session += 1
            self._inst_session = s
        return s

    def _to_frame(self, rows: list[dict]):
        if not rows:
            return self._isession().createDataFrame([], schema="_empty STRING")
        from pyspark.sql.types import (
            ArrayType,
            BooleanType,
            DoubleType,
            LongType,
            StringType,
            StructField,
            StructType,
        )

        # Build an explicit schema — Spark can't infer an all-null column (e.g. a
        # coalesce/lookup input where a source is entirely null).
        def _infer_value(v):
            """Spark type for a single JSON value.

            Dicts become a real StructType (not a stringified Map): a case about
            nested types must hand Spark an actual struct column, otherwise the
            adapter — not the engine — is what the case measures.
            """
            if isinstance(v, bool):
                return BooleanType()
            if isinstance(v, int):
                return LongType()
            if isinstance(v, float):
                return DoubleType()
            if isinstance(v, dict):
                return StructType(
                    [StructField(k, _infer_value(x), True) for k, x in v.items()]
                )
            if isinstance(v, list):
                for item in v:
                    if item is not None:
                        return ArrayType(_infer_value(item))
                return ArrayType(StringType())
            return StringType()

        def _infer(col: str):
            for r in rows:
                v = r.get(col)
                if v is None:
                    continue
                return _infer_value(v)
            return StringType()  # all-null -> string

        cols = list(rows[0].keys())
        schema = StructType([StructField(c, _infer(c), True) for c in cols])
        return self._isession().createDataFrame(rows, schema=schema)

    def _to_rows(self, frame) -> list[dict]:
        import math

        from pyspark.sql import Row

        def _plain(v):
            """Physical Spark containers -> plain Python, so a struct column compares
            against the authored JSONL. A pyspark ``Row`` is not a dict, so without
            this a correctly-preserved struct looks like a mismatch — a harness
            artefact, not an engine defect."""
            if isinstance(v, Row):
                return {k: _plain(x) for k, x in v.asDict(recursive=False).items()}
            if isinstance(v, dict):
                return {k: _plain(x) for k, x in v.items()}
            if isinstance(v, (list, tuple)):
                return [_plain(x) for x in v]
            # pandas represents SQL NULL as NaN — restore None so comparisons match.
            if isinstance(v, float) and math.isnan(v):
                return None
            return v

        # Retry toPandas: it is the operation that actually flakes, and it flakes for
        # reasons outside this corpus.
        #
        # A 30-line script with no LakeLogic and no harness — createDataFrame +
        # toPandas in a loop — fails roughly once in 300 calls on a long-lived local
        # session, with:
        #
        #   PySparkRuntimeError: [CANNOT_OPEN_SOCKET] tried to connect to
        #   ('127.0.0.1', 49674), but an error occurred: timed out
        #
        # a Python worker failing to connect back to the driver over local TCP. The
        # arithmetic matches what the sweeps showed: 159 cases x 2 frames is ~318
        # calls, so ~1 expected failure per run — and every run failed 2-3 cases,
        # a DIFFERENT pair each time, each passing in a fresh process.
        #
        # This was previously misdiagnosed as accumulated driver state (hence session
        # recycling, which did not help). Retrying the one call that fails turns a
        # transient into nothing, without per-case process isolation. It cannot mask
        # a real defect: a genuine failure fails all three attempts, and DuckDB and
        # Polars — which never flake — still have to agree with the result.
        last_exc = None
        for attempt in range(3):
            try:
                records = frame.toPandas().to_dict("records")
                if attempt:
                    print(
                        f"  (toPandas succeeded on attempt {attempt + 1} after a transient Spark error)"
                    )
                return [{k: _plain(v) for k, v in rec.items()} for rec in records]
            except Exception as exc:
                last_exc = exc
                if "SOCKET" not in str(exc).upper() and "collectToPython" not in str(
                    exc
                ):
                    raise  # not the known transient — surface it immediately
        raise last_exc


_ADAPTER_REGISTRY: dict[str, type[LakeLogicAdapter]] = {
    "duckdb": DuckDBAdapter,
    "polars": PolarsAdapter,
    "spark": SparkAdapter,
}


def _enabled_adapter_names() -> list[str]:
    """Which engines the conformance run uses. DuckDB + Polars by default; Spark is
    opt-in via OLC_CONFORMANCE_SPARK=1 or an explicit OLC_CONFORMANCE_ENGINES list."""
    import os

    explicit = os.environ.get("OLC_CONFORMANCE_ENGINES")
    if explicit:
        names = [n.strip().lower() for n in explicit.split(",") if n.strip()]
    elif os.environ.get("OLC_CONFORMANCE_SPARK") == "1":
        names = ["duckdb", "polars", "spark"]
    else:
        names = ["duckdb", "polars"]
    return [n for n in names if n in _ADAPTER_REGISTRY]


ADAPTERS: dict[str, type[LakeLogicAdapter]] = {
    n: _ADAPTER_REGISTRY[n] for n in _enabled_adapter_names()
}
