extends Node2D

## Phase 1 demo harness: wires FTMSDevice + BikeController to a debug HUD and a
## few keys so the telemetry -> motion path and the control round-trip can be
## observed by hand against the real bridge. This is scaffolding, not part of the
## reusable API (FTMSDevice / CyclingInput / BikeController stay UI-agnostic).
##
## Keys:  1 = FTMS source   2 = keyboard source (swap the input feeding the bike)
##        ↑/↓ = keyboard power   ←/→ = keyboard cadence
##        E = ERG (mid power range)   R = RESISTANCE (mid range)   S = SIM (3%%)
##        X = ERG out-of-range (expect on_control_rejected)

const MODE_NAMES := ["NONE", "ERG", "RESISTANCE", "SIM"]
const SOURCE_NAMES := ["FTMS", "keyboard"]  # indexed by InputRouter.Source

@onready var device: FTMSDevice = $FTMSDevice
@onready var bike: BikeController = $BikeController
@onready var router: InputRouter = $InputRouter
@onready var conn_label: Label = %ConnLabel
@onready var telemetry_label: Label = %TelemetryLabel
@onready var caps_label: Label = %CapsLabel
@onready var mode_label: Label = %ModeLabel
@onready var source_label: Label = %SourceLabel
@onready var log_label: Label = %LogLabel

var _log_lines: Array[String] = []


func _ready() -> void:
	device.on_connect.connect(_on_connect)
	device.on_disconnect.connect(func(reason): _log("disconnect: " + reason))
	device.on_reconnecting.connect(func(attempt): _log("reconnecting #%d" % attempt))
	device.on_reconnected.connect(func():
		_show_caps()  # a restarted bridge may report different capabilities
		_log("reconnected"))
	device.on_control_accepted.connect(func(mode): _log("control accepted: " + MODE_NAMES[mode]))
	device.on_control_rejected.connect(func(mode, reason):
		_log("control REJECTED %s: %s" % [MODE_NAMES[mode], reason]))
	caps_label.text = "capabilities: (waiting for connect)"
	_log("dialing %s" % device.url)


func _process(_delta: float) -> void:
	conn_label.text = "trainer: %s" % ("connected" if device.trainer_connected else "disconnected")
	var age := (Time.get_ticks_msec() / 1000.0) - device.last_update_time
	telemetry_label.text = "power %d W   cadence %.0f rpm   speed %.1f km/h   HR %d   (sample %.1fs ago)" % [
		device.power, device.cadence, device.speed, device.heart_rate, age]
	mode_label.text = "mode: %s   |   marker speed: %.0f px/s" % [
		MODE_NAMES[device.current_mode], bike.get_speed()]
	# The active snapshot BikeController is actually consuming (via the router),
	# so the swap is visible: switching source changes what drives the marker.
	var active: CyclingInput = router.get_cycling_input()
	if active != null:
		source_label.text = "input source: %s   |   feeding bike: power %d W   cadence %.0f rpm" % [
			SOURCE_NAMES[router.active], active.power, active.cadence]


func _on_connect() -> void:
	_show_caps()
	_log("connected")


func _show_caps() -> void:
	caps_label.text = "capabilities: ERG=%s (%s)  RESISTANCE=%s (%s)  SIM=%s (%s)" % [
		device.supports_target_power, _fmt_range(device.power_range),
		device.supports_target_resistance, _fmt_range(device.resistance_range),
		device.supports_target_gradient, _fmt_range(device.incline_range)]


func _unhandled_input(event: InputEvent) -> void:
	if not (event is InputEventKey and event.pressed and not event.echo):
		return
	match event.keycode:
		KEY_1:
			router.set_active(InputRouter.Source.FTMS)
			_log("input source -> FTMS")
		KEY_2:
			router.set_active(InputRouter.Source.KEYBOARD)
			_log("input source -> keyboard")
		KEY_E:
			device.set_mode_erg(_mid(device.power_range, 150))
		KEY_R:
			device.set_mode_resistance(float(_mid(device.resistance_range, 5)))
		KEY_S:
			device.set_mode_sim(3.0)
		KEY_X:
			var over := (int(device.power_range.y) + 1000) if device.power_range.y > 0.0 else 99999
			device.set_mode_erg(over)


func _mid(r: Vector2, fallback: int) -> int:
	if r.y > 0.0:
		return int((r.x + r.y) / 2.0)
	return fallback


func _fmt_range(r: Vector2) -> String:
	return "n/a" if r == Vector2.ZERO else "%d-%d" % [int(r.x), int(r.y)]


func _log(line: String) -> void:
	_log_lines.append(line)
	if _log_lines.size() > 8:
		_log_lines.pop_front()
	log_label.text = "\n".join(_log_lines)
