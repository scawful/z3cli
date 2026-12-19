import AppKit
import SwiftUI
import ZeldaRemoteCore

struct EvalRunnerView: View {
    @ObservedObject var profileStore: HarnessProfileStore
    @ObservedObject var evalStore: EvalRunnerStore

    @Environment(\.studioTheme) private var theme
    @State private var mode: EvalMode = .local
    @State private var selectedSuiteId: String = "oracle-coordinator-v1"
    @State private var targetProfileID: UUID
    @State private var endpointOverride: String = ""
    @State private var modelOverride: String = ""
    @State private var dryRun = false
    @State private var selectedRunID: UUID?
    @State private var detailTab: DetailTab = .tasks
    @State private var failedOnlyFilter = false
    @State private var probeStatus: ProbeStatus = .idle

    private enum EvalMode: String, CaseIterable, Identifiable {
        case local = "Local Suites"
        case magi = "MAGI Router"
        var id: String { rawValue }
    }

    private enum DetailTab: String, CaseIterable, Identifiable {
        case tasks = "Task Breakdown"
        case console = "Runner Output"
        var id: String { rawValue }
    }

    private enum ProbeStatus: Equatable {
        case idle
        case probing
        case reachable(String)
        case unreachable(String)
    }

    init(profileStore: HarnessProfileStore, evalStore: EvalRunnerStore) {
        self.profileStore = profileStore
        self.evalStore = evalStore
        let initial = profileStore.selectedProfile ?? profileStore.profiles[0]
        _targetProfileID = State(initialValue: initial.id)
        _endpointOverride = State(initialValue: initial.normalizedEvalEndpoint)
        _modelOverride = State(initialValue: initial.modelName)
    }

    private var selectedSuite: EvalSuiteSpec {
        evalStore.suites.first { $0.id == selectedSuiteId } ?? evalStore.suites[0]
    }

    private var targetProfile: HarnessProfile {
        profileStore.profiles.first { $0.id == targetProfileID }
            ?? profileStore.selectedProfile
            ?? profileStore.profiles[0]
    }

    private var selectedRun: EvalRunRecord? {
        if let selectedRunID {
            return evalStore.history.first { $0.id == selectedRunID } ?? evalStore.history.first
        }
        return evalStore.history.first
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Picker("Eval Mode", selection: $mode) {
                    ForEach(EvalMode.allCases) { item in
                        Text(item.rawValue).tag(item)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 240)

                Spacer()

                Text(mode == .local ? "Local harness & endpoint suites" : "MAGI mesh router /v1/evals API")
                    .font(.system(size: 11.5))
                    .foregroundStyle(theme.textSecondary)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 10)
            .background(theme.sidebar)

            Divider().overlay(theme.border)

            switch mode {
            case .local:
                localSuitesBody
            case .magi:
                MagiEvalRouterView()
            }
        }
        .background(theme.canvas)
    }

    private var localSuitesBody: some View {
        VStack(alignment: .leading, spacing: 14) {
            suiteCardsStrip
            runnerControlsBar

            HSplitView {
                comparisonHistoryColumn
                    .frame(minWidth: 340, idealWidth: 420)
                runDetailAndConsoleColumn
                    .frame(minWidth: 380)
            }
        }
        .padding(18)
        .background(theme.canvas)
        .onChange(of: targetProfileID) { _, _ in
            let p = targetProfile
            endpointOverride = p.normalizedEvalEndpoint
            modelOverride = p.modelName
            probeStatus = .idle
        }
        .onChange(of: evalStore.isRunning) { _, running in
            if running {
                detailTab = .console
            } else if let latest = evalStore.history.first {
                selectedRunID = latest.id
                detailTab = .tasks
            }
        }
    }

    // MARK: - Suite Picker Cards

    private var suiteCardsStrip: some View {
        HStack(spacing: 12) {
            ForEach(evalStore.suites) { suite in
                let active = suite.id == selectedSuiteId
                Button {
                    selectedSuiteId = suite.id
                } label: {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text(suite.name)
                                .font(.system(size: 13, weight: .semibold, design: .rounded))
                                .foregroundStyle(theme.textPrimary)
                                .lineLimit(1)
                            Spacer()
                            StudioBadge(
                                text: "\(suite.totalCases) tasks",
                                color: active ? theme.primary : theme.textSecondary,
                                filled: active
                            )
                        }
                        Text(suite.description)
                            .font(.system(size: 11.5))
                            .foregroundStyle(theme.textSecondary)
                            .lineLimit(2)
                            .multilineTextAlignment(.leading)
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, minHeight: 74, alignment: .topLeading)
                    .background(
                        active ? theme.surfaceElevated : theme.surface,
                        in: RoundedRectangle(cornerRadius: 12)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 12)
                            .stroke(active ? theme.primary.opacity(0.75) : theme.border, lineWidth: active ? 1.5 : 1)
                    )
                }
                .buttonStyle(.plain)
            }
        }
    }

    // MARK: - Controls Bar

    private var runnerControlsBar: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("HARNESS TARGET")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(theme.textMuted)
                    Picker("Target Harness", selection: $targetProfileID) {
                        ForEach(profileStore.profiles) { p in
                            Text(p.name).tag(p.id)
                        }
                    }
                    .labelsHidden()
                    .frame(minWidth: 230)
                }

                if selectedSuite.runnerMode == .openAIEndpointEval {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("ENDPOINT")
                            .font(.system(size: 10, weight: .bold))
                            .foregroundStyle(theme.textMuted)
                        TextField("http://127.0.0.1:8080", text: $endpointOverride)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 12, design: .monospaced))
                    }

                    VStack(alignment: .leading, spacing: 3) {
                        Text("MODEL ID")
                            .font(.system(size: 10, weight: .bold))
                            .foregroundStyle(theme.textMuted)
                        TextField("model-name", text: $modelOverride)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 12, design: .monospaced))
                            .frame(maxWidth: 220)
                    }
                } else {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("EXECUTION")
                            .font(.system(size: 10, weight: .bold))
                            .foregroundStyle(theme.textMuted)
                        Text("Runs offline harness contract & bridges cleanly")
                            .font(.caption)
                            .foregroundStyle(theme.textSecondary)
                            .padding(.top, 5)
                    }
                    Spacer()
                }
            }

            HStack(spacing: 10) {
                if selectedSuite.runnerMode == .openAIEndpointEval {
                    Button {
                        Task { await runProbe() }
                    } label: {
                        HStack(spacing: 5) {
                            probeDot
                            Text(probeButtonLabel)
                                .font(.system(size: 11.5, weight: .medium))
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)

                    Toggle("--dry-run", isOn: $dryRun)
                        .toggleStyle(.checkbox)
                        .font(.system(size: 12))
                }

                Spacer()

                if let err = evalStore.lastError {
                    Text(err)
                        .font(.caption)
                        .foregroundStyle(theme.danger)
                        .lineLimit(1)
                }

                if !evalStore.history.isEmpty {
                    Button("Clear History") {
                        evalStore.clearHistory()
                        selectedRunID = nil
                    }
                    .buttonStyle(.borderless)
                    .font(.system(size: 12))
                    .foregroundStyle(theme.textSecondary)
                }

                if evalStore.isRunning {
                    Button {
                        evalStore.cancel()
                    } label: {
                        Label("Stop Eval", systemImage: "stop.fill")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(theme.danger)
                } else {
                    Button {
                        evalStore.runEval(
                            suite: selectedSuite,
                            profile: targetProfile,
                            endpointOverride: endpointOverride,
                            modelOverride: modelOverride,
                            dryRun: dryRun
                        )
                    } label: {
                        Label("Run Eval", systemImage: "play.fill")
                            .font(.system(size: 12.5, weight: .semibold))
                            .padding(.horizontal, 6)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(theme.primary)
                    .foregroundStyle(Color.black)
                }
            }
        }
        .padding(12)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
    }

    @ViewBuilder
    private var probeDot: some View {
        switch probeStatus {
        case .idle:
            Circle().fill(theme.textMuted).frame(width: 7, height: 7)
        case .probing:
            ProgressView().controlSize(.mini)
        case .reachable:
            Circle().fill(theme.success).frame(width: 7, height: 7)
        case .unreachable:
            Circle().fill(theme.danger).frame(width: 7, height: 7)
        }
    }

    private var probeButtonLabel: String {
        switch probeStatus {
        case .idle: return "Probe Endpoint"
        case .probing: return "Checking..."
        case let .reachable(msg), let .unreachable(msg): return msg
        }
    }

    private func runProbe() async {
        probeStatus = .probing
        let res = await probeEndpointHealth(urlString: endpointOverride)
        probeStatus = res.ok ? .reachable(res.detail) : .unreachable(res.detail)
    }

    // MARK: - Comparison History Column

    private var comparisonHistoryColumn: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Comparison History (\(evalStore.history.count))")
                    .font(.system(size: 13.5, weight: .semibold, design: .rounded))
                    .foregroundStyle(theme.textPrimary)
                Spacer()
            }

            if evalStore.history.isEmpty {
                ContentUnavailableView(
                    "No Eval Runs Yet",
                    systemImage: "chart.bar.xaxis",
                    description: Text("Run any suite above to compare pass rates, category pillars, and tok/s across harnesses.")
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
            } else {
                ScrollView {
                    LazyVStack(spacing: 8) {
                        ForEach(evalStore.history) { run in
                            let isSelected = selectedRun?.id == run.id
                            EvalHistoryCard(run: run, isSelected: isSelected)
                                .onTapGesture {
                                    selectedRunID = run.id
                                    detailTab = .tasks
                                }
                        }
                    }
                    .padding(2)
                }
            }
        }
    }

    // MARK: - Detail / Console Column

    private var runDetailAndConsoleColumn: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Picker("Detail View", selection: $detailTab) {
                    ForEach(DetailTab.allCases) { tab in
                        Text(tab.rawValue).tag(tab)
                    }
                }
                .pickerStyle(.segmented)
                .frame(width: 260)

                Spacer()

                if detailTab == .tasks, let run = selectedRun {
                    Toggle("Failed Only", isOn: $failedOnlyFilter)
                        .toggleStyle(.checkbox)
                        .font(.caption)

                    if FileManager.default.fileExists(atPath: run.reportPath) {
                        Button("Reveal JSON") {
                            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: run.reportPath)])
                        }
                        .controlSize(.small)
                    }
                } else if detailTab == .console && !evalStore.liveLog.isEmpty {
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(evalStore.liveLog.joined(separator: "\n"), forType: .string)
                    } label: {
                        Label("Copy Log", systemImage: "doc.on.doc")
                    }
                    .controlSize(.small)
                }
            }

            if detailTab == .tasks {
                taskBreakdownView
            } else {
                consoleOutputView
            }
        }
    }

    @ViewBuilder
    private var taskBreakdownView: some View {
        if let run = selectedRun {
            let rows = failedOnlyFilter ? run.taskRows.filter { !$0.passed } : run.taskRows
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(run.suiteName)
                            .font(.system(size: 14, weight: .bold))
                            .foregroundStyle(theme.textPrimary)
                        Text("\(run.harnessName) · \(run.modelName)")
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(theme.textSecondary)
                    }
                    Spacer()
                    StudioBadge(
                        text: "\(run.passed)/\(run.total) (\(Int((run.passRate * 100.0).rounded()))%)",
                        color: scoreColor(run.passRate),
                        filled: true
                    )
                    if let tok = run.meanTokPerSec {
                        StudioBadge(text: String(format: "%.1f tok/s", tok), color: theme.accent)
                    }
                }
                .padding(12)
                .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))

                if rows.isEmpty {
                    ContentUnavailableView(
                        run.taskRows.isEmpty ? "No Per-Task Details Saved" : "No Failing Tasks",
                        systemImage: run.taskRows.isEmpty ? "doc.text.magnifyingglass" : "checkmark.circle",
                        description: Text(run.taskRows.isEmpty
                            ? "Select Runner Output or Reveal JSON to inspect this report."
                            : "All recorded tasks passed in this run.")
                    )
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))
                } else {
                    ScrollView {
                        LazyVStack(spacing: 6) {
                            ForEach(rows) { row in
                                HStack(alignment: .top, spacing: 10) {
                                    Image(systemName: row.passed ? "checkmark.circle.fill" : "xmark.circle.fill")
                                        .font(.system(size: 13))
                                        .foregroundStyle(row.passed ? theme.success : theme.danger)
                                        .padding(.top, 2)

                                    VStack(alignment: .leading, spacing: 3) {
                                        HStack {
                                            Text(row.id)
                                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                                .foregroundStyle(theme.textPrimary)
                                            StudioBadge(text: row.category, color: theme.textSecondary)
                                            Spacer()
                                            if let sec = row.durationSeconds {
                                                Text(String(format: "%.2fs", sec))
                                                    .font(.system(size: 11, design: .monospaced))
                                                    .foregroundStyle(theme.textMuted)
                                            }
                                        }
                                        if let reason = row.failureReason, !reason.isEmpty {
                                            Text(reason)
                                                .font(.system(size: 11.5, design: .monospaced))
                                                .foregroundStyle(theme.danger)
                                                .textSelection(.enabled)
                                        }
                                    }
                                }
                                .padding(10)
                                .background(theme.surface, in: RoundedRectangle(cornerRadius: 9))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 9)
                                        .stroke(row.passed ? theme.border : theme.danger.opacity(0.32), lineWidth: 1)
                                )
                            }
                        }
                    }
                }
            }
        } else {
            ContentUnavailableView(
                "Select an Eval Run",
                systemImage: "checklist",
                description: Text("Pick a run from Comparison History to inspect per-task pass/fail breakdowns.")
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
        }
    }

    private var consoleOutputView: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 3) {
                ForEach(Array(evalStore.liveLog.enumerated()), id: \.offset) { _, line in
                    Text(line)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(line.contains("FAIL") || line.contains("ERROR") ? theme.danger : theme.textPrimary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .padding(12)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
    }

    private func scoreColor(_ passRate: Double) -> Color {
        if passRate >= 0.8 { return theme.success }
        if passRate >= 0.5 { return theme.warning }
        return theme.danger
    }
}

private struct EvalHistoryCard: View {
    let run: EvalRunRecord
    let isSelected: Bool

    @Environment(\.studioTheme) private var theme

    private var scoreColor: Color {
        if run.passRate >= 0.8 { return theme.success }
        if run.passRate >= 0.5 { return theme.warning }
        return theme.danger
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(run.suiteName)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(theme.textPrimary)
                if run.dryRun {
                    StudioBadge(text: "DRY", color: theme.warning)
                }
                Spacer()
                Text("\(run.passed)/\(run.total)")
                    .font(.system(size: 13.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(scoreColor)
            }

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 3)
                        .fill(Color.white.opacity(0.08))
                    RoundedRectangle(cornerRadius: 3)
                        .fill(scoreColor)
                        .frame(width: geo.size.width * min(max(run.passRate, 0.0), 1.0))
                }
            }
            .frame(height: 5)

            HStack(spacing: 6) {
                Text(run.harnessName)
                Text("·")
                Text(run.modelName)
                    .font(.system(size: 11, design: .monospaced))
                Spacer()
                if let tok = run.meanTokPerSec {
                    StudioBadge(text: String(format: "%.1f tok/s", tok), color: theme.accent)
                }
                Text(String(format: "%.1fs", run.wallSeconds))
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(theme.textMuted)
            }
            .font(.system(size: 11.5))
            .foregroundStyle(theme.textSecondary)

            if !run.categories.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 5) {
                        ForEach(run.categories) { cat in
                            let catOK = cat.passed == cat.total && cat.total > 0
                            StudioBadge(
                                text: "\(cat.name): \(cat.passed)/\(cat.total)",
                                color: catOK ? theme.success : theme.textSecondary
                            )
                        }
                    }
                }
            }
        }
        .padding(12)
        .background(
            isSelected ? theme.surfaceElevated : theme.surface,
            in: RoundedRectangle(cornerRadius: 11)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 11)
                .stroke(isSelected ? theme.primary.opacity(0.65) : theme.border, lineWidth: isSelected ? 1.5 : 1)
        )
    }
}

// MARK: - MAGI Router Eval Models

private struct MagiEvalSuiteItem: Identifiable, Hashable {
    let id: String
    let name: String
    let description: String
    let totalCases: Int
    let gates: [String]
    let sha256: String?

    init?(json: [String: Any]) {
        let rawId = MagiJSON.string(json["id"]) ?? MagiJSON.string(json["suite"]) ?? MagiJSON.string(json["name"])
        guard let id = rawId, !id.isEmpty else { return nil }
        self.id = id
        self.name = MagiJSON.string(json["name"]) ?? id
        self.description = MagiJSON.string(json["description"]) ?? ""
        self.totalCases = MagiJSON.int(json["total_cases"]) ?? MagiJSON.int(json["cases"]) ?? 0
        self.gates = MagiJSON.stringArray(json["gates"])
        self.sha256 = MagiJSON.string(json["sha256"])
    }
}

private struct MagiEvalRunSummary: Identifiable, Hashable {
    let runId: String
    let suite: String?
    let generatedAt: String?
    let targets: [String]
    let receiptCount: Int
    let hasKVBench: Bool
    let passed: Int?
    let total: Int?
    let passRate: Double?

    var id: String { runId }

    init?(json: [String: Any]) {
        guard let runId = MagiJSON.string(json["run_id"]) ?? MagiJSON.string(json["id"]), !runId.isEmpty else {
            return nil
        }
        self.runId = runId
        self.suite = MagiJSON.string(json["suite"])
        self.generatedAt = MagiJSON.string(json["generated_at"]) ?? MagiJSON.string(json["created_at"])
        self.targets = MagiJSON.stringArray(json["targets"])
        self.receiptCount = MagiJSON.int(json["receipt_count"]) ?? max(targets.count, 0)
        self.hasKVBench = MagiJSON.bool(json["has_kv_bench"]) ?? false

        let overall = (json["overall"] as? [String: Any]) ?? (json["summary"] as? [String: Any])
        let p = MagiJSON.int(json["passed"]) ?? overall.flatMap { MagiJSON.int($0["passed"]) }
        let t = MagiJSON.int(json["total"]) ?? overall.flatMap { MagiJSON.int($0["total"]) }
        let r = MagiJSON.double(json["pass_rate"])
            ?? overall.flatMap { MagiJSON.double($0["pass_rate"]) }
            ?? {
                if let p, let t, t > 0 { return Double(p) / Double(t) }
                return nil
            }()
        self.passed = p
        self.total = t
        self.passRate = r
    }
}

private struct MagiEvalCaseRow: Identifiable, Hashable {
    let id: String
    let caseId: String
    let gate: String
    let passed: Bool
    let status: String
    let reasons: [String]
    let latencyMs: Double?
    let promptTokens: Int?
    let completionTokens: Int?
    let toolCalls: Int?

    var failureReason: String? {
        let joined = reasons.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }.joined(separator: "; ")
        if !joined.isEmpty { return joined }
        return passed ? nil : (status.isEmpty ? "failed" : status)
    }

    init(json: [String: Any], index: Int) {
        let cid = MagiJSON.string(json["case_id"]) ?? MagiJSON.string(json["task_id"]) ?? MagiJSON.string(json["id"]) ?? "case_\(index + 1)"
        self.caseId = cid
        self.id = "\(cid)#\(index)"
        self.gate = MagiJSON.string(json["gate"]) ?? MagiJSON.string(json["category"]) ?? "general"
        self.passed = MagiJSON.bool(json["passed"]) ?? false
        self.status = MagiJSON.string(json["status"]) ?? (self.passed ? "pass" : "fail")
        var collected = MagiJSON.stringArray(json["reasons"])
        if collected.isEmpty, let single = MagiJSON.string(json["reasons"]), !single.isEmpty {
            collected = [single]
        }
        if collected.isEmpty {
            for key in ["detail", "error", "message"] {
                if let text = MagiJSON.string(json[key]), !text.isEmpty {
                    collected = [text]
                    break
                }
            }
        }
        self.reasons = collected
        if let ms = MagiJSON.double(json["latency_ms"]) {
            self.latencyMs = ms
        } else if let s = MagiJSON.double(json["duration_s"]) {
            self.latencyMs = s * 1000.0
        } else {
            self.latencyMs = nil
        }
        self.promptTokens = MagiJSON.int(json["prompt_tokens"])
        self.completionTokens = MagiJSON.int(json["completion_tokens"])
        self.toolCalls = MagiJSON.int(json["tool_calls"])
    }
}

private struct MagiEvalGateSummary: Identifiable, Hashable {
    let name: String
    let passed: Int
    let total: Int

    var id: String { name }
    var passRate: Double { total > 0 ? Double(passed) / Double(total) : 0 }
}

private struct MagiEvalReceipt: Identifiable, Hashable {
    let id: String
    let targetName: String
    let passed: Int
    let total: Int
    let passRate: Double
    let wallSeconds: Double?
    let meanLatencyMs: Double?
    let gates: [MagiEvalGateSummary]
    let results: [MagiEvalCaseRow]

    init(json: [String: Any], index: Int) {
        let model = MagiJSON.string(json["candidate_model"])
            ?? MagiJSON.string(json["model"])
            ?? MagiJSON.string(json["target"])
            ?? "target-\(index + 1)"
        self.targetName = model
        self.id = "\(model)#\(index)"

        let rawResults = (json["results"] as? [[String: Any]]) ?? []
        let parsedRows = rawResults.enumerated().map { MagiEvalCaseRow(json: $0.element, index: $0.offset) }
        self.results = parsedRows

        let overall = (json["overall"] as? [String: Any]) ?? [:]
        let computedPassed = parsedRows.filter(\.passed).count
        let computedTotal = parsedRows.count
        self.passed = MagiJSON.int(overall["passed"]) ?? MagiJSON.int(json["passed"]) ?? computedPassed
        self.total = MagiJSON.int(overall["total"]) ?? MagiJSON.int(json["total"]) ?? computedTotal
        self.passRate = MagiJSON.double(overall["pass_rate"])
            ?? MagiJSON.double(json["pass_rate"])
            ?? (self.total > 0 ? Double(self.passed) / Double(self.total) : 0.0)

        if let wall = MagiJSON.double(overall["wall_s"]) ?? MagiJSON.double(overall["duration_s"]) {
            self.wallSeconds = wall
        } else if let totalMs = MagiJSON.double(overall["total_latency_ms"]) {
            self.wallSeconds = totalMs / 1000.0
        } else {
            let latencies = parsedRows.compactMap(\.latencyMs)
            self.wallSeconds = latencies.isEmpty ? nil : latencies.reduce(0, +) / 1000.0
        }

        if let meanMs = MagiJSON.double(overall["mean_latency_ms"]) ?? MagiJSON.double(overall["avg_latency_ms"]) {
            self.meanLatencyMs = meanMs
        } else {
            let latencies = parsedRows.compactMap(\.latencyMs)
            self.meanLatencyMs = latencies.isEmpty ? nil : latencies.reduce(0, +) / Double(latencies.count)
        }

        // Build per-gate summaries from rows (or fallback to explicit gates dict)
        if !parsedRows.isEmpty {
            var grouped: [String: (Int, Int)] = [:]
            for row in parsedRows {
                var cur = grouped[row.gate] ?? (0, 0)
                if row.passed { cur.0 += 1 }
                cur.1 += 1
                grouped[row.gate] = cur
            }
            self.gates = grouped.keys.sorted().map { key in
                let pair = grouped[key] ?? (0, 0)
                return MagiEvalGateSummary(name: key, passed: pair.0, total: pair.1)
            }
        } else if let gatesMap = json["gates"] as? [String: [String: Any]] {
            self.gates = gatesMap.keys.sorted().map { key in
                let obj = gatesMap[key] ?? [:]
                return MagiEvalGateSummary(
                    name: key,
                    passed: MagiJSON.int(obj["passed"]) ?? 0,
                    total: MagiJSON.int(obj["total"]) ?? 0
                )
            }
        } else {
            self.gates = []
        }
    }
}

private struct MagiKVBenchRow: Identifiable, Hashable {
    let id: String
    let target: String
    let coldTTFTMs: Double?
    let warmTTFTMs: Double?
    let speedup: Double?
    let coldTokPerSec: Double?
    let warmTokPerSec: Double?
    let cacheHitRate: Double?
    let passed: Bool?
    let summaryText: String?

    init(json: [String: Any], index: Int) {
        let target = MagiJSON.string(json["target"])
            ?? MagiJSON.string(json["model"])
            ?? MagiJSON.string(json["name"])
            ?? "target-\(index + 1)"
        self.target = target
        self.id = "\(target)#\(index)"
        let cold = MagiJSON.double(json["cold_ttft_ms"]) ?? MagiJSON.double(json["ttft_cold_ms"]) ?? MagiJSON.double(json["cold_ms"])
        let warm = MagiJSON.double(json["warm_ttft_ms"]) ?? MagiJSON.double(json["ttft_warm_ms"]) ?? MagiJSON.double(json["warm_ms"])
        self.coldTTFTMs = cold
        self.warmTTFTMs = warm
        if let explicitSpeedup = MagiJSON.double(json["speedup"]) ?? MagiJSON.double(json["ttft_speedup"]) {
            self.speedup = explicitSpeedup
        } else if let c = cold, let w = warm, w > 0 {
            self.speedup = c / w
        } else {
            self.speedup = nil
        }
        self.coldTokPerSec = MagiJSON.double(json["cold_tok_per_s"]) ?? MagiJSON.double(json["cold_tps"])
        self.warmTokPerSec = MagiJSON.double(json["warm_tok_per_s"]) ?? MagiJSON.double(json["warm_tps"])
        self.cacheHitRate = MagiJSON.double(json["cache_hit_rate"]) ?? MagiJSON.double(json["prefix_hit_rate"])
        self.passed = MagiJSON.bool(json["passed"])
        self.summaryText = MagiJSON.string(json["summary"]) ?? MagiJSON.string(json["status"]) ?? MagiJSON.string(json["error"])
    }
}

private struct MagiEvalRunDetail {
    let runId: String
    let suite: String
    let generatedAt: String?
    let profile: String?
    let receipts: [MagiEvalReceipt]
    let kvBenchmarks: [MagiKVBenchRow]

    init(json: [String: Any], fallbackRunId: String) {
        self.runId = MagiJSON.string(json["run_id"]) ?? fallbackRunId
        self.suite = MagiJSON.string(json["suite"]) ?? "unknown"
        self.generatedAt = MagiJSON.string(json["generated_at"]) ?? MagiJSON.string(json["created_at"])
        self.profile = MagiJSON.string(json["profile"])

        var rawReceipts: [[String: Any]] = []
        if let list = json["receipts"] as? [[String: Any]] {
            rawReceipts = list
        } else if let resultObj = json["result"] as? [String: Any] {
            if let list = resultObj["receipts"] as? [[String: Any]] {
                rawReceipts = list
            } else if resultObj["results"] is [[String: Any]] {
                rawReceipts = [resultObj]
            }
        } else if json["results"] is [[String: Any]] {
            rawReceipts = [json]
        }
        self.receipts = rawReceipts.enumerated().map { MagiEvalReceipt(json: $0.element, index: $0.offset) }

        let rawKV = (json["kv_cache_benchmarks"] as? [[String: Any]])
            ?? (json["kv_benchmarks"] as? [[String: Any]])
            ?? (json["kv_bench"] as? [[String: Any]])
            ?? []
        self.kvBenchmarks = rawKV.enumerated().map { MagiKVBenchRow(json: $0.element, index: $0.offset) }
    }
}

private struct MagiEvalJobStatus {
    let jobId: String
    let status: String
    let runId: String?
    let progress: Double?
    let completedCases: Int?
    let totalCases: Int?
    let currentTarget: String?
    let currentCase: String?
    let message: String?
    let error: String?
    let rawPayload: [String: Any]

    private static let terminalStatuses: Set<String> = [
        "completed", "succeeded", "done", "failed", "error", "cancelled", "canceled",
    ]
    private static let failedStatuses: Set<String> = [
        "failed", "error", "cancelled", "canceled",
    ]

    var normalizedStatus: String { status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
    var isTerminal: Bool { Self.terminalStatuses.contains(normalizedStatus) }
    var isFailed: Bool { Self.failedStatuses.contains(normalizedStatus) }

    var effectiveProgress: Double? {
        if let p = progress {
            return p > 1.0 ? min(max(p / 100.0, 0.0), 1.0) : min(max(p, 0.0), 1.0)
        }
        if let done = completedCases, let total = totalCases, total > 0 {
            return min(max(Double(done) / Double(total), 0.0), 1.0)
        }
        if isTerminal && !isFailed { return 1.0 }
        return nil
    }

    init(json: [String: Any], fallbackJobId: String = "") {
        self.jobId = MagiJSON.string(json["job_id"]) ?? fallbackJobId
        self.status = MagiJSON.string(json["status"]) ?? "running"
        self.runId = MagiJSON.string(json["run_id"])
            ?? (json["result"] as? [String: Any]).flatMap { MagiJSON.string($0["run_id"]) }
        self.progress = MagiJSON.double(json["progress"]) ?? MagiJSON.double(json["progress_pct"])
        self.completedCases = MagiJSON.int(json["completed_cases"]) ?? MagiJSON.int(json["completed"])
        self.totalCases = MagiJSON.int(json["total_cases"]) ?? MagiJSON.int(json["total"])
        self.currentTarget = MagiJSON.string(json["current_target"]) ?? MagiJSON.string(json["target"])
        self.currentCase = MagiJSON.string(json["current_case"]) ?? MagiJSON.string(json["case_id"])
        self.message = MagiJSON.string(json["message"]) ?? MagiJSON.string(json["detail"])
        self.error = MagiJSON.string(json["error"])
        self.rawPayload = json
    }
}

private struct MagiCompareCaseChange: Identifiable, Hashable {
    let id: String
    let caseId: String
    let gate: String
    let change: String
    let baselinePassed: Bool?
    let candidatePassed: Bool?
    let baselineLatencyMs: Double?
    let candidateLatencyMs: Double?
    let detail: String?

    init(json: [String: Any], index: Int, defaultChange: String = "changed") {
        let cid = MagiJSON.string(json["case_id"]) ?? MagiJSON.string(json["task_id"]) ?? MagiJSON.string(json["id"]) ?? "case_\(index + 1)"
        self.caseId = cid
        self.id = "\(cid)#\(index)"
        self.gate = MagiJSON.string(json["gate"]) ?? MagiJSON.string(json["category"]) ?? "general"
        self.change = (MagiJSON.string(json["change"]) ?? MagiJSON.string(json["status"]) ?? defaultChange).lowercased()
        self.baselinePassed = MagiJSON.bool(json["baseline_passed"])
        self.candidatePassed = MagiJSON.bool(json["candidate_passed"])
        self.baselineLatencyMs = MagiJSON.double(json["baseline_latency_ms"])
        self.candidateLatencyMs = MagiJSON.double(json["candidate_latency_ms"])
        self.detail = MagiJSON.string(json["detail"]) ?? MagiJSON.string(json["reason"]) ?? MagiJSON.string(json["candidate_detail"])
    }
}

private struct MagiCompareResult {
    let baselineLabel: String
    let candidateLabel: String
    let baselinePassRate: Double?
    let candidatePassRate: Double?
    let passRateDelta: Double?
    let latencyDeltaMs: Double?
    let improvedCount: Int
    let regressedCount: Int
    let sameCount: Int
    let changedCases: [MagiCompareCaseChange]

    init(json: [String: Any], baselineId: String, candidateId: String) {
        let baseObj = json["baseline"] as? [String: Any]
        let candObj = json["candidate"] as? [String: Any]

        self.baselineLabel = baseObj.flatMap { MagiJSON.string($0["model"]) ?? MagiJSON.string($0["target"]) ?? MagiJSON.string($0["run_id"]) } ?? baselineId
        self.candidateLabel = candObj.flatMap { MagiJSON.string($0["model"]) ?? MagiJSON.string($0["target"]) ?? MagiJSON.string($0["run_id"]) } ?? candidateId

        let bRate = baseObj.flatMap { MagiJSON.double($0["pass_rate"]) }
        let cRate = candObj.flatMap { MagiJSON.double($0["pass_rate"]) }
        self.baselinePassRate = bRate
        self.candidatePassRate = cRate

        if let explicitDelta = MagiJSON.double(json["pass_rate_delta"]) {
            self.passRateDelta = explicitDelta
        } else if let b = bRate, let c = cRate {
            self.passRateDelta = c - b
        } else {
            self.passRateDelta = nil
        }

        if let latDelta = MagiJSON.double(json["latency_delta_ms"])
            ?? MagiJSON.double(json["mean_latency_delta_ms"])
            ?? MagiJSON.double(json["avg_latency_delta_ms"])
        {
            self.latencyDeltaMs = latDelta
        } else if let bLat = baseObj.flatMap({ MagiJSON.double($0["mean_latency_ms"]) ?? MagiJSON.double($0["avg_latency_ms"]) }),
                  let cLat = candObj.flatMap({ MagiJSON.double($0["mean_latency_ms"]) ?? MagiJSON.double($0["avg_latency_ms"]) })
        {
            self.latencyDeltaMs = cLat - bLat
        } else {
            self.latencyDeltaMs = nil
        }

        // Parse changed cases from any supported array key
        var parsedChanges: [MagiCompareCaseChange] = []
        if let list = json["changed_cases"] as? [[String: Any]] {
            parsedChanges = list.enumerated().map { MagiCompareCaseChange(json: $0.element, index: $0.offset) }
        } else if let list = (json["cases"] as? [[String: Any]]) ?? (json["tasks"] as? [[String: Any]]) {
            parsedChanges = list.enumerated()
                .map { MagiCompareCaseChange(json: $0.element, index: $0.offset) }
                .filter { $0.change != "same" && $0.change != "unchanged" }
        } else {
            var idx = 0
            if let impList = json["improved"] as? [[String: Any]] {
                for item in impList {
                    parsedChanges.append(MagiCompareCaseChange(json: item, index: idx, defaultChange: "improved"))
                    idx += 1
                }
            } else if let impIds = json["improved"] as? [String] {
                for cid in impIds {
                    parsedChanges.append(MagiCompareCaseChange(json: ["case_id": cid, "change": "improved", "baseline_passed": false, "candidate_passed": true], index: idx))
                    idx += 1
                }
            }
            if let regList = json["regressed"] as? [[String: Any]] {
                for item in regList {
                    parsedChanges.append(MagiCompareCaseChange(json: item, index: idx, defaultChange: "regressed"))
                    idx += 1
                }
            } else if let regIds = json["regressed"] as? [String] {
                for cid in regIds {
                    parsedChanges.append(MagiCompareCaseChange(json: ["case_id": cid, "change": "regressed", "baseline_passed": true, "candidate_passed": false], index: idx))
                    idx += 1
                }
            }
        }
        self.changedCases = parsedChanges

        let counts = json["counts"] as? [String: Any]
        self.improvedCount = counts.flatMap { MagiJSON.int($0["improved"]) }
            ?? MagiJSON.int(json["improved"])
            ?? (json["improved"] as? [Any])?.count
            ?? parsedChanges.filter { $0.change == "improved" }.count
        self.regressedCount = counts.flatMap { MagiJSON.int($0["regressed"]) }
            ?? MagiJSON.int(json["regressed"])
            ?? (json["regressed"] as? [Any])?.count
            ?? parsedChanges.filter { $0.change == "regressed" }.count
        self.sameCount = counts.flatMap { MagiJSON.int($0["same"]) ?? MagiJSON.int($0["unchanged"]) }
            ?? MagiJSON.int(json["same"])
            ?? MagiJSON.int(json["unchanged"])
            ?? 0
    }
}

private enum MagiJSON {
    static func string(_ value: Any?) -> String? {
        if let s = value as? String {
            let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? nil : trimmed
        }
        if let num = value as? NSNumber {
            if CFGetTypeID(num) == CFBooleanGetTypeID() { return nil }
            return num.stringValue
        }
        return nil
    }

    static func int(_ value: Any?) -> Int? {
        if let i = value as? Int { return i }
        if let num = value as? NSNumber {
            if CFGetTypeID(num) == CFBooleanGetTypeID() { return nil }
            return num.intValue
        }
        if let s = value as? String { return Int(s.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return nil
    }

    static func double(_ value: Any?) -> Double? {
        if let d = value as? Double { return d }
        if let i = value as? Int { return Double(i) }
        if let num = value as? NSNumber {
            if CFGetTypeID(num) == CFBooleanGetTypeID() { return nil }
            return num.doubleValue
        }
        if let s = value as? String { return Double(s.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return nil
    }

    static func bool(_ value: Any?) -> Bool? {
        if let b = value as? Bool { return b }
        if let num = value as? NSNumber, CFGetTypeID(num) == CFBooleanGetTypeID() {
            return num.boolValue
        }
        return nil
    }

    static func stringArray(_ value: Any?) -> [String] {
        guard let arr = value as? [Any] else { return [] }
        return arr.compactMap { string($0) }
    }
}

// MARK: - MAGI Router Store

@MainActor
private final class MagiEvalRouterStore: ObservableObject {
    @Published var suites: [MagiEvalSuiteItem] = []
    @Published var runs: [MagiEvalRunSummary] = []
    @Published var selectedRunDetail: MagiEvalRunDetail?
    @Published var activeJob: MagiEvalJobStatus?
    @Published var compareResult: MagiCompareResult?

    @Published var isLoadingCatalog = false
    @Published var isLoadingRunDetail = false
    @Published var isSubmittingRun = false
    @Published var isPollingJob = false
    @Published var isComparing = false
    @Published var isConnected = false
    @Published var lastError: String?

    private var pollTask: Task<Void, Never>?

    deinit {
        pollTask?.cancel()
    }

    func refreshAll(endpoint: String, token: String, profile: String) async {
        isLoadingCatalog = true
        lastError = nil
        defer { isLoadingCatalog = false }

        do {
            async let suitesJSON = request(method: "GET", path: "/v1/evals/suites", endpoint: endpoint, token: token, profile: profile)
            async let runsJSON = request(method: "GET", path: "/v1/evals/runs?limit=50", endpoint: endpoint, token: token, profile: profile)
            let (sData, rData) = try await (suitesJSON, runsJSON)

            let rawSuites = (sData["suites"] as? [[String: Any]]) ?? []
            self.suites = rawSuites.compactMap(MagiEvalSuiteItem.init(json:))

            let rawRuns = (rData["runs"] as? [[String: Any]]) ?? []
            self.runs = rawRuns.compactMap(MagiEvalRunSummary.init(json:))
            self.isConnected = true
        } catch {
            self.isConnected = false
            self.lastError = error.localizedDescription
        }
    }

    func loadRunDetail(runId: String, endpoint: String, token: String, profile: String) async {
        isLoadingRunDetail = true
        lastError = nil
        defer { isLoadingRunDetail = false }

        let encoded = runId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? runId
        do {
            let json = try await request(method: "GET", path: "/v1/evals/runs/\(encoded)", endpoint: endpoint, token: token, profile: profile)
            self.selectedRunDetail = MagiEvalRunDetail(json: json, fallbackRunId: runId)
            self.isConnected = true
        } catch {
            self.lastError = error.localizedDescription
        }
    }

    func startRun(
        suite: String,
        targets: [String],
        profile: String,
        kvBench: Bool,
        dryRun: Bool,
        save: Bool,
        endpoint: String,
        token: String
    ) async {
        pollTask?.cancel()
        isSubmittingRun = true
        lastError = nil
        defer { isSubmittingRun = false }

        var payload: [String: Any] = [
            "suite": suite,
            "kv_bench": kvBench,
            "dry_run": dryRun,
            "save": save,
            "async": true,
        ]
        if !targets.isEmpty {
            payload["targets"] = targets
        }
        let cleanedProfile = profile.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanedProfile.isEmpty {
            payload["profile"] = cleanedProfile
        }

        do {
            let json = try await request(
                method: "POST",
                path: "/v1/evals/run",
                endpoint: endpoint,
                token: token,
                profile: profile,
                body: payload
            )
            self.isConnected = true
            let job = MagiEvalJobStatus(json: json)
            self.activeJob = job

            if job.isTerminal {
                await finalizeJob(job, endpoint: endpoint, token: token, profile: profile)
            } else if !job.jobId.isEmpty {
                beginPolling(jobId: job.jobId, endpoint: endpoint, token: token, profile: profile)
            }
        } catch {
            self.lastError = error.localizedDescription
        }
    }

    func stopPolling() {
        pollTask?.cancel()
        pollTask = nil
        isPollingJob = false
    }

    func compareRuns(
        baselineId: String,
        candidateId: String,
        baselineTarget: String,
        candidateTarget: String,
        endpoint: String,
        token: String,
        profile: String
    ) async {
        isComparing = true
        lastError = nil
        defer { isComparing = false }

        var payload: [String: Any] = [
            "baseline_id": baselineId,
            "candidate_id": candidateId,
        ]
        let bTarget = baselineTarget.trimmingCharacters(in: .whitespacesAndNewlines)
        let cTarget = candidateTarget.trimmingCharacters(in: .whitespacesAndNewlines)
        if !bTarget.isEmpty { payload["baseline_target"] = bTarget }
        if !cTarget.isEmpty { payload["candidate_target"] = cTarget }

        do {
            let json = try await request(
                method: "POST",
                path: "/v1/evals/compare",
                endpoint: endpoint,
                token: token,
                profile: profile,
                body: payload
            )
            self.compareResult = MagiCompareResult(json: json, baselineId: baselineId, candidateId: candidateId)
            self.isConnected = true
        } catch {
            self.lastError = error.localizedDescription
        }
    }

    private func beginPolling(jobId: String, endpoint: String, token: String, profile: String) {
        pollTask?.cancel()
        isPollingJob = true
        let encoded = jobId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? jobId

        pollTask = Task { [weak self] in
            guard let self else { return }
            defer {
                Task { @MainActor in
                    self.isPollingJob = false
                }
            }

            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                if Task.isCancelled { break }
                do {
                    let json = try await self.request(
                        method: "GET",
                        path: "/v1/evals/jobs/\(encoded)",
                        endpoint: endpoint,
                        token: token,
                        profile: profile
                    )
                    let status = MagiEvalJobStatus(json: json, fallbackJobId: jobId)
                    self.activeJob = status
                    if status.isTerminal {
                        await self.finalizeJob(status, endpoint: endpoint, token: token, profile: profile)
                        break
                    }
                } catch {
                    self.lastError = error.localizedDescription
                    break
                }
            }
        }
    }

    private func finalizeJob(_ job: MagiEvalJobStatus, endpoint: String, token: String, profile: String) async {
        if job.isFailed {
            self.lastError = job.error ?? job.message ?? "MAGI eval job ended with status \(job.status)"
            return
        }
        await refreshAll(endpoint: endpoint, token: token, profile: profile)
        if let runId = job.runId, !runId.isEmpty {
            await loadRunDetail(runId: runId, endpoint: endpoint, token: token, profile: profile)
        } else {
            let inlineDetail = MagiEvalRunDetail(json: job.rawPayload, fallbackRunId: job.jobId)
            if !inlineDetail.receipts.isEmpty {
                self.selectedRunDetail = inlineDetail
            }
        }
    }

    private func request(
        method: String,
        path: String,
        endpoint: String,
        token: String,
        profile: String,
        body: [String: Any]? = nil
    ) async throws -> [String: Any] {
        var base = endpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        while base.hasSuffix("/") { base.removeLast() }
        guard !base.isEmpty, let url = URL(string: base + path) else {
            throw MagiRequestError.invalidURL(base + path)
        }

        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = 30
        req.setValue("application/json", forHTTPHeaderField: "Accept")

        let trimmedToken = token.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedToken.isEmpty {
            req.setValue("Bearer \(trimmedToken)", forHTTPHeaderField: "Authorization")
        }
        let trimmedProfile = profile.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedProfile.isEmpty {
            req.setValue(trimmedProfile, forHTTPHeaderField: "X-Magi-Profile")
        }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }

        let (data, response) = try await URLSession.shared.data(for: req)
        guard let http = response as? HTTPURLResponse else {
            throw MagiRequestError.badResponse("Non-HTTP response from \(url.absoluteString)")
        }
        guard (200...299).contains(http.statusCode) else {
            let errText = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let snippet = errText.count > 220 ? String(errText.prefix(220)) + "…" : errText
            throw MagiRequestError.httpError(http.statusCode, snippet)
        }
        if data.isEmpty { return [:] }
        let obj = try JSONSerialization.jsonObject(with: data)
        guard let dict = obj as? [String: Any] else {
            throw MagiRequestError.badResponse("Expected JSON object from \(path)")
        }
        return dict
    }

    private enum MagiRequestError: LocalizedError {
        case invalidURL(String)
        case badResponse(String)
        case httpError(Int, String)

        var errorDescription: String? {
            switch self {
            case let .invalidURL(url): return "Invalid MAGI endpoint URL: \(url)"
            case let .badResponse(msg): return msg
            case let .httpError(code, body):
                return body.isEmpty ? "MAGI HTTP \(code)" : "MAGI HTTP \(code): \(body)"
            }
        }
    }
}

// MARK: - MAGI Router View

private struct MagiEvalRouterView: View {
    @AppStorage("z3studio.magi.endpoint") private var endpoint: String = "http://127.0.0.1:18776"
    @AppStorage("z3studio.magi.token") private var bearerToken: String = ""
    @AppStorage("z3studio.magi.profile") private var profile: String = "oracle"

    @StateObject private var store = MagiEvalRouterStore()
    @Environment(\.studioTheme) private var theme

    @State private var selectedSuiteId: String = ""
    @State private var targetsText: String = ""
    @State private var kvBench = false
    @State private var dryRun = false
    @State private var saveRun = true

    @State private var selectedRunId: String?
    @State private var selectedReceiptIndex: Int = 0
    @State private var failedOnly = false
    @State private var detailTab: MagiDetailTab = .runDetail

    @State private var baselineRunId: String?
    @State private var candidateRunId: String?
    @State private var baselineTarget: String = ""
    @State private var candidateTarget: String = ""

    private enum MagiDetailTab: String, CaseIterable, Identifiable {
        case runDetail = "Run Detail"
        case compare = "Compare"
        var id: String { rawValue }
    }

    private var parsedTargets: [String] {
        targetsText
            .split(whereSeparator: { $0 == "," || $0 == " " })
            .map { String($0).trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    private var effectiveSuiteId: String {
        if !selectedSuiteId.isEmpty { return selectedSuiteId }
        return store.suites.first?.id ?? ""
    }

    private var activeReceipt: MagiEvalReceipt? {
        guard let detail = store.selectedRunDetail, !detail.receipts.isEmpty else { return nil }
        let idx = min(max(selectedReceiptIndex, 0), detail.receipts.count - 1)
        return detail.receipts[idx]
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            connectionConfigBar
            suitesStrip
            runTriggerAndJobBar

            HSplitView {
                runHistoryColumn
                    .frame(minWidth: 340, idealWidth: 410)
                detailAndCompareColumn
                    .frame(minWidth: 400)
            }
        }
        .padding(18)
        .background(theme.canvas)
        .task {
            await refreshCatalog()
        }
    }

    // MARK: Connection Bar

    private var connectionConfigBar: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("MAGI ENDPOINT")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(theme.textMuted)
                    TextField("http://127.0.0.1:18776", text: $endpoint)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12, design: .monospaced))
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text("BEARER TOKEN (OPTIONAL)")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(theme.textMuted)
                    SecureField("Optional bearer token", text: $bearerToken)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12, design: .monospaced))
                        .frame(maxWidth: 210)
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text("PROFILE")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(theme.textMuted)
                    TextField("oracle", text: $profile)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12, design: .monospaced))
                        .frame(maxWidth: 140)
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text("STATUS")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(theme.textMuted)
                    HStack(spacing: 8) {
                        HStack(spacing: 5) {
                            StatusDot(
                                color: store.isConnected ? theme.success : theme.textMuted,
                                pulsing: store.isLoadingCatalog || store.isPollingJob,
                                size: 7
                            )
                            Text(store.isConnected ? "Connected" : "Idle")
                                .font(.system(size: 11.5, weight: .medium))
                                .foregroundStyle(store.isConnected ? theme.success : theme.textSecondary)
                        }

                        Button {
                            Task { await refreshCatalog() }
                        } label: {
                            Label("Refresh", systemImage: "arrow.clockwise")
                                .font(.system(size: 11.5, weight: .medium))
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(store.isLoadingCatalog)
                    }
                    .padding(.top, 2)
                }
            }

            if let err = store.lastError, !err.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 11))
                    Text(err)
                        .font(.system(size: 11.5, design: .monospaced))
                        .lineLimit(2)
                        .textSelection(.enabled)
                    Spacer()
                    Button("Dismiss") { store.lastError = nil }
                        .buttonStyle(.borderless)
                        .font(.system(size: 11))
                }
                .foregroundStyle(theme.danger)
            }
        }
        .padding(12)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
    }

    // MARK: Suites Strip

    @ViewBuilder
    private var suitesStrip: some View {
        if store.suites.isEmpty {
            HStack(spacing: 8) {
                Image(systemName: "square.stack.3d.up")
                    .foregroundStyle(theme.textMuted)
                Text(store.isLoadingCatalog ? "Loading MAGI eval suites…" : "No MAGI eval suites loaded yet. Check endpoint and click Refresh.")
                    .font(.system(size: 12))
                    .foregroundStyle(theme.textSecondary)
                Spacer()
            }
            .padding(12)
            .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
        } else {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 10) {
                    ForEach(store.suites) { suite in
                        let active = suite.id == effectiveSuiteId
                        Button {
                            selectedSuiteId = suite.id
                        } label: {
                            VStack(alignment: .leading, spacing: 6) {
                                HStack(spacing: 6) {
                                    Text(suite.name)
                                        .font(.system(size: 13, weight: .semibold, design: .rounded))
                                        .foregroundStyle(theme.textPrimary)
                                        .lineLimit(1)
                                    Spacer(minLength: 8)
                                    StudioBadge(
                                        text: "\(suite.totalCases) cases",
                                        color: active ? theme.primary : theme.textSecondary,
                                        filled: active
                                    )
                                }

                                if !suite.description.isEmpty {
                                    Text(suite.description)
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(theme.textSecondary)
                                        .lineLimit(2)
                                        .multilineTextAlignment(.leading)
                                } else if !suite.gates.isEmpty {
                                    Text("Gates: \(suite.gates.joined(separator: ", "))")
                                        .font(.system(size: 11, design: .monospaced))
                                        .foregroundStyle(theme.textSecondary)
                                        .lineLimit(1)
                                } else {
                                    Text(suite.id)
                                        .font(.system(size: 11, design: .monospaced))
                                        .foregroundStyle(theme.textMuted)
                                        .lineLimit(1)
                                }
                            }
                            .padding(12)
                            .frame(minWidth: 230, maxWidth: 290, minHeight: 72, alignment: .topLeading)
                            .background(
                                active ? theme.surfaceElevated : theme.surface,
                                in: RoundedRectangle(cornerRadius: 12)
                            )
                            .overlay(
                                RoundedRectangle(cornerRadius: 12)
                                    .stroke(active ? theme.primary.opacity(0.75) : theme.border, lineWidth: active ? 1.5 : 1)
                            )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
    }

    // MARK: Run Trigger + Live Job Bar

    private var runTriggerAndJobBar: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("TARGETS (COMMA OR SPACE SEPARATED)")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(theme.textMuted)
                    TextField("e.g. hylia, zelda (blank = router default)", text: $targetsText)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12, design: .monospaced))
                }

                Toggle("KV Bench", isOn: $kvBench)
                    .toggleStyle(.checkbox)
                    .font(.system(size: 12))
                    .padding(.top, 14)

                Toggle("Dry Run", isOn: $dryRun)
                    .toggleStyle(.checkbox)
                    .font(.system(size: 12))
                    .padding(.top, 14)

                Toggle("Save", isOn: $saveRun)
                    .toggleStyle(.checkbox)
                    .font(.system(size: 12))
                    .padding(.top, 14)

                Spacer(minLength: 4)

                if store.isPollingJob {
                    Button {
                        store.stopPolling()
                    } label: {
                        Label("Stop Polling", systemImage: "stop.fill")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(theme.danger)
                    .padding(.top, 10)
                } else {
                    Button {
                        guard !effectiveSuiteId.isEmpty else { return }
                        Task {
                            await store.startRun(
                                suite: effectiveSuiteId,
                                targets: parsedTargets,
                                profile: profile,
                                kvBench: kvBench,
                                dryRun: dryRun,
                                save: saveRun,
                                endpoint: endpoint,
                                token: bearerToken
                            )
                        }
                    } label: {
                        Label(store.isSubmittingRun ? "Starting…" : "Run MAGI Eval", systemImage: "play.fill")
                            .font(.system(size: 12.5, weight: .semibold))
                            .padding(.horizontal, 6)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(theme.primary)
                    .foregroundStyle(Color.black)
                    .disabled(effectiveSuiteId.isEmpty || store.isSubmittingRun)
                    .padding(.top, 10)
                }
            }

            if let job = store.activeJob {
                liveJobProgressBanner(job)
            }
        }
        .padding(12)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
    }

    private func liveJobProgressBanner(_ job: MagiEvalJobStatus) -> some View {
        let statusColor: Color = job.isFailed
            ? theme.danger
            : (job.isTerminal ? theme.success : theme.primary)

        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                StudioBadge(text: job.status.uppercased(), color: statusColor, filled: !job.isTerminal)
                Text("Job \(job.jobId.isEmpty ? "inline" : job.jobId)")
                    .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(theme.textPrimary)
                if let runId = job.runId, !runId.isEmpty {
                    Text("· Run \(runId)")
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(theme.textSecondary)
                }
                Spacer()
                if let done = job.completedCases, let total = job.totalCases, total > 0 {
                    Text("\(done)/\(total) cases")
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(theme.textSecondary)
                } else if let pct = job.effectiveProgress {
                    Text("\(Int((pct * 100).rounded()))%")
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(theme.textSecondary)
                }
            }

            if let pct = job.effectiveProgress {
                ProgressView(value: pct, total: 1.0)
                    .progressViewStyle(.linear)
                    .tint(statusColor)
            } else if !job.isTerminal {
                ProgressView()
                    .progressViewStyle(.linear)
                    .tint(theme.primary)
            }

            let detailBits = [
                job.currentTarget.map { "target: \($0)" },
                job.currentCase.map { "case: \($0)" },
                job.message,
                job.error,
            ].compactMap { $0 }.filter { !$0.isEmpty }
            if !detailBits.isEmpty {
                Text(detailBits.joined(separator: " · "))
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(job.isFailed ? theme.danger : theme.textSecondary)
                    .lineLimit(2)
            }
        }
        .padding(10)
        .background(theme.surfaceElevated, in: RoundedRectangle(cornerRadius: 9))
        .overlay(RoundedRectangle(cornerRadius: 9).stroke(statusColor.opacity(0.45), lineWidth: 1))
    }

    // MARK: Run History Column

    private var runHistoryColumn: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("MAGI Runs (\(store.runs.count))")
                    .font(.system(size: 13.5, weight: .semibold, design: .rounded))
                    .foregroundStyle(theme.textPrimary)
                Spacer()
                if baselineRunId != nil || candidateRunId != nil {
                    Button("Clear Pins") {
                        baselineRunId = nil
                        candidateRunId = nil
                        store.compareResult = nil
                    }
                    .buttonStyle(.borderless)
                    .font(.system(size: 11))
                    .foregroundStyle(theme.textSecondary)
                }
            }

            if store.runs.isEmpty {
                ContentUnavailableView(
                    "No Saved MAGI Runs",
                    systemImage: "server.rack",
                    description: Text("Trigger a MAGI eval above or click Refresh to load run history from /v1/evals/runs.")
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
            } else {
                ScrollView {
                    LazyVStack(spacing: 8) {
                        ForEach(store.runs) { run in
                            magiRunCard(run)
                        }
                    }
                    .padding(2)
                }
            }

            if baselineRunId != nil || candidateRunId != nil {
                pinnedCompareBar
            }
        }
    }

    private func magiRunCard(_ run: MagiEvalRunSummary) -> some View {
        let isSelected = selectedRunId == run.runId
        let isBaseline = baselineRunId == run.runId
        let isCandidate = candidateRunId == run.runId

        return VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Text(run.runId)
                    .font(.system(size: 12.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(theme.textPrimary)
                    .lineLimit(1)
                if run.hasKVBench {
                    StudioBadge(text: "KV", color: theme.accent)
                }
                Spacer()
                if let rate = run.passRate {
                    let rateColor = scoreColor(rate)
                    let label = (run.passed != nil && run.total != nil)
                        ? "\(run.passed!)/\(run.total!) (\(Int((rate * 100).rounded()))%)"
                        : "\(Int((rate * 100).rounded()))%"
                    Text(label)
                        .font(.system(size: 12.5, weight: .bold, design: .monospaced))
                        .foregroundStyle(rateColor)
                } else {
                    StudioBadge(text: "\(run.receiptCount) rec", color: theme.textSecondary)
                }
            }

            if let rate = run.passRate {
                GeometryReader { geo in
                    ZStack(alignment: .leading) {
                        RoundedRectangle(cornerRadius: 3)
                            .fill(Color.white.opacity(0.08))
                        RoundedRectangle(cornerRadius: 3)
                            .fill(scoreColor(rate))
                            .frame(width: geo.size.width * min(max(rate, 0.0), 1.0))
                    }
                }
                .frame(height: 4)
            }

            HStack(spacing: 6) {
                if let suite = run.suite {
                    Text(suite)
                        .font(.system(size: 11))
                        .foregroundStyle(theme.textSecondary)
                        .lineLimit(1)
                }
                if !run.targets.isEmpty {
                    Text(run.targets.joined(separator: ", "))
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(theme.textSecondary)
                        .lineLimit(1)
                }
                Spacer()
                if let ts = run.generatedAt {
                    Text(ts)
                        .font(.system(size: 10.5, design: .monospaced))
                        .foregroundStyle(theme.textMuted)
                        .lineLimit(1)
                }
            }

            HStack(spacing: 6) {
                Button {
                    baselineRunId = isBaseline ? nil : run.runId
                } label: {
                    Text(isBaseline ? "Baseline ✓" : "Set Baseline")
                        .font(.system(size: 10.5, weight: .medium))
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .tint(isBaseline ? theme.nayru : nil)

                Button {
                    candidateRunId = isCandidate ? nil : run.runId
                } label: {
                    Text(isCandidate ? "Candidate ✓" : "Set Candidate")
                        .font(.system(size: 10.5, weight: .medium))
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .tint(isCandidate ? theme.primary : nil)

                Spacer()
            }
        }
        .padding(11)
        .background(
            isSelected ? theme.surfaceElevated : theme.surface,
            in: RoundedRectangle(cornerRadius: 11)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 11)
                .stroke(isSelected ? theme.primary.opacity(0.65) : theme.border, lineWidth: isSelected ? 1.5 : 1)
        )
        .contentShape(Rectangle())
        .onTapGesture {
            selectedRunId = run.runId
            selectedReceiptIndex = 0
            detailTab = .runDetail
            Task {
                await store.loadRunDetail(runId: run.runId, endpoint: endpoint, token: bearerToken, profile: profile)
            }
        }
    }

    private var pinnedCompareBar: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text("BASE: \(baselineRunId ?? "—")")
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(theme.nayru)
                    .lineLimit(1)
                Text("CAND: \(candidateRunId ?? "—")")
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(theme.primary)
                    .lineLimit(1)
            }
            Spacer()
            Button {
                detailTab = .compare
                Task { await triggerCompare() }
            } label: {
                Label("Compare", systemImage: "arrow.left.arrow.right")
                    .font(.system(size: 11.5, weight: .semibold))
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.small)
            .tint(theme.primary)
            .foregroundStyle(Color.black)
            .disabled(baselineRunId == nil || candidateRunId == nil || store.isComparing)
        }
        .padding(10)
        .background(theme.surfaceElevated, in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.borderStrong, lineWidth: 1))
    }

    // MARK: Right Column (Detail & Compare)

    private var detailAndCompareColumn: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Picker("MAGI Detail Tab", selection: $detailTab) {
                    ForEach(MagiDetailTab.allCases) { tab in
                        Text(tab.rawValue).tag(tab)
                    }
                }
                .pickerStyle(.segmented)
                .frame(width: 220)

                Spacer()

                if detailTab == .runDetail, activeReceipt != nil {
                    Toggle("Failed Only", isOn: $failedOnly)
                        .toggleStyle(.checkbox)
                        .font(.caption)
                }
            }

            switch detailTab {
            case .runDetail:
                runDetailView
            case .compare:
                compareView
            }
        }
    }

    @ViewBuilder
    private var runDetailView: some View {
        if store.isLoadingRunDetail {
            VStack(spacing: 10) {
                ProgressView()
                Text("Loading run detail…")
                    .font(.caption)
                    .foregroundStyle(theme.textSecondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
        } else if let detail = store.selectedRunDetail {
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    // Run Header + Target Selector
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(detail.suite)
                                    .font(.system(size: 14, weight: .bold))
                                    .foregroundStyle(theme.textPrimary)
                                Text("Run \(detail.runId)\(detail.profile.map { " · profile \($0)" } ?? "")")
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundStyle(theme.textSecondary)
                            }
                            Spacer()
                            if let receipt = activeReceipt {
                                StudioBadge(
                                    text: "\(receipt.passed)/\(receipt.total) (\(Int((receipt.passRate * 100).rounded()))%)",
                                    color: scoreColor(receipt.passRate),
                                    filled: true
                                )
                                if let meanMs = receipt.meanLatencyMs {
                                    StudioBadge(text: String(format: "%.0f ms avg", meanMs), color: theme.accent)
                                }
                            }
                        }

                        if detail.receipts.count > 1 {
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(Array(detail.receipts.enumerated()), id: \.element.id) { idx, rec in
                                        let isCurrent = idx == min(selectedReceiptIndex, detail.receipts.count - 1)
                                        Button {
                                            selectedReceiptIndex = idx
                                        } label: {
                                            StudioBadge(
                                                text: "\(rec.targetName): \(rec.passed)/\(rec.total)",
                                                color: isCurrent ? theme.tint(forModel: rec.targetName) : theme.textSecondary,
                                                filled: isCurrent
                                            )
                                        }
                                        .buttonStyle(.plain)
                                    }
                                }
                            }
                        }
                    }
                    .padding(12)
                    .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))

                    // Per-Gate Chips
                    if let receipt = activeReceipt, !receipt.gates.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("GATES")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(theme.textMuted)
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(receipt.gates) { gate in
                                        let allOK = gate.passed == gate.total && gate.total > 0
                                        StudioBadge(
                                            text: "\(gate.name): \(gate.passed)/\(gate.total)",
                                            color: allOK ? theme.success : scoreColor(gate.passRate)
                                        )
                                    }
                                }
                            }
                        }
                        .padding(10)
                        .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))
                    }

                    // KV-Cache Benchmark Rows
                    if !detail.kvBenchmarks.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("KV-CACHE BENCHMARKS (\(detail.kvBenchmarks.count))")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundStyle(theme.textMuted)

                            ForEach(detail.kvBenchmarks) { row in
                                HStack(spacing: 10) {
                                    Text(row.target)
                                        .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                        .foregroundStyle(theme.tint(forModel: row.target))
                                    Spacer()
                                    if let cold = row.coldTTFTMs {
                                        StudioBadge(text: String(format: "cold %.0fms", cold), color: theme.textSecondary)
                                    }
                                    if let warm = row.warmTTFTMs {
                                        StudioBadge(text: String(format: "warm %.0fms", warm), color: theme.success)
                                    }
                                    if let spd = row.speedup {
                                        StudioBadge(text: String(format: "%.2fx", spd), color: theme.primary, filled: spd >= 2.0)
                                    }
                                    if let tps = row.warmTokPerSec ?? row.coldTokPerSec {
                                        StudioBadge(text: String(format: "%.1f tok/s", tps), color: theme.accent)
                                    }
                                    if let hit = row.cacheHitRate {
                                        StudioBadge(text: String(format: "hit %.0f%%", hit <= 1.0 ? hit * 100 : hit), color: theme.navi)
                                    }
                                    if let summary = row.summaryText, row.coldTTFTMs == nil && row.warmTTFTMs == nil {
                                        Text(summary)
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundStyle(theme.textSecondary)
                                    }
                                }
                                .padding(9)
                                .background(theme.surfaceElevated, in: RoundedRectangle(cornerRadius: 8))
                                .overlay(RoundedRectangle(cornerRadius: 8).stroke(theme.border, lineWidth: 1))
                            }
                        }
                        .padding(10)
                        .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))
                    }

                    // Task Breakdown
                    if let receipt = activeReceipt {
                        let rows = failedOnly ? receipt.results.filter { !$0.passed } : receipt.results
                        if rows.isEmpty {
                            ContentUnavailableView(
                                receipt.results.isEmpty ? "No Case Results" : "No Failing Cases",
                                systemImage: receipt.results.isEmpty ? "doc.text.magnifyingglass" : "checkmark.circle",
                                description: Text(receipt.results.isEmpty
                                    ? "This receipt contains no per-case result rows."
                                    : "All \(receipt.total) recorded cases passed for \(receipt.targetName).")
                            )
                            .frame(minHeight: 180)
                            .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
                            .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))
                        } else {
                            LazyVStack(spacing: 6) {
                                ForEach(rows) { row in
                                    HStack(alignment: .top, spacing: 10) {
                                        Image(systemName: row.passed ? "checkmark.circle.fill" : "xmark.circle.fill")
                                            .font(.system(size: 13))
                                            .foregroundStyle(row.passed ? theme.success : theme.danger)
                                            .padding(.top, 2)

                                        VStack(alignment: .leading, spacing: 3) {
                                            HStack(spacing: 6) {
                                                Text(row.caseId)
                                                    .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                                    .foregroundStyle(theme.textPrimary)
                                                StudioBadge(text: row.gate, color: theme.textSecondary)
                                                Spacer()
                                                if let calls = row.toolCalls {
                                                    Text("\(calls) tools")
                                                        .font(.system(size: 10.5, design: .monospaced))
                                                        .foregroundStyle(theme.textMuted)
                                                }
                                                if let ms = row.latencyMs {
                                                    Text(ms >= 1000 ? String(format: "%.2fs", ms / 1000.0) : String(format: "%.0fms", ms))
                                                        .font(.system(size: 11, design: .monospaced))
                                                        .foregroundStyle(theme.textMuted)
                                                }
                                            }
                                            if let reason = row.failureReason, !reason.isEmpty {
                                                Text(reason)
                                                    .font(.system(size: 11.5, design: .monospaced))
                                                    .foregroundStyle(row.passed ? theme.textSecondary : theme.danger)
                                                    .textSelection(.enabled)
                                            }
                                        }
                                    }
                                    .padding(10)
                                    .background(theme.surface, in: RoundedRectangle(cornerRadius: 9))
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 9)
                                            .stroke(row.passed ? theme.border : theme.danger.opacity(0.32), lineWidth: 1)
                                    )
                                }
                            }
                        }
                    }
                }
                .padding(.bottom, 8)
            }
        } else {
            ContentUnavailableView(
                "Select a MAGI Run",
                systemImage: "checklist",
                description: Text("Pick a run from MAGI Runs to inspect per-gate scores, task breakdowns, and KV-cache benchmarks.")
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
        }
    }

    // MARK: Compare View

    private var compareView: some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("BASELINE RUN")
                            .font(.system(size: 10, weight: .bold))
                            .foregroundStyle(theme.textMuted)
                        Text(baselineRunId ?? "Not pinned (use Set Baseline)")
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(baselineRunId != nil ? theme.nayru : theme.textMuted)
                    }
                    Spacer()
                    VStack(alignment: .leading, spacing: 2) {
                        Text("CANDIDATE RUN")
                            .font(.system(size: 10, weight: .bold))
                            .foregroundStyle(theme.textMuted)
                        Text(candidateRunId ?? "Not pinned (use Set Candidate)")
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(candidateRunId != nil ? theme.primary : theme.textMuted)
                    }
                    Spacer()
                    Button {
                        Task { await triggerCompare() }
                    } label: {
                        Label(store.isComparing ? "Comparing…" : "Run Diff", systemImage: "arrow.left.arrow.right")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(theme.primary)
                    .foregroundStyle(Color.black)
                    .disabled(baselineRunId == nil || candidateRunId == nil || store.isComparing)
                }

                HStack(spacing: 10) {
                    TextField("Optional baseline target", text: $baselineTarget)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 11.5, design: .monospaced))
                    TextField("Optional candidate target", text: $candidateTarget)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 11.5, design: .monospaced))
                }
            }
            .padding(12)
            .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))

            if let cmp = store.compareResult {
                ScrollView {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack(spacing: 10) {
                            compareMetricCard(
                                title: "PASS RATE DELTA",
                                value: cmp.passRateDelta.map { String(format: "%+.1f%%", $0 * 100.0) } ?? "—",
                                color: (cmp.passRateDelta ?? 0) > 0 ? theme.success : ((cmp.passRateDelta ?? 0) < 0 ? theme.danger : theme.textSecondary)
                            )
                            compareMetricCard(
                                title: "LATENCY DELTA",
                                value: cmp.latencyDeltaMs.map { String(format: "%+.0f ms", $0) } ?? "—",
                                color: (cmp.latencyDeltaMs ?? 0) < 0 ? theme.success : ((cmp.latencyDeltaMs ?? 0) > 0 ? theme.warning : theme.textSecondary)
                            )
                            compareMetricCard(
                                title: "IMPROVED",
                                value: "\(cmp.improvedCount)",
                                color: cmp.improvedCount > 0 ? theme.success : theme.textSecondary
                            )
                            compareMetricCard(
                                title: "REGRESSED",
                                value: "\(cmp.regressedCount)",
                                color: cmp.regressedCount > 0 ? theme.danger : theme.textSecondary
                            )
                        }

                        HStack(spacing: 8) {
                            Text("\(cmp.baselineLabel) → \(cmp.candidateLabel)")
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundStyle(theme.textPrimary)
                            Spacer()
                            if let b = cmp.baselinePassRate, let c = cmp.candidatePassRate {
                                Text(String(format: "%.1f%% → %.1f%%", b * 100.0, c * 100.0))
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundStyle(theme.textSecondary)
                            }
                            StudioBadge(text: "same: \(cmp.sameCount)", color: theme.textSecondary)
                        }
                        .padding(10)
                        .background(theme.surface, in: RoundedRectangle(cornerRadius: 9))
                        .overlay(RoundedRectangle(cornerRadius: 9).stroke(theme.border, lineWidth: 1))

                        if cmp.changedCases.isEmpty {
                            ContentUnavailableView(
                                "No Changed Cases",
                                systemImage: "equal.circle",
                                description: Text("All shared cases had identical pass/fail outcomes between baseline and candidate.")
                            )
                            .frame(minHeight: 160)
                            .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
                            .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))
                        } else {
                            LazyVStack(spacing: 6) {
                                ForEach(cmp.changedCases) { item in
                                    let isImproved = item.change == "improved"
                                    let isRegressed = item.change == "regressed"
                                    let badgeColor = isImproved ? theme.success : (isRegressed ? theme.danger : theme.warning)

                                    VStack(alignment: .leading, spacing: 4) {
                                        HStack(spacing: 8) {
                                            StudioBadge(text: item.change.uppercased(), color: badgeColor, filled: isImproved || isRegressed)
                                            Text(item.caseId)
                                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                                .foregroundStyle(theme.textPrimary)
                                            StudioBadge(text: item.gate, color: theme.textSecondary)
                                            Spacer()
                                            if let bMs = item.baselineLatencyMs, let cMs = item.candidateLatencyMs {
                                                Text(String(format: "%.0f→%.0fms", bMs, cMs))
                                                    .font(.system(size: 11, design: .monospaced))
                                                    .foregroundStyle(theme.textMuted)
                                            }
                                        }
                                        if let detail = item.detail, !detail.isEmpty {
                                            Text(detail)
                                                .font(.system(size: 11, design: .monospaced))
                                                .foregroundStyle(theme.textSecondary)
                                                .textSelection(.enabled)
                                        }
                                    }
                                    .padding(10)
                                    .background(theme.surface, in: RoundedRectangle(cornerRadius: 9))
                                    .overlay(RoundedRectangle(cornerRadius: 9).stroke(badgeColor.opacity(0.35), lineWidth: 1))
                                }
                            }
                        }
                    }
                }
            } else {
                ContentUnavailableView(
                    "Pin Baseline & Candidate",
                    systemImage: "arrow.left.arrow.right.circle",
                    description: Text("Use Set Baseline and Set Candidate on any two MAGI runs, then click Run Diff to compare pass-rate delta, latency delta, and changed cases.")
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
            }
        }
    }

    private func compareMetricCard(title: String, value: String, color: Color) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.system(size: 9.5, weight: .bold))
                .foregroundStyle(theme.textMuted)
            Text(value)
                .font(.system(size: 16, weight: .bold, design: .monospaced))
                .foregroundStyle(color)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))
    }

    // MARK: Actions

    private func refreshCatalog() async {
        await store.refreshAll(endpoint: endpoint, token: bearerToken, profile: profile)
        if selectedSuiteId.isEmpty, let first = store.suites.first {
            selectedSuiteId = first.id
        }
    }

    private func triggerCompare() async {
        guard let base = baselineRunId, let cand = candidateRunId else { return }
        await store.compareRuns(
            baselineId: base,
            candidateId: cand,
            baselineTarget: baselineTarget,
            candidateTarget: candidateTarget,
            endpoint: endpoint,
            token: bearerToken,
            profile: profile
        )
    }

    private func scoreColor(_ passRate: Double) -> Color {
        if passRate >= 0.8 { return theme.success }
        if passRate >= 0.5 { return theme.warning }
        return theme.danger
    }
}
