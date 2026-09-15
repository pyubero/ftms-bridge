# Phase 2 — DebugKeyboardInput swap (Reference)

> **Status: code-complete, hardware/Godot acceptance pending (all 🔧).** The
> keyboard source, the runtime source-switch, and the demo wiring are written and
> statically consistent, but the dev box has **no Godot**, so the swap is proven
> only by the guided run in [`../godot/README.md`](../godot/README.md). This file
> is the consolidated Phase-2 reference. See also the Phase-1 client core + API
> design ([`phase-1-specs.md`](phase-1-specs.md)); status is the milestone table
> in §6 below and the [README roadmap](../README.md#status--roadmap).

---

## 1. Overview & scope

Phase 2 adds a **second `CyclingInput` source** (keyboard) and proves
`BikeController` is genuinely agnostic to which source feeds it — **the
prototype's primary success criterion**. If the exact same `BikeController` can be
driven by a real trainer *and* by the keyboard, with no changes to it, the design's
core premise (a clean, swappable input boundary) holds.

Two new files, plus small edits to the demo harness — and, crucially, **zero edits
to `bike_controller.gd`**:

- `godot/scripts/debug_keyboard_input.gd` — the keyboard source
- `godot/scripts/input_router.gd` — the runtime source selector
- edits: `scripts/cycling_input.gd` (contract doc), `scripts/main.gd` +
  `scenes/main.tscn` (wiring, keys, HUD)

Gamepad input is a deferred/optional extension of the same contract, not a Phase-2
milestone.

---

## 2. The source-provider contract (formalized — M2.1)

A **source provider** is any `Node` exposing:

```gdscript
get_cycling_input() -> CyclingInput
```

returning its *last-known* snapshot (never extrapolated; sample-hold contract,
[`phase-1-specs.md`](phase-1-specs.md) §4). Consumers
(`BikeController`) depend only on that one method — no source-specific types — so
any provider is interchangeable. The contract is documented in one place, the
header of `scripts/cycling_input.gd`. Providers in the project:

| Provider | `source` | Role |
|---|---|---|
| `FTMSDevice` | `"ftms"` | real trainer telemetry (Phase 1) |
| `DebugKeyboardInput` | `"keyboard"` | hardware-free dev source |
| `InputRouter` | (forwards) | mux — forwards the active provider's snapshot |

`FTMSDevice` was left **unchanged** (it already conformed) and `BikeController`
already duck-typed the method, so "formalizing" the contract was documentation plus
two new conformers.

---

## 3. `DebugKeyboardInput` (scripts/debug_keyboard_input.gd — M2.2)

`class_name DebugKeyboardInput extends Node`. Holds one reused `CyclingInput` with
`source="keyboard"`. In `_process(delta)` it ramps from **held** keys and writes
the snapshot:

- `↑`/`↓` → power ± `power_ramp` (default 200 W/s), clamped `[0, max_power]` (600)
- `←`/`→` → cadence ± `cadence_ramp` (default 60 rpm/s), clamped `[0, max_cadence]`
  (150)
- stamps `timestamp = Time.get_ticks_msec()/1000.0` (engine time, matching
  `FTMSDevice`)

It honors the **sample-hold** contract: it only ever holds the last value the keys
set — it never invents or extrapolates data, exactly like the real source. Keys are
chosen to avoid the harness's `E/R/S/X` control keys. `get_cycling_input()` returns
the snapshot.

---

## 4. `InputRouter` (scripts/input_router.gd — M2.4)

`class_name InputRouter extends Node`. A **multiplexer** that forwards the active
source's snapshot: `enum Source { FTMS, KEYBOARD }`, `@export ftms_path`,
`@export keyboard_path`, `@export active` (default `FTMS`). It resolves both
sources in `_ready()`, exposes `set_active(source)`, and:

```gdscript
func get_cycling_input() -> CyclingInput:
    var src = _sources.get(active)
    if src != null and src.has_method("get_cycling_input"):
        return src.get_cycling_input()
    return null   # BikeController early-returns on a null input
```

### Why it exists (the crux of Phase 2)

The goal is to flip between trainer and keyboard **while the app runs, without
touching `BikeController`**. But `BikeController` resolves its provider **once in
`_ready()`** and caches it (see [`phase-1-specs.md`](phase-1-specs.md) §5) — telling
it "use the other source now" would do nothing.

`InputRouter` solves it like a **switchboard / input-select button**:
`BikeController` is plugged into the router permanently and never changes; the
router holds both sources and passes along whichever is selected. Because the
router *itself* implements `get_cycling_input()`, it looks exactly like a source to
the consumer and like a consumer to the two real sources — so it drops in with no
special-casing, and it doubles as proof that the provider contract **composes**.

Alternatives rejected: editing `BikeController` to add a `set_provider()` (the
milestones require it stay untouched); swapping/reparenting the node at
`provider_path` (fragile — the reference is already cached). The mux is ~25 lines
and the minimal correct mechanism.

---

## 5. Runtime swap in the harness (M2.3 + M2.4)

`scenes/main.tscn` gains `DebugKeyboardInput` and `InputRouter` nodes;
`BikeController.provider_path` points at `../InputRouter` (its paths point at the
two sources). `scripts/main.gd`:

- `1` → `router.set_active(FTMS)`, `2` → `router.set_active(KEYBOARD)`
- a HUD `SourceLabel` shows the active source **and the exact snapshot
  `BikeController` is consuming** (`router.get_cycling_input()`), so the swap is
  visible — switching source changes what drives the marker.

**The validation:** `bike_controller.gd` is unmodified across all of Phase 2
(confirmable with `git diff --stat`), yet it's driven interchangeably by trainer
and keyboard. That untouched file *is* the passing test of the core premise.

---

## 6. Milestone status (M2.1 – M2.5)

| # | What it delivers | Status |
|---|---|---|
| M2.1 | Provider contract documented; `FTMSDevice` unchanged; `BikeController` contract-only | 🔧 (fully verifiable here — met; kept 🔧 with the phase) |
| M2.2 | `DebugKeyboardInput` (`source="keyboard"`, ramped, sample-hold) | 🔧 code-complete — Godot run pending |
| M2.3 | Source-agnostic swap, `bike_controller.gd` untouched | 🔧 wired via router; diff clean — on-screen motion unverified here |
| M2.4 | Runtime FTMS↔keyboard switch (`InputRouter` + `1`/`2` keys) | 🔧 code-complete — live toggle unverified here |
| M2.5 | Guided manual acceptance (swap both ways) | 🔧 runbook written (`../godot/README.md`) — hardware run pending |

---

## 7. Architecture decisions (Phase 2)

Format: `YYYY-MM-DD — decision — reason`

- 2026-09-15 — runtime source-switch uses an `InputRouter` mux (itself a
  `get_cycling_input()` provider forwarding the active source) rather than editing
  `BikeController` — the consumer caches its provider in `_ready()`, and M2.3/M2.4
  require it stay untouched; the mux also proves the provider contract composes.
- 2026-09-15 — the source-provider contract is a documented duck-typed convention
  (`get_cycling_input() -> CyclingInput`), not a base class — GDScript has no
  interfaces, and a base class would force a change to the already-conforming
  `FTMSDevice`; duck-typing keeps every provider independent.
- 2026-09-15 — `DebugKeyboardInput` holds the last key-set value (sample-hold) and
  never extrapolates — it must behave like the real source so `BikeController`'s
  smoothing is exercised identically under either source.
- 2026-09-15 — keyboard-only for Phase 2; gamepad is a deferred extension of the
  same contract — keeps the swap-validation goal minimal (programmer's call).
