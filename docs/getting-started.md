# Getting Started

An Open Lakehouse Contract is just a YAML file plus a JSON Schema to validate it against. You can start using OLC with nothing but a schema validator — and run it with the reference framework when you're ready.

## 1. Validate a contract against the spec

The spec is a single JSON Schema (Draft 2020-12): [`schema/open-lakehouse-contract.schema.json`](https://olc.lakelogic.io/schema/v1/open-lakehouse-contract.schema.json). Validate any OLC file against it with any JSON-Schema tool, in any language, or with OLC's own command:

```bash
pip install open-lakehouse-contract
olc validate orders.olc.yaml      # the file you write in step 2
```

It prints `OK` for a valid file. For anything else it names the key that is wrong and, when one is close, the right one. See [CLI](reference/cli.md) for every option.

## 2. Write your first contract

The smallest valid contract declares its `version`, identity, and data model. Save it as `orders.olc.yaml`:

```yaml
version: 1.0.0
info:
  title: Orders
  table_name: orders
  target_layer: silver
model:
  fields:
    - { name: order_id, type: integer, required: true }
    - { name: amount,   type: float,   required: true }
primary_key: [order_id]
```

Add governance as you need it — quality rules, PII masking, lineage, materialization. Add this to the same file:

```yaml
quality:
  row_rules:
    - { name: positive_amount, sql: "amount > 0" }
  dataset_rules:
    - { name: order_id_unique, unique: order_id }
lineage:
  enabled: true            # provenance columns injected on every row
materialization:
  strategy: merge          # converge the target to the declared shape
  format: delta
  target_path: output/orders
quarantine:
  enabled: true
  target: output/orders_quarantine   # rows that fail a rule, with the reason
```

The full vocabulary is in the [Field Reference](reference/schema.md); a complete annotated example is [`examples/orders.olc.yaml`](https://github.com/LakeLogic/open-lakehouse-contract/blob/main/examples/orders.olc.yaml).

## 3. Execute it with the reference framework

The contract becomes *executable* through a conforming framework. [LakeLogic](https://www.lakelogic.io) is the reference implementation:

```bash
pip install lakelogic
```

```python
import polars as pl
from lakelogic import DataProcessor

orders = pl.DataFrame({"order_id": [1, 2, 3], "amount": [10.0, -5.0, 7.5]})

proc = DataProcessor("orders.olc.yaml", engine="polars")  # or "duckdb" / "spark"
good, bad = proc.run(orders)  # validate + quarantine
proc.materialize(good, bad)  # write per `materialization`
print(len(good), "accepted,", len(bad), "quarantined")  # 2 accepted, 1 quarantined
```

Save it as `run.py` beside the contract and run `python run.py`. The order with a negative amount goes to `output/orders_quarantine`; the other two are in `output/orders`.

The *same* contract runs unchanged on another engine, table format, or platform — that's the whole point. Pick your backend on the [Providers](providers/index.md) pages.

## 4. Keep the schema honest

The JSON Schema is **generated** from the typed models in this repository (`olc/models/`) — never hand-edited — so the specification tracks a working implementation instead of rotting:

```bash
git clone https://github.com/LakeLogic/open-lakehouse-contract.git
cd open-lakehouse-contract
pip install -e ".[models]"
python scripts/generate_schema.py     # schema/ ← the Pydantic model, OLCContractV1
```

Read why that matters in [Why Pydantic](concepts/why-pydantic.md).

## CLI reference

Install the standalone validator and agent-integration CLI:

```bash
pip install open-lakehouse-contract
olc validate --root contracts        # discover + validate; fails if none found
```

Full command reference — `olc validate` and `olc init`, with flags and CI usage — is on
the dedicated [CLI](reference/cli.md) page.
