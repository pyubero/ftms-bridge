class_name InputRouter
extends Node

## A source multiplexer: forwards the *active* provider's CyclingInput so the
## source feeding a consumer can be swapped at runtime (docs/phase-2-specs.md §4, M2.4).
##
## Why this exists: BikeController resolves its provider once in _ready() and
## never re-reads it, so switching sources live without editing BikeController
## requires a stable node it points at permanently. InputRouter is that node —
## and, by implementing get_cycling_input() itself, it *is* a provider too, so the
## swap boundary composes with zero consumer knowledge of which source is live.

enum Source { FTMS, KEYBOARD }

@export var ftms_path: NodePath
@export var keyboard_path: NodePath
## Which source is currently forwarded to consumers.
@export var active: Source = Source.FTMS

var _sources := {}


func _ready() -> void:
	_sources[Source.FTMS] = get_node_or_null(ftms_path)
	_sources[Source.KEYBOARD] = get_node_or_null(keyboard_path)


func set_active(source: Source) -> void:
	active = source


# ── Source provider: forward the active source's last-known snapshot ──
func get_cycling_input() -> CyclingInput:
	var src: Node = _sources.get(active)
	if src != null and src.has_method("get_cycling_input"):
		return src.get_cycling_input()
	return null  # BikeController early-returns on a null input
