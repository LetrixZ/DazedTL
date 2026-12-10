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
}
