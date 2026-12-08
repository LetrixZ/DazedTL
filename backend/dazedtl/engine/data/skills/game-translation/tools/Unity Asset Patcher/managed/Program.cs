using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using dnlib.DotNet;
using dnlib.DotNet.Emit;
using dnlib.DotNet.Writer;

internal static class Program
{
    private const int MaxResolveStates = 600;
    private const int MaxResolveSpan = 256;
    private const int MaxPassThroughHops = 6;

    private static readonly HashSet<string> PassThrough = new HashSet<string>(StringComparer.Ordinal)
    {
        "System.String::Concat",
        "System.String::Format",
        "System.String::Join",
        "System.String::Copy",
        "System.String::Intern",
        "System.String::op_Addition",
        "System.String::Trim",
        "System.String::TrimStart",
        "System.String::TrimEnd",
        "System.String::ToUpper",
        "System.String::ToLower",
        "System.String::ToUpperInvariant",
        "System.String::ToLowerInvariant",
        "System.String::PadLeft",
        "System.String::PadRight",
        "System.String::Replace",
        "System.String::Insert",
        "System.String::Substring",
        "System.String::Remove",
        "System.Text.StringBuilder::Append",
        "System.Text.StringBuilder::AppendLine",
        "System.Text.StringBuilder::AppendFormat",
        "System.Text.StringBuilder::Insert",
        "System.Text.StringBuilder::ToString",
        "System.Runtime.CompilerServices.DefaultInterpolatedStringHandler::AppendLiteral",
        "System.Runtime.CompilerServices.DefaultInterpolatedStringHandler::AppendFormatted",
        "System.Runtime.CompilerServices.DefaultInterpolatedStringHandler::ToStringAndClear",
    };

    private sealed class LiteralRecord
    {
        public string key { get; set; }
        public string text { get; set; }
        public string context { get; set; }
        public int count { get; set; }
        public List<string> sinks { get; set; }
        public List<string> sites { get; set; }
        public List<SiteGroup> siteGroups { get; set; }
    }

    private sealed class SiteGroup
    {
        public List<string> sinks { get; set; }
        public int count { get; set; }
        public string at { get; set; }
    }

    private sealed class PatchRule
    {
        public string source { get; set; }
        public string target { get; set; }
        public string at { get; set; }
    }

    private static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        try
        {
            if (args.Length >= 3 && args[0] == "list")
            {
                return DoList(args[1], args[2]);
            }
            if (args.Length >= 4 && args[0] == "apply")
            {
                return DoApply(args[1], args[2], args[3]);
            }
            if (args.Length >= 3 && args[0] == "verify")
            {
                string expected = (args.Length >= 5 && args[3] == "--expected") ? args[4] : null;
                return DoVerify(args[1], args[2], expected);
            }
            Console.Error.WriteLine(
                "usage: managed-patcher list <dll> <out.json> | apply <dll> <in.json> <out.dll> | verify <orig.dll> <patched.dll> [--expected <in.json>]"
            );
            return 2;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("error: " + ex.Message);
            return 1;
        }
    }

    private static int DoList(string dllPath, string outPath)
    {
        using ModuleDefMD module = LoadModule(dllPath);
        var byText = new Dictionary<string, LiteralRecord>(StringComparer.Ordinal);
        var sinkSets = new Dictionary<string, HashSet<string>>(StringComparer.Ordinal);
        var groupedSites = new Dictionary<string, Dictionary<string, List<string>>>(StringComparer.Ordinal);

        foreach (TypeDef type in module.GetTypes())
        {
            foreach (MethodDef method in type.Methods)
            {
                if (!method.HasBody || method.Body.Instructions == null)
                {
                    continue;
                }
                IList<Instruction> instrs = method.Body.Instructions;
                Dictionary<Instruction, int> indexOf = null;
                for (int i = 0; i < instrs.Count; i++)
                {
                    if (instrs[i].OpCode.Code != Code.Ldstr || instrs[i].Operand is not string text || text.Length == 0)
                    {
                        continue;
                    }
                    if (!byText.TryGetValue(text, out LiteralRecord rec))
                    {
                        rec = new LiteralRecord
                        {
                            key = ShortHash(text),
                            text = text,
                            context = MethodLabel(method),
                            count = 0,
                            sinks = new List<string>(),
                            sites = new List<string>(),
                        };
                        byText[text] = rec;
                        sinkSets[text] = new HashSet<string>(StringComparer.Ordinal);
                        groupedSites[text] = new Dictionary<string, List<string>>(StringComparer.Ordinal);
                    }
                    rec.count++;
                    string site = SiteAddress(method, instrs[i]);
                    rec.sites.Add(site);

                    if (indexOf == null)
                    {
                        indexOf = new Dictionary<Instruction, int>(instrs.Count);
                        for (int j = 0; j < instrs.Count; j++)
                        {
                            indexOf[instrs[j]] = j;
                        }
                    }
                    HashSet<string> resolved = ResolveSinks(instrs, indexOf, i);
                    sinkSets[text].UnionWith(resolved);

                    List<string> sortedSinks = resolved.ToList();
                    sortedSinks.Sort(StringComparer.Ordinal);
                    string sig = string.Join("\u0001", sortedSinks);
                    if (!groupedSites[text].TryGetValue(sig, out List<string> siteList))
                    {
                        siteList = new List<string>();
                        groupedSites[text][sig] = siteList;
                    }
                    siteList.Add(site);
                }
            }
        }

        List<LiteralRecord> records = byText.Values.ToList();
        foreach (LiteralRecord rec in records)
        {
            rec.sinks = sinkSets[rec.text].ToList();
            rec.sinks.Sort(StringComparer.Ordinal);
            Dictionary<string, List<string>> groups = groupedSites[rec.text];
            if (groups.Count > 1)
            {
                var siteGroups = new List<SiteGroup>(groups.Count);
                foreach (KeyValuePair<string, List<string>> kv in groups)
                {
                    siteGroups.Add(new SiteGroup
                    {
                        sinks = kv.Key.Length == 0 ? new List<string>() : kv.Key.Split('\u0001').ToList(),
                        count = kv.Value.Count,
                        at = string.Join(",", kv.Value),
                    });
                }
                siteGroups.Sort((a, b) => b.count.CompareTo(a.count));
                rec.siteGroups = siteGroups;
            }
        }
        records.Sort((a, b) => string.CompareOrdinal(a.key, b.key));

        string dir = Path.GetDirectoryName(Path.GetFullPath(outPath));
        if (!string.IsNullOrEmpty(dir))
        {
            Directory.CreateDirectory(dir);
        }
        var opts = new JsonSerializerOptions { WriteIndented = true };
        File.WriteAllText(outPath, JsonSerializer.Serialize(records, opts), new UTF8Encoding(false));
        Console.WriteLine($"listed {records.Count} distinct string literal(s) from {Path.GetFileName(dllPath)}");
        return 0;
    }

    private static int DoApply(string dllPath, string inPath, string outPath)
    {
        (Dictionary<string, string> replacements, Dictionary<string, HashSet<string>> allowedSites) = ReadRules(inPath);
        if (replacements.Count == 0)
        {
            Console.WriteLine("nothing to apply");
            return 0;
        }

        string tmpPath = outPath + ".tmp";
        int appliedSites = 0;
        int skippedSites = 0;
        var expectedCounts = new Dictionary<string, int>(StringComparer.Ordinal);

        using (ModuleDefMD module = LoadModule(dllPath))
        {
            foreach (TypeDef type in module.GetTypes())
            {
                foreach (MethodDef method in type.Methods)
                {
                    if (!method.HasBody || method.Body.Instructions == null)
                    {
                        continue;
                    }
                    foreach (Instruction instr in method.Body.Instructions)
                    {
                        if (instr.OpCode.Code != Code.Ldstr || instr.Operand is not string src)
                        {
                            continue;
                        }
                        if (!replacements.TryGetValue(src, out string dst))
                        {
                            continue;
                        }
                        if (allowedSites.TryGetValue(src, out HashSet<string> sites) &&
                            !sites.Contains(SiteAddress(method, instr)))
                        {
                            skippedSites++;
                            continue;
                        }
                        instr.Operand = dst;
                        expectedCounts[dst] = expectedCounts.TryGetValue(dst, out int n) ? n + 1 : 1;
                        appliedSites++;
                    }
                }
            }

            if (appliedSites == 0)
            {
                Console.WriteLine("no matching literals — assembly left untouched");
                return 0;
            }

            string outDir = Path.GetDirectoryName(Path.GetFullPath(tmpPath));
            if (!string.IsNullOrEmpty(outDir))
            {
                Directory.CreateDirectory(outDir);
            }
            WriteModule(module, tmpPath);
        }

        VerifyAssemblies(dllPath, tmpPath, replacements, allowedSites, expectedCounts);
        File.Move(tmpPath, outPath, overwrite: true);
        Console.WriteLine(
            $"applied {replacements.Count} translation(s) across {appliedSites} literal site(s)" +
            (skippedSites > 0 ? $", left {skippedSites} filtered site(s) untouched" : string.Empty)
        );
        return 0;
    }

    private static int DoVerify(string origPath, string patchedPath, string expectedPath)
    {
        if (string.IsNullOrEmpty(expectedPath))
        {
            VerifyAssemblies(origPath, patchedPath, null, null, null);
            Console.WriteLine("verified assembly structure and IL match original");
            return 0;
        }
        (Dictionary<string, string> replacements, Dictionary<string, HashSet<string>> allowedSites) = ReadRules(expectedPath);
        VerifyAssemblies(origPath, patchedPath, replacements, allowedSites, null);
        Console.WriteLine($"verified {Path.GetFileName(patchedPath)} against {Path.GetFileName(origPath)}");
        return 0;
    }

    private static (Dictionary<string, string>, Dictionary<string, HashSet<string>>) ReadRules(string path)
    {
        List<PatchRule> rules = JsonSerializer.Deserialize<List<PatchRule>>(
            File.ReadAllText(path, new UTF8Encoding(false))
        ) ?? new List<PatchRule>();

        var replacements = new Dictionary<string, string>(StringComparer.Ordinal);
        var allowedSites = new Dictionary<string, HashSet<string>>(StringComparer.Ordinal);
        foreach (PatchRule rule in rules)
        {
            if (string.IsNullOrEmpty(rule.source) || rule.target == null)
            {
                continue;
            }
            replacements[rule.source] = rule.target;
            if (!string.IsNullOrWhiteSpace(rule.at))
            {
                allowedSites[rule.source] = new HashSet<string>(
                    rule.at.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries),
                    StringComparer.Ordinal
                );
            }
        }
        return (replacements, allowedSites);
    }

    private static void WriteModule(ModuleDefMD module, string path)
    {
        if (module.IsILOnly)
        {
            var opts = new ModuleWriterOptions(module);
            opts.MetadataOptions.Flags |= (MetadataFlags)0x7FFF;
            opts.Logger = DummyLogger.NoThrowInstance;
            module.Write(path, opts);
        }
        else
        {
            var opts = new NativeModuleWriterOptions(module, true);
            opts.MetadataOptions.Flags |= (MetadataFlags)0x7FFF;
            opts.Logger = DummyLogger.NoThrowInstance;
            module.NativeWrite(path, opts);
        }
    }

    private static void VerifyAssemblies(
        string origPath,
        string patchedPath,
        Dictionary<string, string> replacements,
        Dictionary<string, HashSet<string>> allowedSites,
        Dictionary<string, int> expectedCounts)
    {
        using ModuleDefMD orig = LoadModule(origPath);
        using ModuleDefMD patched = LoadModule(patchedPath);

        List<MethodDef> origMethods = orig.GetTypes().SelectMany(t => t.Methods).ToList();
        List<MethodDef> patchedMethods = patched.GetTypes().SelectMany(t => t.Methods).ToList();
        if (origMethods.Count != patchedMethods.Count)
        {
            throw new InvalidOperationException(
                $"rebuilt assembly has {patchedMethods.Count} methods, expected {origMethods.Count}"
            );
        }

        var foundCounts = new Dictionary<string, int>(StringComparer.Ordinal);
        for (int i = 0; i < origMethods.Count; i++)
        {
            MethodDef a = origMethods[i];
            MethodDef b = patchedMethods[i];
            if (!string.Equals(MethodKey(a), MethodKey(b), StringComparison.Ordinal))
            {
                throw new InvalidOperationException($"method mismatch at index {i}: {MethodKey(b)} != {MethodKey(a)}");
            }

            if (replacements != null)
            {
                VerifyMethodInstructions(a, b, replacements, allowedSites, foundCounts);
            }
            else if (!string.Equals(FingerprintRaw(a), FingerprintRaw(b), StringComparison.Ordinal))
            {
                throw new InvalidOperationException($"IL difference in {MethodKey(a)}");
            }
        }

        if (expectedCounts != null)
        {
            foreach (KeyValuePair<string, int> kv in expectedCounts)
            {
                int got = foundCounts.TryGetValue(kv.Key, out int n) ? n : 0;
                if (got < kv.Value)
                {
                    throw new InvalidOperationException(
                        $"rebuilt assembly has {got} site(s) for {kv.Key}, expected at least {kv.Value}"
                    );
                }
            }
        }
        else if (replacements != null)
        {
            foreach (string dst in replacements.Values.Distinct(StringComparer.Ordinal))
            {
                if (!foundCounts.TryGetValue(dst, out int got) || got == 0)
                {
                    throw new InvalidOperationException($"expected translated string not found in rebuilt assembly: {dst}");
                }
            }
        }
    }

    private static void VerifyMethodInstructions(
        MethodDef origMethod,
        MethodDef patchedMethod,
        Dictionary<string, string> replacements,
        Dictionary<string, HashSet<string>> allowedSites,
        Dictionary<string, int> foundCounts)
    {
        bool aHas = origMethod.HasBody && origMethod.Body.Instructions != null;
        bool bHas = patchedMethod.HasBody && patchedMethod.Body.Instructions != null;
        if (aHas != bHas)
        {
            throw new InvalidOperationException($"method body presence changed in {MethodKey(origMethod)}");
        }
        if (!aHas)
        {
            return;
        }
        IList<Instruction> aInstrs = origMethod.Body.Instructions;
        IList<Instruction> bInstrs = patchedMethod.Body.Instructions;
        if (aInstrs.Count != bInstrs.Count)
        {
            throw new InvalidOperationException($"instruction count changed in {MethodKey(origMethod)}");
        }
        var aIndexOf = BuildIndexMap(aInstrs);
        var bIndexOf = BuildIndexMap(bInstrs);

        for (int i = 0; i < aInstrs.Count; i++)
        {
            Instruction ai = aInstrs[i];
            Instruction bi = bInstrs[i];
            if (ai.OpCode.Code != bi.OpCode.Code)
            {
                throw new InvalidOperationException($"opcode changed in {MethodKey(origMethod)} at #{i}");
            }
            if (ai.OpCode.Code == Code.Ldstr && ai.Operand is string src && bi.Operand is string dst)
            {
                bool shouldPatch = replacements.TryGetValue(src, out string expectedDst) &&
                    (allowedSites == null || !allowedSites.TryGetValue(src, out HashSet<string> sites) ||
                     sites.Contains(SiteAddress(origMethod, ai)));
                if (shouldPatch)
                {
                    if (!string.Equals(dst, expectedDst, StringComparison.Ordinal))
                    {
                        throw new InvalidOperationException(
                            $"expected '{expectedDst}' at {SiteAddress(origMethod, ai)}, got '{dst}'"
                        );
                    }
                    foundCounts[dst] = foundCounts.TryGetValue(dst, out int n) ? n + 1 : 1;
                    continue;
                }
                if (!string.Equals(src, dst, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException($"unexpected string change in {MethodKey(origMethod)} at #{i}");
                }
                continue;
            }
            if (!string.Equals(OperandKey(ai.Operand, aIndexOf), OperandKey(bi.Operand, bIndexOf), StringComparison.Ordinal))
            {
                throw new InvalidOperationException($"unexpected operand change in {MethodKey(origMethod)} at #{i}");
            }
        }
    }

    private static HashSet<string> ResolveSinks(IList<Instruction> instrs, Dictionary<Instruction, int> indexOf, int start)
    {
        var sinks = new HashSet<string>(StringComparer.Ordinal);
        var visited = new HashSet<long>();
        var queue = new Queue<int[]>();
        queue.Enqueue(new[] { start + 1, 0, 0 });
        int steps = 0;

        while (queue.Count > 0 && ++steps <= MaxResolveStates)
        {
            int[] state = queue.Dequeue();
            int idx = state[0];
            int depth = state[1];
            int hops = state[2];
            if (idx < 0 || idx >= instrs.Count || idx - start > MaxResolveSpan)
            {
                continue;
            }
            long visitKey = ((long)idx << 20) ^ depth;
            if (!visited.Add(visitKey))
            {
                continue;
            }
            Instruction instr = instrs[idx];
            FlowControl fc = instr.OpCode.FlowControl;
            if (fc == FlowControl.Return || fc == FlowControl.Throw)
            {
                continue;
            }
            instr.CalculateStackUsage(out int pushes, out int pops);
            if (pops < 0)
            {
                continue;
            }
            if (pops > depth)
            {
                if ((instr.OpCode.Code == Code.Dup || instr.OpCode.Code == Code.Stelem_Ref) && depth == 0)
                {
                    queue.Enqueue(new[] { idx + 1, 0, hops });
                    continue;
                }
                bool isCall = instr.OpCode.Code == Code.Call || instr.OpCode.Code == Code.Callvirt || instr.OpCode.Code == Code.Newobj;
                if (isCall && instr.Operand is IMethod callee)
                {
                    string name = MethodRef(callee);
                    if (pushes > 0 && hops < MaxPassThroughHops && PassThrough.Contains(name))
                    {
                        queue.Enqueue(new[] { idx + 1, 0, hops + 1 });
                    }
                    else
                    {
                        sinks.Add(name);
                    }
                }
                else
                {
                    sinks.Add(instr.OpCode.Name);
                }
            }
            else
            {
                int nextDepth = depth - pops + pushes;
                if (fc == FlowControl.Branch)
                {
                    EnqueueTarget(queue, indexOf, instr.Operand, nextDepth, hops);
                }
                else if (fc == FlowControl.Cond_Branch)
                {
                    EnqueueTarget(queue, indexOf, instr.Operand, nextDepth, hops);
                    queue.Enqueue(new[] { idx + 1, nextDepth, hops });
                }
                else
                {
                    queue.Enqueue(new[] { idx + 1, nextDepth, hops });
                }
            }
        }
        return sinks;
    }

    private static void EnqueueTarget(
        Queue<int[]> queue,
        Dictionary<Instruction, int> indexOf,
        object operand,
        int depth,
        int hops)
    {
        if (operand is Instruction single && indexOf.TryGetValue(single, out int idx))
        {
            queue.Enqueue(new[] { idx, depth, hops });
        }
        else if (operand is IList<Instruction> list)
        {
            foreach (Instruction item in list)
            {
                if (item != null && indexOf.TryGetValue(item, out int tIdx))
                {
                    queue.Enqueue(new[] { tIdx, depth, hops });
                }
            }
        }
    }

    private static Dictionary<Instruction, int> BuildIndexMap(IList<Instruction> instrs)
    {
        var map = new Dictionary<Instruction, int>(instrs.Count);
        for (int i = 0; i < instrs.Count; i++)
        {
            map[instrs[i]] = i;
        }
        return map;
    }

    private static string FingerprintRaw(MethodDef m)
    {
        if (!m.HasBody || m.Body.Instructions == null)
        {
            return "";
        }
        IList<Instruction> instrs = m.Body.Instructions;
        var indexOf = BuildIndexMap(instrs);
        var sb = new StringBuilder(instrs.Count * 12);
        foreach (Instruction instr in instrs)
        {
            sb.Append(instr.OpCode.Name).Append(' ').Append(OperandKey(instr.Operand, indexOf)).Append('\n');
        }
        return sb.ToString();
    }

    private static string OperandKey(object operand, Dictionary<Instruction, int> indexOf)
    {
        if (operand == null)
        {
            return "";
        }
        if (operand is Instruction target)
        {
            return indexOf.TryGetValue(target, out int idx) ? "#" + idx.ToString(CultureInfo.InvariantCulture) : "#?";
        }
        if (operand is IList<Instruction> targets)
        {
            return string.Join(",", targets.Select(t => OperandKey(t, indexOf)));
        }
        if (operand is Local local)
        {
            return "V" + local.Index.ToString(CultureInfo.InvariantCulture);
        }
        if (operand is string text)
        {
            return "\"" + text + "\"";
        }
        if (operand is IFullName named)
        {
            return named.FullName;
        }
        return Convert.ToString(operand, CultureInfo.InvariantCulture) ?? "";
    }

    private static ModuleDefMD LoadModule(string path) => ModuleDefMD.Load(File.ReadAllBytes(path));

    private static string SiteAddress(MethodDef m, Instruction instr) =>
        m.MDToken.Raw.ToString("x8", CultureInfo.InvariantCulture) + ":" +
        instr.Offset.ToString("x", CultureInfo.InvariantCulture);

    private static string MethodRef(IMethod m) =>
        (m.DeclaringType == null ? "?" : m.DeclaringType.FullName) + "::" + m.Name.String;

    private static string MethodLabel(MethodDef m) =>
        (m.DeclaringType == null ? "?" : m.DeclaringType.FullName) + "::" + m.Name.String;

    private static string MethodKey(MethodDef m) =>
        (m.DeclaringType == null ? "?" : m.DeclaringType.FullName) + "::" + m.FullName;

    private static string ShortHash(string text)
    {
        byte[] hash = SHA1.HashData(Encoding.UTF8.GetBytes(text));
        return Convert.ToHexString(hash.AsSpan(0, 8)).ToLowerInvariant();
    }
}
