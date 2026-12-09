import AppKit
import SwiftUI
import ZeldaRemoteCore

struct ChatWorkspaceView: View {
    @ObservedObject var profileStore: HarnessProfileStore
    @ObservedObject var backendStore: BackendStore
    @ObservedObject var sessions: StudioSessionStore
    @ObservedObject var taskLaneStore: ZRTaskLaneStore
    @Binding var pendingTaskRun: ZRTaskLaneItem?
    @Binding var pendingTaskQueue: ZRTaskLaneItem?

    @Environment(\.studioTheme) private var theme
    @State private var input = ""
    @State private var modelOverride = ""
    @State private var showSubagents = true
    @State private var pendingRewind: ZRCheckpoint?
    @State private var taskQueue: [QueuedOracleTask] = []
    @State private var queueRunning = false
    @State private var activeTrackedTaskID: String?
    @State private var showPermArgs = false

    private struct QueuedOracleTask: Identifiable, Equatable {
        let id = UUID()
        let taskID: String?
        let title: String
        let prompt: String
    }

    private let modes = ["manual", "adaptive", "orchestrator", "hybrid", "trace", "debug", "author"]

    private var isConnected: Bool {
        backendStore.connectionState.isLive
    }

    var body: some View {
        VStack(spacing: 0) {
            if let err = backendStore.error, !err.isEmpty {
                errorBanner(err)
            }

            ScrollViewReader { proxy in
                ScrollView {
                    VStack(spacing: 0) {
                        if backendStore.messages.isEmpty && !backendStore.isStreaming {
                            welcomeHero
                                .padding(.top, 36)
                                .padding(.horizontal, 24)
                        } else {
                            LazyVStack(alignment: .leading, spacing: 16) {
                                ForEach(backendStore.messages) { msg in
                                    TimelineMessageRow(message: msg) { resendText in
                                        input = resendText
                                    }
                                }

                                ForEach(visibleCheckpoints) { checkpoint in
                                    checkpointRow(checkpoint)
                                }

                                ForEach(visibleWriteEvents) { event in
                                    writeEventCard(event)
                                }

                                if !backendStore.toolEvents.isEmpty && backendStore.isStreaming {
                                    activeToolsStrip
                                }

                                if backendStore.isStreaming
                                    || !backendStore.streamingContent.isEmpty
                                    || !backendStore.streamingThinking.isEmpty
                                {
                                    streamingAssistantRow
                                        .id("streaming-card")
                                }
                            }
                            .frame(maxWidth: 820, alignment: .leading)
                            .padding(.horizontal, 24)
                            .padding(.top, 20)
                            .padding(.bottom, 16)
                        }

                        Color.clear.frame(height: 8).id("bottom-anchor")
                    }
                    .frame(maxWidth: .infinity)
                }
                .onChange(of: backendStore.messages.count) { _, _ in
                    proxy.scrollTo("bottom-anchor", anchor: .bottom)
                }
                .onChange(of: backendStore.streamingContent) { _, _ in
                    proxy.scrollTo("bottom-anchor", anchor: .bottom)
                }
            }

            if !backendStore.subagentRuns.isEmpty {
                subagentLaneDrawer
            }

            if let perm = backendStore.pendingPermission {
                inlinePermissionBar(perm)
                    .padding(.horizontal, 24)
                    .padding(.bottom, 8)
            }

            if !taskQueue.isEmpty {
                taskQueueStrip
                    .padding(.horizontal, 24)
                    .padding(.bottom, 8)
            }

            composerDock
        }
        .background(theme.canvas)
        .onChange(of: backendStore.connectionState) { _, newState in
            if newState == .ready {
                Task {
                    if backendStore.permissionMode == .manual {
                        try? await backendStore.setPermissionMode(.autoRead)
                    }
                    if queueRunning && !taskQueue.isEmpty && !backendStore.isStreaming {
                        await runNextQueuedTask()
                    }
                }
            }
        }
        .onChange(of: backendStore.isStreaming) { wasStreaming, nowStreaming in
            if wasStreaming && !nowStreaming {
                captureHandoffForActiveTask()
                if queueRunning && !taskQueue.isEmpty && isConnected {
                    Task { await runNextQueuedTask() }
                }
            }
        }
        .onAppear {
            consumePendingTaskBindings()
        }
        .onChange(of: pendingTaskRun) { _, _ in
            consumePendingTaskBindings()
        }
        .onChange(of: pendingTaskQueue) { _, _ in
            consumePendingTaskBindings()
        }
        .onChange(of: sessions.pendingComposerText) { _, newValue in
            guard let text = newValue else { return }
            input += (input.isEmpty || input.hasSuffix(" ") ? "" : " ") + text
            sessions.pendingComposerText = nil
        }
        .confirmationDialog(
            "Rewind these files?",
            isPresented: Binding(
                get: { pendingRewind != nil },
                set: { if !$0 { pendingRewind = nil } }
            ),
            titleVisibility: .visible,
            presenting: pendingRewind
        ) { checkpoint in
            Button("Rewind \(checkpoint.fileCountLabel)", role: .destructive) {
                Task { try? await backendStore.rewindCheckpoint(checkpoint.checkpointId) }
                pendingRewind = nil
            }
            Button("Cancel", role: .cancel) { pendingRewind = nil }
        } message: { checkpoint in
            Text("Restores the files to their state before this turn. The transcript is kept. If a file changed since, the rewind is refused.")
        }
    }

    // MARK: - Checkpoints, Permission Mode, Usage

    private var visibleCheckpoints: [ZRCheckpoint] {
        Array(backendStore.checkpoints.filter { !$0.rewound }.prefix(8))
    }

    private var canApprovePlan: Bool {
        backendStore.permissionMode == .plan
            && !backendStore.isStreaming
            && backendStore.messages.contains { $0.role == "assistant" }
    }

    private func checkpointRow(_ checkpoint: ZRCheckpoint) -> some View {
        let names = checkpoint.paths.prefix(3).map { URL(fileURLWithPath: $0).lastPathComponent }
        let extra = checkpoint.paths.count > 3 ? " +\(checkpoint.paths.count - 3) more" : ""
        return HStack(spacing: 10) {
            Image(systemName: "arrow.uturn.backward.circle")
                .font(.system(size: 15))
                .foregroundStyle(theme.accent)
            VStack(alignment: .leading, spacing: 2) {
                Text("Checkpoint · \(checkpoint.label)")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(theme.textPrimary)
                Text(names.joined(separator: ", ") + extra)
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(theme.textMuted)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer()
            Text(checkpoint.fileCountLabel)
                .font(.system(size: 11))
                .foregroundStyle(theme.textSecondary)
            Button("Rewind") {
                pendingRewind = checkpoint
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .help("Restore these files to their state before this turn")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))
    }

    // MARK: - Writes, diffs, and verification

    private var visibleWriteEvents: [ZRWriteTimelineEvent] {
        ZRWriteTimelineEvent.build(
            reviews: backendStore.reviewHistory,
            runs: backendStore.verificationRuns
        )
    }

    @ViewBuilder
    private func writeEventCard(_ event: ZRWriteTimelineEvent) -> some View {
        if let review = event.review {
            writeReviewCard(review, verification: event.verification)
        } else if let run = event.verification {
            verificationRow(run)
        }
    }

    private func writeReviewCard(_ review: ZRReviewRecord, verification: ZRVerificationRun?) -> some View {
        let tint: Color = {
            switch review.outcome {
            case .accepted: return theme.success
            case .rejected: return theme.danger
            case .pending: return theme.warning
            case .expired: return theme.textMuted
            }
        }()
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "doc.badge.gearshape")
                    .font(.system(size: 13))
                    .foregroundStyle(tint)
                Text("\(review.name.isEmpty ? "Write" : review.name)\(review.server.isEmpty ? "" : " · \(review.server)")")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(theme.textPrimary)
                Text(review.fileCountLabel)
                    .font(.system(size: 11))
                    .foregroundStyle(theme.textMuted)
                Spacer()
                Text("+\(review.addedCount)")
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    .foregroundStyle(theme.success)
                Text("−\(review.removedCount)")
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    .foregroundStyle(theme.danger)
                reviewOutcomeChip(review, tint: tint)
            }

            let names = review.paths.prefix(4).map { URL(fileURLWithPath: $0).lastPathComponent }
            if !names.isEmpty {
                Text(names.joined(separator: ", ") + (review.paths.count > 4 ? " +\(review.paths.count - 4) more" : ""))
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(theme.textMuted)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }

            if !review.diffLines.isEmpty {
                DisclosureGroup {
                    inlineDiff(review)
                } label: {
                    Text("Diff")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(theme.textSecondary)
                }
            }

            if let run = verification {
                Divider().overlay(theme.border)
                verificationBody(run)
            }
        }
        .padding(12)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(tint.opacity(0.4), lineWidth: 1))
    }

    private func reviewOutcomeChip(_ review: ZRReviewRecord, tint: Color) -> some View {
        let label: String
        switch review.outcome {
        case .accepted: label = review.autoDecided ? "Auto-accepted" : "Accepted"
        case .rejected: label = review.autoDecided ? "Auto-rejected" : "Rejected"
        case .pending: label = "Awaiting decision"
        case .expired: label = "No decision"
        }
        return Text(label)
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(tint)
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(tint.opacity(0.14), in: Capsule())
    }

    private func inlineDiff(_ review: ZRReviewRecord) -> some View {
        let limit = 400
        let lines = Array(review.diffLines.prefix(limit))
        return VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                let kind = ZRReviewRecord.lineKind(line)
                Text(line.isEmpty ? " " : line)
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(diffColor(kind))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 6)
                    .background(diffBackground(kind))
            }
            if review.diffLines.count > limit || review.omitted > 0 {
                let hidden = max(review.diffLines.count - limit, 0) + review.omitted
                Text("… \(hidden) more line\(hidden == 1 ? "" : "s") not shown")
                    .font(.system(size: 10.5))
                    .foregroundStyle(theme.textMuted)
                    .padding(.top, 4)
            }
        }
        .textSelection(.enabled)
        .padding(6)
        .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 6))
    }

    private func diffColor(_ kind: ZRReviewRecord.LineKind) -> Color {
        switch kind {
        case .added: return theme.success
        case .removed: return theme.danger
        case .hunk: return theme.navi
        case .context: return theme.textSecondary
        }
    }

    private func diffBackground(_ kind: ZRReviewRecord.LineKind) -> Color {
        switch kind {
        case .added: return theme.success.opacity(0.08)
        case .removed: return theme.danger.opacity(0.08)
        case .hunk, .context: return .clear
        }
    }

    private func verificationRow(_ run: ZRVerificationRun) -> some View {
        let tint = run.ok ? theme.success : theme.danger
        return VStack(alignment: .leading, spacing: 8) {
            verificationBody(run)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(tint.opacity(0.45), lineWidth: 1))
    }

    private func verificationBody(_ run: ZRVerificationRun) -> some View {
        let tint = run.ok ? theme.success : theme.danger
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: run.ok ? "checkmark.seal.fill" : "xmark.seal.fill")
                    .font(.system(size: 14))
                    .foregroundStyle(tint)
                Text(run.title)
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(theme.textPrimary)
                Text("after \(run.toolName.isEmpty ? "write" : run.toolName)")
                    .font(.system(size: 11))
                    .foregroundStyle(theme.textMuted)
                Spacer()
                if run.failedCount > 0 {
                    Text("\(run.failedCount) failed")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(theme.danger)
                }
            }

            ForEach(run.steps) { step in
                verificationStepRow(step)
            }
        }
    }

    private func verificationStepRow(_ step: ZRVerificationStep) -> some View {
        let symbol: String
        let color: Color
        switch step.state {
        case .passed: symbol = "checkmark.circle.fill"; color = theme.success
        case .failed: symbol = "xmark.circle.fill"; color = theme.danger
        case .skipped: symbol = "minus.circle"; color = theme.textMuted
        }
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Image(systemName: symbol)
                    .font(.system(size: 12))
                    .foregroundStyle(color)
                Text(step.kindTitle)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(theme.textSecondary)
                    .frame(width: 70, alignment: .leading)
                Text(step.command)
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(theme.textMuted)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer()
                if step.state != .skipped {
                    Text(step.durationLabel)
                        .font(.system(size: 10.5))
                        .foregroundStyle(theme.textMuted)
                }
            }

            if step.state == .failed, !step.output.isEmpty {
                Text(step.output)
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(theme.textSecondary)
                    .lineLimit(6)
                    .textSelection(.enabled)
                    .padding(.leading, 26)
            }

            ForEach(Array(step.assertions.enumerated()), id: \.offset) { _, assertion in
                HStack(spacing: 6) {
                    Image(systemName: assertion.ok ? "checkmark" : "xmark")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(assertion.ok ? theme.success : theme.danger)
                    Text(assertion.expr + (assertion.detail.map { " — \($0)" } ?? ""))
                        .font(.system(size: 10.5, design: .monospaced))
                        .foregroundStyle(theme.textSecondary)
                        .lineLimit(2)
                }
                .padding(.leading, 26)
            }

            if let visual = step.visual {
                verificationVisual(visual)
                    .padding(.leading, 26)
            }
        }
    }

    private func verificationVisual(_ visual: ZRVisualDiff) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(visual.summaryLabel)
                .font(.system(size: 10.5))
                .foregroundStyle(visual.hasChanges ? theme.warning : theme.textMuted)
            HStack(alignment: .top, spacing: 8) {
                verificationThumbnail("Before", path: visual.beforePath)
                verificationThumbnail("After", path: visual.afterPath)
                verificationThumbnail("Diff", path: visual.diffPath)
            }
        }
    }

    @ViewBuilder
    private func verificationThumbnail(_ label: String, path: String?) -> some View {
        if let path, let image = NSImage(contentsOfFile: path) {
            VStack(alignment: .leading, spacing: 2) {
                Image(nsImage: image)
                    .resizable()
                    .interpolation(.none)
                    .aspectRatio(contentMode: .fit)
                    .frame(maxHeight: 120)
                    .clipShape(RoundedRectangle(cornerRadius: 6))
                    .overlay(RoundedRectangle(cornerRadius: 6).stroke(theme.border, lineWidth: 1))
                Text(label)
                    .font(.system(size: 9.5))
                    .foregroundStyle(theme.textMuted)
            }
        }
    }

    private var permissionModePill: some View {
        let current = backendStore.permissionMode
        return Menu {
            ForEach(ZRPermissionMode.allCases) { mode in
                Button {
                    Task { try? await backendStore.setPermissionMode(mode) }
                } label: {
                    HStack {
                        Image(systemName: mode.symbol)
                        Text(mode.title)
                        if mode == current {
                            Image(systemName: "checkmark")
                        }
                    }
                }
                .help(mode.detail)
            }
        } label: {
            HStack(spacing: 4) {
                Image(systemName: current.symbol)
                Text(current.title)
            }
            .font(.system(size: 11.5, weight: .medium))
            .foregroundStyle(current == .plan ? theme.accent : theme.textSecondary)
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(Color.white.opacity(0.06), in: Capsule())
        }
        .menuStyle(.borderlessButton)
        .fixedSize()
        .help(current.detail)
    }

    private var usageMeterPill: some View {
        let usage = backendStore.usage
        return Menu {
            Section("Session token budget") {
                ForEach([0, 50_000, 200_000, 1_000_000], id: \.self) { budget in
                    Button(budget == 0 ? "Off" : "\(ZRUsageSnapshot.compact(budget)) tokens") {
                        Task { try? await backendStore.setTokenBudget(budget) }
                    }
                }
            }
        } label: {
            HStack(spacing: 4) {
                if usage.budgetLevel == .warn || usage.budgetLevel == .over {
                    Image(systemName: "exclamationmark.triangle.fill")
                }
                Text(usage.tokenLabel)
                if let cost = usage.costLabel {
                    Text(cost).foregroundStyle(theme.textMuted)
                }
            }
            .font(.system(size: 11, weight: .medium, design: .monospaced))
            .foregroundStyle(budgetColor(usage.budgetLevel))
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(Color.white.opacity(0.06), in: Capsule())
        }
        .menuStyle(.borderlessButton)
        .fixedSize()
        .help(usageHelp(usage))
    }

    private func budgetColor(_ level: ZRUsageSnapshot.BudgetLevel) -> Color {
        switch level {
        case .over: return theme.danger
        case .warn: return theme.warning
        case .ok, .off: return theme.textSecondary
        }
    }

    private func usageHelp(_ usage: ZRUsageSnapshot) -> String {
        var lines = ["Prompt \(ZRUsageSnapshot.compact(usage.promptTokens)) · completion \(ZRUsageSnapshot.compact(usage.completionTokens))"]
        if usage.unpricedTokens > 0 {
            lines.append("\(ZRUsageSnapshot.compact(usage.unpricedTokens)) tokens are unpriced (local models)")
        }
        if usage.budgetLevel == .warn {
            lines.append("Near the session budget")
        } else if usage.budgetLevel == .over {
            lines.append("Over the session budget")
        }
        return lines.joined(separator: "\n")
    }

    // MARK: - Welcome Hero

    private var welcomeHero: some View {
        VStack(spacing: 22) {
            VStack(spacing: 12) {
                ZStack {
                    Circle()
                        .fill(theme.primary.opacity(0.14))
                        .frame(width: 64, height: 64)
                        .overlay(
                            Circle().stroke(theme.primary.opacity(0.35), lineWidth: 1)
                        )
                    TriforceEmblem(size: 30, color: theme.primary)
                }

                Text("Oracle Harness Studio")
                    .font(.system(size: 24, weight: .bold, design: .rounded))
                    .foregroundStyle(theme.textPrimary)

                if let active = backendStore.activeProfile, isConnected {
                    HStack(spacing: 8) {
                        StatusDot(color: theme.success, size: 7)
                        Text("Connected to \(active.name)")
                            .font(.callout.weight(.medium))
                            .foregroundStyle(theme.textSecondary)
                        if let cfg = backendStore.config {
                            StudioBadge(text: cfg.activeModel, color: theme.tint(forModel: cfg.activeModel))
                            StudioBadge(text: "\(cfg.toolCount) tools", color: theme.accent)
                        }
                    }
                } else if let selected = profileStore.selectedProfile {
                    VStack(spacing: 10) {
                        Text("Selected: \(selected.name) · \(selected.kind.displayName)")
                            .font(.callout)
                            .foregroundStyle(theme.textSecondary)
                        Button {
                            Task { await backendStore.connect(profile: selected) }
                        } label: {
                            Label("Connect \(selected.name)", systemImage: "bolt.fill")
                                .font(.system(size: 13, weight: .semibold))
                                .padding(.horizontal, 14)
                                .padding(.vertical, 6)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(theme.primary)
                        .foregroundStyle(Color.black)
                    }
                }
            }

            LazyVGrid(
                columns: [GridItem(.adaptive(minimum: 270), spacing: 12)],
                spacing: 12
            ) {
                ForEach(ZeldaWorkflows.presets) { preset in
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 6) {
                            Image(systemName: iconForPreset(preset.id))
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(theme.primary)
                            Text(preset.title)
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(theme.textPrimary)
                                .lineLimit(1)
                            Spacer()
                        }
                        Text(preset.prompt)
                            .font(.system(size: 11.5))
                            .foregroundStyle(theme.textSecondary)
                            .lineLimit(2)
                            .multilineTextAlignment(.leading)
                        HStack(spacing: 6) {
                            Button {
                                runPresetNow(preset)
                            } label: {
                                Label("Run", systemImage: "play.fill")
                                    .font(.system(size: 11, weight: .semibold))
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(theme.primary)
                            .foregroundStyle(Color.black)
                            .controlSize(.small)

                            Button {
                                enqueueTask(title: preset.title, prompt: preset.prompt)
                            } label: {
                                Label("Queue", systemImage: "plus.circle")
                                    .font(.system(size: 11, weight: .medium))
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                            Spacer()
                        }
                    }
                    .padding(13)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12)
                            .stroke(theme.border, lineWidth: 1)
                    )
                }
            }
            .frame(maxWidth: 740)
        }
        .frame(maxWidth: 780)
    }

    private func iconForPreset(_ id: String) -> String {
        switch id {
        case "explain-asm": return "cpu"
        case "trace-crash": return "ladybug.fill"
        case "room-edit": return "square.grid.3x3.topleft.filled"
        default: return "arrow.triangle.branch"
        }
    }

    // MARK: - Streaming & Active Tools

    private var activeToolsStrip: some View {
        let recent = Array(backendStore.toolEvents.suffix(3))
        return VStack(alignment: .leading, spacing: 6) {
            ForEach(recent) { ev in
                HStack(spacing: 8) {
                    if ev.finishedAt == nil {
                        ProgressView().controlSize(.mini)
                    } else {
                        Image(systemName: "checkmark.circle.fill")
                            .font(.system(size: 12))
                            .foregroundStyle(theme.success)
                    }
                    Text(ev.server.isEmpty ? ev.name : "\(ev.server) · \(ev.name)")
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(theme.navi)
                    if !ev.arguments.isEmpty {
                        Text(ev.arguments)
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(theme.textMuted)
                            .lineLimit(1)
                    }
                    Spacer()
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(theme.surface, in: RoundedRectangle(cornerRadius: 8))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(theme.border, lineWidth: 1))
            }
        }
    }

    private var streamingAssistantRow: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                ZStack {
                    Circle()
                        .fill(theme.primary.opacity(0.16))
                        .frame(width: 24, height: 24)
                    TriforceEmblem(size: 11, color: theme.primary)
                }
                Text(backendStore.config?.activeModel ?? "Assistant")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(theme.textPrimary)
                ProgressView()
                    .controlSize(.mini)
                if let tool = backendStore.activeToolName {
                    let elapsed = backendStore.activeToolStartedAt.map { Int(Date().timeIntervalSince($0)) } ?? 0
                    StudioBadge(text: "\(tool) · \(elapsed)s", color: theme.navi)
                }
                Spacer()
            }

            if !backendStore.streamingThinking.isEmpty {
                ReasoningDisclosureBlock(
                    text: backendStore.streamingThinking,
                    defaultExpanded: false
                )
            }

            if !backendStore.streamingContent.isEmpty {
                MarkdownMessageView(markdown: backendStore.streamingContent)
                    .padding(.leading, 32)
            }
        }
        .padding(.vertical, 8)
    }

    // MARK: - Subagents Drawer

    private var subagentLaneDrawer: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button {
                withAnimation(.easeInOut(duration: 0.15)) {
                    showSubagents.toggle()
                }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: showSubagents ? "chevron.down" : "chevron.right")
                        .font(.system(size: 11, weight: .semibold))
                    TriforceEmblem(size: 12, color: theme.accent)
                    Text("Specialist Subagent Lanes (\(backendStore.subagentRuns.count))")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(theme.textPrimary)
                    Spacer()
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
            }
            .buttonStyle(.plain)

            if showSubagents {
                ScrollView(.horizontal, showsIndicators: true) {
                    HStack(alignment: .top, spacing: 10) {
                        ForEach(backendStore.subagentRuns) { run in
                            SubagentLaneCard(run: run)
                        }
                    }
                    .padding(.horizontal, 16)
                    .padding(.bottom, 10)
                }
                .frame(maxHeight: 200)
            }
        }
        .background(theme.sidebar)
        .overlay(alignment: .top) {
            Rectangle().fill(theme.border).frame(height: 1)
        }
    }

    // MARK: - Floating Composer

    private var composerDock: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 8) {
                ComposerTextView(
                    text: $input,
                    placeholder: isConnected
                        ? "Ask Oracle anything or type /status, /models, /route..."
                        : "Connect a harness in the sidebar to begin...",
                    isEnabled: true,
                    onSubmit: {
                        if isConnected && !backendStore.isStreaming {
                            Task { await sendChat() }
                        }
                    }
                )

                HStack(spacing: 8) {
                    permissionModePill
                    presetsMenuPill

                    Menu {
                        Menu("Mode (\(backendStore.config?.mode ?? "manual"))") {
                            ForEach(modes, id: \.self) { m in
                                Button(m) {
                                    Task { try? await backendStore.switchMode(m) }
                                }
                            }
                        }
                        if let cfg = backendStore.config, !cfg.models.isEmpty {
                            Menu("Model (\(modelOverride.isEmpty ? cfg.activeModel : modelOverride))") {
                                Button("Auto (\(cfg.activeModel))") { modelOverride = "" }
                                Divider()
                                ForEach(cfg.models) { m in
                                    Button("\(m.name) — \(m.role)") {
                                        modelOverride = m.name
                                        if cfg.backend == "studio" {
                                            Task { try? await backendStore.switchModel(m.name) }
                                        }
                                    }
                                }
                            }
                        }
                        Divider()
                        Button("Compact Context (/compact)") {
                            Task { _ = try? await backendStore.sendCommand(cmd: "/compact", args: []) }
                        }
                        .disabled(!isConnected)
                        Button("Copy Latest Chat ID") {
                            copyLatestSessionID()
                        }
                        Button("Copy Thread as Markdown") {
                            copyFullThreadMarkdown()
                        }
                        .disabled(backendStore.messages.isEmpty)
                    } label: {
                        Image(systemName: "ellipsis.circle")
                            .font(.system(size: 13.5, weight: .medium))
                            .foregroundStyle(theme.textSecondary)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 4)
                            .background(Color.white.opacity(0.06), in: Capsule())
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                    .help("Mode, Model, Compact & Copy Chat ID / Thread")

                    if canApprovePlan {
                        Button {
                            Task { try? await backendStore.approvePlanAndImplement() }
                        } label: {
                            Label("Approve Plan", systemImage: "checkmark.seal")
                                .font(.system(size: 11.5, weight: .semibold))
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(theme.primary)
                        .foregroundStyle(Color.black)
                        .controlSize(.small)
                        .help("Leave plan mode, allow edits, and carry out the plan")
                    }

                    Spacer()

                    usageMeterPill

                    if backendStore.isStreaming {
                        Button {
                            Task { try? await backendStore.cancelStream() }
                        } label: {
                            Image(systemName: "stop.fill")
                                .font(.system(size: 11, weight: .bold))
                                .foregroundStyle(Color.white)
                                .frame(width: 28, height: 28)
                                .background(theme.danger, in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("Stop Generation")
                    } else {
                        let canSend = !input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && isConnected
                        Button {
                            Task { await sendChat() }
                        } label: {
                            Image(systemName: "arrow.up")
                                .font(.system(size: 12, weight: .bold))
                                .foregroundStyle(canSend ? Color.black : theme.textMuted)
                                .frame(width: 28, height: 28)
                                .background(
                                    canSend ? theme.primary : Color.white.opacity(0.08),
                                    in: Circle()
                                )
                        }
                        .buttonStyle(.plain)
                        .disabled(!canSend)
                        .keyboardShortcut(.return, modifiers: .command)
                        .help("Send Message (Return or ⌘Return)")
                    }
                }
            }
            .padding(.horizontal, 14)
            .padding(.top, 8)
            .padding(.bottom, 10)
            .background(theme.composerBackground, in: RoundedRectangle(cornerRadius: 16))
            .overlay(
                RoundedRectangle(cornerRadius: 16)
                    .stroke(isConnected ? theme.borderStrong : theme.border, lineWidth: 1)
            )
            .shadow(color: Color.black.opacity(0.32), radius: 14, y: 4)
            .frame(maxWidth: 820)
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 14)
        .frame(maxWidth: .infinity)
        .background(theme.canvas)
    }

    private var modeMenuPill: some View {
        Menu {
            ForEach(modes, id: \.self) { m in
                Button(m) {
                    Task { try? await backendStore.switchMode(m) }
                }
            }
        } label: {
            HStack(spacing: 4) {
                Image(systemName: "slider.horizontal.3")
                Text(backendStore.config?.mode ?? "orchestrator")
            }
            .font(.system(size: 11.5, weight: .medium))
            .foregroundStyle(theme.textSecondary)
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(Color.white.opacity(0.06), in: Capsule())
        }
        .menuStyle(.borderlessButton)
        .fixedSize()
    }

    private func modelMenuPill(cfg: ZRAppConfig) -> some View {
        Menu {
            Button("Auto (\(cfg.activeModel))") { modelOverride = "" }
            Divider()
            ForEach(cfg.models) { m in
                Button("\(m.name) — \(m.role)") {
                    modelOverride = m.name
                    if cfg.backend == "studio" {
                        Task { try? await backendStore.switchModel(m.name) }
                    }
                }
            }
        } label: {
            HStack(spacing: 4) {
                Image(systemName: "sparkles")
                Text(modelOverride.isEmpty ? cfg.activeModel : modelOverride)
                    .lineLimit(1)
            }
            .font(.system(size: 11.5, weight: .medium, design: .monospaced))
            .foregroundStyle(theme.tint(forModel: modelOverride.isEmpty ? cfg.activeModel : modelOverride))
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(Color.white.opacity(0.06), in: Capsule())
        }
        .menuStyle(.borderlessButton)
        .fixedSize()
    }

    private var presetsMenuPill: some View {
        Menu {
            ForEach(ZeldaWorkflows.presets) { preset in
                Button("+ Queue: \(preset.title)") {
                    enqueueTask(title: preset.title, prompt: preset.prompt)
                }
            }
            Divider()
            Button("Queue All 6 Oracle Tasks") {
                for preset in ZeldaWorkflows.presets {
                    enqueueTask(title: preset.title, prompt: preset.prompt)
                }
            }
        } label: {
            HStack(spacing: 4) {
                Image(systemName: "checklist")
                Text(taskQueue.isEmpty ? "OoS Tasks" : "OoS Tasks (\(taskQueue.count))")
            }
            .font(.system(size: 11.5, weight: .medium))
            .foregroundStyle(theme.primary)
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            .background(theme.primary.opacity(0.12), in: Capsule())
        }
        .menuStyle(.borderlessButton)
        .fixedSize()
    }

    private func inlinePermissionBar(_ perm: ZRPendingPermission) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Image(systemName: "hand.raised.fill")
                    .font(.system(size: 13))
                    .foregroundStyle(theme.warning)
                VStack(alignment: .leading, spacing: 1) {
                    Text(perm.server.isEmpty ? perm.name : "\(perm.server) · \(perm.name)")
                        .font(.system(size: 12, weight: .semibold, design: .monospaced))
                        .foregroundStyle(theme.textPrimary)
                        .lineLimit(1)
                    Text("Approval needed before running this tool")
                        .font(.system(size: 10.5))
                        .foregroundStyle(theme.textSecondary)
                }
                Spacer()
                Button(showPermArgs ? "Hide Args" : "Args") {
                    showPermArgs.toggle()
                }
                .buttonStyle(.plain)
                .font(.system(size: 11))
                .foregroundStyle(theme.textSecondary)

                Button("Deny") {
                    showPermArgs = false
                    Task { try? await backendStore.denyTool() }
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button("Allow Session") {
                    showPermArgs = false
                    Task { try? await backendStore.approveToolForSession() }
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button("Allow") {
                    showPermArgs = false
                    Task { try? await backendStore.approveTool() }
                }
                .buttonStyle(.borderedProminent)
                .tint(theme.primary)
                .foregroundStyle(Color.black)
                .controlSize(.small)
            }

            if showPermArgs {
                ScrollView {
                    Text(perm.arguments)
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(theme.textPrimary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                }
                .frame(maxHeight: 110)
                .padding(8)
                .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 8))
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(maxWidth: 820)
        .background(theme.warning.opacity(0.10), in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.warning.opacity(0.45), lineWidth: 1))
    }

    private var taskQueueStrip: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Image(systemName: queueRunning ? "bolt.circle.fill" : "list.bullet.circle")
                    .font(.system(size: 13))
                    .foregroundStyle(theme.primary)
                Text("Task Queue · \(taskQueue.count) pending")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(theme.textPrimary)
                Spacer()
                if queueRunning {
                    Button("Pause") { queueRunning = false }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                } else {
                    Button {
                        queueRunning = true
                        if !isConnected, let selected = profileStore.selectedProfile {
                            Task { await backendStore.connect(profile: selected) }
                        } else if !backendStore.isStreaming {
                            Task { await runNextQueuedTask() }
                        }
                    } label: {
                        Label("Run Queue", systemImage: "play.fill")
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(theme.primary)
                    .foregroundStyle(Color.black)
                    .controlSize(.small)
                }
                Button("Clear") {
                    queueRunning = false
                    taskQueue.removeAll()
                }
                .buttonStyle(.plain)
                .font(.system(size: 11))
                .foregroundStyle(theme.textMuted)
            }

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(Array(taskQueue.enumerated()), id: \.element.id) { idx, item in
                        HStack(spacing: 5) {
                            Text("\(idx + 1). \(item.title)")
                                .font(.system(size: 11))
                                .foregroundStyle(theme.textPrimary)
                                .lineLimit(1)
                            Button {
                                taskQueue.removeAll { $0.id == item.id }
                            } label: {
                                Image(systemName: "xmark")
                                    .font(.system(size: 9, weight: .bold))
                                    .foregroundStyle(theme.textMuted)
                            }
                            .buttonStyle(.plain)
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(theme.surface, in: Capsule())
                        .overlay(Capsule().stroke(theme.border, lineWidth: 1))
                    }
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .frame(maxWidth: 820)
        .background(theme.surfaceElevated, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
    }

    private func enqueueTask(title: String, prompt: String, taskID: String? = nil) {
        taskQueue.append(QueuedOracleTask(taskID: taskID, title: title, prompt: prompt))
    }

    private func consumePendingTaskBindings() {
        if let runItem = pendingTaskRun {
            pendingTaskRun = nil
            runTrackedTaskNow(runItem)
        }
        if let qItem = pendingTaskQueue {
            pendingTaskQueue = nil
            enqueueTask(title: qItem.title, prompt: qItem.buildDispatchPrompt(), taskID: qItem.id)
        }
    }

    private func runTrackedTaskNow(_ item: ZRTaskLaneItem) {
        let dispatchPrompt = item.buildDispatchPrompt()
        if isConnected && !backendStore.isStreaming {
            activeTrackedTaskID = item.id
            taskLaneStore.markRunning(id: item.id, sessionId: newestLocalSessionID())
            Task {
                do {
                    try await backendStore.sendMessage(
                        dispatchPrompt,
                        model: modelOverride.isEmpty ? nil : modelOverride
                    )
                } catch {
                    backendStore.addSystemMessage("Task error (\(item.title)): \(error.localizedDescription)")
                }
            }
        } else {
            taskQueue.insert(QueuedOracleTask(taskID: item.id, title: item.title, prompt: dispatchPrompt), at: 0)
            queueRunning = true
            if !isConnected, let selected = profileStore.selectedProfile {
                Task { await backendStore.connect(profile: selected) }
            }
        }
    }

    private func captureHandoffForActiveTask() {
        guard let tid = activeTrackedTaskID else { return }
        activeTrackedTaskID = nil
        guard let lastAsst = backendStore.messages.last(where: { $0.role == "assistant" && !$0.content.isEmpty }) else {
            return
        }
        let text = lastAsst.content
        let summary: String
        if let range = text.range(of: "Handoff Summary", options: .caseInsensitive) {
            summary = String(text[range.lowerBound...])
        } else {
            summary = String(text.suffix(2000))
        }
        taskLaneStore.recordHandoff(
            id: tid,
            summary: summary,
            status: .needsReview,
            sessionId: newestLocalSessionID()
        )
    }

    private func newestLocalSessionID() -> String? {
        let dir = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/share/z3cli/sessions", isDirectory: true)
        guard let urls = try? FileManager.default.contentsOfDirectory(
            at: dir,
            includingPropertiesForKeys: [.contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else { return nil }
        return urls
            .filter { $0.pathExtension == "jsonl" }
            .max { a, b in
                let da = (try? a.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
                let db = (try? b.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
                return da < db
            }?
            .deletingPathExtension()
            .lastPathComponent
    }

    private func runPresetNow(_ preset: ZeldaWorkflows.Preset) {
        if let matched = taskLaneStore.items.first(where: { $0.id == preset.id || $0.title == preset.title }) {
            runTrackedTaskNow(matched)
            return
        }
        if isConnected && !backendStore.isStreaming {
            Task {
                do {
                    try await backendStore.sendMessage(
                        preset.prompt,
                        model: modelOverride.isEmpty ? nil : modelOverride
                    )
                } catch {
                    backendStore.addSystemMessage("Chat error: \(error.localizedDescription)")
                }
            }
        } else {
            taskQueue.insert(QueuedOracleTask(taskID: nil, title: preset.title, prompt: preset.prompt), at: 0)
            queueRunning = true
            if !isConnected, let selected = profileStore.selectedProfile {
                Task { await backendStore.connect(profile: selected) }
            }
        }
    }

    private func runNextQueuedTask() async {
        guard queueRunning, !backendStore.isStreaming, !taskQueue.isEmpty, isConnected else { return }
        if !backendStore.messages.isEmpty {
            _ = try? await backendStore.sendCommand(cmd: "/compact", args: [])
        }
        let next = taskQueue.removeFirst()
        activeTrackedTaskID = next.taskID
        if let tid = next.taskID {
            taskLaneStore.markRunning(id: tid, sessionId: newestLocalSessionID())
        }
        do {
            try await backendStore.sendMessage(
                next.prompt,
                model: modelOverride.isEmpty ? nil : modelOverride
            )
        } catch {
            queueRunning = false
            activeTrackedTaskID = nil
            backendStore.addSystemMessage("Queued task failed (\(next.title)): \(error.localizedDescription)")
        }
    }

    private func errorBanner(_ err: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(theme.danger)
            Text(err)
                .font(.caption)
                .foregroundStyle(theme.textPrimary)
                .textSelection(.enabled)
            Spacer()
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(theme.danger.opacity(0.14))
        .overlay(alignment: .bottom) {
            Rectangle().fill(theme.danger.opacity(0.3)).frame(height: 1)
        }
    }

    private func sendChat() async {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        input = ""

        if trimmed.hasPrefix("/"), let parts = splitSlashCommand(trimmed) {
            do {
                let res = try await backendStore.sendCommand(cmd: parts.cmd, args: parts.args)
                backendStore.addSystemMessage("\(parts.cmd): \(String(describing: res ?? "ok"))")
            } catch {
                backendStore.addSystemMessage("Command error: \(error.localizedDescription)")
            }
            return
        }

        do {
            try await backendStore.sendMessage(
                trimmed,
                model: modelOverride.isEmpty ? nil : modelOverride
            )
        } catch {
            backendStore.addSystemMessage("Chat error: \(error.localizedDescription)")
        }
    }

    private func copyLatestSessionID() {
        let dir = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/share/z3cli/sessions", isDirectory: true)
        guard let urls = try? FileManager.default.contentsOfDirectory(
            at: dir,
            includingPropertiesForKeys: [.contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else { return }
        let newest = urls
            .filter { $0.pathExtension == "jsonl" }
            .max { a, b in
                let da = (try? a.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
                let db = (try? b.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
                return da < db
            }
        guard let id = newest?.deletingPathExtension().lastPathComponent else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(id, forType: .string)
        backendStore.addSystemMessage("Copied Chat ID: \(id)")
    }

    private func copyFullThreadMarkdown() {
        let md = backendStore.messages.map { m -> String in
            let header = m.role == "user" ? "## User" : "## \(m.model ?? m.role.capitalized)"
            return "\(header)\n\n\(m.content)"
        }.joined(separator: "\n\n---\n\n")
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(md, forType: .string)
        backendStore.addSystemMessage("Copied \(backendStore.messages.count) messages as Markdown.")
    }

    private func splitSlashCommand(_ line: String) -> (cmd: String, args: [String])? {
        let tokens = line.split(whereSeparator: \.isWhitespace).map(String.init)
        guard let first = tokens.first, first.hasPrefix("/") else { return nil }
        return (first, Array(tokens.dropFirst()))
    }
}

// MARK: - Timeline Message Row

private struct TimelineMessageRow: View {
    let message: ZRMessage
    let onResend: (String) -> Void

    @Environment(\.studioTheme) private var theme
    @State private var isHovering = false
    @State private var copied = false
    @State private var toolExpanded = false

    var body: some View {
        Group {
            switch message.role {
            case "user":
                userBubble
            case "system":
                systemNotice
            case "tool":
                toolCard
            default:
                assistantTurn
            }
        }
        .onHover { hovering in
            isHovering = hovering
        }
    }

    private var userBubble: some View {
        HStack {
            Spacer(minLength: 80)
            VStack(alignment: .trailing, spacing: 6) {
                Text(message.content)
                    .font(.system(size: 13.5))
                    .lineSpacing(3.5)
                    .foregroundStyle(theme.textPrimary)
                    .textSelection(.enabled)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(theme.userBubble, in: RoundedRectangle(cornerRadius: 14))
                    .overlay(
                        RoundedRectangle(cornerRadius: 14)
                            .stroke(theme.primary.opacity(0.28), lineWidth: 1)
                    )

                HStack(spacing: 8) {
                    Button("Re-edit") { onResend(message.content) }
                    Button(copied ? "Copied" : "Copy") { copyContent() }
                }
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(copied ? theme.success : theme.textMuted)
                .opacity(isHovering || copied ? 1.0 : 0.45)
                .buttonStyle(.plain)
            }
            .frame(maxWidth: 620, alignment: .trailing)
        }
    }

    private var assistantTurn: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                let modelTint = theme.tint(forModel: message.model ?? "")
                ZStack {
                    Circle()
                        .fill(modelTint.opacity(0.16))
                        .frame(width: 24, height: 24)
                    TriforceEmblem(size: 11, color: modelTint)
                }
                Text(message.model ?? "Assistant")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(theme.textPrimary)
                if let ms = message.durationMs {
                    Text(String(format: "%.2fs", Double(ms) / 1000.0))
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(theme.textMuted)
                }
                Spacer()
                Button {
                    copyContent()
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                        Text(copied ? "Copied" : "Copy")
                    }
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(copied ? theme.success : theme.textSecondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2.5)
                    .background(theme.surface, in: Capsule())
                }
                .opacity(isHovering || copied ? 1.0 : 0.55)
                .buttonStyle(.plain)
            }

            if let thinking = message.thinking, !thinking.isEmpty {
                ReasoningDisclosureBlock(text: thinking, defaultExpanded: false)
                    .padding(.leading, 32)
            }

            if !message.content.isEmpty {
                MarkdownMessageView(markdown: message.content)
                    .padding(.leading, 32)
            }
        }
        .padding(.vertical, 4)
    }

    private var toolCard: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Button {
                    withAnimation(.easeInOut(duration: 0.14)) {
                        toolExpanded.toggle()
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: toolExpanded ? "chevron.down" : "chevron.right")
                            .font(.system(size: 9.5, weight: .semibold))
                            .foregroundStyle(theme.textMuted)
                        Image(systemName: "wrench.and.screwdriver.fill")
                            .font(.system(size: 11))
                            .foregroundStyle(theme.navi)
                        Text(message.toolName ?? "Tool")
                            .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                            .foregroundStyle(theme.textPrimary)
                        if let srv = message.toolServer, !srv.isEmpty {
                            StudioBadge(text: srv, color: theme.navi)
                        }
                        if !toolExpanded {
                            let preview = (message.toolArguments?.isEmpty == false ? message.toolArguments : message.content) ?? ""
                            Text(preview.replacingOccurrences(of: "\n", with: " "))
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(theme.textMuted)
                                .lineLimit(1)
                                .truncationMode(.tail)
                        }
                        Spacer()
                    }
                }
                .buttonStyle(.plain)

                Button {
                    copyContent()
                } label: {
                    Image(systemName: copied ? "checkmark" : "doc.on.doc")
                        .font(.system(size: 10))
                        .foregroundStyle(copied ? theme.success : theme.textMuted)
                }
                .buttonStyle(.plain)
                .help("Copy tool output")
            }

            if toolExpanded {
                if let args = message.toolArguments, !args.isEmpty {
                    Text(args)
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(theme.textSecondary)
                        .textSelection(.enabled)
                        .padding(8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 7))
                }
                if !message.content.isEmpty {
                    ScrollView {
                        Text(message.content)
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(theme.textMuted)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 200)
                    .padding(8)
                    .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 7))
                }
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 9))
        .overlay(RoundedRectangle(cornerRadius: 9).stroke(theme.border, lineWidth: 1))
    }

    private var systemNotice: some View {
        HStack(spacing: 8) {
            Image(systemName: "info.circle")
                .font(.system(size: 12))
                .foregroundStyle(theme.warning)
            Text(message.content)
                .font(.system(size: 12))
                .foregroundStyle(theme.textSecondary)
                .textSelection(.enabled)
            Spacer()
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .background(theme.warning.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(theme.warning.opacity(0.22), lineWidth: 1))
    }

    private func copyContent() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(message.content, forType: .string)
        copied = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
            copied = false
        }
    }
}

private struct ReasoningDisclosureBlock: View {
    let text: String
    @State private var expanded: Bool
    @State private var copied = false

    @Environment(\.studioTheme) private var theme

    init(text: String, defaultExpanded: Bool) {
        self.text = text
        _expanded = State(initialValue: defaultExpanded)
    }

    private var previewLine: String {
        text.replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Button {
                    withAnimation(.easeInOut(duration: 0.14)) {
                        expanded.toggle()
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: expanded ? "chevron.down" : "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                        Image(systemName: "brain.head.profile")
                            .font(.system(size: 11))
                        Text("Thinking · \(max(1, text.split(whereSeparator: \.isWhitespace).count)) words")
                            .font(.system(size: 11, weight: .medium))
                        if !expanded && !previewLine.isEmpty {
                            Text("— \(previewLine)")
                                .font(.system(size: 10.5))
                                .foregroundStyle(theme.textMuted)
                                .lineLimit(1)
                                .truncationMode(.tail)
                        }
                        Spacer()
                    }
                }
                .buttonStyle(.plain)

                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(text, forType: .string)
                    copied = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) { copied = false }
                } label: {
                    Image(systemName: copied ? "checkmark" : "doc.on.doc")
                        .font(.system(size: 10))
                        .foregroundStyle(copied ? theme.success : theme.textMuted)
                }
                .buttonStyle(.plain)
                .help("Copy thinking trace")
            }
            .foregroundStyle(theme.textSecondary)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(theme.surface, in: RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(theme.border, lineWidth: 1))

            if expanded {
                HStack(alignment: .top, spacing: 10) {
                    RoundedRectangle(cornerRadius: 1.5)
                        .fill(theme.veran.opacity(0.65))
                        .frame(width: 2.5)
                    Text(text)
                        .font(.system(size: 11.5, design: .monospaced))
                        .lineSpacing(3)
                        .foregroundStyle(theme.textSecondary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.leading, 6)
                .padding(.vertical, 4)
            }
        }
    }
}

private struct SubagentLaneCard: View {
    let run: ZRSubagentRun
    @Environment(\.studioTheme) private var theme
    @State private var showThinking = false

    var body: some View {
        let tint = theme.tint(forModel: run.name)
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                if !run.isDone {
                    ProgressView().controlSize(.mini)
                } else if run.error != nil {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(theme.danger)
                } else {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(theme.success)
                }
                Text(run.name)
                    .font(.system(size: 12, weight: .bold))
                    .foregroundStyle(tint)
                Spacer()
                StudioBadge(text: "d\(run.depth)", color: tint)
            }

            Text(run.model)
                .font(.system(size: 10.5, design: .monospaced))
                .foregroundStyle(theme.textMuted)

            if let tool = run.activeToolName, !tool.isEmpty {
                Text("Running: \(tool)")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(theme.navi)
            }

            if !run.thinking.isEmpty {
                DisclosureGroup("Reasoning (\(run.thinking.count)c)", isExpanded: $showThinking) {
                    ScrollView {
                        Text(run.thinking)
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(theme.textSecondary)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 60)
                }
                .font(.system(size: 10.5, weight: .medium))
                .foregroundStyle(theme.textSecondary)
            }

            if !run.content.isEmpty {
                ScrollView {
                    Text(run.content)
                        .font(.system(size: 11.5))
                        .foregroundStyle(theme.textPrimary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 74)
            }

            HStack {
                Text("\(run.toolCalls) tools")
                Spacer()
                Text("\(run.completionTokens) tok")
            }
            .font(.system(size: 10.5, design: .monospaced))
            .foregroundStyle(theme.textMuted)
        }
        .padding(10)
        .frame(width: 280, alignment: .leading)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
        .overlay(
            RoundedRectangle(cornerRadius: 10)
                .stroke(tint.opacity(0.32), lineWidth: 1)
        )
    }
}
