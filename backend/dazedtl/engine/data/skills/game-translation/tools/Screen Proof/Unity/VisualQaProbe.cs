// Copy-only Visual QA probe for Unity Mono (`screen-proof/probe-req.txt`).
// Merged into a copy's Assembly-CSharp.dll via `tools/Screen Proof/Unity/proof.py` (no BepInEx).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEngine;
#if HAS_UGUI
using UnityEngine.UI;
#endif
#if HAS_TMPRO
using TMPro;
#endif

namespace DazedTL.VisualQa
{
    public static class VisualQaProbeBootstrap
    {
        private static int _installed;

        public static void EnsureInstalled()
        {
            if (_installed != 0)
            {
                return;
            }
            _installed = 1;
            var go = new GameObject("DazedTLVisualQaProbe");
            go.hideFlags = HideFlags.HideAndDontSave;
            UnityEngine.Object.DontDestroyOnLoad(go);
            go.AddComponent(typeof(VisualQaProbeBehaviour));
            go.AddComponent(typeof(ProbeActionBehaviour));
        }
    }

    public class VisualQaProbeBehaviour : MonoBehaviour
    {
        private const string LabelsHeader = "__LABELS_HEADER__";
        private const string BoxesHeader = "__BOXES_HEADER__";

        private static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(false);

        private string _outputDir;
        private string _lastAck = "";
        private float _nextPoll;
        private float _onceAt = -1f;
        private bool _onceDone;
        private Dictionary<string, bool> _boxesSeen;

        private void Awake()
        {
            _boxesSeen = new Dictionary<string, bool>(StringComparer.Ordinal);
            string baseDir = Path.GetDirectoryName(Application.dataPath);
            if (string.IsNullOrEmpty(baseDir))
            {
                baseDir = Directory.GetCurrentDirectory();
            }
            _outputDir = Path.Combine(baseDir, "screen-proof");
            Directory.CreateDirectory(_outputDir);
            File.WriteAllText(Path.Combine(_outputDir, "probe-info.txt"), "unity-mono", Utf8NoBom);
            _onceAt = Time.unscaledTime + 0.35f;
        }

        private void Update()
        {
            if (!_onceDone && File.Exists(Path.Combine(_outputDir, "probe-once.txt")) && Time.unscaledTime >= _onceAt)
            {
                _onceDone = true;
                CaptureScreen("title");
                File.WriteAllText(Path.Combine(_outputDir, "done.txt"), "done", Utf8NoBom);
                return;
            }

            if (Time.unscaledTime < _nextPoll)
            {
                return;
            }
            _nextPoll = Time.unscaledTime + 0.05f;

            string reqPath = Path.Combine(_outputDir, "probe-req.txt");
            if (!File.Exists(reqPath))
            {
                return;
            }
            string screenId = File.ReadAllText(reqPath, Encoding.UTF8).Trim();
            if (string.IsNullOrEmpty(screenId) || screenId == _lastAck)
            {
                return;
            }

            CaptureScreen(screenId);
            _lastAck = screenId;
            File.WriteAllText(Path.Combine(_outputDir, "probe-ack.txt"), screenId, Utf8NoBom);
        }

        private void CaptureScreen(string screenId)
        {
            string labelsPath = Path.Combine(_outputDir, "labels.tsv");
            if (!File.Exists(labelsPath))
            {
                File.WriteAllText(labelsPath, LabelsHeader + "\n", Utf8NoBom);
            }

            string boxesPath = Path.Combine(_outputDir, "boxes.tsv");
            if (!File.Exists(boxesPath))
            {
                File.WriteAllText(boxesPath, BoxesHeader + "\n", Utf8NoBom);
            }

            var sbLabels = new StringBuilder();
            var sbBoxes = new StringBuilder();
            int sw = Screen.width;
            int sh = Screen.height;
            var corners = new Vector3[4];

#if HAS_TMPRO
            TMP_Text[] tmps = FindObjectsOfType<TMP_Text>();
            for (int i = 0; i < tmps.Length; i++)
            {
                TMP_Text tmp = tmps[i];
                if (tmp == null || !tmp.gameObject.activeInHierarchy || string.IsNullOrWhiteSpace(tmp.text))
                {
                    continue;
                }
                RectTransform rt = tmp.rectTransform;
                if (rt == null)
                {
                    continue;
                }
                float minX;
                float minY;
                float w;
                float h;
                ComputeScreenRect(rt, sh, corners, out minX, out minY, out w, out h);
                bool truncated = tmp.isTextTruncated || tmp.isTextOverflowing;
                string boxName = BuildPath(tmp.transform);
                string clean = Escape(tmp.text);
                int scrollW = (int)Math.Round(tmp.preferredWidth);
                sbLabels.AppendFormat(
                    CultureInfo.InvariantCulture,
                    "{0}\t{1}\t{2}\t{3:F0}\t{4:F0}\t{5:F0}\t{6:F0}\t{7}\t{8}\t{9}\t{10}\n",
                    Escape(screenId),
                    Escape(boxName),
                    clean,
                    minX,
                    minY,
                    w,
                    h,
                    sw,
                    sh,
                    scrollW,
                    truncated ? "1" : "0"
                );
                if (!_boxesSeen.ContainsKey(boxName))
                {
                    _boxesSeen[boxName] = true;
                    string fontName = tmp.font != null ? tmp.font.name : "TMP";
                    int rows = tmp.textInfo != null && tmp.textInfo.lineCount > 0 ? tmp.textInfo.lineCount : 1;
                    sbBoxes.AppendFormat(
                        CultureInfo.InvariantCulture,
                        "{0}\t{1}\t{2:F2}\t{3:F0}\t{4}\t{5}\t{6:F0}\tyes\t\n",
                        Escape(boxName),
                        Escape(fontName),
                        tmp.fontSize,
                        rt.rect.width,
                        rows,
                        clean,
                        tmp.preferredWidth
                    );
                }
            }
#endif

#if HAS_UGUI
            Text[] uis = FindObjectsOfType<Text>();
            for (int i = 0; i < uis.Length; i++)
            {
                Text uiText = uis[i];
                if (uiText == null || !uiText.gameObject.activeInHierarchy || string.IsNullOrWhiteSpace(uiText.text))
                {
                    continue;
                }
                RectTransform rt = uiText.rectTransform;
                if (rt == null)
                {
                    continue;
                }
                float minX;
                float minY;
                float w;
                float h;
                ComputeScreenRect(rt, sh, corners, out minX, out minY, out w, out h);
                bool truncated = uiText.horizontalOverflow == HorizontalWrapMode.Wrap && uiText.preferredWidth > rt.rect.width + 1f;
                string boxName = BuildPath(uiText.transform);
                string clean = Escape(uiText.text);
                int scrollW = (int)Math.Round(uiText.preferredWidth);
                sbLabels.AppendFormat(
                    CultureInfo.InvariantCulture,
                    "{0}\t{1}\t{2}\t{3:F0}\t{4:F0}\t{5:F0}\t{6:F0}\t{7}\t{8}\t{9}\t{10}\n",
                    Escape(screenId),
                    Escape(boxName),
                    clean,
                    minX,
                    minY,
                    w,
                    h,
                    sw,
                    sh,
                    scrollW,
                    truncated ? "1" : "0"
                );
                if (!_boxesSeen.ContainsKey(boxName))
                {
                    _boxesSeen[boxName] = true;
                    string fontName = uiText.font != null ? uiText.font.name : "UI.Text";
                    sbBoxes.AppendFormat(
                        CultureInfo.InvariantCulture,
                        "{0}\t{1}\t{2}\t{3:F0}\t1\t{4}\t{5:F0}\tyes\t\n",
                        Escape(boxName),
                        Escape(fontName),
                        uiText.fontSize,
                        rt.rect.width,
                        clean,
                        uiText.preferredWidth
                    );
                }
            }
#endif

            File.AppendAllText(labelsPath, sbLabels.ToString(), Utf8NoBom);
            File.AppendAllText(boxesPath, sbBoxes.ToString(), Utf8NoBom);
            string controlsPath = Path.Combine(_outputDir, "controls.tsv");
            if (!File.Exists(controlsPath))
            {
                File.WriteAllText(controlsPath, "screen\tkind\tpath\tvalue\tactive\n", Utf8NoBom);
            }
            var sbControls = new StringBuilder();
#if HAS_TMPRO
            TMP_InputField[] tmpFields = FindObjectsOfType<TMP_InputField>();
            for (int i = 0; i < tmpFields.Length; i++)
            {
                TMP_InputField field = tmpFields[i];
                if (field == null || !field.gameObject.activeInHierarchy) continue;
                sbControls.AppendFormat(CultureInfo.InvariantCulture, "{0}\ttmp_input\t{1}\t{2}\t{3}\n",
                    Escape(screenId), Escape(BuildPath(field.transform)), Escape(field.text),
                    field.interactable ? "1" : "0");
            }
#endif
#if HAS_UGUI
            InputField[] fields = FindObjectsOfType<InputField>();
            for (int i = 0; i < fields.Length; i++)
            {
                InputField field = fields[i];
                if (field == null || !field.gameObject.activeInHierarchy) continue;
                sbControls.AppendFormat(CultureInfo.InvariantCulture, "{0}\tinput\t{1}\t{2}\t{3}\n",
                    Escape(screenId), Escape(BuildPath(field.transform)), Escape(field.text),
                    field.interactable ? "1" : "0");
            }
            Toggle[] toggleList = FindObjectsOfType<Toggle>();
            for (int i = 0; i < toggleList.Length; i++)
            {
                Toggle toggle = toggleList[i];
                if (toggle == null || !toggle.gameObject.activeInHierarchy) continue;
                sbControls.AppendFormat(CultureInfo.InvariantCulture, "{0}\ttoggle\t{1}\t{2}\t{3}\n",
                    Escape(screenId), Escape(BuildPath(toggle.transform)), toggle.isOn ? "on" : "off",
                    toggle.interactable ? "1" : "0");
            }
#endif
            if (sbControls.Length > 0) File.AppendAllText(controlsPath, sbControls.ToString(), Utf8NoBom);
        }

        private static void ComputeScreenRect(RectTransform rt, int sh, Vector3[] corners, out float minX, out float minY, out float w, out float h)
        {
            rt.GetWorldCorners(corners);
            Vector2 bl = new Vector2(corners[0].x, corners[0].y);
            Vector2 tr = new Vector2(corners[2].x, corners[2].y);
            Canvas canvas = rt.gameObject.GetComponentInParent<Canvas>();
            if (canvas != null && canvas.renderMode != RenderMode.ScreenSpaceOverlay && canvas.worldCamera != null)
            {
                bl = RectTransformUtility.WorldToScreenPoint(canvas.worldCamera, corners[0]);
                tr = RectTransformUtility.WorldToScreenPoint(canvas.worldCamera, corners[2]);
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
            while (cur != null)
            {
                parts.Add(cur.name);
                cur = cur.parent;
            }
            parts.Reverse();
            return string.Join("/", parts.ToArray());
        }

        private static string Escape(string s)
            => (s ?? "").Replace("\\", "\\\\").Replace("\t", "\\t").Replace("\r", "").Replace("\n", "\\n");
    }

    public class ProbeActionBehaviour : MonoBehaviour
    {
        private string _outputDir;
        private string _doneId = "";
        private float _nextPoll;
        private string _pendingRaw = "";
        private int _pendingTries;
        private string _ackLine = "";

        private void Awake()
        {
            string baseDir = Path.GetDirectoryName(Application.dataPath);
            if (string.IsNullOrEmpty(baseDir)) baseDir = Directory.GetCurrentDirectory();
            _outputDir = Path.Combine(baseDir, "screen-proof");
            Directory.CreateDirectory(_outputDir);
        }

        private void Update()
        {
            if (Time.unscaledTime < _nextPoll) return;
            _nextPoll = Time.unscaledTime + 0.1f;
            if (_ackLine.Length > 0)
            {
                if (!TryWriteAck(_ackLine)) return;
                _ackLine = "";
            }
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
            if (id == _doneId) return;
            if (raw != _pendingRaw) { _pendingRaw = raw; _pendingTries = 0; }
            string verb = parts[1].Trim();
            string arg = parts.Length > 2 ? parts[2].Trim() : "";
            string detail;
            bool ok;
            try
            {
                ok = TryExecute(verb, arg, out detail);
            }
            catch (Exception error)
            {
                detail = error.GetType().Name + ": " + error.Message;
                ok = false;
                _pendingTries = 100000;
            }
            _pendingTries++;
            if (ok)
            {
                _doneId = id; _pendingRaw = ""; _pendingTries = 0;
                _ackLine = id + "\tok\t" + detail;
                if (TryWriteAck(_ackLine)) _ackLine = "";
            }
            else if (_pendingTries > 280)
            {
                _doneId = id; _pendingRaw = ""; _pendingTries = 0;
                _ackLine = id + "\terr\tnot-found\t" + verb + "\t" + arg;
                if (TryWriteAck(_ackLine)) _ackLine = "";
            }
        }

        private bool TryWriteAck(string line)
        {
            // Atomic via a temp file: the keeper polls this ack every 50ms,
            // and a direct truncate-write can lose the line to a sharing
            // race on Windows. A failed flush stays queued (_ackLine) and
            // is retried next poll instead of dropping the ack.
            try
            {
                string dest = Path.Combine(_outputDir, "action-ack.txt");
                string tmp = dest + ".tmp";
                File.WriteAllText(tmp, line, new UTF8Encoding(false));
                if (File.Exists(dest)) File.Delete(dest);
                File.Move(tmp, dest);
                return true;
            }
            catch (IOException) { return false; }
        }

        private bool TryExecute(string verb, string arg, out string detail)
        {
            detail = "";
            if (verb == "set") return TrySet(arg, out detail);
            if (verb == "click_at") return TryClickAt(arg, out detail);
            if (verb == "lists") { DumpLists(); detail = "lists.tsv"; return true; }
            if (verb == "scroll_at") return TryScrollAt(arg, out detail);
#if HAS_UGUI
            Button[] buttons = FindObjectsOfType<Button>();
            for (int i = 0; i < buttons.Length; i++)
            {
                Button b = buttons[i];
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
#endif
            return false;
        }


        private bool TrySet(string arg, out string detail)
        {
            detail = "";
            int bar = arg.IndexOf('|');
            if (bar < 0) return false;
            string target = arg.Substring(0, bar).Trim();
            string value = arg.Substring(bar + 1);
#if HAS_TMPRO
            TMP_InputField[] tmpInputs = FindObjectsOfType<TMP_InputField>();
            for (int i = 0; i < tmpInputs.Length; i++)
            {
                TMP_InputField input = tmpInputs[i];
                if (input == null || !input.gameObject.activeInHierarchy) continue;
                if (BuildPath(input.transform).IndexOf(target, StringComparison.OrdinalIgnoreCase) < 0) continue;
                input.text = value;
                detail = BuildPath(input.transform);
                return true;
            }
#endif
#if HAS_UGUI
            InputField[] inputs = FindObjectsOfType<InputField>();
            for (int i = 0; i < inputs.Length; i++)
            {
                InputField input = inputs[i];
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
                Toggle[] toggles = FindObjectsOfType<Toggle>();
                for (int i = 0; i < toggles.Length; i++)
                {
                    Toggle toggle = toggles[i];
                    if (toggle == null || !toggle.gameObject.activeInHierarchy) continue;
                    if (BuildPath(toggle.transform).IndexOf(target, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    toggle.isOn = on;
                    detail = BuildPath(toggle.transform);
                    return true;
                }
            }
#endif
            return false;
        }

        private void DumpLists()
        {
            var sb = new StringBuilder();
            sb.Append("index\tpath\tactive\tvertical\tposition\tcontentH\tviewportH\n");
#if HAS_UGUI
            ScrollRect[] all = FindObjectsOfType<ScrollRect>();
            for (int i = 0; i < all.Length; i++)
            {
                ScrollRect scroll = all[i];
                if (scroll == null) continue;
                RectTransform view = scroll.viewport != null
                    ? scroll.viewport
                    : scroll.transform as RectTransform;
                float viewH = view != null ? view.rect.height : 0f;
                float contentH = 0f;
                if (scroll.content != null)
                {
                    contentH = scroll.content.rect.height;
                }
                sb.AppendFormat(
                    CultureInfo.InvariantCulture,
                    "{0}\t{1}\t{2}\t{3}\t{4:F2}\t{5:F0}\t{6:F0}\n",
                    i,
                    BuildPath(scroll.transform).Replace("\t", " "),
                    scroll.gameObject.activeInHierarchy ? "1" : "0",
                    scroll.vertical ? "1" : "0",
                    scroll.verticalNormalizedPosition,
                    contentH,
                    viewH
                );
            }
#endif
            try { File.WriteAllText(Path.Combine(_outputDir, "lists.tsv"), sb.ToString(), new UTF8Encoding(false)); }
            catch (IOException) { }
        }
        private static bool TryClickAt(string arg, out string detail)
        {
            detail = "";
            string[] parts = arg.Split(',');
            float rx;
            float ry;
            if (parts.Length != 2) return false;
            if (!float.TryParse(parts[0], NumberStyles.Float, CultureInfo.InvariantCulture, out rx)) return false;
            if (!float.TryParse(parts[1], NumberStyles.Float, CultureInfo.InvariantCulture, out ry)) return false;
            var events = UnityEngine.EventSystems.EventSystem.current;
            if (events == null) return false;
            var pointer = new UnityEngine.EventSystems.PointerEventData(events)
            {
                position = new Vector2(rx * Screen.width, ry * Screen.height),
                button = UnityEngine.EventSystems.PointerEventData.InputButton.Left,
            };
            pointer.pressPosition = pointer.position;
            var results = new List<UnityEngine.EventSystems.RaycastResult>();
            events.RaycastAll(pointer, results);
            for (int i = 0; i < results.Count; i++)
            {
                GameObject hit = results[i].gameObject;
                GameObject handler = UnityEngine.EventSystems.ExecuteEvents.GetEventHandler<UnityEngine.EventSystems.IPointerClickHandler>(hit);
                if (handler == null) continue;
                UnityEngine.EventSystems.ExecuteEvents.Execute(handler, pointer, UnityEngine.EventSystems.ExecuteEvents.pointerClickHandler);
                detail = BuildPath(handler.transform);
                return true;
            }
            return false;
        }

        private static bool TryScrollAt(string arg, out string detail)
        {
            detail = "";
            string[] parts = arg.Split(',');
            float rx;
            float ry;
            float notches;
            if (parts.Length != 3) return false;
            if (!float.TryParse(parts[0], NumberStyles.Float, CultureInfo.InvariantCulture, out rx)) return false;
            if (!float.TryParse(parts[1], NumberStyles.Float, CultureInfo.InvariantCulture, out ry)) return false;
            if (!float.TryParse(parts[2], NumberStyles.Float, CultureInfo.InvariantCulture, out notches)) return false;
#if HAS_UGUI
            var pointerPos = new Vector2(rx * Screen.width, ry * Screen.height);
            var events = UnityEngine.EventSystems.EventSystem.current;
            if (events != null)
            {
                var pointer = new UnityEngine.EventSystems.PointerEventData(events)
                {
                    position = pointerPos,
                };
                var results = new List<UnityEngine.EventSystems.RaycastResult>();
                events.RaycastAll(pointer, results);
                for (int i = 0; i < results.Count; i++)
                {
                    ScrollRect scroll = results[i].gameObject.GetComponentInParent<ScrollRect>();
                    if (scroll == null) continue;
                    ScrollIt(scroll, notches);
                    detail = BuildPath(scroll.transform) + ":" + scroll.verticalNormalizedPosition.ToString("F2", CultureInfo.InvariantCulture);
                    return true;
                }
            }
            ScrollRect[] all = FindObjectsOfType<ScrollRect>();
            for (int i = 0; i < all.Length; i++)
            {
                ScrollRect scroll = all[i];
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
            }
#endif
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
                if (UnityEngine.EventSystems.EventSystem.current != null)
                {
                    UnityEngine.EventSystems.ExecuteEvents.Execute(b.gameObject,
                        new UnityEngine.EventSystems.PointerEventData(UnityEngine.EventSystems.EventSystem.current),
                        UnityEngine.EventSystems.ExecuteEvents.pointerClickHandler);
                    clicked = true;
                }
            }
            catch (Exception) { clicked = false; }
            if (!clicked) { try { b.onClick.Invoke(); } catch (Exception) { } }
        }

        private static string ChildText(Transform t)
        {
            var sb = new StringBuilder();
#if HAS_TMPRO
            TMP_Text[] tmps = t.GetComponentsInChildren<TMP_Text>(true);
            for (int i = 0; i < tmps.Length; i++) { sb.Append(tmps[i].text); sb.Append('\n'); }
#endif
#if HAS_UGUI
            Text[] texts = t.GetComponentsInChildren<Text>(true);
            for (int i = 0; i < texts.Length; i++) { sb.Append(texts[i].text); sb.Append('\n'); }
#endif
            return sb.ToString();
        }

        private static string BuildPath(Transform t)
        {
            var parts = new List<string>();
            Transform cur = t;
            while (cur != null) { parts.Add(cur.name); cur = cur.parent; }
            parts.Reverse();
            return string.Join("/", parts.ToArray());
        }
    }}

