// Optional BepInEx 5/6 probe for DazedTL Visual QA (`screen-proof/probe-req.txt`).
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using UnityEngine;
using UnityEngine.UI;
using TMPro;

namespace DazedTL.VisualQa
{
    public class VisualQaProbeBehaviour : MonoBehaviour
    {
        private string _outputDir;
        private string _lastAck = "";
        private float _nextPoll;

        private void Awake()
        {
            _outputDir = Path.Combine(Directory.GetCurrentDirectory(), "screen-proof");
            Directory.CreateDirectory(_outputDir);
        }

        private void Update()
        {
            if (Time.unscaledTime < _nextPoll) return;
            _nextPoll = Time.unscaledTime + 0.05f;

            var reqPath = Path.Combine(_outputDir, "probe-req.txt");
            if (!File.Exists(reqPath)) return;
            var screenId = File.ReadAllText(reqPath, Encoding.UTF8).Trim();
            if (string.IsNullOrEmpty(screenId) || screenId == _lastAck) return;

            CaptureScreen(screenId);
            _lastAck = screenId;
            File.WriteAllText(Path.Combine(_outputDir, "probe-ack.txt"), screenId, Encoding.UTF8);
        }

        private void CaptureScreen(string screenId)
        {
            var labelsPath = Path.Combine(_outputDir, "labels.tsv");
            if (!File.Exists(labelsPath))
                File.WriteAllText(labelsPath, "screen\tbox\ttext\tx\ty\twidth\theight\tscreen_width\tscreen_height\ttruncated\n", Encoding.UTF8);

            var boxesPath = Path.Combine(_outputDir, "boxes.tsv");
            if (!File.Exists(boxesPath))
                File.WriteAllText(boxesPath, "box\tfont\tscale\twidth\trows\tline\tline_width\tpictured\twhy\n", Encoding.UTF8);

            var sbLabels = new StringBuilder();
            var sbBoxes = new StringBuilder();
            int sw = Screen.width;
            int sh = Screen.height;

            foreach (var tmp in FindObjectsOfType<TMP_Text>())
            {
                if (!tmp.gameObject.activeInHierarchy || string.IsNullOrWhiteSpace(tmp.text)) continue;
                var rt = tmp.rectTransform;
                var corners = new Vector3[4];
                rt.GetWorldCorners(corners);
                float minX = corners[0].x, maxX = corners[2].x;
                float minY = sh - corners[2].y, maxY = sh - corners[0].y;
                bool truncated = tmp.isTextTruncated || tmp.isTextOverflowing;
                string boxName = tmp.gameObject.name;
                string clean = Escape(tmp.text);
                sbLabels.AppendFormat("{0}\t{1}\t{2}\t{3:F0}\t{4:F0}\t{5:F0}\t{6:F0}\t{7}\t{8}\t{9}\n",
                    Escape(screenId), Escape(boxName), clean, minX, minY, maxX - minX, maxY - minY, sw, sh, truncated ? "1" : "0");
                sbBoxes.AppendFormat("{0}\t{1}\t{2:F2}\t{3:F0}\t1\t{4}\t{5:F0}\tyes\t\n",
                    Escape(boxName), Escape(tmp.font != null ? tmp.font.name : "TMP"), tmp.fontSize, rt.rect.width, clean, tmp.preferredWidth);
            }

            foreach (var uiText in FindObjectsOfType<Text>())
            {
                if (!uiText.gameObject.activeInHierarchy || string.IsNullOrWhiteSpace(uiText.text)) continue;
                var rt = uiText.rectTransform;
                var corners = new Vector3[4];
                rt.GetWorldCorners(corners);
                float minX = corners[0].x, maxX = corners[2].x;
                float minY = sh - corners[2].y, maxY = sh - corners[0].y;
                bool truncated = uiText.preferredWidth > rt.rect.width + 1f;
                string boxName = uiText.gameObject.name;
                string clean = Escape(uiText.text);
                sbLabels.AppendFormat("{0}\t{1}\t{2}\t{3:F0}\t{4:F0}\t{5:F0}\t{6:F0}\t{7}\t{8}\t{9}\n",
                    Escape(screenId), Escape(boxName), clean, minX, minY, maxX - minX, maxY - minY, sw, sh, truncated ? "1" : "0");
                sbBoxes.AppendFormat("{0}\t{1}\t{2}\t{3:F0}\t1\t{4}\t{5:F0}\tyes\t\n",
                    Escape(boxName), Escape(uiText.font != null ? uiText.font.name : "UI.Text"), uiText.fontSize, rt.rect.width, clean, uiText.preferredWidth);
            }

            File.AppendAllText(labelsPath, sbLabels.ToString(), Encoding.UTF8);
            File.AppendAllText(boxesPath, sbBoxes.ToString(), Encoding.UTF8);
        }

        private static string Escape(string s)
            => (s ?? "").Replace("\\", "\\\\").Replace("\t", "\\t").Replace("\r", "").Replace("\n", "\\n");
    }
}
