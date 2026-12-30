# Using OLC with dbt

OLC and dbt overlap a little and work well together. OLC states what a dataset must be: its shape, rules, meaning and owner. dbt builds models in the warehouse, and its Semantic Layer answers questions about metrics.

> **OLC says what the number means and what must be true. dbt can build the table and calculate the number on request.**

## Who does what

| | OLC | dbt |
|---|---|---|
| **Business concepts** | `concepts` in `_domain.yaml`: a definition, other names, and the column that identifies one | Entities: the join keys between semantic models |
| **Relationships** | `relationships` in `_domain.yaml`: a verb, and how many of one relate to the other | Implied by the entity types (`primary`, `unique`, `foreign`, `natural`) |
| **Metrics** | `metrics` on the contract: simple and ratio, with the concept each one measures | Simple, ratio, derived, cumulative and conversion |
| **Asking for a metric** | Not in the specification. A framework or tool can generate SQL from the definition. | The dbt Semantic Layer |
| **Data checks** | `quality`: failing rows can be quarantined with the reason | Data tests: `not_null`, `unique`, `accepted_values`, `relationships`, and your own |
| **Formal rules and reasoning** | None | None |

The dbt column describes dbt's documentation as read in December 2026. Check the [dbt documentation](https://docs.getdbt.com/docs/build/semantic-models) for your version.

## Relationship rules

Neither tool has formal ontology axioms, and neither works out new facts from the ones you state. Both can check that linked records exist.

| Rule | OLC | dbt |
|---|---|---|
| Every order belongs to a real customer | `referential_integrity` | `relationships` data test |
| A customer has many orders | Stated as `cardinality: one_to_many`. This is a statement, not a check. | Implied by the entity types |
| Every order has at least one line | A custom SQL rule | A custom data test |

Stating a relationship in `_domain.yaml` does not create a check. Add the rule to the contract as well:

```yaml
# _domain.yaml: what the business agreed
concepts:
  Customer:
    definition: A person or company that has placed at least one order.
    identifier: customer_id
  Order:
    definition: A confirmed request to buy.
    identifier: order_id
relationships:
  - from: Customer
    verb: places
    to: Order
    cardinality: one_to_many
```

```yaml
# The orders contract: what is checked on every run
version: 1.0.0
info:
  title: Orders
  table_name: silver_orders
  target_layer: silver
model:
  fields:
    - { name: order_id, type: string, required: true }
    - { name: customer_id, type: string }
    - { name: amount, type: "decimal(18,2)" }
primary_key: [order_id]
links:
  - { name: customers, path: "references/customers.parquet" }
quality:
  row_rules:
    - referential_integrity: { field: customer_id, reference: customers, key: customer_id }
metrics:
  - name: Order value
    of: Order
    aggregation: sum
    expr: amount
    description: The total amount of all orders.
```

`reference` must name an entry in `links`. In LakeLogic, an empty `customer_id` fails this rule too. dbt's `relationships` test ignores empty values.

## Ways to combine them

- **dbt builds, OLC checks.** Keep your dbt models and use the contract to check the table they produce. See [External Logic](../reference/external-logic.md).
- **OLC builds, dbt serves metrics.** Let a conforming framework build the tables, and define the metrics people query in dbt's Semantic Layer. Keep the meaning, owner and rules in the contract.
- **Start from dbt.** LakeLogic can draft contracts from an existing `schema.yml`:

    ```bash
    lakelogic import-dbt --schema models/schema.yml --output contracts/
    ```

!!! warning "Check imported relationship tests"
    `import-dbt` turns a dbt `relationships` test into a rule that the column is not empty. It does not check the linked table. Replace it with `referential_integrity`, as shown above.

If the same metric is defined in both places, choose one as the source. OLC does not keep the two in step.
