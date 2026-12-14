// Copy-only Visual QA probe for Unity IL2CPP (BepInEx 6 + Il2CppInterop).
// Port of the Unity Mono probe (tools/Screen Proof/Unity/VisualQaProbe.cs) to
// Il2CppInterop types: same file protocol (screen-proof/probe-req.txt ->
// labels.tsv/boxes.tsv/controls.tsv, action.txt -> action-ack.txt), same verbs.
// Test copies only — never part of a shipped translation patch. The shipped
// DLL is built once against generated interop assemblies and pinned by
// SHA256 in proof.py; one build runs across Unity versions because the
// interop API surface this probe uses (TMP_Text, UnityEngine.UI.Text/Button,
// ScrollRect, Toggle, InputField) is stable across Unity 2022-6000.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using BepInEx;
using BepInEx.Logging;
using BepInEx.Unity.IL2CPP;
using Il2CppInterop.Runtime.Injection;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;
using TMPro;

namespace DazedTL.VisualQaIl2Cpp
{
    [BepInPlugin("dazedtl.visualqa.il2cpp-probe", "DazedTL Visual QA IL2CPP Probe", "1.0.0")]
    public class Plugin : BasePlugin
    {
        internal static new ManualLogSource Log;

        public override void Load()
        {
            Log = base.Log;
            ClassInjector.RegisterTypeInIl2Cpp<ProbeBehaviour>();
            var go = new GameObject("DazedTLVisualQaIl2CppProbe");
            go.hideFlags = HideFlags.HideAndDontSave;
            UnityEngine.Object.DontDestroyOnLoad(go);
            go.AddComponent<ProbeBehaviour>();
            Log.LogInfo("DazedTL Visual QA IL2CPP Probe loaded");
        }
    }

    public class ProbeBehaviour : MonoBehaviour
    {
        private const string LabelsHeader = "screen\tbox\ttext\tx\ty\twidth\theight\tscreen_width\tscreen_height\tscrollWidth\ttruncated";
        private const string BoxesHeader = "box\tfont\tscale\twidth\trows\tline\tline_width\tpictured\twhy";
        private static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(false);

        private string _outputDir;
        private string _lastAck = "";
        private float _nextPoll;
        private string _doneActionId = "";
        private string _pendingRaw = "";
        private int _pendingTries;
        private string _pendingAck = "";
        private float _onceAt = -1f;
        private bool _onceDone;
        private readonly Dictionary<string, bool> _boxesSeen = new Dictionary<string, bool>(StringComparer.Ordinal);

        private void Awake()
        {
            string baseDir = Path.GetDirectoryName(Application.dataPath);
            if (string.IsNullOrEmpty(baseDir)) baseDir = Directory.GetCurrentDirectory();
            _outputDir = Path.Combine(baseDir, "screen-proof");
            Directory.CreateDirectory(_outputDir);
            File.WriteAllText(Path.Combine(_outputDir, "probe-info.txt"), "unity-il2cpp", Utf8NoBom);
            _onceAt = Time.unscaledTime + 0.35f;
        }

        private void Update()
        {
            if (Time.unscaledTime < _nextPoll) return;
            _nextPoll = Time.unscaledTime + 0.05f;
            try { PollSnapshot(); } catch (Exception e) { Plugin.Log?.LogError("snapshot: " + e); }
            try { PollAction(); } catch (Exception e) { Plugin.Log?.LogError("action: " + e); }
        }

        private void PollSnapshot()
        {
            if (!_onceDone && File.Exists(Path.Combine(_outputDir, "probe-once.txt")) && Time.unscaledTime >= _onceAt)
            {
                _onceDone = true;
                CaptureScreen("title");
                WriteAtomic(Path.Combine(_outputDir, "done.txt"), "done");
                return;
            }
            string reqPath = Path.Combine(_outputDir, "probe-req.txt");
            if (!File.Exists(reqPath)) return;
            string screenId = File.ReadAllText(reqPath, Encoding.UTF8).Trim();
            if (string.IsNullOrEmpty(screenId) || screenId == _lastAck) return;
            CaptureScreen(screenId);
            _lastAck = screenId;
            WriteAtomic(Path.Combine(_outputDir, "probe-ack.txt"), screenId);
        }

        private void PollAction()
        {
            FlushAck();
            string raw = "";
            try
            {
                string p = Path.Combine(_outputDir, "action.txt");
                if (File.Exists(p)) raw = File.ReadAllText(p, Encoding.UTF8).Trim();
            }
            catch (IOException) { return; }
            if (string.IsNullOrEmpty(raw)) { _pendingRaw = ""; _pendingTries = 0; return; }
            string[] parts = raw.Split('\t');
            if (parts.Length < 2) return;
            string id = parts[0].Trim();
            if (id == _doneActionId) return;
            if (raw != _pendingRaw) { _pendingRaw = raw; _pendingTries = 0; }
            string verb = parts[1].Trim();
            string arg = parts.Length > 2 ? parts[2].Trim() : "";
            string detail;
            bool ok;
            try { ok = TryExecute(verb, arg, out detail); }
            catch (Exception error)
            {
                detail = error.GetType().Name + ": " + error.Message;
                ok = false;
                _pendingTries = 100000;
            }
            _pendingTries++;
            if (ok)
            {
                _doneActionId = id; _pendingRaw = ""; _pendingTries = 0;
                _pendingAck = id + "\tok\t" + detail;
                FlushAck();
            }
            else if (_pendingTries > 280)
            {
                _doneActionId = id; _pendingRaw = ""; _pendingTries = 0;
                _pendingAck = id + "\terr\tnot-found\t" + verb + "\t" + arg;
                FlushAck();
            }
        }

        private bool WriteAtomic(string dest, string contents)
        {
            try
            {
                string tmp = dest + ".tmp";
                File.WriteAllText(tmp, contents, Utf8NoBom);
                if (File.Exists(dest)) File.Delete(dest);
                File.Move(tmp, dest);
                return true;
            }
            catch (IOException) { return false; }
        }

        private void FlushAck()
        {
            // An ack lost to a sharing race would read as an action timeout
            // for an action that executed; keep it queued (as the Mono probe
            // does) and retry on the next poll instead of dropping it.
            if (_pendingAck.Length == 0) return;
            if (WriteAtomic(Path.Combine(_outputDir, "action-ack.txt"), _pendingAck)) _pendingAck = "";
        }

        private void CaptureScreen(string screenId)
        {
            string labelsPath = Path.Combine(_outputDir, "labels.tsv");
            if (!File.Exists(labelsPath)) File.WriteAllText(labelsPath, LabelsHeader + "\n", Utf8NoBom);
            string boxesPath = Path.Combine(_outputDir, "boxes.tsv");
            if (!File.Exists(boxesPath)) File.WriteAllText(boxesPath, BoxesHeader + "\n", Utf8NoBom);
            var sbLabels = new StringBuilder();
            var sbBoxes = new StringBuilder();
            int sw = Screen.width;
            int sh = Screen.height;

            foreach (var tmp in UnityEngine.Object.FindObjectsOfType<TMP_Text>())
            {
                try
                {
                    if (tmp == null || !tmp.gameObject.activeInHierarchy || string.IsNullOrWhiteSpace(tmp.text)) continue;
                    RectTransform rt = tmp.rectTransform;
                    if (rt == null) continue;
                    float minX, minY, w, h;
                    ComputeRect(rt, sh, out minX, out minY, out w, out h);
                    bool truncated = false;
                    try { truncated = tmp.isTextTruncated || tmp.isTextOverflowing; } catch (Exception) { }
                    string boxName = BuildPath(tmp.transform);
                    string clean = Escape(tmp.text);
                    int scrollW = 0;
                    try { scrollW = (int)Math.Round(tmp.preferredWidth); } catch (Exception) { }
                    sbLabels.AppendFormat(CultureInfo.InvariantCulture, "{0}\t{1}\t{2}\t{3:F0}\t{4:F0}\t{5:F0}\t{6:F0}\t{7}\t{8}\t{9}\t{10}\n",
                        Escape(screenId), Escape(boxName), clean, minX, minY, w, h, sw, sh, scrollW, truncated ? "1" : "0");
                    if (!_boxesSeen.ContainsKey(boxName))
                    {
                        _boxesSeen[boxName] = true;
                        string fontName = "TMP";
                        try { if (tmp.font != null) fontName = tmp.font.name; } catch (Exception) { }
                        int rows = 1;
                        try { if (tmp.textInfo != null && tmp.textInfo.lineCount > 0) rows = tmp.textInfo.lineCount; } catch (Exception) { }
                        float fs = 0f;
                        try { fs = tmp.fontSize; } catch (Exception) { }
                        sbBoxes.AppendFormat(CultureInfo.InvariantCulture, "{0}\t{1}\t{2:F2}\t{3:F0}\t{4}\t{5}\t{6:F0}\tyes\t\n",
                            Escape(boxName), Escape(fontName), fs, rt.rect.width, rows, clean, tmp.preferredWidth);
                    }
                }
                catch (Exception e) { Plugin.Log?.LogWarning("tmp row: " + e.Message); }
            }

            foreach (var uiText in UnityEngine.Object.FindObjectsOfType<Text>())
            {
                try
                {
                    if (uiText == null || !uiText.gameObject.activeInHierarchy || string.IsNullOrWhiteSpace(uiText.text)) continue;
                    RectTransform rt = uiText.rectTransform;
                    if (rt == null) continue;
                    float minX, minY, w, h;
                    ComputeRect(rt, sh, out minX, out minY, out w, out h);
                    bool truncated = false;
                    try { truncated = uiText.horizontalOverflow == HorizontalWrapMode.Wrap && uiText.preferredWidth > rt.rect.width + 1f; } catch (Exception) { }
                    string boxName = BuildPath(uiText.transform);
                    string clean = Escape(uiText.text);
                    int scrollW = 0;
                    try { scrollW = (int)Math.Round(uiText.preferredWidth); } catch (Exception) { }
                    sbLabels.AppendFormat(CultureInfo.InvariantCulture, "{0}\t{1}\t{2}\t{3:F0}\t{4:F0}\t{5:F0}\t{6:F0}\t{7}\t{8}\t{9}\t{10}\n",
                        Escape(screenId), Escape(boxName), clean, minX, minY, w, h, sw, sh, scrollW, truncated ? "1" : "0");
                    if (!_boxesSeen.ContainsKey(boxName))
                    {
                        _boxesSeen[boxName] = true;
                        string fontName = "UI.Text";
                        try { if (uiText.font != null) fontName = uiText.font.name; } catch (Exception) { }
                        sbBoxes.AppendFormat(CultureInfo.InvariantCulture, "{0}\t{1}\t{2}\t{3:F0}\t1\t{4}\t{5:F0}\tyes\t\n",
                            Escape(boxName), Escape(fontName), uiText.fontSize, rt.rect.width, clean, scrollW);
                    }
                }
                catch (Exception e) { Plugin.Log?.LogWarning("ui row: " + e.Message); }
            }

            File.AppendAllText(labelsPath, sbLabels.ToString(), Utf8NoBom);
            File.AppendAllText(boxesPath, sbBoxes.ToString(), Utf8NoBom);
            DumpControls(screenId);
            Plugin.Log?.LogInfo("captured " + screenId);
        }

        private void DumpControls(string screenId)
        {
            try
            {
                string controlsPath = Path.Combine(_outputDir, "controls.tsv");
                if (!File.Exists(controlsPath)) File.WriteAllText(controlsPath, "screen\tkind\tpath\tvalue\tactive\n", Utf8NoBom);
                var sb = new StringBuilder();
                foreach (var field in UnityEngine.Object.FindObjectsOfType<TMP_InputField>())
                {
                    try
                    {
                        if (field == null || !field.gameObject.activeInHierarchy) continue;
                        sb.AppendFormat(CultureInfo.InvariantCulture, "{0}\ttmp_input\t{1}\t{2}\t{3}\n",
                            Escape(screenId), Escape(BuildPath(field.transform)), Escape(field.text), field.interactable ? "1" : "0");
                    } catch (Exception) { }
                }
                foreach (var field in UnityEngine.Object.FindObjectsOfType<InputField>())
                {
                    try
                    {
                        if (field == null || !field.gameObject.activeInHierarchy) continue;
                        sb.AppendFormat(CultureInfo.InvariantCulture, "{0}\tinput\t{1}\t{2}\t{3}\n",
                            Escape(screenId), Escape(BuildPath(field.transform)), Escape(field.text), field.interactable ? "1" : "0");
                    } catch (Exception) { }
                }
                foreach (var toggle in UnityEngine.Object.FindObjectsOfType<Toggle>())
                {
                    try
                    {
                        if (toggle == null || !toggle.gameObject.activeInHierarchy) continue;
                        sb.AppendFormat(CultureInfo.InvariantCulture, "{0}\ttoggle\t{1}\t{2}\t{3}\n",
                            Escape(screenId), Escape(BuildPath(toggle.transform)), toggle.isOn ? "on" : "off", toggle.interactable ? "1" : "0");
                    } catch (Exception) { }
                }
                if (sb.Length > 0) File.AppendAllText(controlsPath, sb.ToString(), Utf8NoBom);
            }
            catch (Exception e) { Plugin.Log?.LogWarning("controls: " + e.Message); }
        }

        private bool TryExecute(string verb, string arg, out string detail)
        {
            detail = "";
            if (verb == "set") return TrySet(arg, out detail);
            if (verb == "click_at") return TryClickAt(arg, out detail);
            if (verb == "lists") { DumpLists(); detail = "lists.tsv"; return true; }
            if (verb == "scroll_at") return TryScrollAt(arg, out detail);
            foreach (var b in UnityEngine.Object.FindObjectsOfType<Button>())
            {
                if (b == null || !b.gameObject.activeInHierarchy || !b.interactable) continue;
                bool match = false;
                if (verb == "click_path") match = BuildPath(b.transform).IndexOf(arg, StringComparison.OrdinalIgnoreCase) >= 0;
                else if (verb == "click_text") match = ChildText(b.transform).IndexOf(arg, StringComparison.OrdinalIgnoreCase) >= 0;
                else if (verb == "advance") match = true;
                else return false;
                if (!match) continue;
                ClickButton(b);
                detail = BuildPath(b.transform);
                return true;
            }
            return false;
        }

        private bool TrySet(string arg, out string detail)
        {
            detail = "";
            int bar = arg.IndexOf('|');
            if (bar < 0) return false;
            string target = arg.Substring(0, bar).Trim();
            string value = arg.Substring(bar + 1);
            foreach (var input in UnityEngine.Object.FindObjectsOfType<TMP_InputField>())
            {
                if (input == null || !input.gameObject.activeInHierarchy) continue;
                if (BuildPath(input.transform).IndexOf(target, StringComparison.OrdinalIgnoreCase) < 0) continue;
                input.text = value;
                detail = BuildPath(input.transform);
                return true;
            }
            foreach (var input in UnityEngine.Object.FindObjectsOfType<InputField>())
            {
                if (input == null || !input.gameObject.activeInHierarchy) continue;
                if (BuildPath(input.transform).IndexOf(target, StringComparison.OrdinalIgnoreCase) < 0) continue;
                input.text = value;
                detail = BuildPath(input.transform);
                return true;
            }
            string lowered = value.Trim().ToLowerInvariant();
            if (lowered == "true" || lowered == "on" || lowered == "1" || lowered == "false" || lowered == "off" || lowered == "0")
            {
                bool on = lowered == "true" || lowered == "on" || lowered == "1";
                foreach (var toggle in UnityEngine.Object.FindObjectsOfType<Toggle>())
                {
                    if (toggle == null || !toggle.gameObject.activeInHierarchy) continue;
                    if (BuildPath(toggle.transform).IndexOf(target, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    toggle.isOn = on;
                    detail = BuildPath(toggle.transform);
                    return true;
                }
            }
            return false;
        }

        private void DumpLists()
        {
            var sb = new StringBuilder();
            sb.Append("index\tpath\tactive\tvertical\tposition\tcontentH\tviewportH\n");
            int i = 0;
            foreach (var scroll in UnityEngine.Object.FindObjectsOfType<ScrollRect>())
            {
                try
                {
                    if (scroll == null) continue;
                    RectTransform view = scroll.viewport != null ? scroll.viewport : scroll.transform as RectTransform;
                    float viewH = view != null ? view.rect.height : 0f;
                    float contentH = 0f;
                    if (scroll.content != null) contentH = scroll.content.rect.height;
                    sb.AppendFormat(CultureInfo.InvariantCulture, "{0}\t{1}\t{2}\t{3}\t{4:F2}\t{5:F0}\t{6:F0}\n",
                        i, BuildPath(scroll.transform).Replace("\t", " "), scroll.gameObject.activeInHierarchy ? "1" : "0",
                        scroll.vertical ? "1" : "0", scroll.verticalNormalizedPosition, contentH, viewH);
                } catch (Exception) { }
                i++;
            }
            try { File.WriteAllText(Path.Combine(_outputDir, "lists.tsv"), sb.ToString(), Utf8NoBom); } catch (IOException) { }
        }

        private static bool TryClickAt(string arg, out string detail)
        {
            detail = "";
            string[] parts = arg.Split(',');
            float rx, ry;
            if (parts.Length != 2) return false;
            if (!float.TryParse(parts[0], NumberStyles.Float, CultureInfo.InvariantCulture, out rx)) return false;
            if (!float.TryParse(parts[1], NumberStyles.Float, CultureInfo.InvariantCulture, out ry)) return false;
            var pointerPos = new Vector2(rx * Screen.width, ry * Screen.height);
            if (TryRaycastClick(pointerPos, out detail)) return true;
            foreach (var b in UnityEngine.Object.FindObjectsOfType<Button>())
            {
                try
                {
                    if (b == null || !b.gameObject.activeInHierarchy || !b.interactable) continue;
                    RectTransform rect = b.transform as RectTransform;
                    if (rect == null) continue;
                    Canvas canvas = rect.GetComponentInParent<Canvas>();
                    Camera camera = null;
                    if (canvas != null && canvas.renderMode != RenderMode.ScreenSpaceOverlay) camera = canvas.worldCamera;
                    if (!RectTransformUtility.RectangleContainsScreenPoint(rect, pointerPos, camera)) continue;
                    ClickButton(b);
                    detail = BuildPath(b.transform);
                    return true;
                } catch (Exception) { }
            }
            return false;
        }

        private static bool TryRaycastClick(Vector2 pointerPos, out string detail)
        {
            detail = "";
            try
            {
                var events = EventSystem.current;
                if (events == null) return false;
                var pointer = new PointerEventData(events);
                pointer.position = pointerPos;
                pointer.pressPosition = pointerPos;
                pointer.button = PointerEventData.InputButton.Left;
                var results = new Il2CppSystem.Collections.Generic.List<RaycastResult>();
                events.RaycastAll(pointer, results);
                for (int i = 0; i < results.Count; i++)
                {
                    GameObject hit = results[i].gameObject;
                    if (hit == null) continue;
                    GameObject handler = ExecuteEvents.GetEventHandler<IPointerClickHandler>(hit);
                    if (handler == null) continue;
                    ExecuteEvents.Execute(handler, pointer, ExecuteEvents.pointerClickHandler);
                    detail = BuildPath(handler.transform);
                    return true;
                }
            } catch (Exception e) { Plugin.Log?.LogWarning("raycast click: " + e.Message); }
            return false;
        }

        private static bool TryScrollAt(string arg, out string detail)
        {
            detail = "";
            string[] parts = arg.Split(',');
            float rx, ry, notches;
            if (parts.Length != 3) return false;
            if (!float.TryParse(parts[0], NumberStyles.Float, CultureInfo.InvariantCulture, out rx)) return false;
            if (!float.TryParse(parts[1], NumberStyles.Float, CultureInfo.InvariantCulture, out ry)) return false;
            if (!float.TryParse(parts[2], NumberStyles.Float, CultureInfo.InvariantCulture, out notches)) return false;
            var pointerPos = new Vector2(rx * Screen.width, ry * Screen.height);
            var events = EventSystem.current;
            if (events != null)
            {
                try
                {
                    var pointer = new PointerEventData(events);
                    pointer.position = pointerPos;
                    var results = new Il2CppSystem.Collections.Generic.List<RaycastResult>();
                    events.RaycastAll(pointer, results);
                    for (int i = 0; i < results.Count; i++)
                    {
                        ScrollRect scroll = results[i].gameObject.GetComponentInParent<ScrollRect>();
                        if (scroll == null) continue;
                        ScrollIt(scroll, notches);
                        detail = BuildPath(scroll.transform) + ":" + scroll.verticalNormalizedPosition.ToString("F2", CultureInfo.InvariantCulture);
                        return true;
                    }
                } catch (Exception e) { Plugin.Log?.LogWarning("raycast scroll: " + e.Message); }
            }
            foreach (var scroll in UnityEngine.Object.FindObjectsOfType<ScrollRect>())
            {
                try
                {
                    if (scroll == null || !scroll.gameObject.activeInHierarchy) continue;
                    RectTransform rect = scroll.transform as RectTransform;
                    if (rect == null) continue;
                    Canvas canvas = rect.GetComponentInParent<Canvas>();
                    Camera camera = null;
                    if (canvas != null && canvas.renderMode != RenderMode.ScreenSpaceOverlay) camera = canvas.worldCamera;
                    if (!RectTransformUtility.RectangleContainsScreenPoint(rect, pointerPos, camera)) continue;
                    ScrollIt(scroll, notches);
                    detail = BuildPath(scroll.transform) + ":" + scroll.verticalNormalizedPosition.ToString("F2", CultureInfo.InvariantCulture);
                    return true;
                } catch (Exception) { }
            }
            return false;
        }

        private static void ScrollIt(ScrollRect scroll, float notches)
        {
            float step = Mathf.Clamp01(Mathf.Abs(notches) * 0.1f);
            float next = scroll.verticalNormalizedPosition + (notches > 0f ? step : -step);
            scroll.verticalNormalizedPosition = Mathf.Clamp01(next);
        }

        private static void ClickButton(Button b)
        {
            bool clicked = false;
            try
            {
                if (EventSystem.current != null)
                {
                    ExecuteEvents.Execute(b.gameObject,
                        new PointerEventData(EventSystem.current),
                        ExecuteEvents.pointerClickHandler);
                    clicked = true;
                }
            }
            catch (Exception) { clicked = false; }
            if (!clicked) { try { b.onClick.Invoke(); } catch (Exception) { } }
        }

        private static string ChildText(Transform t)
        {
            var sb = new StringBuilder();
            foreach (var x in t.GetComponentsInChildren<TMP_Text>(true)) { if (x != null) { try { sb.Append(x.text); } catch (Exception) { } sb.Append('\n'); } }
            foreach (var x in t.GetComponentsInChildren<Text>(true)) { if (x != null) { try { sb.Append(x.text); } catch (Exception) { } sb.Append('\n'); } }
            return sb.ToString();
        }

        private static void ComputeRect(RectTransform rt, int sh, out float minX, out float minY, out float w, out float h)
        {
            var blW = rt.TransformPoint(new Vector3(rt.rect.xMin, rt.rect.yMin, 0f));
            var trW = rt.TransformPoint(new Vector3(rt.rect.xMax, rt.rect.yMax, 0f));
            Vector2 bl = blW;
            Vector2 tr = trW;
            Canvas canvas = null;
            try { canvas = rt.gameObject.GetComponentInParent<Canvas>(); } catch (Exception) { }
            if (canvas != null && canvas.renderMode != RenderMode.ScreenSpaceOverlay && canvas.worldCamera != null)
            {
                bl = RectTransformUtility.WorldToScreenPoint(canvas.worldCamera, blW);
                tr = RectTransformUtility.WorldToScreenPoint(canvas.worldCamera, trW);
            }
            minX = Math.Min(bl.x, tr.x);
            float maxX = Math.Max(bl.x, tr.x);
            float bottomY = Math.Min(bl.y, tr.y);
            float topY = Math.Max(bl.y, tr.y);
            minY = sh - topY;
            w = maxX - minX;
            h = topY - bottomY;
        }

        private static string BuildPath(Transform t)
        {
            var parts = new List<string>();
            Transform cur = t;
            while (cur != null) { parts.Add(cur.name); cur = cur.parent; }
            parts.Reverse();
            return string.Join("/", parts.ToArray());
        }

        private static string Escape(string s)
            => (s ?? "").Replace("\\", "\\\\").Replace("\t", "\\t").Replace("\r", "").Replace("\n", "\\n");
    }
}