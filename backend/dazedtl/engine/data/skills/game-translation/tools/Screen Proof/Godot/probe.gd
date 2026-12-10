extends Node

const LABELS_HEADER := "__LABELS_HEADER__"
const BOXES_HEADER := "__BOXES_HEADER__"

var _output_dir := ""
var _last_ack := ""
var _poll_accum := 0.0
var _once_frames := 0
var _once_done := false
var _boxes_seen := {}

func _ready() -> void:
	_output_dir = OS.get_executable_path().get_base_dir().path_join("screen-proof")
	DirAccess.make_dir_recursive_absolute(_output_dir)
	var info := FileAccess.open(_output_dir.path_join("probe-info.txt"), FileAccess.WRITE)
	if info:
		info.store_string("godot")
		info.close()

func _process(delta: float) -> void:
	var once_path := _output_dir.path_join("probe-once.txt")
	if not _once_done and FileAccess.file_exists(once_path):
		_once_frames += 1
		if _once_frames >= 20:
			_once_done = true
			_capture_screen("title")
			var done := FileAccess.open(_output_dir.path_join("done.txt"), FileAccess.WRITE)
			if done:
				done.store_string("done")
				done.close()
			return

	_poll_accum += delta
	if _poll_accum < 0.05:
		return
	_poll_accum = 0.0

	var req_path := _output_dir.path_join("probe-req.txt")
	if not FileAccess.file_exists(req_path):
		return
	var f := FileAccess.open(req_path, FileAccess.READ)
	if not f:
		return
	var screen_id := f.get_as_text().strip_edges()
	f.close()
	if screen_id.is_empty() or screen_id == _last_ack:
		return
	_capture_screen(screen_id)
	_last_ack = screen_id
	var ack := FileAccess.open(_output_dir.path_join("probe-ack.txt"), FileAccess.WRITE)
	if ack:
		ack.store_string(screen_id)
		ack.close()

func _esc(s: String) -> String:
	return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\r", "").replace("\n", "\\n")

func _node_box_name(node: Node) -> String:
	var root := get_tree().current_scene
	if root and root.is_ancestor_of(node):
		return String(root.get_path_to(node))
	return String(node.get_path())

func _read_existing(path: String, header: String) -> PackedStringArray:
	var lines := PackedStringArray()
	if not FileAccess.file_exists(path):
		lines.append(header)
		return lines
	var rf := FileAccess.open(path, FileAccess.READ)
	if rf:
		var existing := rf.get_as_text()
		rf.close()
		if existing.ends_with("\n"):
			existing = existing.substr(0, existing.length() - 1)
		if existing.is_empty():
			lines.append(header)
		else:
			lines.append(existing)
	else:
		lines.append(header)
	return lines

func _capture_screen(screen_id: String) -> void:
	var labels_path := _output_dir.path_join("labels.tsv")
	var boxes_path := _output_dir.path_join("boxes.tsv")
	var label_lines := _read_existing(labels_path, LABELS_HEADER)
	var box_lines := _read_existing(boxes_path, BOXES_HEADER)

	var vp := get_viewport()
	var vp_size := vp.get_visible_rect().size if vp else Vector2.ZERO
	var sw := int(round(vp_size.x))
	var sh := int(round(vp_size.y))
	var root := get_tree().root
	if root:
		_walk(root, screen_id, sw, sh, label_lines, box_lines)

	var wf := FileAccess.open(labels_path, FileAccess.WRITE)
	if wf:
		wf.store_string("\n".join(label_lines) + "\n")
		wf.close()
	var wb := FileAccess.open(boxes_path, FileAccess.WRITE)
	if wb:
		wb.store_string("\n".join(box_lines) + "\n")
		wb.close()

func _walk(node: Node, screen_id: String, sw: int, sh: int, label_lines: PackedStringArray, box_lines: PackedStringArray) -> void:
	if node is CanvasItem and not (node as CanvasItem).is_visible_in_tree():
		return
	if node is Control:
		var ctrl := node as Control
		var txt := ""
		var font: Font = null
		var font_size := 16
		var truncated := false
		var rows := 1
		var line_width := 0.0
		var box_width := ctrl.size.x
		var matched := false

		if ctrl is Label:
			matched = true
			var lbl := ctrl as Label
			txt = lbl.text
			font = lbl.get_theme_font("font")
			font_size = lbl.get_theme_font_size("font_size")
			for ln in txt.split("\n"):
				var w := font.get_string_size(ln, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x if font else 0.0
				if w > line_width:
					line_width = w
			rows = maxi(1, lbl.get_line_count())
			var wrapped := lbl.autowrap_mode != TextServer.AUTOWRAP_OFF
			if (lbl.clip_text or lbl.text_overrun_behavior != TextServer.OVERRUN_NO_TRIMMING) and not wrapped and line_width > box_width + 1.0:
				truncated = true
			if lbl.max_lines_visible >= 0 and lbl.get_line_count() > lbl.max_lines_visible:
				truncated = true
		elif ctrl is RichTextLabel:
			matched = true
			var rtl := ctrl as RichTextLabel
			txt = rtl.get_parsed_text()
			font = rtl.get_theme_font("normal_font")
			font_size = rtl.get_theme_font_size("normal_font_size")
			line_width = float(rtl.get_content_width())
			rows = maxi(1, rtl.get_line_count())
			if rtl.clip_contents and (line_width > box_width + 1.0 or float(rtl.get_content_height()) > ctrl.size.y + 1.0):
				truncated = true
		elif ctrl is BaseButton:
			if ctrl is Button:
				matched = true
				var btn := ctrl as Button
				txt = btn.text
				font = btn.get_theme_font("font")
				font_size = btn.get_theme_font_size("font_size")
				for ln in txt.split("\n"):
					var w := font.get_string_size(ln, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x if font else 0.0
					if w > line_width:
						line_width = w
				if btn.clip_text and line_width > box_width + 1.0:
					truncated = true
		elif ctrl is LineEdit:
			matched = true
			var le := ctrl as LineEdit
			txt = le.text if not le.text.is_empty() else le.placeholder_text
			font = le.get_theme_font("font")
			font_size = le.get_theme_font_size("font_size")
			line_width = font.get_string_size(txt, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x if font else 0.0
			if line_width > box_width + 1.0:
				truncated = true
		elif ctrl is TextEdit:
			matched = true
			var te := ctrl as TextEdit
			txt = te.text if not te.text.is_empty() else te.placeholder_text
			font = te.get_theme_font("font")
			font_size = te.get_theme_font_size("font_size")
			rows = maxi(1, te.get_line_count())
			for ln in txt.split("\n"):
				var w := font.get_string_size(ln, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x if font else 0.0
				if w > line_width:
					line_width = w
			if te.wrap_mode == TextEdit.LINE_WRAPPING_NONE and line_width > box_width + 1.0:
				truncated = true

		if matched and not txt.strip_edges().is_empty():
			var rect := ctrl.get_global_rect()
			var bname := _node_box_name(ctrl)
			var clean := _esc(txt)
			var scroll_w := int(round(maxf(0.0, line_width)))
			label_lines.append("%s\t%s\t%s\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%s" % [
				_esc(screen_id), _esc(bname), clean,
				int(round(rect.position.x)), int(round(rect.position.y)),
				int(round(rect.size.x)), int(round(rect.size.y)),
				sw, sh, scroll_w, "1" if truncated else "0"
			])
			if not _boxes_seen.has(bname):
				_boxes_seen[bname] = true
				var font_name := font.get_font_name() if font else "ThemeFont"
				var tight_line := ""
				var tight_w := -1.0
				for ln in txt.split("\n"):
					var w := font.get_string_size(ln, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x if font else 0.0
					if w > tight_w:
						tight_w = w
						tight_line = ln
				box_lines.append("%s\t%s\t%d\t%d\t%d\t%s\t%d\tyes\t" % [
					_esc(bname), _esc(font_name), font_size,
					int(round(box_width)), rows, _esc(tight_line),
					int(round(maxf(0.0, tight_w)))
				])

	for child in node.get_children():
		_walk(child, screen_id, sw, sh, label_lines, box_lines)
