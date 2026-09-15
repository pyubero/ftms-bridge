class_name DebugKeyboardInput
extends Node

## Keyboard-driven CyclingInput source for hardware-free development
## (docs/phase-2-specs.md §3). Same provider contract as FTMSDevice (see CyclingInput's header):
## get_cycling_input() returns the last-known snapshot, source="keyboard". It only
## ever holds the last value set by the keys — it never extrapolates or invents
## data, exactly like the real source (smoothing stays BikeController's job).
##
## Keys are chosen to not collide with main.gd's E/R/S/X control keys:
##   ↑ / ↓  ramp power up/down      ← / →  ramp cadence down/up

## Watts added/removed per second while the key is held.
@export var power_ramp: float = 200.0
## RPM added/removed per second while the key is held.
@export var cadence_ramp: float = 60.0
@export var max_power: int = 600
@export var max_cadence: float = 150.0

var _input := CyclingInput.new()   # single reused snapshot (last-known sample)


func _ready() -> void:
	_input.source = "keyboard"


func _process(delta: float) -> void:
	var p := float(_input.power)
	if Input.is_key_pressed(KEY_UP):
		p += power_ramp * delta
	if Input.is_key_pressed(KEY_DOWN):
		p -= power_ramp * delta
	var c := _input.cadence
	if Input.is_key_pressed(KEY_RIGHT):
		c += cadence_ramp * delta
	if Input.is_key_pressed(KEY_LEFT):
		c -= cadence_ramp * delta
	_input.power = int(clampf(p, 0.0, float(max_power)))
	_input.cadence = clampf(c, 0.0, max_cadence)
	# Engine time, matching FTMSDevice's stamping so staleness is comparable.
	_input.timestamp = Time.get_ticks_msec() / 1000.0


# ── Source provider (the swap boundary consumed by BikeController) ──
func get_cycling_input() -> CyclingInput:
	return _input
