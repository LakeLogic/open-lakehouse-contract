# Business Map

A contract describes a dataset in technical terms: `pnr_segment`, `passenger_token`, `fct_trip`.
The **business map** puts it in the words the business uses — *Booked flight segment*, *Passenger*, *Trip* — and
says how those things relate: *Rider books Trip*.

OLC keeps the two apart, the same way it keeps [data products](data-products.md) apart from contracts:

- a **concept** is **defined once**, in its domain's `_domain.yaml` (`concepts:`);
- a **contract** **references** it by name (top-level `entity`, and `identifies` on a field) — it never copies the definition.

Everything in the business map is optional. A contract with no `entity` is valid; a domain with no `concepts` is valid.

## Defining concepts

```yaml
# _domain.yaml
domain: marketplace

concepts:
  Trip:                                   # the business name — the key contracts refer to
    definition: One ride from pickup to drop-off, requested by a rider and driven by a driver.
    identifier: trip_id                   # the column that identifies one instance
    also_called: [ride, journey]          # other names people use, incl. the old technical one
    not_to_be_confused_with: Booking — a trip that has been requested but not yet started.
    example: "Trip 8F2A: Lisbon airport to Baixa, 14 km"
  Rider:
    definition: A person who requests trips.
    identifier: rider_id

relationships:
  - {from: Rider, verb: books, to: Trip, cardinality: one_to_many}
  - {from: Driver, verb: drives, to: Trip, cardinality: one_to_many}

story:                                    # optional · the business process, in order
  actors: [Rider, Driver]
  steps:
    - {id: request, actor: Rider,  text: Rider requests a trip, concepts: [Trip]}
    - {id: accept,  actor: Driver, text: Driver accepts the trip, after: [request]}
    - {id: cancel,  actor: Rider,  text: Rider cancels, after: [request], kind: branch}
```

| Field | Rules |
|---|---|
| `concepts.<name>` | The business name. Contracts refer to this exact string. Rename it the way you rename an id: update the contracts that refer to it in the same change. |
| `definition` | One or two plain sentences a business reader would agree with. |
| `identifier` | One column name. Optional; when present it is how the map links contracts to the concept. |
| `also_called` | Other names, including the technical one a rename replaced (`pnr_segment`), so search and older documents still find it. |
| `conditions.<name>` | A named state of the concept, agreed once for the domain. See [shared conditions](#shared-conditions). |
| `relationships[].verb` | A plain verb, read `from verb to`: *Rider books Trip*. |
| `relationships[].cardinality` | `one_to_one`, `one_to_many`, `many_to_one`, `many_to_many`, `unknown`. `unknown` is a real answer — never replace it with a guess. |
| `relationships[].at_least_one` | `true`: every `from` has one or more `to`. Left out means *not stated*, never "none is allowed". See [relationship checks](#relationship-checks). |
| `relationships[].join` | The dataset and column on each side, or a list of columns when the key has several. |
| `relationships[].checks` | The checks people approved: `to_exists`, `from_has_one`, `only_one`. |
| `story.steps[].kind` | `step` (default), `branch` (an alternative to the steps sharing its `after`), `gap` (a step the business has that no contract records yet). |

Validation checks that story step ids are unique, that every `after` names a step in the story, and that every
`actor` is one of `actors`. `concepts`, `relationships`, `story` and [`goals`](#goals) are **domain-only**: a `_system.yaml` does not
declare them.

## Relationship checks

A relationship can also say how its two datasets join, and which checks people agreed on. A runtime then tests the
data against the statement. LakeLogic Core runs these checks from version 2.22.

```yaml
# _domain.yaml
relationships:
  - from: Order
    verb: includes
    to: Order line
    cardinality: one_to_many
    at_least_one: true                      # every order has one or more lines
    join:
      from: {dataset: silver_orders, column: order_id}
      to: {dataset: silver_order_lines, column: order_id}
    checks: [to_exists, from_has_one]
```

| Check | What it finds | Needs |
|---|---|---|
| `to_exists` | Order lines whose order does not exist | `one_to_many` or `one_to_one` |
| `from_has_one` | Orders with no line | the same, and `at_least_one: true` |
| `only_one` | Orders with more than one, where one is the limit | `one_to_one` |

- `checks` needs `join`. A `many_to_one` relationship is stated from its other side to be checked.
- A relationship check runs **after both datasets have loaded** and **only reports**. No row is quarantined by one. To
  refuse rows during a load, use a contract's [`referential_integrity`](quality.md) rule instead.
- When the key has several columns, list them in the same order on both sides:
  `{dataset: silver_policy_versions, column: [policy_id, version_no]}`.
- An empty joining column is not a broken link, so `to_exists` does not report it. "Must not be empty" is a separate rule.

## Shared conditions

A concept can say what it means for a row to be in a given state. Every contract of the domain then uses the name
instead of copying the SQL, so a change of policy is one change.

```yaml
# _domain.yaml
concepts:
  Tenancy:
    definition: An agreement to rent one home.
    identifier: tenancy_ref
    conditions:
      active:
        description: Started, and not ended.
        dataset: tenancies                  # the table whose columns the SQL reads
        key: tenancy_ref                    # what other datasets refer to it by; default: identifier
        sql: start_date <= CURRENT_DATE AND (end_date IS NULL OR end_date >= CURRENT_DATE)
```

```yaml
# repairs.yaml
quality:
  row_rules:
    - name: open_repair_is_for_active_tenancy
      sql: status <> 'open' OR meets('Tenancy.active')
```

`sql` is one true or false test of a row: no `SELECT`, no counting, no other condition. In a contract of another
dataset, `meets` is true when the row's reference finds a row that meets it; a row with no reference, or one that finds
nothing, does not. Where that column has another name, say so: `meets('Tenancy.active', 'tenant_ref')`. A name that is
not defined is an error in that rule, never a pass.

## Goals

A goal says where an agreed metric should get to, and by when. *From October to March, at least 97% of finished repairs
are on time.*

```yaml
# _domain.yaml
goals:
  - id: repairs_on_time
    name: Repairs are finished on time
    description: Tenants get their repairs done within the agreed time.
    metric: gold_fact_repair_job.repairs_on_time_rate     # <dataset>.<metric id>
    at_least: 0.97
    from: 2026-10-01
    by: 2027-03-31
    guardrails:                                            # optional
      - metric: gold_fact_repair_job.repairs_open_overdue
        at_most: 10
        period: all
```

```yaml
# gold_fact_repair_job.yaml
metrics:
  - id: repairs_on_time_rate                               # never changes, so the name can
    name: Repairs completed on time rate
    type: ratio
    numerator: Repairs completed on time
    denominator: Repairs completed
```

| Field | Rules |
|---|---|
| `id` | Never changes, and is unique in the domain. The next period keeps it and changes the dates and the limit. |
| `metric` | The dataset, a dot, then the metric's `id`. A metric needs an `id` only when a goal uses it. |
| `at_least`, `at_most` | One of them, never both, in the metric's own unit: 97% is `0.97`. |
| `from`, `by` | The first and last day that count, both included. The metric's `date_column` decides which rows fall in them. |
| `guardrails[]` | What must stay true meanwhile: a `metric` and one limit. Missing one never makes the goal missed; it is shown beside the result. |
| `guardrails[].period` | `goal` (default) uses the goal's dates. `all` counts every row whatever its date, such as repairs that are still open. |

A goal has no owner of its own: the domain's `business_owner` answers for it. It has no status either. Whether it is met,
and past results, belong to the platform, because a status in a file goes out of date.

Validation reads one file at a time, so it cannot tell that the metric exists. A platform should check that when a change
is reviewed.

## Referencing a concept from a contract

```yaml
info:
  title: silver_trips
  domain: marketplace
entity: Trip                        # TOP LEVEL, not under info · this contract records Trips
model:
  fields:
    - {name: trip_id,   type: string}
    - {name: rider_id,  type: string, identifies: Rider}
    - {name: driver_id, type: string, identifies: Driver}
    - {name: payer_id,  type: string, identifies: Customer, role: payer}   # one concept, several roles
```

- `entity` (top level) names the concept the contract **represents** — one per contract.
- `identifies` on a field names the concept that column **points at**. `role` says which part it plays when one
  concept appears more than once (`payer`, `driver`).
- Both are names in the owning domain's `concepts`. A name that is not defined there is a gap to fix, not an error the
  validator raises: the domain file and the contract are often changed by different people.

## Agreed versus suggested

Tools may **infer** a map from what is already in the contracts — keys and columns that recur across tables, foreign
keys, Gold dimensions. An inferred concept or link is a **suggestion**. It becomes **agreed** only when it is written
into the domain file (or a contract's `entity` / `identifies`) and that change is merged. So:

- the domain file holds only what people agreed; nothing is written to it automatically;
- a suggested name, definition or relationship is proposed as a pull request against `_domain.yaml`, and merging it is
  the approval;
- a proposal edits only the `concepts:` / `relationships:` / `story:` blocks and leaves the rest of the file —
  comments, headers, ordering — untouched.

Two inference results are worth naming because they change what a map shows:

- **Shared key.** An identifier carried by several contracts with no table of its own (`record_locator`,
  `aircraft_registration`) is still a business thing. Tools may suggest it as a concept; when a concept with that name
  is agreed in the domain file, it takes over the key.
- **Calendar.** A date dimension (keyed on `date_key`) joins to almost everything. It is not a business relationship,
  so maps should not draw it as one.

## Exports

A business map is a small graph: concepts are classes, relationships are object properties, `definition` is a
comment and `also_called` are alternative labels. It maps directly onto RDF/OWL (Turtle) and onto a glossary.
Exporters should take only **agreed** content, or mark suggestions explicitly.
