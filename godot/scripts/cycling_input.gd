class_name CyclingInput
extends Resource

## Plain-data, transport-agnostic snapshot of rider input (docs/phase-1-specs.md §4).
##
## Whatever source is active (FTMSDevice now; a keyboard/synthetic source in
## Phase 2) fills this in. It always holds the *last known* sample and never
## extrapolates or invents data — smoothing/interpolation is BikeController's job
## (docs/phase-1-specs.md §5). BikeController consumes only this type and has no knowledge of
## FTMS, BLE, or the WebSocket bridge; that is the swap boundary being validated.
##
## ── Source provider contract (the swap boundary; docs/phase-1-specs.md §4, phase-2-specs.md §2) ──
## A "source provider" is any Node exposing:
##     get_cycling_input() -> CyclingInput
## returning its *last-known* snapshot (never extrapolated). Consumers
## (BikeController) depend only on that one method — no source-specific types —
## so any provider is interchangeable. Providers in this project:
##   - FTMSDevice          — real trainer telemetry (source="ftms")
##   - DebugKeyboardInput  — keyboard-driven, hardware-free dev (source="keyboard")
##   - InputRouter         — a mux: forwards the active provider's snapshot, so the
##                           active source can be swapped at runtime and is itself a
##                           provider (the contract composes).

var power: int = 0          ## watts
var cadence: float = 0.0    ## rpm
var timestamp: float = 0.0  ## engine time (seconds) of the sample this reflects
var source: String = ""     ## "ftms" | "keyboard" | "synthetic"
