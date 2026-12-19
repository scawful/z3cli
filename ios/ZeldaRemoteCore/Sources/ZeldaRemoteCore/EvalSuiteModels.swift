import Combine
import Foundation

public enum EvalSuiteRunnerMode: String, Codable, Sendable {
    case z3cliHarnessEval
    case openAIEndpointEval
    /// Fixture tasks run through a live z3cli turn, then graded by the fixture's build and emulator checks.
    case outcomeTaskEval
}

public struct EvalSuiteSpec: Codable, Identifiable, Equatable, Sendable {
    public let id: String
    public let name: String
    public let description: String
    public let runnerMode: EvalSuiteRunnerMode
    public let pythonExecutable: String
    public let scriptPath: String
    public let workingDirectory: String
    /// JSONL pack whose non-empty rows are the cases. Counted live, so the UI never drifts from the file.
    public let packPath: String?
    /// Fallback used when the pack cannot be read (for example, an external worktree is not checked out).
    private let declaredCases: Int

    /// Number of cases in the suite. Counted from `packPath` when readable; otherwise the declared fallback.
    public var totalCases: Int {
        if let packPath, let counted = Self.countCases(inJSONL: packPath) {
            return counted
        }
        return declaredCases
    }

    public init(
        id: String,
        name: String,
        description: String,
        runnerMode: EvalSuiteRunnerMode,
        pythonExecutable: String,
        scriptPath: String,
        workingDirectory: String,
        packPath: String? = nil,
        declaredCases: Int
    ) {
        self.id = id
        self.name = name
        self.description = description
        self.runnerMode = runnerMode
        self.pythonExecutable = pythonExecutable
        self.scriptPath = scriptPath
        self.workingDirectory = workingDirectory
        self.packPath = packPath
        self.declaredCases = declaredCases
    }

    /// Counts non-empty JSON object rows in a JSONL file. Returns nil when the file is missing.
    public static func countCases(inJSONL path: String) -> Int? {
        guard let data = FileManager.default.contents(atPath: path),
              let text = String(data: data, encoding: .utf8)
        else { return nil }
        return text.split(whereSeparator: \.isNewline)
            .filter { $0.trimmingCharacters(in: .whitespaces).hasPrefix("{") }
            .count
    }

    public static func builtInSuites() -> [EvalSuiteSpec] {
        [
            EvalSuiteSpec(
                id: "z3cli-harness-offline",
                name: "z3cli Harness Eval (Offline)",
                description: "Tests z3cli registry aliases, AFS skills bridge, frontier CLI bridge, workbench RPC, engine reliability (duplicate-call guard, empty-reply recovery), safety gates, and context budgeting offline.",
                runnerMode: .z3cliHarnessEval,
                pythonExecutable: StudioPaths.pythonExecutable,
                scriptPath: "\(StudioPaths.repoRoot)/scripts/run_z3cli_harness_eval.py",
                workingDirectory: StudioPaths.repoRoot,
                packPath: "\(StudioPaths.repoRoot)/evals/z3cli_harness_eval_v1.jsonl",
                declaredCases: 22
            ),
            EvalSuiteSpec(
                id: "z3cli-outcome-v1",
                name: "z3cli Outcome Tasks (Fixture)",
                description: "Runs fixture tasks through a live z3cli turn, then grades the result with the fixture's build check. Tasks that need an emulator are unverified without an owned Mesen2 session. Use --model override to pick the agent model.",
                runnerMode: .outcomeTaskEval,
                pythonExecutable: StudioPaths.pythonExecutable,
                scriptPath: "\(StudioPaths.repoRoot)/scripts/run_z3cli_outcome_eval.py",
                workingDirectory: StudioPaths.repoRoot,
                packPath: "\(StudioPaths.repoRoot)/evals/outcome/tasks_v1.jsonl",
                declaredCases: 3
            ),
            EvalSuiteSpec(
                id: "oracle-coordinator-v1",
                name: "Oracle Coordinator Eval (16)",
                description: "Evaluates delegation routing, receipt synthesis grounding, safety/stop escalation, and contradiction audit.",
                runnerMode: .openAIEndpointEval,
                pythonExecutable: "/opt/homebrew/bin/python3",
                scriptPath: "\(StudioPaths.zeldaEvalRoot)/scripts/eval_oracle_coordinator.py",
                workingDirectory: StudioPaths.zeldaEvalRoot,
                declaredCases: 16
            ),
            EvalSuiteSpec(
                id: "oracle-v3-domain-v1",
                name: "Oracle v3 Domain & Live-CPU Eval (20)",
                description: "Live asar + 65816 CPU dual-mode execution, Mesen2-OOS, z3dk toolchain, Music/Dialogue, and Yaze pipeline.",
                runnerMode: .openAIEndpointEval,
                pythonExecutable: "/opt/homebrew/bin/python3",
                scriptPath: "\(StudioPaths.zeldaEvalRoot)/scripts/eval_oracle_v3_domain.py",
                workingDirectory: StudioPaths.zeldaEvalRoot,
                declaredCases: 20
            ),
        ]
    }
}

public struct EvalCategoryScore: Codable, Equatable, Sendable, Identifiable {
    public var id: String { name }
    public let name: String
    public let passed: Int
    public let total: Int

    public init(name: String, passed: Int, total: Int) {
        self.name = name
        self.passed = passed
        self.total = total
    }
}

public struct EvalTaskRow: Codable, Equatable, Sendable, Identifiable {
    public let id: String
    public let category: String
    public let passed: Bool
    public let durationSeconds: Double?
    public let failureReason: String?

    public init(
        id: String,
        category: String,
        passed: Bool,
        durationSeconds: Double? = nil,
        failureReason: String? = nil
    ) {
        self.id = id
        self.category = category
        self.passed = passed
        self.durationSeconds = durationSeconds
        self.failureReason = failureReason
    }
}

public func probeEndpointHealth(urlString: String) async -> (ok: Bool, detail: String) {
    var trimmed = urlString.trimmingCharacters(in: .whitespacesAndNewlines)
    while trimmed.hasSuffix("/") { trimmed.removeLast() }
    if trimmed.hasSuffix("/v1") { trimmed = String(trimmed.dropLast(3)) }
    while trimmed.hasSuffix("/") { trimmed.removeLast() }
    guard !trimmed.isEmpty, let healthURL = URL(string: "\(trimmed)/health") else {
        return (false, "Invalid endpoint URL")
    }

    let cfg = URLSessionConfiguration.ephemeral
    cfg.timeoutIntervalForRequest = 2.5
    cfg.timeoutIntervalForResource = 2.5
    let session = URLSession(configuration: cfg)
    defer { session.invalidateAndCancel() }

    if let (_, response) = try? await session.data(from: healthURL),
       let http = response as? HTTPURLResponse,
       (200 ..< 300).contains(http.statusCode)
    {
        return (true, "Healthy (\(trimmed))")
    }

    if let modelsURL = URL(string: "\(trimmed)/v1/models"),
       let (_, response) = try? await session.data(from: modelsURL),
       let http = response as? HTTPURLResponse,
       (200 ..< 300).contains(http.statusCode)
    {
        return (true, "Models API ready (\(trimmed))")
    }

    return (false, "Unreachable at \(trimmed)")
}

public struct EvalRunRecord: Codable, Identifiable, Equatable, Sendable {
    public let id: UUID
    public let suiteId: String
    public let suiteName: String
    public let harnessName: String
    public let endpointURL: String
    public let modelName: String
    public let dryRun: Bool
    public let passed: Int
    public let total: Int
    public let passRate: Double
    public let meanTokPerSec: Double?
    public let wallSeconds: Double
    public let exitCode: Int32
    public let categories: [EvalCategoryScore]
    public let taskRows: [EvalTaskRow]
    public let reportPath: String
    public let startedAt: Date

    public init(
        id: UUID = UUID(),
        suiteId: String,
        suiteName: String,
        harnessName: String,
        endpointURL: String,
        modelName: String,
        dryRun: Bool,
        passed: Int,
        total: Int,
        passRate: Double,
        meanTokPerSec: Double?,
        wallSeconds: Double,
        exitCode: Int32,
        categories: [EvalCategoryScore],
        taskRows: [EvalTaskRow] = [],
        reportPath: String,
        startedAt: Date
    ) {
        self.id = id
        self.suiteId = suiteId
        self.suiteName = suiteName
        self.harnessName = harnessName
        self.endpointURL = endpointURL
        self.modelName = modelName
        self.dryRun = dryRun
        self.passed = passed
        self.total = total
        self.passRate = passRate
        self.meanTokPerSec = meanTokPerSec
        self.wallSeconds = wallSeconds
        self.exitCode = exitCode
        self.categories = categories
        self.taskRows = taskRows
        self.reportPath = reportPath
        self.startedAt = startedAt
    }

    private enum CodingKeys: String, CodingKey {
        case id, suiteId, suiteName, harnessName, endpointURL, modelName, dryRun
        case passed, total, passRate, meanTokPerSec, wallSeconds, exitCode
        case categories, taskRows, reportPath, startedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(UUID.self, forKey: .id)
        suiteId = try c.decode(String.self, forKey: .suiteId)
        suiteName = try c.decode(String.self, forKey: .suiteName)
        harnessName = try c.decode(String.self, forKey: .harnessName)
        endpointURL = try c.decode(String.self, forKey: .endpointURL)
        modelName = try c.decode(String.self, forKey: .modelName)
        dryRun = try c.decode(Bool.self, forKey: .dryRun)
        passed = try c.decode(Int.self, forKey: .passed)
        total = try c.decode(Int.self, forKey: .total)
        passRate = try c.decode(Double.self, forKey: .passRate)
        meanTokPerSec = try c.decodeIfPresent(Double.self, forKey: .meanTokPerSec)
        wallSeconds = try c.decode(Double.self, forKey: .wallSeconds)
        exitCode = try c.decode(Int32.self, forKey: .exitCode)
        categories = try c.decodeIfPresent([EvalCategoryScore].self, forKey: .categories) ?? []
        taskRows = try c.decodeIfPresent([EvalTaskRow].self, forKey: .taskRows) ?? []
        reportPath = try c.decode(String.self, forKey: .reportPath)
        startedAt = try c.decode(Date.self, forKey: .startedAt)
    }

    public static func parseReportJSON(
        _ data: Data,
        suite: EvalSuiteSpec,
        harnessName: String,
        endpointURL: String,
        modelName: String,
        dryRun: Bool,
        exitCode: Int32,
        fallbackWallSeconds: Double,
        reportPath: String,
        startedAt: Date = Date()
    ) -> EvalRunRecord {
        guard let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return EvalRunRecord(
                suiteId: suite.id,
                suiteName: suite.name,
                harnessName: harnessName,
                endpointURL: endpointURL,
                modelName: modelName,
                dryRun: dryRun,
                passed: 0,
                total: suite.totalCases,
                passRate: 0.0,
                meanTokPerSec: nil,
                wallSeconds: fallbackWallSeconds,
                exitCode: exitCode,
                categories: [],
                reportPath: reportPath,
                startedAt: startedAt
            )
        }

        // `run_z3cli_harness_eval.py` nests results under `"offline"`.
        let payload = (root["offline"] as? [String: Any]) ?? root

        let passed = ParsedRPC.intValue(payload["passed"]) ?? 0
        let total = ParsedRPC.intValue(payload["total"]) ?? suite.totalCases
        let passRate: Double
        if let explicitRate = doubleValue(payload["pass_rate"]) {
            passRate = explicitRate
        } else if total > 0 {
            passRate = Double(passed) / Double(total)
        } else {
            passRate = 0.0
        }

        let timing = payload["timing"] as? [String: Any]
        let tokPerSec = doubleValue(timing?["mean_tok_s"])
            ?? doubleValue(payload["tokens_per_sec"])
            ?? doubleValue(payload["avg_tok_s"])
        let wallSeconds = doubleValue(timing?["wall_s"]) ?? fallbackWallSeconds

        let rawCategories = (payload["by_pillar"] as? [String: Any])
            ?? (payload["by_category"] as? [String: Any])
            ?? (payload["categories"] as? [String: Any])
            ?? [:]
        var categories: [EvalCategoryScore] = []
        for key in rawCategories.keys.sorted() {
            if let bucket = rawCategories[key] as? [String: Any] {
                categories.append(
                    EvalCategoryScore(
                        name: key,
                        passed: ParsedRPC.intValue(bucket["passed"]) ?? 0,
                        total: ParsedRPC.intValue(bucket["total"]) ?? 0
                    )
                )
            }
        }

        let rawResults = (payload["results"] as? [[String: Any]]) ?? []
        var taskRows: [EvalTaskRow] = []
        for (idx, row) in rawResults.enumerated() {
            let rowId = (row["task_id"] as? String)
                ?? (row["id"] as? String)
                ?? "task-\(idx + 1)"
            let category = (row["pillar"] as? String)
                ?? (row["category"] as? String)
                ?? (row["kind"] as? String)
                ?? "general"
            let rowPassed = (row["passed"] as? Bool)
                ?? (row["passed"] as? NSNumber)?.boolValue
                ?? false
            let duration = doubleValue(row["duration_s"])
            let errorStr = (row["error"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
            let failedChecks = (row["failed_checks"] as? [String])?.joined(separator: "; ")
            let detailStr = (row["detail"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
            let reason = [errorStr, failedChecks, detailStr]
                .compactMap { $0 }
                .first { !$0.isEmpty }
            taskRows.append(
                EvalTaskRow(
                    id: rowId,
                    category: category,
                    passed: rowPassed,
                    durationSeconds: duration,
                    failureReason: rowPassed ? nil : reason
                )
            )
        }

        return EvalRunRecord(
            suiteId: suite.id,
            suiteName: suite.name,
            harnessName: harnessName,
            endpointURL: endpointURL,
            modelName: (payload["model"] as? String) ?? modelName,
            dryRun: dryRun,
            passed: passed,
            total: total,
            passRate: passRate,
            meanTokPerSec: tokPerSec,
            wallSeconds: wallSeconds,
            exitCode: exitCode,
            categories: categories,
            taskRows: taskRows,
            reportPath: reportPath,
            startedAt: startedAt
        )
    }

    private static func doubleValue(_ any: Any?) -> Double? {
        if let d = any as? Double { return d }
        if let i = any as? Int { return Double(i) }
        if let n = any as? NSNumber { return n.doubleValue }
        return nil
    }
}

#if os(macOS)
private final class EvalProcessBox: @unchecked Sendable {
    var process: Process?
    var stdoutHandle: FileHandle?
    var stderrHandle: FileHandle?

    func terminateNow() {
        stdoutHandle?.readabilityHandler = nil
        stderrHandle?.readabilityHandler = nil
        stdoutHandle = nil
        stderrHandle = nil
        if let proc = process {
            proc.terminationHandler = nil
            if proc.isRunning {
                proc.terminate()
            }
        }
        process = nil
    }
}

@MainActor
public final class EvalRunnerStore: ObservableObject {
    @Published public private(set) var suites: [EvalSuiteSpec] = EvalSuiteSpec.builtInSuites()
    @Published public private(set) var history: [EvalRunRecord]
    @Published public private(set) var isRunning = false
    @Published public private(set) var liveLog: [String] = []
    @Published public private(set) var lastError: String?

    private let historyURL: URL
    private let runsDirectoryURL: URL
    private let processBox = EvalProcessBox()

    public init(historyURL: URL? = nil, runsDirectoryURL: URL? = nil) {
        let baseDir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: StudioPaths.homeDirectory, isDirectory: true).appendingPathComponent("Library/Application Support", isDirectory: true)
        let appDir = baseDir.appendingPathComponent("Z3Studio", isDirectory: true)
        self.historyURL = historyURL ?? appDir.appendingPathComponent("eval_history.json", isDirectory: false)
        self.runsDirectoryURL = runsDirectoryURL ?? appDir.appendingPathComponent("eval_runs", isDirectory: true)
        self.history = Self.loadHistory(url: self.historyURL)
    }

    deinit {
        processBox.terminateNow()
    }

    public func runEval(
        suite: EvalSuiteSpec,
        profile: HarnessProfile,
        endpointOverride: String,
        modelOverride: String,
        dryRun: Bool
    ) {
        guard !isRunning else { return }
        lastError = nil
        liveLog.removeAll()
        isRunning = true

        let startedAt = Date()
        let formatter = ISO8601DateFormatter()
        let safeStamp = formatter.string(from: startedAt).replacingOccurrences(of: ":", with: "-")
        let reportFile = runsDirectoryURL.appendingPathComponent("\(suite.id)_\(safeStamp).json", isDirectory: false)
        try? FileManager.default.createDirectory(at: runsDirectoryURL, withIntermediateDirectories: true)

        let rawEndpoint = endpointOverride.trimmingCharacters(in: .whitespacesAndNewlines)
        var effectiveProfile = profile
        if !rawEndpoint.isEmpty {
            effectiveProfile.endpointURL = rawEndpoint
        }
        let cleanEndpoint = effectiveProfile.normalizedEvalEndpoint
        let overrideModel = modelOverride.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanModel = modelOverride.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? profile.modelName
            : modelOverride.trimmingCharacters(in: .whitespacesAndNewlines)

        var args: [String] = [suite.scriptPath]
        switch suite.runnerMode {
        case .z3cliHarnessEval:
            args.append(contentsOf: ["--json-out", reportFile.path])
        case .outcomeTaskEval:
            args.append(contentsOf: ["--json-out", reportFile.path])
            let overrideModel = modelOverride.trimmingCharacters(in: .whitespacesAndNewlines)
            if !overrideModel.isEmpty {
                args.append(contentsOf: ["--model", overrideModel])
            }
            if dryRun {
                args.append("--dry-run")
            }
        case .openAIEndpointEval:
            args.append(contentsOf: [
                "--endpoint", cleanEndpoint,
                "--model", cleanModel.isEmpty ? "local-model" : cleanModel,
                "--out", reportFile.path,
            ])
            if dryRun {
                args.append("--dry-run")
            }
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: suite.pythonExecutable)
        proc.arguments = args
        proc.currentDirectoryURL = URL(fileURLWithPath: suite.workingDirectory, isDirectory: true)

        var env = ProcessInfo.processInfo.environment
        let extraPaths = StudioPaths.extraToolPaths
        let existingPath = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        env["PATH"] = (extraPaths + [existingPath]).joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = suite.runnerMode == .openAIEndpointEval
            ? suite.workingDirectory
            : "\(suite.workingDirectory)/src"
        proc.environment = env

        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe

        liveLog.append("$ \(suite.pythonExecutable) \(args.joined(separator: " "))")

        let outHandle = outPipe.fileHandleForReading
        let errHandle = errPipe.fileHandleForReading

        outHandle.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if let text = String(data: data, encoding: .utf8) {
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        self?.appendLogChunk(text)
                    }
                }
            }
        }

        errHandle.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if let text = String(data: data, encoding: .utf8) {
                DispatchQueue.main.async {
                    MainActor.assumeIsolated {
                        self?.appendLogChunk(text)
                    }
                }
            }
        }

        proc.terminationHandler = { [weak self] finished in
            let code = finished.terminationStatus
            let elapsed = Date().timeIntervalSince(startedAt)
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.finishEval(
                        exitCode: code,
                        wallSeconds: elapsed,
                        suite: suite,
                        harnessName: profile.name,
                        endpointURL: Self.endpointLabel(for: suite, cleanEndpoint: cleanEndpoint),
                        modelName: Self.modelLabel(for: suite, cleanModel: cleanModel, overrideModel: overrideModel),
                        dryRun: dryRun,
                        reportFile: reportFile,
                        startedAt: startedAt
                    )
                }
            }
        }

        do {
            try proc.run()
            processBox.process = proc
            processBox.stdoutHandle = outHandle
            processBox.stderrHandle = errHandle
        } catch {
            outHandle.readabilityHandler = nil
            errHandle.readabilityHandler = nil
            isRunning = false
            lastError = error.localizedDescription
            liveLog.append("ERROR: \(error.localizedDescription)")
        }
    }

    public func cancel() {
        processBox.terminateNow()
        if isRunning {
            isRunning = false
            liveLog.append("--- Cancelled ---")
        }
    }

    public func clearHistory() {
        history.removeAll()
        saveHistory()
    }

    private func appendLogChunk(_ text: String) {
        let lines = text.split(whereSeparator: \.isNewline).map(String.init)
        liveLog.append(contentsOf: lines)
        if liveLog.count > 1000 {
            liveLog.removeFirst(liveLog.count - 1000)
        }
    }

    private static func endpointLabel(for suite: EvalSuiteSpec, cleanEndpoint: String) -> String {
        switch suite.runnerMode {
        case .z3cliHarnessEval: return "offline"
        case .outcomeTaskEval: return "live z3cli"
        case .openAIEndpointEval: return cleanEndpoint
        }
    }

    private static func modelLabel(for suite: EvalSuiteSpec, cleanModel: String, overrideModel: String) -> String {
        switch suite.runnerMode {
        case .z3cliHarnessEval: return "z3cli-offline"
        // The outcome runner only receives --model when the user typed an override.
        case .outcomeTaskEval: return overrideModel.isEmpty ? "registry default" : overrideModel
        case .openAIEndpointEval: return cleanModel
        }
    }

    private func finishEval(
        exitCode: Int32,
        wallSeconds: Double,
        suite: EvalSuiteSpec,
        harnessName: String,
        endpointURL: String,
        modelName: String,
        dryRun: Bool,
        reportFile: URL,
        startedAt: Date
    ) {
        processBox.stdoutHandle?.readabilityHandler = nil
        processBox.stderrHandle?.readabilityHandler = nil
        processBox.stdoutHandle = nil
        processBox.stderrHandle = nil
        processBox.process = nil
        isRunning = false

        liveLog.append(String(format: "--- Exited with status %d in %.2fs ---", exitCode, wallSeconds))

        if let data = try? Data(contentsOf: reportFile) {
            let record = EvalRunRecord.parseReportJSON(
                data,
                suite: suite,
                harnessName: harnessName,
                endpointURL: endpointURL,
                modelName: modelName,
                dryRun: dryRun,
                exitCode: exitCode,
                fallbackWallSeconds: wallSeconds,
                reportPath: reportFile.path,
                startedAt: startedAt
            )
            history.insert(record, at: 0)
            saveHistory()
        } else {
            lastError = "Eval exited (\(exitCode)) without writing \(reportFile.lastPathComponent)"
        }
    }

    private static func loadHistory(url: URL) -> [EvalRunRecord] {
        guard let data = try? Data(contentsOf: url) else { return [] }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return (try? decoder.decode([EvalRunRecord].self, from: data)) ?? []
    }

    private func saveHistory() {
        do {
            try FileManager.default.createDirectory(
                at: historyURL.deletingLastPathComponent(),
                withIntermediateDirectories: true
            )
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            encoder.dateEncodingStrategy = .iso8601
            let data = try encoder.encode(history)
            try data.write(to: historyURL, options: .atomic)
        } catch {
            // Non-fatal persistence failure.
        }
    }
}
#endif
