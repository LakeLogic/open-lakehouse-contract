---
title: Stability promise
description: What stays the same between OLC releases, how much notice a change gets, and what 1.0 will mean.
---

# Stability promise

A contract you write today should still work after you upgrade. This page says what we promise, what we do not, and how to check.

## Where OLC is today

OLC is an **open specification** in beta, below version 1.0. It is maintained by LakeLogic, and [LakeLogic Core](https://docs.lakelogic.io/) is the only runtime we know of that executes it. New optional settings are still being added.

## What we promise

1. **A valid contract stays valid.** A minor or patch release does not refuse a contract the previous release accepted, except as listed below.
2. **It keeps its meaning.** The same contract gives the same result for the same data. We do not quietly change a default.
3. **Renames keep the old name.** The old spelling goes on working until the notice period ends.
4. **Removals get notice.** A setting is marked deprecated at least **six months** before it is removed. The changelog names what replaces it.
5. **An upgrade comes with its fix.** When a contract has to change, the release says exactly what to change, and includes a command that does it wherever that can be done safely.

## The exceptions

We may change something without the notice period when:

- it is a **security or data loss** problem;
- a setting **never had any effect**, so refusing it shows a mistake that was already there;
- a runtime did not do what the specification says. The runtime is then corrected.

Each one is listed under **Breaking** in the [changelog](https://github.com/LakeLogic/open-lakehouse-contract/blob/main/CHANGELOG.md), with the reason.

## How often it changes

New settings are released together, **at most once a month**. Fixes are released when they are ready.

## How to rely on it

- **Pin the version** you validate with, and upgrade on purpose: `pip install "open-lakehouse-contract==X.Y.Z"`.
- **Validate in CI** with `olc validate`, before the upgrade reaches production.
- **Check a runtime** against the [conformance suite](../reference/conformance.md), which compares behaviour, not only structure.

## What 1.0 will mean

We will call it 1.0 when all of these are true:

- no contract has needed a change to stay valid for six months;
- contracts from earlier releases are checked automatically before every release;
- at least one organisation outside LakeLogic runs it in production and agrees to be named.

From 1.0, a breaking change needs a new major version, and the previous one is supported for at least **twelve months**.
