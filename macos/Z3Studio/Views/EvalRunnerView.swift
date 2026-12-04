import AppKit
import SwiftUI
import ZeldaRemoteCore

struct EvalRunnerView: View {
    @ObservedObject var profileStore: HarnessProfileStore
    @ObservedObject var evalStore: EvalRunnerStore

    @Environment(\.studioTheme) private var theme
    @State private var selectedSuiteId: String = "oracle-coordinator-v1"
    @State private var targetProfileID: UUID
    @State private var endpointOverride: String = ""
    @State private var modelOverride: String = ""
    @State private var dryRun = false
    @State private var selectedRunID: UUID?
    @State private var detailTab: DetailTab = .tasks
    @State private var failedOnlyFilter = false
    @State private var probeStatus: ProbeStatus = .idle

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
