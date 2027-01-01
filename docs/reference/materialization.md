# Materialization & Storage

Materialization is **declarative convergence**: the contract declares the desired state of the target table, and the framework converges the actual table toward it. The `materialization` block (`Materialization`) chooses the write strategy, table format, partitioning, history handling, and delete semantics.

!!! abstract "Powered by"
    `Materialization` is a **Pydantic** model. The write goes through the format's library: **Delta** via **deltalake** (delta-rs) on DuckDB/Polars or **delta-spark** on **PySpark**; **Iceberg** via **pyiceberg** (+ a catalog such as Glue) or the Iceberg Spark framework; **DuckLake** via DuckDB's **`ducklake`** extension; plain Parquet via **pyarrow**.

## Shape

```yaml
materialization:
  strategy: merge            # append | merge | scd2 | overwrite | replace_partitions | replace_keys
  format: iceberg            # delta | iceberg | ducklake | parquet | native
  location: "s3://lake/silver/orders"    # or target_path
  partition_by: [order_date]
  cluster_by: [customer_id]
  merge_dedup_guard: true
```

## Write strategies

| `strategy` | Converges the table to… |
|---|---|
| `append` | …all rows, added. |
| `merge` | …latest row per `primary_key` (upsert). A declared column the batch does not carry is left as it is on matched rows (not set to null). |
| `scd2` | …full history — a slowly-changing dimension with validity windows. |
| `overwrite` | …exactly the current batch (replace). |
| `replace_partitions` | …the current batch in the partitions it has rows for, and everything already stored in the others. Needs `partition_by`. |
| `replace_keys` | …the current batch for the keys it holds, and everything already stored for other keys. Needs `replace_keys`. |

| Field | Purpose |
|---|---|
| `strategy` | The convergence semantics above. |
| `format` | Table format for the target. |
| `location` / `target_path` | Where the table is written. |
| `partition_by` | Physical partition columns. |
| `cluster_by` | Clustering/Z-order columns for read pruning. |
| `merge_dedup_guard` | Guard against duplicate keys within a merge batch. |
| `table_properties` | Format-specific table properties passed through to the writer. |
| `compaction` | Compaction/optimize settings for the table. |

## Replacing only some partitions

`strategy: replace_partitions` is for a load that rebuilds whole days (or regions, or batches) at a
time: `INSERT OVERWRITE ... PARTITION`, a dynamic partition overwrite, or a delete by day followed
by an insert.

LakeLogic Core runs it from version 2.22.

```yaml
materialization:
  strategy: replace_partitions
  partition_by: [order_date]
```

- A partition the batch has **any** row for is replaced by exactly the batch's rows.
- A partition the batch has **no** row for is left as it is. A day whose rows were all removed at
  source is therefore not emptied.
- A batch with **no rows** changes nothing.
- Rows whose partition column is empty are a partition of their own.
- Every `partition_by` column must be in the data; the run is refused otherwise.
- No key is needed: rows inside a replaced partition may repeat.

It needs a lakehouse or warehouse table. `format: database` and `format: dlt` refuse it.

## Replacing everything held for a key

`strategy: replace_keys` is for a load that sends a whole document again: an invoice with all its
lines, an order with all its items. The old way was a delete by key followed by an insert.

LakeLogic Core runs it from version 2.22.

```yaml
materialization:
  strategy: replace_keys
  replace_keys: [invoice_id]
```

- Every stored row whose key the batch brings is removed, and all the batch's rows are added. An
  invoice sent again with fewer lines therefore loses the old ones, which a merge on the line would keep.
- A key the batch does **not** bring is left as it is.
- A row with **no** key replaces nothing and is added.
- The write is all or nothing.

Use `replace_partitions` for whole days, and `merge` when each row has a key of its own. It needs a
Delta, Iceberg or DuckLake table, or a warehouse table on Snowflake or BigQuery.

## Defaults from the system config

A contract does not need to repeat what its system config already says. Each key is
resolved in this order, the first one found wins:

1. the contract's own `materialization` block;
2. `_system.yaml` → `materialization.<layer>` (`bronze`, `silver`, `gold`);
3. `_system.yaml` → `materialization._all`;
4. the model default — `strategy: append`.

The merge is per key, so a contract can declare only `scd1:` or `fact:` and take its
`strategy` and `format` from the layer default. A contract that leaves `strategy` out is
only as safe as the system config it ships with: one moved to a system with no layer
default appends.

## SCD2 history

`strategy: scd2` keeps history with validity columns instead of overwriting. The
version key is the contract's `primary_key` — there is no separate business-key
setting inside the `scd2` block:

```yaml
primary_key: [customer_id]

materialization:
  strategy: scd2
  scd2:
    track_columns: [name, tier, address]   # change detection
    timestamp_field: updated_at            # SOURCE column holding the change date
    effective_from_field: effective_from   # names of the injected columns
    effective_to_field: effective_to
    current_flag_field: is_current
    version_column: _version
    effective_from_default: "1900-01-01"
    effective_to_default: "9999-12-31"
```

The framework injects the surrogate key + audit columns; [quality rules that reference them](quality.md#dataset-rules) are enforced at materialization, not validation.

### `scd2` keys

Every key is optional and has a default. The strict OLC v1 model rejects any key
not on this list, because an undeclared key is silently ignored — and the most
expensive case is a misspelled `track_columns`, which does not mean "no tracking"
but "compare every column", cutting a new version on every load.

**Injected column names** — these name columns in the *target* dimension; they do
not select source columns.

| Key | Default | Purpose |
|---|---|---|
| `surrogate_key` | `_sk` | Name of the injected surrogate-key column. |
| `surrogate_key_strategy` | `hash` | `hash` (deterministic, from `primary_key` + version start) or `uuid`. |
| `effective_from_field` | `effective_from` | Version-start column. |
| `effective_to_field` | `effective_to` | Version-end column. |
| `current_flag_field` | `is_current` | Boolean column marking the live row. |
| `version_column` | `_version` | 1-based version counter per key. |
| `change_reason_column` | `_change_reason` | Holds `initial_load`, or the comma-joined names of the columns that changed. |

**Change detection**

| Key | Default | Purpose |
|---|---|---|
| `track_columns` | *(none)* | Only open a new version when one of these columns actually changed. Omit it and **every** incoming row for a known key is treated as a change. |

**Aliased keys** — each group below is one setting with two accepted spellings.
Both are load-bearing for contracts already in the wild; neither is deprecated.

| Alias group | Which wins | Default | Purpose |
|---|---|---|---|
| `timestamp_field` · `change_date_field` | `timestamp_field` | the value of `effective_from_field` | The **source** column whose value is the change-event date. |
| `end_date_default` · `effective_to_default` | `end_date_default`, by key presence (an explicit `null` still wins) | `9999-12-31` | Sentinel written to the end column of an open row. |
| `start_date_default` · `effective_from_default` | `start_date_default`, by key presence | `1900-01-01` | Start date for an initial load, or a key's first appearance. |

**Other**

| Key | Default | Purpose |
|---|---|---|
| `default_effective_from` | *(current UTC time)* | Despite the name, **not** an alias of the start defaults: it is the value substituted for "now", used when the incoming data carries neither the effective-from column nor a usable change-date column, and to close rows superseded within a single batch. Pin it to make a load reproducible. |
| `merge_dedup_guard` | `false` | Deduplicate incoming rows by primary key (latest change-date wins) before applying SCD2. Some writer paths take this from the materialization-level `merge_dedup_guard` flag instead. |
| `unknown_member` | *(see below)* | Kimball unknown-member row. |

**`scd2.unknown_member`**

| Key | Default | Purpose |
|---|---|---|
| `enabled` | `true` | Inject the unknown-member row. (The Spark already-written-table path treats a missing value as `false`.) |
| `surrogate_key_value` | `-1` | Surrogate-key value for the unknown row. |
| `default_values` | `{}` | Column → value for the unknown row's remaining columns. |

## SCD1 surrogate key

A **type-1** dimension keeps one row per key, overwritten in place — no history. It still
needs a surrogate key for facts to point at, and an unknown-member row for the facts whose
key does not resolve. Declare both in the `scd1` block, under `strategy: merge` (stated here, or inherited from
the system config's layer default — see [Defaults from the system config](#defaults-from-the-system-config)):

```yaml
primary_key: [city_code]          # what the surrogate key is a hash of — see below
materialization:
  strategy: merge
  scd1:
    surrogate_key: city_sk
    surrogate_key_strategy: hash
    unknown_member:
      enabled: true
      surrogate_key_value: '-1'
```

The key is a hash of **`primary_key`** — the values joined with `|`, sha256, first 16 hex
characters — so the same city gets the same `city_sk` on every run. `primary_key` is the
whole statement of what the key is made from; `natural_key` is deprecated and not read.

### `scd1` keys

The strict OLC v1 model rejects any key not on this list.

| Key | Default | Purpose |
|---|---|---|
| `surrogate_key` | *(none — no key is written without it)* | Name of the surrogate-key column. Written by the materializer and placed first in the table. |
| `surrogate_key_strategy` | `hash` | `hash` — deterministic, the same key every run. `uuid` — a new value every run, which a fact cannot point at stably; use it only where nothing looks the key up. |
| `unknown_member` | *(falls back to `materialization.unknown_member`)* | Kimball unknown-member row — the same keys as [`scd2.unknown_member`](#scd2-keys): `enabled`, `surrogate_key_value`, `default_values`. |

## Facts & dimensions

`fact` (`FactConfig`) marks a table as a fact and declares milestone-date semantics (e.g. accumulating snapshot facts):

```yaml
materialization:
  fact:
    type: transaction        # transaction | periodic | accumulating
    milestone_dates: [requested_at, accepted_at, completed_at]
```

## Soft deletes

Rather than physically removing rows (e.g. from a [CDC delete](ingestion.md#change-data-capture-cdc)), mark them — preserving history and enabling audit:

```yaml
materialization:
  soft_delete_column: is_deleted
  soft_delete_value: true
  soft_delete_time_column: deleted_at
  soft_delete_reason_column: delete_reason
```

| Field | Purpose |
|---|---|
| `soft_delete_column` | Column set when a row is deleted. |
| `soft_delete_value` | The value written to mark a delete. |
| `soft_delete_time_column` | When the delete happened. |
| `soft_delete_reason_column` | Why (e.g. the CDC op or a rule). |

## Detecting deletes from full snapshots

Some sources never say what was deleted: they send the **complete** current set of records every time (a bank's full daily settlement file over SFTP, a nightly full extract of a table). A record the table holds but today's file lacks has been deleted at source. `deletion: {strategy: snapshot_reconcile}` finds those records and deletes them, flagged (soft) or removed (hard).

```yaml
primary_key: [settlement_id]
materialization:
  strategy: merge                      # required: reconcile compares against the current set
  soft_delete_column: is_deleted       # omit to REMOVE missing records instead
  soft_delete_time_column: deleted_at
  soft_delete_reason_column: delete_reason
  deletion:
    strategy: snapshot_reconcile       # every load is the COMPLETE current set
    max_delete_ratio: 0.2              # safety stop (default 0.2)
    scope: [country]                   # optional: one file covers one country
```

| Behaviour | |
|---|---|
| A key in the table, not already deleted, absent from the load | Deleted: `is_deleted: true`, `deleted_at` set, `delete_reason: missing_from_snapshot`. Its other columns keep their last values. |
| A deleted key that appears again | Restored: `is_deleted: false`, with the new values. |
| More than `max_delete_ratio` of current records would be deleted | The run **fails and deletes nothing**: an empty or truncated file must never wipe a table. |
| `scope` set | Only records whose scope values appear in the load are compared, so a GB-only file never deletes FR records. |
| The first load (empty table) | Nothing to compare: loaded as is. |

!!! warning "Full loads only"
    Use it only when **every** load is a complete snapshot. On an incremental feed every record not in that batch would be deleted, and the safety stop is the only thing between you and an emptied table. For a source that sends delete events, use [CDC deletes](ingestion.md#change-data-capture-cdc) instead.

## Reprocessing

Bounded, idempotent re-runs over a date window — replace a slice without duplicating the rest:

```yaml
materialization:
  reprocess_policy: window          # how a reprocess replaces existing data
  reprocess_date_column: order_date
```

## Schema evolution

`schema_policy` (`SchemaPolicy`) governs how the target reacts when the incoming schema changes, and what to do with unexpected columns:

```yaml
schema_policy:
  evolution: compatible     # strict | append | merge | overwrite | compatible | allow
  unknown_fields: quarantine   # quarantine | drop | allow
```

| Field | Values | Meaning |
|---|---|---|
| `evolution` | `strict` / `append` / `merge` / `overwrite` / `compatible` / `allow` | How much schema change is tolerated on write. `strict` rejects any change; `compatible` allows safe additions; `allow` (the default) allows anything. |
| `unknown_fields` | `quarantine` / `drop` / `allow` | What to do with columns not in the contract — route to quarantine, silently drop, or pass through. |

What happens when a later load has a different shape:

- **A column added to the contract** is added to the table; rows loaded earlier read it as null. `strict` refuses it.
- **A column the source stops sending** stays in the table; new rows read it as null.
- **Columns in another order** are matched by name.
- **A changed type** is refused with nothing written, because every stored row would need rewriting.

## Unknown dimension members

`unknown_member` configures the placeholder row used when a fact references a dimension key that doesn't exist yet (the classic `-1 / "Unknown"` member), so facts never lose rows to a missing lookup.
