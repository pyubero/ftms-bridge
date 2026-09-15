class_name BikeController
extends Node2D

## Consumes a CyclingInput each physics tick and turns it into forward motion
## (docs/phase-1-specs.md §5). It knows nothing about FTMS, BLE, or the WebSocket bridge — it
## only ever reads a CyclingInput from an assigned provider. That is the swap
## boundary the prototype exists to validate: in Phase 2 a keyboard/synthetic
## source will feed the exact same input with no change here.
##
## The physics/gearing model is deliberately a placeholder: velocity is simply
## proportional to (smoothed) power. Smoothing lives here, on top of the held
## last-known sample, because CyclingInput itself never extrapolates.

## Any node exposing `get_cycling_input() -> CyclingInput` (e.g. FTMSDevice).
@export var provider_path: NodePath
## The Node2D moved to visualise forward motion (a placeholder marker).
@export var target_path: NodePath

## Stub physics: pixels/second of travel per watt of smoothed power.
@export var speed_per_watt: float = 1.5
## EMA factor for smoothing between device-cadence samples (0 = frozen, 1 = raw).
@export_range(0.0, 1.0) var smoothing: float = 0.12

var _provider: Node = null
var _target: Node2D = null
var _smoothed_power: float = 0.0


func _ready() -> void:
	if not provider_path.is_empty():
		_provider = get_node_or_null(provider_path)
	if _provider != null and not _provider.has_method("get_cycling_input"):
		push_warning("BikeController: provider has no get_cycling_input(); ignoring")
		_provider = null
	if not target_path.is_empty():
		_target = get_node_or_null(target_path) as Node2D


func _physics_process(delta: float) -> void:
	if _provider == null:
		return
	var input: CyclingInput = _provider.get_cycling_input()
	if input == null:
		return
	# Smooth on top of the held sample (device cadence ~1-4 Hz vs 60 Hz physics).
	_smoothed_power = lerp(_smoothed_power, float(input.power), smoothing)
	if _target != null:
		_target.position.x += _smoothed_power * speed_per_watt * delta
		# Loop the marker across the viewport so motion stays visible.
		var width := get_viewport_rect().size.x
		if width > 0.0 and _target.position.x > width:
			_target.position.x -= width


## Current smoothed forward speed (px/s) — handy for a HUD / debugging.
func get_speed() -> float:
	return _smoothed_power * speed_per_watt
