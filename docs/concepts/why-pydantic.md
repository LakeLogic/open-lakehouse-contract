# Why Pydantic

OLC has three layers — the **specification** (what the fields mean), its **JSON Schema** (machine-readable structure), and the **reference implementation** (executable behaviour). The JSON Schema is **not hand-written**: it's *derived* from [Pydantic](https://docs.pydantic.dev) models kept in this repository (`olc/models/`), which the reference implementation builds on. That's a deliberate choice — and the thing to be careful about is *not* to read it as "the Pydantic models **are** the specification." They're the reference implementation the schema is generated from; the spec is separable, and another framework in another language could implement it.

## The rot problem

Hand-maintained schemas rot. The document says one thing, the implementation does another, and every release widens the gap until the schema is folklore. The usual "fix" — manually keeping a schema file in sync with N implementations — is exactly how the drift happens.

OLC removes that gap for the *machine-readable* layer: the **JSON Schema is generated from the reference models**, so the structural form can't drift from a working framework:

```bash
python scripts/generate_schema.py     # schema/ ← OLCContractV1.model_json_schema()
```

```python
# scripts/generate_schema.py (essence)
from olc.models import OLCContractV1  # the strict public model, in this repository

schema = OLCContractV1.model_json_schema()  # Pydantic → JSON Schema, for free
```

The reference framework builds its own contract model on these same types, and the executable conformance suite checks what it does with them. The machine-readable layer tracks a working implementation instead of a hand-kept document — while the specification itself stays framework-neutral.

!!! note "Reference implementation ≠ specification"
    The Pydantic models are the **reference implementation**, not the specification. The specification is *what the fields mean* (the [field reference](../reference/schema.md)) plus its structural form (the JSON Schema). Generating the schema from a real framework is a pragmatic way to keep them honest — not a claim that one vendor's Python classes are the spec. See [What is OLC? → independent of the framework](what-is-olc.md#the-contract-is-independent-of-the-framework).

## What Pydantic gives OLC

- **A typed reference model.** `OLCContractV1`, `Materialization`, `Quarantine`, `Link`, and the rest are ordinary Python classes with typed fields and validators — the *reference* model; the JSON Schema and the framework behavior both fall out of them.
- **Language-neutral output.** `model_json_schema()` produces a standard **JSON Schema (Draft 2020-12)**. Any tool, in any language — Go, TypeScript, Rust, a CI linter — can validate OLC files without touching Python. The schema is the interop boundary.
- **Validation for free.** The same Pydantic models that define the shape also *parse and validate* it at runtime, with precise, structured errors ("`model.fields.2.type` is not a valid type") rather than a vague failure.
- **Evolvability.** Add a field to the model, regenerate, and the spec, the validator, and the framework all move together in one commit. Versioning is a property of the model, not a manual reconciliation.

## The division of labour

```mermaid
flowchart TB
    subgraph ref["This repository (olc/models)"]
      M[Pydantic contract models]
    end
    M -->|"model_json_schema()"| S["open-lakehouse-contract.schema.json"]
    S -->|"validate, any language"| A["Your tools / CI / agents"]
    M -->|"build on, then execute"| R["Framework: validate · quarantine · materialize"]
```

- **This repo** owns the canonical strict Pydantic model (`olc/models/`), generates the JSON Schema from it, and publishes both plus a conformance corpus. It is vendor-neutral: any framework can implement it, and anyone can regenerate the schema from public code — no private dependency.
- **[LakeLogic](https://www.lakelogic.io)** is the reference framework that *consumes* this specification: it validates and executes the same contracts, and its behaviour is held to the model by the executable-conformance suite.

That's the honest version of "open specification + reference implementation": the specification is a *file you can validate against in any language*, generated from a *public* model in this repo — not extracted from a private runtime.

## For agents, especially

A JSON Schema derived from strict types is the ideal target for an LLM: it can be used as a **structured-output / tool-call constraint**, so a model *generates a valid contract by construction* rather than emitting free text you hope parses. More on that in [Agent-Native](agent-native.md).
