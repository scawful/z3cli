import SwiftUI
import ZeldaRemoteCore

struct EvalRunnerView: View {
    @ObservedObject var profileStore: HarnessProfileStore
    @ObservedObject var evalStore: EvalRunnerStore

    @State private var selectedSuiteId: String = "oracle-coordinator-v1"
    @State private var targetProfileID: UUID
    @State private var endpointOverride: String = ""
    @State private var modelOverride: String = ""
    @State private var dryRun = false
    @State private var selectedRunID: UUID?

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

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            controlsCard
            VSplitView {
                historyCard
                liveLogCard
            }
        }
        .padding(14)
        .onChange(of: targetProfileID) { _, _ in
            let p = targetProfile
            endpointOverride = p.normalizedEvalEndpoint
            modelOverride = p.modelName
        }
    }

    private var controlsCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Eval Suite")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Picker("Eval Suite", selection: $selectedSuiteId) {
                        ForEach(evalStore.suites) { suite in
                            Text(suite.name).tag(suite.id)
                        }
                    }
                    .labelsHidden()
                    Text(selectedSuite.description)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)

                VStack(alignment: .leading, spacing: 4) {
                    Text("Target Harness")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Picker("Target Harness", selection: $targetProfileID) {
                        ForEach(profileStore.profiles) { p in
                            Text(p.name).tag(p.id)
                        }
                    }
                    .labelsHidden()
                    Text(targetProfile.kind.displayName)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }

            if selectedSuite.runnerMode == .openAIEndpointEval {
                HStack(spacing: 12) {
                    LabeledContent("Endpoint") {
                        TextField("http://127.0.0.1:8080", text: $endpointOverride)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(.caption, design: .monospaced))
                    }
                    LabeledContent("Model") {
                        TextField("model-name", text: $modelOverride)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(.caption, design: .monospaced))
                    }
                    Toggle("--dry-run", isOn: $dryRun)
                }
            }

            HStack {
                if evalStore.isRunning {
                    Button("Stop Eval") {
                        evalStore.cancel()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.red)
                    ProgressView().controlSize(.small)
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
                        Label("Run \(selectedSuite.name)", systemImage: "play.fill")
                    }
                    .buttonStyle(.borderedProminent)
                }

                if let err = evalStore.lastError {
                    Text(err)
                        .font(.caption)
                        .foregroundStyle(.red)
                        .lineLimit(1)
                }

                Spacer()

                Button("Clear History") {
                    evalStore.clearHistory()
                }
                .buttonStyle(.borderless)
                .disabled(evalStore.history.isEmpty)
            }
        }
        .padding(12)
        .background(.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
    }

    private var historyCard: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Comparison History (\(evalStore.history.count))")
                .font(.subheadline.weight(.semibold))

            if evalStore.history.isEmpty {
                ContentUnavailableView(
                    "No Eval Runs Recorded",
                    systemImage: "chart.bar",
                    description: Text("Run any suite above to log scores, pass rates, category pillars, and tok/s across harnesses.")
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(evalStore.history, selection: $selectedRunID) { run in
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text(run.suiteName)
                                .font(.subheadline.weight(.semibold))
                            if run.dryRun {
                                Text("DRY")
                                    .font(.caption2.bold())
                                    .padding(.horizontal, 5)
                                    .padding(.vertical, 1)
                                    .background(.orange.opacity(0.2), in: Capsule())
                            }
                            Spacer()
                            Text("\(run.passed)/\(run.total) (\(Int((run.passRate * 100.0).rounded()))%)")
                                .font(.subheadline.monospacedDigit().weight(.bold))
                                .foregroundStyle(run.passRate >= 0.8 ? .green : (run.passRate >= 0.5 ? .orange : .red))
                            if let tok = run.meanTokPerSec {
                                Text(String(format: "%.1f tok/s", tok))
                                    .font(.caption.monospacedDigit())
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(.blue.opacity(0.14), in: Capsule())
                            }
                        }

                        HStack(spacing: 8) {
                            Text(run.harnessName)
                            Text("· \(run.modelName)")
                            Text("· \(run.endpointURL)")
                            Spacer()
                            Text(String(format: "%.1fs", run.wallSeconds))
                        }
                        .font(.caption)
                        .foregroundStyle(.secondary)

                        if !run.categories.isEmpty {
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(run.categories) { cat in
                                        Text("\(cat.name): \(cat.passed)/\(cat.total)")
                                            .font(.caption2.monospacedDigit())
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 2)
                                            .background(
                                                (cat.passed == cat.total && cat.total > 0 ? Color.green : Color.secondary).opacity(0.14),
                                                in: Capsule()
                                            )
                                    }
                                }
                            }
                        }
                    }
                    .padding(.vertical, 4)
                }
                .listStyle(.inset)
            }
        }
        .frame(minHeight: 190)
    }

    private var liveLogCard: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Runner Output")
                .font(.subheadline.weight(.semibold))
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(evalStore.liveLog.enumerated()), id: \.offset) { _, line in
                        Text(line)
                            .font(.system(.caption, design: .monospaced))
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .padding(8)
            }
            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(Color.secondary.opacity(0.2), lineWidth: 1)
            )
        }
        .frame(minHeight: 140)
    }
}
