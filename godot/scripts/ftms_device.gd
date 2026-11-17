class_name FTMSDevice
extends Node

## Thin GDScript WebSocketPeer client of the Phase-0 Python bridge
## (docs/phase-1-specs.md §3, phase-0-specs.md §3). Wraps a single FTMS trainer connection: exposes telemetry, capabilities
## discovered at runtime from the device, and an explicit mode-based control API,
## and re-exposes the bridge's connection lifecycle as Godot signals.
##
## The bridge is authoritative: it discovers capabilities/ranges from the device's
## own FTMS characteristics, and it gates every control write (rejecting
## unsupported/out-of-range commands before any bytes hit the wire) and replies
## with a control_result. This client mirrors that state; it never assumes
## anything from a device name or model (device-agnostic invariant).
##
## Two connection layers converge on the same signals:
##   - trainer <-> bridge (BLE): the bridge sends disconnect/reconnecting/
##     reconnected frames, mapped 1:1 below.
##   - bridge <-> Godot (WebSocket): if the bridge process itself dies, we detect
##     the closed socket and auto-redial on a fixed cadence.

# ── Control mode model (docs/phase-1-specs.md §3): modes are mutually exclusive on hardware ──
enum ControlMode { NONE, ERG, RESISTANCE, SIM }

const _MODE_FROM_STRING := {
	"erg": ControlMode.ERG,
	"resistance": ControlMode.RESISTANCE,
	"sim": ControlMode.SIM,
}

@export var url: String = "ws://127.0.0.1:8765"
## Fixed cadence for re-dialing the bridge WebSocket after an unexpected close.
@export var reconnect_interval: float = 2.0

# ── Telemetry (read-only for consumers) ──
var power: int = 0
var cadence: float = 0.0
var speed: float = 0.0
var heart_rate: int = 0
## Engine time (seconds) of the most recent telemetry sample, so consumers can
## detect staleness independent of BikeController's smoothing (docs/phase-1-specs.md §3).
var last_update_time: float = 0.0

# ── Capabilities (populated on the connect frame; false/zero until reported) ──
var supports_target_power: bool = false
var supports_target_resistance: bool = false
var supports_target_gradient: bool = false
var power_range: Vector2 = Vector2.ZERO       ## (min, max) watts; ZERO if not reported
var resistance_range: Vector2 = Vector2.ZERO  ## (min, max) level; ZERO if not reported
var incline_range: Vector2 = Vector2.ZERO     ## (min, max) incline %; ZERO if not reported (optional even with SIM)

## Reflects the last mode successfully set (or restored after a reconnect).
var current_mode: int = ControlMode.NONE
## True while the bridge reports a live trainer connection. (Not `is_connected`:
## that name is Object.is_connected(), and GDScript rejects shadowing it.)
var trainer_connected: bool = false

# ── Signals (docs/phase-1-specs.md §3) ──
signal on_connect()
signal on_disconnect(reason: String)
signal on_reconnecting(attempt: int)
signal on_reconnected()
signal on_telemetry_updated()
signal on_control_accepted(mode: int)
signal on_control_rejected(mode: int, reason: String)

var _socket: WebSocketPeer = null
var _input := CyclingInput.new()   # single reused snapshot (last-known sample)
var _connected_once: bool = false  # have we ever received a connect frame?
var _link_down: bool = false       # currently in a WS-down episode?
var _reconnect_countdown: float = 0.0
var _ws_attempt: int = 0


func _ready() -> void:
	_input.source = "ftms"
	_dial()


func _process(delta: float) -> void:
	if _socket == null:
		return
	_socket.poll()
	match _socket.get_ready_state():
		WebSocketPeer.STATE_OPEN:
			if _link_down:
				# Socket is back: the WS-down episode is over, whatever frames follow
				# (the bridge greets with connect, plus disconnect if the trainer is down).
				_link_down = false
				_ws_attempt = 0
			_drain_packets()
		WebSocketPeer.STATE_CLOSING:
			pass  # keep polling until the close completes
		WebSocketPeer.STATE_CLOSED:
			_handle_closed(delta)


# ── Source provider (the swap boundary consumed by BikeController) ──
func get_cycling_input() -> CyclingInput:
	return _input


# ── Control API (mode model) ──
func set_mode_erg(target_watts: int) -> void:
	_send({"cmd": "set_mode_erg", "watts": target_watts})


func set_mode_resistance(target_level: float) -> void:
	_send({"cmd": "set_mode_resistance", "level": target_level})


func set_mode_sim(grade_percent: float, wind_speed: float = 0.0,
		crr: float = 0.0, cw: float = 0.0) -> void:
	_send({"cmd": "set_mode_sim", "grade": grade_percent,
		"wind": wind_speed, "crr": crr, "cw": cw})


func _send(command: Dictionary) -> void:
	if _socket == null or _socket.get_ready_state() != WebSocketPeer.STATE_OPEN:
		push_warning("FTMSDevice: bridge not connected; dropped %s" % command.get("cmd"))
		return
	_socket.send_text(JSON.stringify(command))


# ── WebSocket lifecycle ──
func _dial() -> void:
	_socket = WebSocketPeer.new()
	var err := _socket.connect_to_url(url)
	if err != OK:
		# Treated as a failed attempt; _handle_closed will retry on the next tick.
		push_warning("FTMSDevice: connect_to_url(%s) failed: %s" % [url, err])


func _handle_closed(delta: float) -> void:
	if not _link_down:
		_link_down = true
		trainer_connected = false
		_ws_attempt = 0
		_reconnect_countdown = reconnect_interval
		if _connected_once:
			# Only meaningful after a real connection; silent while first dialing.
			on_disconnect.emit("bridge connection closed")
		return
	_reconnect_countdown -= delta
	if _reconnect_countdown <= 0.0:
		_ws_attempt += 1
		on_reconnecting.emit(_ws_attempt)
		_reconnect_countdown = reconnect_interval
		_dial()


func _drain_packets() -> void:
	while _socket.get_available_packet_count() > 0:
		var pkt := _socket.get_packet()
		if not _socket.was_string_packet():
			continue  # bridge only sends JSON text frames
		var parsed: Variant = JSON.parse_string(pkt.get_string_from_utf8())
		if typeof(parsed) == TYPE_DICTIONARY:
			_dispatch(parsed)


# ── Frame dispatch (docs/phase-0-specs.md §3 wire format) ──
func _dispatch(frame: Dictionary) -> void:
	match frame.get("type", ""):
		"connect":
			_apply_capabilities(frame.get("capabilities", {}))
			# The bridge's mode on join: still active after a WS blip, NONE after a
			# bridge restart.
			current_mode = _mode_from(frame.get("mode", ""))
			trainer_connected = true
			if _connected_once:
				on_reconnected.emit()
			else:
				_connected_once = true
				on_connect.emit()
		"telemetry":
			_apply_telemetry(frame)
		"disconnect":
			trainer_connected = false
			on_disconnect.emit(str(frame.get("reason", "")))
		"reconnecting":
			on_reconnecting.emit(int(frame.get("attempt", 0)))
		"reconnected":
			trainer_connected = true
			on_reconnected.emit()
		"mode_restored":
			# A failed restore leaves the trainer uncontrolled, not in the old mode.
			if bool(frame.get("accepted", false)):
				current_mode = _mode_from(frame.get("mode", ""))
			else:
				current_mode = ControlMode.NONE
		"control_result":
			var mode := _mode_from(frame.get("mode", ""))
			if bool(frame.get("accepted", false)):
				current_mode = mode
				on_control_accepted.emit(mode)
			else:
				on_control_rejected.emit(mode, str(frame.get("reason", "")))
		"error":
			push_warning("FTMSDevice: bridge error: %s" % frame.get("reason", ""))


func _apply_capabilities(caps: Dictionary) -> void:
	supports_target_power = bool(caps.get("supports_target_power", false))
	supports_target_resistance = bool(caps.get("supports_target_resistance", false))
	supports_target_gradient = bool(caps.get("supports_target_gradient", false))
	power_range = _range_to_vector2(caps.get("power_range"))
	resistance_range = _range_to_vector2(caps.get("resistance_range"))
	# Bridge sends the incline range under the wire key "gradient_range"; the API
	# names it incline_range here. It is the optional Supported Inclination Range
	# (0x2AD5), NOT the SIM flag (Feature bit 13 -> supports_target_gradient).
	incline_range = _range_to_vector2(caps.get("gradient_range"))


func _apply_telemetry(frame: Dictionary) -> void:
	# Missing fields arrive as null (stable key set); keep the prior value so a
	# device that doesn't report cadence doesn't zero it out every frame.
	if frame.get("power") != null:
		power = int(frame["power"])
	if frame.get("cadence") != null:
		cadence = float(frame["cadence"])
	if frame.get("speed") != null:
		speed = float(frame["speed"])
	if frame.get("heart_rate") != null:
		heart_rate = int(frame["heart_rate"])
	# Stamp with engine time (not the bridge clock) so staleness is measured
	# against Godot's own timeline.
	last_update_time = Time.get_ticks_msec() / 1000.0
	_input.power = power
	_input.cadence = cadence
	_input.timestamp = last_update_time
	on_telemetry_updated.emit()


func _mode_from(mode_string: Variant) -> int:
	return _MODE_FROM_STRING.get(str(mode_string), ControlMode.NONE)


func _range_to_vector2(r: Variant) -> Vector2:
	# Bridge sends [min, max, step] or null.
	if r is Array and r.size() >= 2 and r[0] != null and r[1] != null:
		return Vector2(float(r[0]), float(r[1]))
	return Vector2.ZERO
