# Milestones

Progress tracker for the FTMS bridge (Phase 0). See [`SPECS.md`](./SPECS.md) for
the full design and [`README.md`](./README.md) for scope. Detailed per-milestone
proof notes are archived in [`docs/phase-0-specs.md`](./docs/phase-0-specs.md) §9.

> **Keep this file honest.** A milestone counts as done only when its *done when*
> criterion is met — not when the code merely exists. When one finishes: mark it
> ✅ with the date, and move **Current focus** to the next.

**Current focus:** M0.10 — Packaging, distribution & deployment. Packaging is
implemented and locally verified (PyInstaller portable binary builds + launches;
`set-mode` dry run byte-identical). Remaining to close it: a CI release build on a
clean machine + a hardware telemetry/control round-trip from the binary. (M0.7
acceptance and the bundled M0.8 BLE smoke both PASSED on hardware 2026-09-15.)

> **Device-agnostic invariant (applies to every milestone).** The bridge must work
> with any FTMS-compliant trainer. Discover capabilities, ranges, and available
> fields at runtime from the device's own FTMS characteristics — never hardcode
> assumptions from the D100 (or any model). The D100 is only our development device.

---

## Phase 0 — Python bridge (this folder, active)

Status detail and what proved each milestone: [`docs/phase-0-specs.md`](./docs/phase-0-specs.md) §9.

| # | Milestone | Status |
|------|-----------|--------|
| M0.1 | Scaffolding (clean-env install + entry point) | ✅ done 2026-09-10 |
| M0.2 | Scan + connect + capability discovery | ✅ done 2026-09-10 |
| M0.3 | Telemetry parse (Indoor Bike Data) | ✅ done 2026-09-10 |
| M0.4 | Control point (ERG/RESISTANCE/SIM mode model) | ✅ done 2026-09-10 |
| M0.5 | Reconnection (auto background reconnect) | ✅ done 2026-09-10 |
| M0.6 | WebSocket server (`ws://127.0.0.1:8765`) | ✅ done 2026-09-10 |
| M0.7 | Standalone end-to-end acceptance (no Godot) | ✅ done 2026-09-15 |
| M0.8 | Production-readiness refactor (`ftmsbridge/` package) | ✅ done 2026-09-15 |
| M0.9 | Test suite (unit + WS integration, no hardware) | ✅ done 2026-09-10 |
| M0.10 | Packaging, distribution & deployment | 🔧 packaging done 2026-09-15 — acceptance pending (CI build + hardware round-trip) |

---

## Later phases (tracked, deferred — not worked in this folder)

Reference only; these belong to the Godot side and follow-up specs. Do not start
them here. See [`SPECS.md §4`](./SPECS.md).

- [ ] **Phase 1** — GDScript `FTMSDevice` (WebSocket client) + `CyclingInput` +
  stub `BikeController`; prove telemetry and mode-switching round-trip end-to-end.
- [ ] **Phase 2** — `DebugKeyboardInput` alternative source; confirm
  `BikeController` is source-agnostic. *(The prototype's primary success criterion.)*
- [ ] **Phase 3** — Evaluate whether the API shape held up, before any native
  GDExtension / BLE-GATT work begins.

---

> **Hardware note:** the Van Rysel D100 (our *development* device — the bridge
> itself is device-agnostic) is single-channel BLE, so only one app can hold the
> trainer at a time. M0.4 and M0.7 require Zwift (or any other client) to be
> disconnected first.
