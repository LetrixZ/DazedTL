// BepInEx entry point for the copy-only Visual QA probe (compiled together
// with VisualQaProbe.cs; see proof.py bepinex_install). Test copies only —
// never part of a shipped translation patch.
using BepInEx;
using UnityEngine;

namespace DazedTL.VisualQa
{
    [BepInPlugin("dazedtl.visualqa.probe", "DazedTL Visual QA Probe", "1.0.0")]
    public class BepInExVisualQaPlugin : BaseUnityPlugin
    {
        private void Awake()
        {
            VisualQaProbeBootstrap.EnsureInstalled();
            Logger.LogInfo("DazedTL Visual QA Probe loaded");
        }
    }
}