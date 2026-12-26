"""Every load story, on every engine: the same rows after each step. See ``load_stories.py``.

Polars and DuckDB always run. Spark runs when ``OLC_CONFORMANCE_ENGINES`` names it.
"""

import json
import os
import tempfile

import pytest

pytest.importorskip("lakelogic", reason="LakeLogic runtime not installed")
pytest.importorskip("deltalake", reason="deltalake not installed")

from load_stories import STORIES, Place, run_story  # noqa: E402

ENGINES = [
    e.strip()
    for e in os.environ.get("OLC_CONFORMANCE_ENGINES", "polars,duckdb").split(",")
    if e.strip()
]


def _spark():
    from delta import configure_spark_with_delta_pip
    from pyspark.sql import SparkSession

    active = SparkSession.getActiveSession()
    if active is not None:
        return active
    builder = (
        SparkSession.builder.master("local[2]")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config(
            "spark.sql.catalog.spark_catalog",
            "org.apache.spark.sql.delta.catalog.DeltaCatalog",
        )
        .config("spark.sql.shuffle.partitions", "1")
        .config(
            "spark.databricks.delta.snapshotPartitions", "1"
        )  # 50 by default: slow on tiny tables
        .config("spark.sql.warehouse.dir", tempfile.mkdtemp())
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.ui.enabled", "false")
    )
    return configure_spark_with_delta_pip(builder).getOrCreate()


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", list(STORIES))
def test_story(name, engine, tmp_path):
    spark = _spark() if engine == "spark" else None
    wrong = run_story(STORIES[name], Place(engine, tmp_path / "s", spark))
    assert not wrong, f"{STORIES[name]['about']}\n" + json.dumps(
        wrong, indent=1, default=str
    )
