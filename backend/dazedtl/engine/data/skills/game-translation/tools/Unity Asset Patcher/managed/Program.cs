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
    private const int MaxCalleeHops = 5;
    private const int MaxFieldReaders = 32;
    private const int GlyphArmLength = 9;
    private const int GlyphTailLength = 5;

    private static readonly OpCode[] GlyphLdcOpCodes =
    {
        OpCodes.Ldc_I4_0, OpCodes.Ldc_I4_1, OpCodes.Ldc_I4_2,
        OpCodes.Ldc_I4_3, OpCodes.Ldc_I4_4, OpCodes.Ldc_I4_5,
        OpCodes.Ldc_I4_6, OpCodes.Ldc_I4_7, OpCodes.Ldc_I4_8,
    };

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

    private static readonly HashSet<string> DeepPassThrough = new HashSet<string>(StringComparer.Ordinal)
    {
        "System.String::ToCharArray",
        "System.String::Split",
        "System.String::get_Chars",
        "System.String::ToString",
        "System.Object::ToString",
        "System.String::Clone",
        "System.Char[]::Clone",
    };

    private readonly struct ParamKey : IEquatable<ParamKey>
    {
        public readonly uint Token;
        public readonly int Param;

        public ParamKey(uint token, int param)
        {
            Token = token;
            Param = param;
        }

        public bool Equals(ParamKey other) => Token == other.Token && Param == other.Param;
        public override bool Equals(object obj) => obj is ParamKey other && Equals(other);
        public override int GetHashCode() => unchecked((int)(Token * 397) ^ Param);
    }

    private sealed class FieldReaders
    {
        private readonly Dictionary<uint, List<KeyValuePair<MethodDef, int>>> _byField = new();

        public FieldReaders(ModuleDefMD module)
        {
            foreach (TypeDef type in module.GetTypes())
            {
                foreach (MethodDef method in type.Methods)
                {
                    if (!method.HasBody || method.Body.Instructions == null)
                    {
                        continue;
                    }
                    IList<Instruction> instrs = method.Body.Instructions;
                    for (int i = 0; i < instrs.Count; i++)
                    {
                        Code code = instrs[i].OpCode.Code;
                        if (code != Code.Ldfld && code != Code.Ldsfld)
                        {
                            continue;
                        }
                        if (instrs[i].Operand is not IField field)
                        {
                            continue;
                        }
                        uint raw = ((IMDTokenProvider)field).MDToken.Raw;
                        if (!_byField.TryGetValue(raw, out var list))
                        {
                            list = new List<KeyValuePair<MethodDef, int>>();
                            _byField[raw] = list;
                        }
                        if (list.Count < MaxFieldReaders)
                        {
                            list.Add(new KeyValuePair<MethodDef, int>(method, i));
                        }
                    }
                }
            }
        }

        public List<KeyValuePair<MethodDef, int>> Of(IField f)
        {
            if (f != null && _byField.TryGetValue(((IMDTokenProvider)f).MDToken.Raw, out var list))
            {
                return list;
            }
            return new List<KeyValuePair<MethodDef, int>>();
        }
    }

    private sealed class LiteralRecord
    {
        public string key { get; set; }
        public string text { get; set; }
        public string context { get; set; }
        public int count { get; set; }
        public List<string> sinks { get; set; }
        public List<string> deepSinks { get; set; }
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

    private sealed class GlyphSpec
    {
        public object glyphs { get; set; }
        public object chars { get; set; }
        public string field { get; set; }
        public int? firstSlot { get; set; }
        public List<GlyphTargetInput> targets { get; set; }
    }

    private sealed class GlyphTargetInput
    {
        public string type { get; set; }
        public string method { get; set; }
        public string expectField { get; set; }
        public int? expectSlotBase { get; set; }
        public bool? allowIndirectChain { get; set; }
    }

    private sealed class GlyphTargetSpec
    {
        public string TypeName;
        public string MethodName;
        public string ExpectField;
        public int ExpectSlotBase = -1;
        public bool AllowIndirectChain;
    }

    private sealed class GlyphChain
    {
        public MethodDef Method;
        public IField Field;
        public ITypeDefOrRef StringRef;
        public readonly List<string> ArmLiterals = new();
        public readonly List<int> ArmSlots = new();
        public readonly List<int> ArmAt = new();
        public readonly List<string> PrologueDispatch = new();
        public int ArmEnd;
        public int TailStart;
        public int ExtensionLength;
        public int DefaultSlot;
        public int SlotBase;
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
            if (args.Length >= 4 && args[0] == "patchglyphs")
            {
                return DoPatchGlyphs(args[1], args[2], args[3], args.Length >= 5 ? args[4] : null);
            }
            if (args.Length >= 4 && args[0] == "injectprobe")
            {
                string hookSpec = null;
                string reportPath = null;
                for (int i = 4; i < args.Length; i++)
                {
                    if (args[i] == "--hook" && i + 1 < args.Length) { hookSpec = args[++i]; }
                    else if (args[i] == "--report" && i + 1 < args.Length) { reportPath = args[++i]; }
                }
                return DoInjectProbe(args[1], args[2], args[3], hookSpec, reportPath);
            }
            if (args.Length >= 3 && args[0] == "verify")
            {
                string expected = (args.Length >= 5 && args[3] == "--expected") ? args[4] : null;
                string probeReport = (args.Length >= 5 && args[3] == "--probe-report") ? args[4] : null;
                return DoVerify(args[1], args[2], expected, probeReport);
            }
            Console.Error.WriteLine(
                "usage: managed-patcher list <dll> <out.json> | apply <dll> <in.json> <out.dll> | " +
                "patchglyphs <dll> <glyphs.json> <out.dll> [report.json] | " +
                "injectprobe <orig.dll> <probe.dll> <out.dll> [--hook Type::Method] [--report report.json] | " +
                "verify <orig.dll> <patched.dll> [--expected <in.json> | --probe-report <report.json>]"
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
        var deepSets = new Dictionary<string, HashSet<string>>(StringComparer.Ordinal);
        var groupedSites = new Dictionary<string, Dictionary<string, List<string>>>(StringComparer.Ordinal);
        var memo = new Dictionary<ParamKey, HashSet<string>>();
        var readers = new FieldReaders(module);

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
                        deepSets[text] = new HashSet<string>(StringComparer.Ordinal);
                        groupedSites[text] = new Dictionary<string, List<string>>(StringComparer.Ordinal);
                    }
                    rec.count++;
                    string site = SiteAddress(method, instrs[i]);
                    rec.sites.Add(site);

                    indexOf ??= BuildIndexMap(instrs);
                    HashSet<string> resolved = ResolveSinks(instrs, indexOf, i);
                    sinkSets[text].UnionWith(resolved);

                    HashSet<string> deep = ResolveSinksDeep(method, instrs, indexOf, i, MaxCalleeHops, memo, readers);
                    deepSets[text].UnionWith(deep);

                    List<string> sortedDeep = deep.ToList();
                    sortedDeep.Sort(StringComparer.Ordinal);
                    string sig = string.Join("\u0001", sortedDeep);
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
            if (deepSets[rec.text].Count > 0)
            {
                rec.deepSinks = deepSets[rec.text].ToList();
                rec.deepSinks.Sort(StringComparer.Ordinal);
            }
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
        WriteJson(outPath, records);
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

            EnsureParentDir(tmpPath);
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

    private static int DoPatchGlyphs(string dllPath, string inPath, string outPath, string reportPath)
    {
        List<GlyphTargetSpec> specs = ReadGlyphRequest(inPath, out string table);
        if (specs.Count == 0)
        {
            throw new InvalidOperationException("glyphs.json names no targets");
        }
        if (table.Length == 0)
        {
            throw new InvalidOperationException("glyphs.json carries no glyphs");
        }

        string tmpPath = outPath + ".tmp";
        var targetReports = new List<Dictionary<string, object>>();
        var expectedExtension = new Dictionary<string, int>(StringComparer.Ordinal);
        int expectedTypes = 0;
        int expectedMethods = 0;

        using (ModuleDefMD module = LoadModule(dllPath))
        {
            foreach (TypeDef type in module.GetTypes())
            {
                expectedTypes++;
                expectedMethods += type.Methods.Count;
                foreach (MethodDef method in type.Methods)
                {
                    if (!method.HasBody || method.Body.Instructions == null)
                    {
                        continue;
                    }
                    foreach (Instruction instr in method.Body.Instructions)
                    {
                        if (instr.OpCode.Code == Code.Ldstr && string.Equals(instr.Operand as string, table, StringComparison.Ordinal))
                        {
                            throw new InvalidOperationException(
                                $"glyph table already appears as a string literal in {MethodLabel(method)} — pick a different glyph order"
                            );
                        }
                    }
                }
            }

            var seenTargets = new HashSet<string>(StringComparer.Ordinal);
            foreach (GlyphTargetSpec spec in specs)
            {
                MethodDef target = FindGlyphMethod(module, spec);
                string label = MethodLabel(target);
                if (!seenTargets.Add(label))
                {
                    throw new InvalidOperationException("target named twice: " + label);
                }
                GlyphChain chain = DecodeGlyphChain(target);
                if (spec.ExpectField != null && !string.Equals(spec.ExpectField, chain.Field.Name.String, StringComparison.Ordinal))
                {
                    throw new InvalidOperationException(
                        $"{label}: chain indexes {chain.Field.Name.String}, caller expected {spec.ExpectField}"
                    );
                }
                if (spec.ExpectSlotBase >= 0 && spec.ExpectSlotBase != chain.SlotBase)
                {
                    throw new InvalidOperationException(
                        $"{label}: alphabet is {chain.SlotBase} slot(s), caller expected {spec.ExpectSlotBase}"
                    );
                }
                if (!spec.AllowIndirectChain)
                {
                    RefuseIndirectChain(module, target, chain);
                }
                if (chain.ExtensionLength != 0)
                {
                    throw new InvalidOperationException(
                        $"{label}: already carries {chain.ExtensionLength} instruction(s) before default arm; patch the original assembly"
                    );
                }
                CheckGlyphTable(table, chain, label);
                int beforeCount = target.Body.Instructions.Count;
                int inserted = EmitGlyphLookup(module, chain, table);
                int afterCount = target.Body.Instructions.Count;
                expectedExtension[label] = inserted;
                targetReports.Add(new Dictionary<string, object>
                {
                    ["type"] = target.DeclaringType.FullName,
                    ["method"] = target.Name.String,
                    ["field"] = chain.Field.Name.String,
                    ["armCount"] = chain.ArmLiterals.Count,
                    ["slotBase"] = chain.SlotBase,
                    ["defaultSlot"] = chain.DefaultSlot,
                    ["appendedSlots"] = table.Length,
                    ["lastSlot"] = chain.SlotBase + table.Length - 1,
                    ["instructionsBefore"] = beforeCount,
                    ["instructionsAfter"] = afterCount,
                    ["prologueDispatch"] = chain.PrologueDispatch,
                });
            }

            EnsureParentDir(tmpPath);
            WriteModule(module, tmpPath);
        }

        VerifyGlyphPatch(dllPath, tmpPath, specs, table, expectedTypes, expectedMethods, expectedExtension);
        File.Move(tmpPath, outPath, overwrite: true);
        if (!string.IsNullOrEmpty(reportPath))
        {
            WriteJson(reportPath, new Dictionary<string, object>
            {
                ["glyphs"] = table,
                ["glyphCount"] = table.Length,
                ["targets"] = targetReports,
            });
        }
        Console.WriteLine($"patched {targetReports.Count} glyph chain(s) with {table.Length} appended character(s)");
        return 0;
    }

    private sealed class ProbeReport
    {
        public string hookMethod { get; set; }
        public string bootstrapMethod { get; set; }
        public List<string> probeTypes { get; set; }
    }

    private sealed class ProbeImportMapper : ImportMapper
    {
        private readonly Dictionary<TypeDef, TypeDef> _types;
        private readonly Dictionary<MethodDef, MethodDef> _methods;
        private readonly Dictionary<FieldDef, FieldDef> _fields;

        public ProbeImportMapper(
            Dictionary<TypeDef, TypeDef> types,
            Dictionary<MethodDef, MethodDef> methods,
            Dictionary<FieldDef, FieldDef> fields)
        {
            _types = types;
            _methods = methods;
            _fields = fields;
        }

        public override ITypeDefOrRef Map(ITypeDefOrRef source)
            => source is TypeDef td && _types.TryGetValue(td, out TypeDef nt) ? nt : null;

        public override IMethod Map(MethodDef source)
            => _methods.TryGetValue(source, out MethodDef nm) ? nm : null;

        public override IField Map(FieldDef source)
            => _fields.TryGetValue(source, out FieldDef nf) ? nf : null;
    }

    private static int DoInjectProbe(
        string dllPath,
        string probePath,
        string outPath,
        string hookSpec,
        string reportPath)
    {
        string tmpPath = outPath + ".tmp";
        string hookedKey;
        string bootstrapName;
        var probeTypeNames = new List<string>();

        using (ModuleDefMD target = LoadModule(dllPath))
        using (ModuleDefMD probe = LoadModule(probePath))
        {
            if (target.Types.Any(t => t.FullName == "DazedTL.VisualQa.VisualQaProbeBootstrap"))
            {
                throw new InvalidOperationException("Assembly already carries DazedTL.VisualQa.VisualQaProbeBootstrap; inject against a clean copy.");
            }

            var typeMap = new Dictionary<TypeDef, TypeDef>();
            var methodMap = new Dictionary<MethodDef, MethodDef>();
            var fieldMap = new Dictionary<FieldDef, FieldDef>();

            foreach (TypeDef pt in probe.Types)
            {
                if (pt.IsGlobalModuleType)
                {
                    continue;
                }
                var nt = new TypeDefUser(pt.Namespace, pt.Name) { Attributes = pt.Attributes };
                target.Types.Add(nt);
                typeMap[pt] = nt;
                probeTypeNames.Add(nt.FullName);
                CloneProbeMembersShell(pt, nt, typeMap, methodMap, fieldMap);
            }

            var mapper = new ProbeImportMapper(typeMap, methodMap, fieldMap);
            var sigImporter = new Importer(target, ImporterOptions.TryToUseDefs, new GenericParamContext(), mapper);

            foreach (KeyValuePair<TypeDef, TypeDef> kv in typeMap)
            {
                TypeDef pt = kv.Key;
                TypeDef nt = kv.Value;
                nt.BaseType = pt.BaseType != null ? sigImporter.Import(pt.BaseType) : null;
                foreach (FieldDef pf in pt.Fields)
                {
                    fieldMap[pf].FieldSig = sigImporter.Import(pf.FieldSig);
                }
                foreach (MethodDef pm in pt.Methods)
                {
                    MethodDef nm = methodMap[pm];
                    nm.MethodSig = (MethodSig)sigImporter.Import(pm.MethodSig);
                    nm.Parameters.UpdateParameterTypes();
                    foreach (ParamDef pp in pm.ParamDefs)
                    {
                        nm.ParamDefs.Add(new ParamDefUser(pp.Name, pp.Sequence, pp.Attributes));
                    }
                    if (pm.HasBody && pm.Body != null)
                    {
                        CloneProbeBody(pm, nm, sigImporter);
                    }
                }
            }

            MethodDef bootstrap = methodMap.Values.FirstOrDefault(
                m => m.DeclaringType.FullName == "DazedTL.VisualQa.VisualQaProbeBootstrap" && m.Name == "EnsureInstalled"
            ) ?? throw new InvalidOperationException("Probe DLL lacks DazedTL.VisualQa.VisualQaProbeBootstrap::EnsureInstalled.");

            MethodDef hookTarget = SelectProbeHookTarget(target, hookSpec);
            hookTarget.Body.SimplifyBranches();
            Instruction callInstr = Instruction.Create(OpCodes.Call, bootstrap);
            Instruction oldFirst = hookTarget.Body.Instructions[0];
            hookTarget.Body.Instructions.Insert(0, callInstr);
            foreach (ExceptionHandler eh in hookTarget.Body.ExceptionHandlers)
            {
                if (eh.TryStart == oldFirst)
                {
                    eh.TryStart = oldFirst;
                }
            }
            hookTarget.Body.OptimizeBranches();
            hookTarget.Body.UpdateInstructionOffsets();
            if (hookTarget.Body.MaxStack < 1)
            {
                hookTarget.Body.MaxStack = 1;
            }

            hookedKey = MethodKey(hookTarget);
            bootstrapName = MethodLabel(bootstrap);
            EnsureParentDir(tmpPath);
            WriteModule(target, tmpPath);
        }

        VerifyProbeInjection(dllPath, tmpPath, hookedKey, new HashSet<string>(probeTypeNames, StringComparer.Ordinal));
        File.Move(tmpPath, outPath, overwrite: true);

        if (!string.IsNullOrEmpty(reportPath))
        {
            WriteJson(reportPath, new ProbeReport
            {
                hookMethod = hookedKey,
                bootstrapMethod = bootstrapName,
                probeTypes = probeTypeNames,
            });
        }
        Console.WriteLine($"merged {probeTypeNames.Count} probe type(s) and hooked {hookedKey}");
        return 0;
    }

    private static void CloneProbeMembersShell(
        TypeDef pt,
        TypeDef nt,
        Dictionary<TypeDef, TypeDef> typeMap,
        Dictionary<MethodDef, MethodDef> methodMap,
        Dictionary<FieldDef, FieldDef> fieldMap)
    {
        foreach (TypeDef nested in pt.NestedTypes)
        {
            var nn = new TypeDefUser(nested.Namespace, nested.Name) { Attributes = nested.Attributes };
            nt.NestedTypes.Add(nn);
            typeMap[nested] = nn;
            CloneProbeMembersShell(nested, nn, typeMap, methodMap, fieldMap);
        }
        foreach (FieldDef pf in pt.Fields)
        {
            var nf = new FieldDefUser(pf.Name, null, pf.Attributes);
            nt.Fields.Add(nf);
            fieldMap[pf] = nf;
        }
        foreach (MethodDef pm in pt.Methods)
        {
            var nm = new MethodDefUser(pm.Name, null, pm.ImplAttributes, pm.Attributes);
            nt.Methods.Add(nm);
            methodMap[pm] = nm;
        }
    }

    private static void CloneProbeBody(MethodDef pm, MethodDef nm, Importer importer)
    {
        CilBody pb = pm.Body;
        var nb = new CilBody(pb.InitLocals, new List<Instruction>(), new List<ExceptionHandler>(), new List<Local>())
        {
            MaxStack = pb.MaxStack,
        };
        var localMap = new Dictionary<Local, Local>();
        foreach (Local pl in pb.Variables)
        {
            var nl = new Local(importer.Import(pl.Type), pl.Name);
            nb.Variables.Add(nl);
            localMap[pl] = nl;
        }
        var instrMap = new Dictionary<Instruction, Instruction>();
        foreach (Instruction pi in pb.Instructions)
        {
            var ni = new Instruction(pi.OpCode, pi.Operand);
            nb.Instructions.Add(ni);
            instrMap[pi] = ni;
        }
        foreach (Instruction ni in nb.Instructions)
        {
            object op = ni.Operand;
            if (op is Instruction targetInstr) ni.Operand = instrMap[targetInstr];
            else if (op is IList<Instruction> targets) ni.Operand = targets.Select(t => instrMap[t]).ToArray();
            else if (op is Local l) ni.Operand = localMap[l];
            else if (op is Parameter p) ni.Operand = nm.Parameters[p.Index];
            else if (op is ITypeDefOrRef tdor) ni.Operand = importer.Import(tdor);
            else if (op is MethodSpec ms) ni.Operand = new MethodSpecUser((IMethodDefOrRef)importer.Import(ms.Method), (GenericInstMethodSig)importer.Import(ms.GenericInstMethodSig));
            else if (op is IMethod m) ni.Operand = importer.Import(m);
            else if (op is IField f) ni.Operand = importer.Import(f);
            else if (op is TypeSig ts) ni.Operand = importer.Import(ts);
            else if (op is MethodSig msig) ni.Operand = importer.Import(msig);
        }
        foreach (ExceptionHandler peh in pb.ExceptionHandlers)
        {
            nb.ExceptionHandlers.Add(new ExceptionHandler(peh.HandlerType)
            {
                TryStart = peh.TryStart != null ? instrMap[peh.TryStart] : null,
                TryEnd = peh.TryEnd != null ? instrMap[peh.TryEnd] : null,
                FilterStart = peh.FilterStart != null ? instrMap[peh.FilterStart] : null,
                HandlerStart = peh.HandlerStart != null ? instrMap[peh.HandlerStart] : null,
                HandlerEnd = peh.HandlerEnd != null ? instrMap[peh.HandlerEnd] : null,
                CatchType = peh.CatchType != null ? importer.Import(peh.CatchType) : null,
            });
        }
        nm.Body = nb;
    }

    private static bool InheritsMonoBehaviour(TypeDef type)
    {
        ITypeDefOrRef cur = type.BaseType;
        int depth = 0;
        while (cur != null && depth++ < 16)
        {
            if (cur.FullName == "UnityEngine.MonoBehaviour" || cur.Name == "MonoBehaviour")
            {
                return true;
            }
            if (cur is TypeDef td)
            {
                cur = td.BaseType;
            }
            else
            {
                break;
            }
        }
        return false;
    }

    private static MethodDef SelectProbeHookTarget(ModuleDefMD target, string hookSpec)
    {
        if (!string.IsNullOrWhiteSpace(hookSpec))
        {
            int sep = hookSpec.IndexOf("::", StringComparison.Ordinal);
            if (sep <= 0)
            {
                throw new InvalidOperationException($"Invalid --hook spec '{hookSpec}'; expected TypeName::MethodName.");
            }
            string typeName = hookSpec.Substring(0, sep);
            string methodName = hookSpec.Substring(sep + 2);
            MethodDef match = target.GetTypes()
                .Where(t => string.Equals(t.FullName, typeName, StringComparison.Ordinal) || string.Equals(t.Name.String, typeName, StringComparison.Ordinal))
                .SelectMany(t => t.Methods)
                .FirstOrDefault(m => string.Equals(m.Name.String, methodName, StringComparison.Ordinal) && m.HasBody && m.Body.Instructions.Count > 0);
            return match ?? throw new InvalidOperationException($"Hook target not found with IL body: {hookSpec}");
        }

        var candidates = target.GetTypes()
            .Where(t => !t.IsAbstract && !t.HasGenericParameters && !t.Name.String.StartsWith("<", StringComparison.Ordinal) && !t.Namespace.String.StartsWith("DazedTL.", StringComparison.Ordinal))
            .SelectMany(t => t.Methods.Select(m => (Type: t, Method: m, Mono: InheritsMonoBehaviour(t))))
            .Where(x => x.Method.HasBody && x.Method.Body.Instructions.Count > 0 && x.Method.MethodSig.Params.Count == 0 && (x.Method.Name == "Awake" || x.Method.Name == "Start"))
            .OrderByDescending(x => x.Mono)
            .ThenByDescending(x => x.Method.Name == "Awake")
            .ThenBy(x => x.Type.Namespace.String.Length)
            .ThenBy(x => x.Type.FullName, StringComparer.Ordinal)
            .ToList();

        return candidates.Count > 0
            ? candidates[0].Method
            : throw new InvalidOperationException("No suitable parameterless Awake/Start hook target found in assembly; specify --hook Type::Method.");
    }

    private static void VerifyProbeInjection(
        string origPath,
        string patchedPath,
        string hookedKey,
        HashSet<string> probeTypeNames)
    {
        using ModuleDefMD orig = LoadModule(origPath);
        using ModuleDefMD patched = LoadModule(patchedPath);

        var origMethods = orig.GetTypes().SelectMany(t => t.Methods).ToDictionary(MethodKey, m => m, StringComparer.Ordinal);
        int matchedOrig = 0;
        bool sawHooked = false;

        foreach (TypeDef pt in patched.GetTypes())
        {
            if (pt.IsGlobalModuleType)
            {
                matchedOrig += pt.Methods.Count(m => origMethods.ContainsKey(MethodKey(m)));
                continue;
            }
            bool isProbe = probeTypeNames.Contains(pt.FullName) || pt.Namespace.String == "DazedTL.VisualQa";
            if (isProbe)
            {
                if (pt.Namespace.String != "DazedTL.VisualQa")
                {
                    throw new InvalidOperationException($"Unexpected injected type namespace: {pt.FullName}");
                }
                continue;
            }
            foreach (MethodDef pm in pt.Methods)
            {
                string key = MethodKey(pm);
                if (!origMethods.TryGetValue(key, out MethodDef om))
                {
                    throw new InvalidOperationException("rebuilt assembly gained unexpected method: " + key);
                }
                matchedOrig++;
                if (key == hookedKey)
                {
                    sawHooked = true;
                    IList<Instruction> oi = om.Body.Instructions;
                    IList<Instruction> pi = pm.Body.Instructions;
                    if (pi.Count != oi.Count + 1)
                    {
                        throw new InvalidOperationException($"hooked method {key} instruction count delta was {pi.Count - oi.Count}, expected 1");
                    }
                    if (pi[0].OpCode.Code != Code.Call || pi[0].Operand is not IMethod callee ||
                        callee.Name != "EnsureInstalled" || callee.DeclaringType?.FullName != "DazedTL.VisualQa.VisualQaProbeBootstrap")
                    {
                        throw new InvalidOperationException($"hooked method {key} does not start with VisualQaProbeBootstrap::EnsureInstalled call");
                    }
                    var oIdx = BuildIndexMap(oi);
                    var pIdx = BuildIndexMap(pi);
                    for (int i = 0; i < oi.Count; i++)
                    {
                        if (oi[i].OpCode.Code != pi[i + 1].OpCode.Code)
                        {
                            throw new InvalidOperationException($"hooked method {key} opcode changed after prepended call at #{i}");
                        }
                        if (oi[i].Operand is Instruction ot && pi[i + 1].Operand is Instruction ptgt)
                        {
                            if (oIdx[ot] + 1 != pIdx[ptgt])
                            {
                                throw new InvalidOperationException($"hooked method {key} branch target shifted unexpectedly at #{i}");
                            }
                        }
                        else if (!string.Equals(OperandKey(oi[i].Operand, oIdx), OperandKey(pi[i + 1].Operand, pIdx), StringComparison.Ordinal))
                        {
                            throw new InvalidOperationException($"hooked method {key} operand changed after prepended call at #{i}");
                        }
                    }
                }
                else if (!string.Equals(FingerprintRaw(om), FingerprintRaw(pm), StringComparison.Ordinal))
                {
                    throw new InvalidOperationException($"untouched method IL changed in {key}");
                }
            }
        }

        if (matchedOrig != origMethods.Count || !sawHooked)
        {
            throw new InvalidOperationException($"probe verification mismatch: matched={matchedOrig}/{origMethods.Count}, sawHooked={sawHooked}");
        }
    }

    private static int DoVerify(string origPath, string patchedPath, string expectedPath, string probeReportPath)
    {
        if (!string.IsNullOrEmpty(probeReportPath))
        {
            ProbeReport report = JsonSerializer.Deserialize<ProbeReport>(
                File.ReadAllText(probeReportPath, new UTF8Encoding(false))
            ) ?? throw new InvalidOperationException("probe report is empty");
            VerifyProbeInjection(
                origPath,
                patchedPath,
                report.hookMethod ?? "",
                new HashSet<string>(report.probeTypes ?? new List<string>(), StringComparer.Ordinal)
            );
            Console.WriteLine($"verified probe merge in {Path.GetFileName(patchedPath)} against {Path.GetFileName(origPath)}");
            return 0;
        }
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
            if (!visited.Add(((long)idx << 20) ^ depth))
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
                AdvanceControlFlow(queue, indexOf, instr, idx, depth - pops + pushes, hops);
            }
        }
        return sinks;
    }

    private static HashSet<string> ResolveSinksDeep(
        MethodDef owner,
        IList<Instruction> instrs,
        Dictionary<Instruction, int> indexOf,
        int start,
        int hopsLeft,
        Dictionary<ParamKey, HashSet<string>> memo,
        FieldReaders readers)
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
            if (!visited.Add(((long)idx << 20) ^ depth))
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
                if ((instr.OpCode.Code == Code.Castclass || instr.OpCode.Code == Code.Isinst ||
                     instr.OpCode.Code == Code.Ldelem_Ref || instr.OpCode.Code == Code.Ldelem_U2) &&
                    depth == 1 && hops < MaxPassThroughHops)
                {
                    queue.Enqueue(new[] { idx + 1, 0, hops + 1 });
                    continue;
                }
                bool isCall = instr.OpCode.Code == Code.Call || instr.OpCode.Code == Code.Callvirt || instr.OpCode.Code == Code.Newobj;
                if (isCall && instr.Operand is IMethod callee)
                {
                    string name = MethodRef(callee);
                    if (pushes > 0 && hops < MaxPassThroughHops && (PassThrough.Contains(name) || DeepPassThrough.Contains(name)))
                    {
                        if (!PassThrough.Contains(name))
                        {
                            sinks.Add(name);
                        }
                        queue.Enqueue(new[] { idx + 1, 0, hops + 1 });
                        continue;
                    }
                    sinks.Add(name);
                    MethodDef resolved = ResolveInModule(owner, callee);
                    if (resolved != null && hopsLeft > 0)
                    {
                        int paramIdx = pops - 1 - depth;
                        int param = instr.OpCode.Code == Code.Newobj ? paramIdx + 1 : paramIdx;
                        sinks.UnionWith(ParameterSinks(resolved, param, hopsLeft, memo, readers));
                    }
                    continue;
                }
                sinks.Add(instr.OpCode.Name);
                if ((instr.OpCode.Code == Code.Stfld || instr.OpCode.Code == Code.Stsfld) &&
                    depth == 0 && hopsLeft > 0 && instr.Operand is IField field)
                {
                    sinks.UnionWith(FieldSinks(field, readers, hopsLeft, memo));
                }
            }
            else
            {
                AdvanceControlFlow(queue, indexOf, instr, idx, depth - pops + pushes, hops);
            }
        }
        return sinks;
    }

    private static HashSet<string> ParameterSinks(
        MethodDef method,
        int param,
        int hopsLeft,
        Dictionary<ParamKey, HashSet<string>> memo,
        FieldReaders readers)
    {
        var empty = new HashSet<string>(StringComparer.Ordinal);
        if (method == null || !method.HasBody || method.Body.Instructions == null || param < 0 || hopsLeft <= 0)
        {
            return empty;
        }
        var key = new ParamKey(method.MDToken.Raw, param);
        if (memo.TryGetValue(key, out HashSet<string> cached))
        {
            return cached;
        }
        memo[key] = empty;
        IList<Instruction> instrs = method.Body.Instructions;
        var indexOf = BuildIndexMap(instrs);
        var collected = new HashSet<string>(StringComparer.Ordinal);
        for (int i = 0; i < instrs.Count; i++)
        {
            if (LoadedArgIndex(instrs[i]) == param)
            {
                collected.UnionWith(ResolveSinksDeep(method, instrs, indexOf, i, hopsLeft - 1, memo, readers));
            }
        }
        memo[key] = collected;
        return collected;
    }

    private static HashSet<string> FieldSinks(
        IField field,
        FieldReaders readers,
        int hopsLeft,
        Dictionary<ParamKey, HashSet<string>> memo)
    {
        var empty = new HashSet<string>(StringComparer.Ordinal);
        if (field == null || hopsLeft <= 0)
        {
            return empty;
        }
        var key = new ParamKey(((IMDTokenProvider)field).MDToken.Raw, -1);
        if (memo.TryGetValue(key, out HashSet<string> cached))
        {
            return cached;
        }
        memo[key] = empty;
        var collected = new HashSet<string>(StringComparer.Ordinal);
        foreach (KeyValuePair<MethodDef, int> site in readers.Of(field))
        {
            MethodDef m = site.Key;
            if (!m.HasBody || m.Body.Instructions == null)
            {
                continue;
            }
            IList<Instruction> instrs = m.Body.Instructions;
            var indexOf = BuildIndexMap(instrs);
            collected.UnionWith(ResolveSinksDeep(m, instrs, indexOf, site.Value, hopsLeft - 1, memo, readers));
        }
        memo[key] = collected;
        return collected;
    }

    private static int LoadedArgIndex(Instruction instr)
    {
        return instr.OpCode.Code switch
        {
            Code.Ldarg_0 => 0,
            Code.Ldarg_1 => 1,
            Code.Ldarg_2 => 2,
            Code.Ldarg_3 => 3,
            Code.Ldarg_S or Code.Ldarg => instr.Operand is Parameter p ? p.Index : -1,
            _ => -1,
        };
    }

    private static MethodDef ResolveInModule(MethodDef owner, IMethod callee)
    {
        MethodDef def = callee as MethodDef;
        if (def == null)
        {
            try
            {
                def = callee.ResolveMethodDef();
            }
            catch
            {
                return null;
            }
        }
        if (def == null || def.Module == null || owner.Module == null || def.Module != owner.Module)
        {
            return null;
        }
        return def;
    }

    private static void AdvanceControlFlow(
        Queue<int[]> queue,
        Dictionary<Instruction, int> indexOf,
        Instruction instr,
        int idx,
        int nextDepth,
        int hops)
    {
        FlowControl fc = instr.OpCode.FlowControl;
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

    private static MethodDef FindGlyphMethod(ModuleDefMD module, GlyphTargetSpec spec)
    {
        if (string.IsNullOrEmpty(spec.MethodName))
        {
            throw new InvalidOperationException("a glyph target has no \"method\"");
        }
        var matches = new List<MethodDef>();
        foreach (TypeDef type in module.GetTypes())
        {
            if (spec.TypeName != null &&
                !string.Equals(type.FullName, spec.TypeName, StringComparison.Ordinal) &&
                !string.Equals(type.Name.String, spec.TypeName, StringComparison.Ordinal))
            {
                continue;
            }
            foreach (MethodDef method in type.Methods)
            {
                if (string.Equals(method.Name.String, spec.MethodName, StringComparison.Ordinal))
                {
                    matches.Add(method);
                }
            }
        }
        string label = (spec.TypeName ?? "<any type>") + "::" + spec.MethodName;
        if (matches.Count == 0)
        {
            throw new InvalidOperationException("no such method: " + label);
        }
        if (matches.Count > 1)
        {
            throw new InvalidOperationException($"ambiguous target {label} ({matches.Count} matches)");
        }
        return matches[0];
    }

    private static GlyphChain DecodeGlyphChain(MethodDef method)
    {
        string label = MethodLabel(method);
        if (!method.HasBody || method.Body.Instructions == null)
        {
            throw new InvalidOperationException(label + ": no method body");
        }
        MethodSig sig = method.MethodSig;
        if (sig == null || !sig.HasThis || sig.Params.Count != 1 ||
            !string.Equals(sig.Params[0].FullName, "System.String", StringComparison.Ordinal))
        {
            throw new InvalidOperationException(label + ": expected an instance method taking one System.String");
        }
        if (method.Body.HasExceptionHandlers)
        {
            throw new InvalidOperationException(label + ": has exception handlers");
        }
        IList<Instruction> instrs = method.Body.Instructions;
        int tailStart = instrs.Count - GlyphTailLength;
        if (tailStart < GlyphArmLength)
        {
            throw new InvalidOperationException(label + ": body is too short to be a glyph chain");
        }
        var chain = new GlyphChain { Method = method, TailStart = tailStart };
        if (instrs[tailStart].OpCode.Code != Code.Ldarg_0 ||
            instrs[tailStart + 1].OpCode.Code != Code.Ldfld ||
            instrs[tailStart + 3].OpCode.Code != Code.Ldelem_Ref ||
            instrs[tailStart + 4].OpCode.Code != Code.Ret ||
            !TryReadInt(instrs[tailStart + 2], out chain.DefaultSlot))
        {
            throw new InvalidOperationException(label + ": does not end in `return <array>[<const>];`");
        }
        chain.Field = instrs[tailStart + 1].Operand as IField
            ?? throw new InvalidOperationException(label + ": default arm loads no field");
        if (chain.Field.FieldSig?.Type is not SZArraySig arrSig)
        {
            throw new InvalidOperationException($"{label}: {chain.Field.Name.String} is not a 1D array");
        }
        if (!string.Equals(arrSig.Next.FullName, sig.RetType.FullName, StringComparison.Ordinal))
        {
            throw new InvalidOperationException(
                $"{label}: {chain.Field.Name.String} holds {arrSig.Next.FullName}, method returns {sig.RetType.FullName}"
            );
        }

        string fieldFullName = chain.Field.FullName;
        int firstArm = -1;
        for (int i = 0; i + GlyphArmLength <= tailStart; i++)
        {
            if (IsGlyphArm(instrs, i, fieldFullName))
            {
                firstArm = i;
                break;
            }
        }
        if (firstArm < 0)
        {
            throw new InvalidOperationException(label + ": found no `if (arg == \"x\") return <array>[n];` arms");
        }
        int cur = firstArm;
        for (; cur + GlyphArmLength <= tailStart && IsGlyphArm(instrs, cur, fieldFullName); cur += GlyphArmLength)
        {
            chain.ArmAt.Add(cur);
        }
        chain.ArmEnd = cur;
        chain.ExtensionLength = tailStart - cur;
        for (int k = 0; k < chain.ArmAt.Count; k++)
        {
            int pos = chain.ArmAt[k];
            chain.ArmLiterals.Add((string)instrs[pos + 1].Operand);
            TryReadInt(instrs[pos + 6], out int slot);
            if (slot < 0)
            {
                throw new InvalidOperationException($"{label}: arm {k} indexes {slot}");
            }
            chain.ArmSlots.Add(slot);
            Instruction nextExpected = (k + 1 < chain.ArmAt.Count) ? instrs[chain.ArmAt[k + 1]] : instrs[chain.ArmEnd];
            if (instrs[pos + 3].Operand != nextExpected)
            {
                throw new InvalidOperationException($"{label}: arm {k} does not fall through to the next arm");
            }
        }
        chain.StringRef = ((IMemberRef)instrs[chain.ArmAt[0] + 2].Operand).DeclaringType;
        chain.SlotBase = chain.ArmSlots.Count > 0 ? chain.ArmSlots.Max() + 1 : 0;
        if (chain.DefaultSlot < 0 || chain.DefaultSlot >= chain.SlotBase)
        {
            throw new InvalidOperationException(
                $"{label}: default slot {chain.DefaultSlot} outside 0..{chain.SlotBase - 1}"
            );
        }
        for (int i = 0; i < chain.ArmAt[0]; i++)
        {
            Code c = instrs[i].OpCode.Code;
            if ((c == Code.Call || c == Code.Callvirt) && instrs[i].Operand is IMethod callee &&
                callee.MethodSig != null &&
                string.Equals(callee.MethodSig.RetType.FullName, sig.RetType.FullName, StringComparison.Ordinal) &&
                callee.MethodSig.Params.Count == 1 &&
                string.Equals(callee.MethodSig.Params[0].FullName, "System.String", StringComparison.Ordinal))
            {
                chain.PrologueDispatch.Add(MethodRef(callee));
            }
        }
        return chain;
    }

    private static GlyphChain TryDecodeGlyphChain(MethodDef method)
    {
        try
        {
            return DecodeGlyphChain(method);
        }
        catch (InvalidOperationException)
        {
            return null;
        }
    }

    private static void RefuseIndirectChain(ModuleDefMD module, MethodDef target, GlyphChain chain)
    {
        var callers = new List<MethodDef>();
        foreach (TypeDef type in module.GetTypes())
        {
            foreach (MethodDef method in type.Methods)
            {
                if (method == target || !method.HasBody || method.Body.Instructions == null)
                {
                    continue;
                }
                foreach (Instruction instr in method.Body.Instructions)
                {
                    Code code = instr.OpCode.Code;
                    if ((code == Code.Call || code == Code.Callvirt) && instr.Operand is IMethod callee &&
                        string.Equals(callee.FullName, target.FullName, StringComparison.Ordinal))
                    {
                        callers.Add(method);
                        break;
                    }
                }
            }
        }
        if (callers.Count == 0)
        {
            return;
        }
        var indirectNames = new List<string>();
        foreach (MethodDef caller in callers)
        {
            GlyphChain callerChain = TryDecodeGlyphChain(caller);
            if (callerChain == null || callerChain.Field.FullName == chain.Field.FullName)
            {
                return;
            }
            indirectNames.Add(MethodLabel(caller));
        }
        throw new InvalidOperationException(
            $"{MethodLabel(target)}: callers ({string.Join(", ", indirectNames)}) are glyph chains over a different array; pass allowIndirectChain=true if intended"
        );
    }

    private static bool IsGlyphArm(IList<Instruction> instrs, int at, string fieldFullName)
    {
        return instrs[at].OpCode.Code == Code.Ldarg_1 &&
            instrs[at + 1].OpCode.Code == Code.Ldstr && instrs[at + 1].Operand is string &&
            instrs[at + 2].OpCode.Code == Code.Call && instrs[at + 2].Operand is IMethod eq &&
            string.Equals(MethodRef(eq), "System.String::op_Equality", StringComparison.Ordinal) &&
            (instrs[at + 3].OpCode.Code == Code.Brfalse || instrs[at + 3].OpCode.Code == Code.Brfalse_S) &&
            instrs[at + 3].Operand is Instruction &&
            instrs[at + 4].OpCode.Code == Code.Ldarg_0 &&
            instrs[at + 5].OpCode.Code == Code.Ldfld && instrs[at + 5].Operand is IField fld &&
            string.Equals(fld.FullName, fieldFullName, StringComparison.Ordinal) &&
            TryReadInt(instrs[at + 6], out _) &&
            instrs[at + 7].OpCode.Code == Code.Ldelem_Ref &&
            instrs[at + 8].OpCode.Code == Code.Ret;
    }

    private static bool TryReadInt(Instruction instr, out int value)
    {
        Code c = instr.OpCode.Code;
        if (c == Code.Ldc_I4) { value = (int)instr.Operand; return true; }
        if (c == Code.Ldc_I4_S) { value = (sbyte)instr.Operand; return true; }
        if (c == Code.Ldc_I4_M1) { value = -1; return true; }
        if (c >= Code.Ldc_I4_0 && c <= Code.Ldc_I4_8) { value = c - Code.Ldc_I4_0; return true; }
        value = 0;
        return false;
    }

    private static void CheckGlyphTable(string table, GlyphChain chain, string label)
    {
        var existing = new HashSet<string>(chain.ArmLiterals, StringComparer.Ordinal);
        var seen = new HashSet<char>();
        for (int i = 0; i < table.Length; i++)
        {
            char c = table[i];
            string where = $" (glyph #{i}, U+{(int)c:X4})";
            if (c == ' ')
            {
                throw new InvalidOperationException(label + ": space is reserved as the default slot" + where);
            }
            if (c < ' ' || (c >= '\u007f' && c <= '\u009f'))
            {
                throw new InvalidOperationException(label + ": control character" + where);
            }
            if (char.IsSurrogate(c) || c == '\ufffd')
            {
                throw new InvalidOperationException(label + ": unsupported or replacement code unit" + where);
            }
            if (!seen.Add(c))
            {
                throw new InvalidOperationException(label + ": duplicate glyph" + where);
            }
            if (existing.Contains(c.ToString()))
            {
                throw new InvalidOperationException(label + ": character already mapped in existing arms" + where);
            }
        }
    }

    private static int EmitGlyphLookup(ModuleDefMD module, GlyphChain chain, string table)
    {
        CilBody body = chain.Method.Body;
        IList<Instruction> instrs = body.Instructions;
        Instruction tail = instrs[chain.TailStart];
        ICorLibTypes corLib = module.CorLibTypes;
        var getLen = new MemberRefUser(module, "get_Length", MethodSig.CreateInstance(corLib.Int32), chain.StringRef);
        var getChars = new MemberRefUser(module, "get_Chars", MethodSig.CreateInstance(corLib.Char, corLib.Int32), chain.StringRef);
        var indexOfMethod = new MemberRefUser(module, "IndexOf", MethodSig.CreateInstance(corLib.Int32, corLib.Char), chain.StringRef);
        var slotLocal = new Local(corLib.Int32);
        body.Variables.Add(slotLocal);
        body.InitLocals = true;

        var block = new List<Instruction>
        {
            Instruction.Create(OpCodes.Ldarg_1),
            Instruction.Create(OpCodes.Brfalse, tail),
            Instruction.Create(OpCodes.Ldarg_1),
            Instruction.Create(OpCodes.Callvirt, getLen),
            Instruction.Create(OpCodes.Ldc_I4_1),
            Instruction.Create(OpCodes.Bne_Un, tail),
            Instruction.Create(OpCodes.Ldstr, table),
            Instruction.Create(OpCodes.Ldarg_1),
            Instruction.Create(OpCodes.Ldc_I4_0),
            Instruction.Create(OpCodes.Callvirt, getChars),
            Instruction.Create(OpCodes.Callvirt, indexOfMethod),
            LoadInt(chain.SlotBase),
            Instruction.Create(OpCodes.Add),
            Instruction.Create(OpCodes.Stloc, slotLocal),
            Instruction.Create(OpCodes.Ldloc, slotLocal),
            LoadInt(chain.SlotBase),
            Instruction.Create(OpCodes.Blt, tail),
            Instruction.Create(OpCodes.Ldarg_0),
            Instruction.Create(OpCodes.Ldfld, chain.Field),
            Instruction.Create(OpCodes.Ldlen),
            Instruction.Create(OpCodes.Conv_I4),
            Instruction.Create(OpCodes.Ldloc, slotLocal),
            Instruction.Create(OpCodes.Ble, tail),
            Instruction.Create(OpCodes.Ldarg_0),
            Instruction.Create(OpCodes.Ldfld, chain.Field),
            Instruction.Create(OpCodes.Ldloc, slotLocal),
            Instruction.Create(OpCodes.Ldelem_Ref),
            Instruction.Create(OpCodes.Ret),
        };

        var branchRefs = instrs
            .Where(ins => ins.Operand == tail || (ins.Operand is IList<Instruction> list && list.Contains(tail)))
            .ToList();
        if (branchRefs.Count == 0)
        {
            throw new InvalidOperationException(MethodLabel(chain.Method) + ": nothing branches to default arm");
        }

        body.SimplifyBranches();
        for (int i = 0; i < block.Count; i++)
        {
            instrs.Insert(chain.TailStart + i, block[i]);
        }
        foreach (Instruction ins in branchRefs)
        {
            if (ins.Operand == tail)
            {
                ins.Operand = block[0];
            }
            else if (ins.Operand is IList<Instruction> list)
            {
                for (int j = 0; j < list.Count; j++)
                {
                    if (list[j] == tail)
                    {
                        list[j] = block[0];
                    }
                }
            }
        }
        body.OptimizeBranches();
        body.UpdateInstructionOffsets();
        if (body.MaxStack < 4)
        {
            body.MaxStack = 4;
        }
        return block.Count;
    }

    private static Instruction LoadInt(int value)
    {
        if (value >= 0 && value <= 8) return Instruction.Create(GlyphLdcOpCodes[value]);
        if (value >= -128 && value <= 127) return Instruction.Create(OpCodes.Ldc_I4_S, (sbyte)value);
        return Instruction.Create(OpCodes.Ldc_I4, value);
    }

    private static List<GlyphTargetSpec> ReadGlyphRequest(string path, out string table)
    {
        GlyphSpec req = JsonSerializer.Deserialize<GlyphSpec>(File.ReadAllText(path, new UTF8Encoding(false)))
            ?? throw new InvalidOperationException("glyphs.json is empty");
        object rawTable = req.glyphs ?? req.chars
            ?? throw new InvalidOperationException("glyphs.json needs \"glyphs\"");
        if (rawTable is JsonElement je)
        {
            if (je.ValueKind == JsonValueKind.String)
            {
                table = je.GetString() ?? "";
            }
            else if (je.ValueKind == JsonValueKind.Array)
            {
                var sb = new StringBuilder();
                int idx = 0;
                foreach (JsonElement item in je.EnumerateArray())
                {
                    string s = item.ValueKind == JsonValueKind.String ? item.GetString() : null;
                    if (s == null || s.Length != 1)
                    {
                        throw new InvalidOperationException($"\"glyphs\"[{idx}] is not a single-character string");
                    }
                    sb.Append(s);
                    idx++;
                }
                table = sb.ToString();
            }
            else
            {
                throw new InvalidOperationException("glyphs.json \"glyphs\" must be a string or list of 1-char strings");
            }
        }
        else
        {
            table = rawTable.ToString() ?? "";
        }

        var specs = new List<GlyphTargetSpec>();
        if (req.targets != null)
        {
            foreach (GlyphTargetInput t in req.targets)
            {
                specs.Add(new GlyphTargetSpec
                {
                    TypeName = string.IsNullOrEmpty(t.type) ? null : t.type,
                    MethodName = string.IsNullOrEmpty(t.method) ? null : t.method,
                    ExpectField = !string.IsNullOrEmpty(t.expectField) ? t.expectField : (string.IsNullOrEmpty(req.field) ? null : req.field),
                    ExpectSlotBase = t.expectSlotBase ?? req.firstSlot ?? -1,
                    AllowIndirectChain = t.allowIndirectChain ?? false,
                });
            }
        }
        return specs;
    }

    private static void VerifyGlyphPatch(
        string origPath,
        string outPath,
        List<GlyphTargetSpec> specs,
        string table,
        int expectedTypes,
        int expectedMethods,
        Dictionary<string, int> expectedExtension)
    {
        var origPrints = new Dictionary<string, string>(StringComparer.Ordinal);
        var origChains = new Dictionary<string, string>(StringComparer.Ordinal);
        var targetSet = new HashSet<string>(StringComparer.Ordinal);

        using (ModuleDefMD orig = LoadModule(origPath))
        {
            foreach (GlyphTargetSpec spec in specs)
            {
                targetSet.Add(MethodLabel(FindGlyphMethod(orig, spec)));
            }
            foreach (TypeDef type in orig.GetTypes())
            {
                foreach (MethodDef m in type.Methods)
                {
                    origPrints[MethodKey(m)] = FingerprintRaw(m);
                    if (targetSet.Contains(MethodLabel(m)))
                    {
                        origChains[MethodLabel(m)] = ChainFingerprint(DecodeGlyphChain(m));
                    }
                }
            }
        }

        int types = 0;
        int methods = 0;
        int changedTargets = 0;
        using (ModuleDefMD patched = LoadModule(outPath))
        {
            foreach (TypeDef type in patched.GetTypes())
            {
                types++;
                foreach (MethodDef m in type.Methods)
                {
                    methods++;
                    string mKey = MethodKey(m);
                    if (!origPrints.TryGetValue(mKey, out string oldFp))
                    {
                        throw new InvalidOperationException("rebuilt assembly gained unexpected method: " + mKey);
                    }
                    bool isTarget = targetSet.Contains(MethodLabel(m));
                    if (FingerprintRaw(m) != oldFp)
                    {
                        if (!isTarget)
                        {
                            throw new InvalidOperationException("rebuilt assembly changed untargeted method: " + mKey);
                        }
                        changedTargets++;
                    }
                    else if (isTarget)
                    {
                        throw new InvalidOperationException("target method was not patched: " + mKey);
                    }
                    if (!isTarget)
                    {
                        continue;
                    }
                    GlyphChain chain = DecodeGlyphChain(m);
                    string label = MethodLabel(m);
                    if (ChainFingerprint(chain) != origChains[label])
                    {
                        throw new InvalidOperationException("original glyph arms moved in " + mKey);
                    }
                    if (chain.ExtensionLength != expectedExtension[label])
                    {
                        throw new InvalidOperationException(
                            $"{mKey} carries {chain.ExtensionLength} inserted instructions, expected {expectedExtension[label]}"
                        );
                    }
                    HashSet<Instruction> reachable = ReachableInstructions(m.Body);
                    if (!reachable.Contains(m.Body.Instructions[chain.ArmEnd]) ||
                        !reachable.Contains(m.Body.Instructions[chain.TailStart]))
                    {
                        throw new InvalidOperationException("inserted lookup or default arm became unreachable in " + mKey);
                    }
                }
            }
        }
        if (types != expectedTypes || methods != expectedMethods || changedTargets != specs.Count)
        {
            throw new InvalidOperationException(
                $"glyph patch verification mismatch: types={types}/{expectedTypes}, methods={methods}/{expectedMethods}, patched={changedTargets}/{specs.Count}"
            );
        }
    }

    private static HashSet<Instruction> ReachableInstructions(CilBody body)
    {
        IList<Instruction> instrs = body.Instructions;
        var indexOf = BuildIndexMap(instrs);
        var seen = new HashSet<Instruction>();
        var stack = new Stack<int>();
        if (instrs.Count > 0) stack.Push(0);
        while (stack.Count > 0)
        {
            for (int i = stack.Pop(); i >= 0 && i < instrs.Count && seen.Add(instrs[i]); i++)
            {
                Instruction ins = instrs[i];
                if (ins.Operand is Instruction target && indexOf.TryGetValue(target, out int idx))
                {
                    stack.Push(idx);
                }
                if (ins.Operand is IList<Instruction> list)
                {
                    foreach (Instruction item in list)
                    {
                        if (item != null && indexOf.TryGetValue(item, out int tIdx))
                        {
                            stack.Push(tIdx);
                        }
                    }
                }
                FlowControl fc = ins.OpCode.FlowControl;
                if (fc == FlowControl.Branch || fc == FlowControl.Return || fc == FlowControl.Throw)
                {
                    break;
                }
            }
        }
        return seen;
    }

    private static string ChainFingerprint(GlyphChain chain)
    {
        var sb = new StringBuilder();
        sb.Append(chain.Field.FullName).Append('|').Append(chain.SlotBase).Append('|').Append(chain.DefaultSlot).Append('\n');
        for (int i = 0; i < chain.ArmLiterals.Count; i++)
        {
            sb.Append(chain.ArmLiterals[i]).Append('=').Append(chain.ArmSlots[i]).Append('\n');
        }
        return sb.ToString();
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
        if (operand == null) return "";
        if (operand is Instruction target)
        {
            return indexOf.TryGetValue(target, out int idx) ? "#" + idx.ToString(CultureInfo.InvariantCulture) : "#?";
        }
        if (operand is IList<Instruction> targets)
        {
            return string.Join(",", targets.Select(t => OperandKey(t, indexOf)));
        }
        if (operand is Local local) return "V" + local.Index.ToString(CultureInfo.InvariantCulture);
        if (operand is string text) return "\"" + text + "\"";
        if (operand is IFullName named) return named.FullName;
        return Convert.ToString(operand, CultureInfo.InvariantCulture) ?? "";
    }

    private static void EnsureParentDir(string path)
    {
        string dir = Path.GetDirectoryName(Path.GetFullPath(path));
        if (!string.IsNullOrEmpty(dir))
        {
            Directory.CreateDirectory(dir);
        }
    }

    private static void WriteJson(string path, object value)
    {
        EnsureParentDir(path);
        var opts = new JsonSerializerOptions { WriteIndented = true };
        File.WriteAllText(path, JsonSerializer.Serialize(value, opts), new UTF8Encoding(false));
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
