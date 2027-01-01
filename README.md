<div align="center">

<picture>
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/LakeLogic/open-lakehouse-contract/main/assets/olc_banner_light.png">
  <img src="https://raw.githubusercontent.com/LakeLogic/open-lakehouse-contract/main/assets/olc_banner_dark.png" width="100%" alt="Open Lakehouse Contract: define your lakehouse data contracts in YAML. An open contract format for sources, schemas, quality rules and processing steps. The specification is a portable contract.yaml; a compatible runtime validates and executes it on Spark, DuckDB or Polars, writing Delta, Iceberg or DuckLake. LakeLogic Core is the reference runtime.">
</picture>

# Open Lakehouse Contract

**An open specification for lakehouse data contracts in YAML.**

[Documentation](https://olc.lakelogic.io/) · [Quickstart](https://olc.lakelogic.io/getting-started.html) · [Contract reference](https://olc.lakelogic.io/reference/schema.html) · [Compatibility evidence](https://olc.lakelogic.io/providers/index.html)

</div>

Define your data's structure, quality rules, ownership and processing steps in one YAML file. Keep the contract in Git so people and AI agents can review changes before they are applied.

Use the included Python CLI to check that your contract follows the Open Lakehouse Contract (OLC) schema. Use [LakeLogic Core](https://docs.lakelogic.io/) to execute supported transformations and data quality checks.

> **Using an AI agent?** After `pip install open-lakehouse-contract`, have it run `olc guide`:
> a task index, every top-level key and the shapes agents get wrong. `olc reference <Section>`
> prints the field tables. `olc init --tools claude,cursor,…` installs it as standing context.
> To run contracts: `lakelogic agent-guide`.

## Validate your first YAML contract

```yaml
version: 1.0.0
info:
  title: Orders
  table_name: orders
model:
  fields:
    - name: order_id
      type: integer
      required: true
quality:
  row_rules:
    - name: positive_order_id
      sql: "order_id > 0"
```

Clone the repository, install the CLI and validate the example:

```bash
git clone https://github.com/LakeLogic/open-lakehouse-contract.git
cd open-lakehouse-contract
python -m pip install -e .
olc validate examples/orders.olc.yaml
```

The validator checks the contract's structure against the published JSON Schema; it does not check the dataset itself. It does not require a data engine or LakeLogic Core.

## What OLC gives you

- **Earlier feedback.** Reject invalid contracts in CI before a pipeline change reaches production.
- **Clear accountability.** Record who owns the data product and the downstream consumers that depend on it.
- **Consistent governance.** Keep schema, quality, PII handling, lineage and service-level expectations in one reviewable artifact.
- **Executable intent.** Let a conforming runtime validate, quarantine, transform and materialise data from the declaration.
- **Portable definitions.** Keep business intent separate from backend-owned engine, catalogue, storage and table-format settings.
- **Safer automation.** Give humans and AI agents a typed contract they can validate before proposing or applying changes.

## Execute with LakeLogic Core

OLC is the specification. [LakeLogic Core](https://docs.lakelogic.io/) is the open-source reference runtime.

```bash
python -m pip install lakelogic
```

```python
from lakelogic import DataProcessor

processor = DataProcessor("orders.olc.yaml", engine="duckdb", strict=True)
accepted, quarantined = processor.run(source_df)
```

You can use the OLC schema without LakeLogic Core, and another runtime may implement the same specification.

## Contract coverage

| Concern | Examples |
|---|---|
| Sources and ingestion | Primary source, linked sources, load mode, watermark and post-ingestion lifecycle |
| Identity and ownership | Product metadata, accountable owner and downstream consumer ownership |
| Schema and keys | Fields, types, required values, primary keys and natural keys |
| Quality | Row rules, dataset rules, uniqueness and null thresholds |
| Transformation | SQL and typed transformation operations |
| Governance | PII classification, masking, compliance metadata and quarantine |
| Service levels | Freshness, availability and volume SLOs; downstream SLA expectations |
| Operations | Lineage, notifications and run controls |
| Materialisation and delivery | Write strategy, table format, target location and downstream consumers |

See the [field reference](https://olc.lakelogic.io/reference/schema.html) for the complete vocabulary.

## Compatibility and evidence

OLC separates portable contract intent from runtime and platform configuration. Support is demonstrated at different levels:

- **Structural conformance** proves a contract matches the public schema.
- **Runtime conformance** compares observable behaviour across supported engines.
- **Provider evidence** records what was deployed and materialised on each platform.

DuckDB and Polars run in the default executable-conformance suite. Other engines and platforms have their own stated scope and limitations. See the [conformance suite](https://olc.lakelogic.io/reference/conformance.html) and [provider evidence matrix](https://olc.lakelogic.io/providers/index.html) rather than assuming every engine × format × platform combination has identical coverage.

## Documentation

- [Getting started](https://olc.lakelogic.io/getting-started.html) — validate and execute your first contract.
- [What is OLC?](https://olc.lakelogic.io/concepts/what-is-olc.html) — understand the contract/runtime boundary.
- [Contract reference](https://olc.lakelogic.io/reference/schema.html) — define sources, ownership, quality, transformation, lineage, service levels and materialisation.
- [Conformance](https://olc.lakelogic.io/reference/conformance.html) — see how structural and runtime behaviour are tested.
- [Providers](https://olc.lakelogic.io/providers/index.html) — inspect evidence and limitations by platform.
- [OLC and ODCS](https://olc.lakelogic.io/concepts/vs-odcs.html) — understand how OLC works alongside the Open Data Contract Standard.
- [Stability promise](https://olc.lakelogic.io/concepts/stability.html) — see what stays the same between releases, and how much notice a change gets.

Contributions are welcome. Start with the [contributing guide](https://olc.lakelogic.io/contributing.html).

## Licence

Apache License 2.0. See [LICENSE](LICENSE).
