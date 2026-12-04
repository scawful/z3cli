import SwiftUI
import ZeldaRemoteCore

struct ChatWorkspaceView: View {
    @ObservedObject var profileStore: HarnessProfileStore
    @ObservedObject var backendStore: BackendStore

    @State private var input = ""
    @State private var modelOverride = ""
    @State private var showSubagents = true

    private let modes = ["manual", "adaptive", "orchestrator", "trace", "debug", "author"]

    var body: some View {
        VStack(spacing: 0) {
            if let err = backendStore.error, !err.isEmpty {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundStyle(.orange)
                    Text(err)
                        .font(.caption)
                        .textSelection(.enabled)
                    Spacer()
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .background(.orange.opacity(0.12))
                Divider()
            }

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                        if backendStore.messages.isEmpty && !backendStore.isStreaming {
                            emptyBanner
                        }
                        ForEach(backendStore.messages) { msg in
                            MessageCardView(message: msg)
                        }
                        if backendStore.isStreaming || !backendStore.streamingContent.isEmpty || !backendStore.streamingThinking.isEmpty {
                            streamingCard
                                .id("streaming-card")
                        }
                        Color.clear.frame(height: 1).id("bottom-anchor")
                    }
                    .padding(14)
                }
                .onChange(of: backendStore.messages.count) { _, _ in
                    proxy.scrollTo("bottom-anchor", anchor: .bottom)
                }
                .onChange(of: backendStore.streamingContent) { _, _ in
                    proxy.scrollTo("bottom-anchor", anchor: .bottom)
                }
            }

            if !backendStore.subagentRuns.isEmpty {
                Divider()
                subagentLanePanel
            }

            Divider()
            composerPanel
        }
    }

    private var emptyBanner: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Z3Studio Harness Workspace")
                .font(.title3.weight(.semibold))
            Text("Connect any built-in or custom harness in the sidebar, send prompts here, or switch to the Eval Runner tab to benchmark across backends.")
                .font(.callout)
                .foregroundStyle(.secondary)
            if let selected = profileStore.selectedProfile,
               backendStore.connectionState != "ready" && backendStore.connectionState != "connected"
            {
                Button("Connect \(selected.name)") {
                    Task { await backendStore.connect(profile: selected) }
                }
                .buttonStyle(.borderedProminent)
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
    }

    private var streamingCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                ProgressView()
                    .controlSize(.small)
                Text("ASSISTANT (STREAMING)")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.secondary)
                if let tool = backendStore.activeToolName {
                    let elapsed = backendStore.activeToolStartedAt.map { Int(Date().timeIntervalSince($0)) } ?? 0
                    Text("Tool: \(tool) (\(elapsed)s)")
                        .font(.caption.monospaced())
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(.blue.opacity(0.15), in: Capsule())
                }
            }

            if !backendStore.streamingThinking.isEmpty {
                DisclosureGroup("Thinking (\(backendStore.streamingThinking.count) chars)") {
                    Text(backendStore.streamingThinking)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .font(.caption.weight(.medium))
            }

            if !backendStore.streamingContent.isEmpty {
                Text(backendStore.streamingContent)
                    .font(.body)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.accentColor.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
    }

    private var subagentLanePanel: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                showSubagents.toggle()
            } label: {
                HStack {
                    Image(systemName: showSubagents ? "chevron.down" : "chevron.right")
                    Label("Specialist Subagents (\(backendStore.subagentRuns.count))", systemImage: "cpu")
                        .font(.caption.weight(.semibold))
                    Spacer()
                }
            }
            .buttonStyle(.plain)
            .padding(.horizontal, 12)
            .padding(.top, 6)

            if showSubagents {
                ScrollView(.horizontal, showsIndicators: true) {
                    HStack(alignment: .top, spacing: 10) {
                        ForEach(backendStore.subagentRuns) { run in
                            SubagentRunCard(run: run)
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.bottom, 8)
                }
                .frame(maxHeight: 190)
            }
        }
        .background(.secondary.opacity(0.05))
    }

    private var composerPanel: some View {
        VStack(spacing: 8) {
            HStack(spacing: 8) {
                Menu {
                    ForEach(modes, id: \.self) { m in
                        Button(m) {
                            Task { try? await backendStore.switchMode(m) }
                        }
                    }
                } label: {
                    Label("Mode: \(backendStore.config?.mode ?? "auto")", systemImage: "slider.horizontal.3")
                        .font(.caption)
                }
                .menuStyle(.borderlessButton)

                if let cfg = backendStore.config, !cfg.models.isEmpty {
                    Menu {
                        Button("Auto (Active)") { modelOverride = "" }
                        Divider()
                        ForEach(cfg.models) { m in
                            Button("\(m.name) (\(m.role))") {
                                modelOverride = m.name
                                if cfg.backend == "studio" {
                                    Task { try? await backendStore.switchModel(m.name) }
                                }
                            }
                        }
                    } label: {
                        Label(
                            modelOverride.isEmpty ? "Model: \(cfg.activeModel)" : "Override: \(modelOverride)",
                            systemImage: "sparkles"
                        )
                        .font(.caption)
                    }
                    .menuStyle(.borderlessButton)
                }

                Menu {
                    ForEach(ZeldaWorkflows.presets) { preset in
                        Button(preset.title) {
                            input = preset.prompt
                        }
                    }
                } label: {
                    Label("Presets", systemImage: "book")
                        .font(.caption)
                }
                .menuStyle(.borderlessButton)

                Spacer()

                Button("New Chat") {
                    Task { try? await backendStore.newSession() }
                }
                .controlSize(.small)
                .buttonStyle(.borderless)
            }

            HStack(alignment: .bottom, spacing: 8) {
                TextEditor(text: $input)
                    .font(.body)
                    .frame(minHeight: 54, maxHeight: 120)
                    .padding(6)
                    .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
                    .overlay(
                        RoundedRectangle(cornerRadius: 8)
                            .stroke(Color.secondary.opacity(0.25), lineWidth: 1)
                    )

                VStack(spacing: 6) {
                    if backendStore.isStreaming {
                        Button("Stop") {
                            Task { try? await backendStore.cancelStream() }
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.red)
                    } else {
                        Button("Send") {
                            Task { await sendChat() }
                        }
                        .buttonStyle(.borderedProminent)
                        .keyboardShortcut(.return, modifiers: .command)
                        .disabled(
                            input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                            || (backendStore.connectionState != "ready" && backendStore.connectionState != "connected")
                        )
                    }
                }
            }
        }
        .padding(12)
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

    private func splitSlashCommand(_ line: String) -> (cmd: String, args: [String])? {
        let tokens = line.split(whereSeparator: \.isWhitespace).map(String.init)
        guard let first = tokens.first, first.hasPrefix("/") else { return nil }
        return (first, Array(tokens.dropFirst()))
    }
}

private struct MessageCardView: View {
    let message: ZRMessage
    @State private var showThinking = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Text(message.role.uppercased())
                    .font(.caption2.weight(.bold))
                    .foregroundStyle(roleColor)
                if let model = message.model, !model.isEmpty {
                    Text(model)
                        .font(.caption2.monospaced())
                        .foregroundStyle(.secondary)
                }
                if let tool = message.toolName, !tool.isEmpty {
                    Text("· \(tool)")
                        .font(.caption2.monospaced())
                        .foregroundStyle(.blue)
                }
                if let ms = message.durationMs {
                    Text(String(format: "%.2fs", Double(ms) / 1000.0))
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(message.content, forType: .string)
                } label: {
                    Image(systemName: "doc.on.doc")
                        .font(.caption2)
                }
                .buttonStyle(.plain)
                .foregroundStyle(.secondary)
            }

            if let thinking = message.thinking, !thinking.isEmpty {
                DisclosureGroup("Thinking (\(thinking.count) chars)", isExpanded: $showThinking) {
                    Text(thinking)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .font(.caption.weight(.medium))
            }

            if let args = message.toolArguments, !args.isEmpty {
                Text(args)
                    .font(.system(.caption, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(4)
                    .textSelection(.enabled)
            }

            if !message.content.isEmpty {
                Text(message.content)
                    .font(.body)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(cardBackground, in: RoundedRectangle(cornerRadius: 10))
    }

    private var roleColor: Color {
        switch message.role {
        case "user": return .accentColor
        case "assistant": return .green
        case "tool": return .blue
        default: return .orange
        }
    }

    private var cardBackground: Color {
        switch message.role {
        case "user": return Color.accentColor.opacity(0.09)
        case "tool": return Color.blue.opacity(0.06)
        case "system": return Color.orange.opacity(0.07)
        default: return Color.secondary.opacity(0.10)
        }
    }
}

private struct SubagentRunCard: View {
    let run: ZRSubagentRun
    @State private var showThinking = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                if !run.isDone {
                    ProgressView().controlSize(.mini)
                } else if run.error != nil {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(.red)
                } else {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                }
                Text(run.name)
                    .font(.caption.weight(.semibold))
                Spacer()
                Text("d\(run.depth)")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
            }

            Text(run.model)
                .font(.caption2.monospaced())
                .foregroundStyle(.secondary)

            if let tool = run.activeToolName, !tool.isEmpty {
                Text("Running: \(tool)")
                    .font(.caption2.monospaced())
                    .foregroundStyle(.blue)
            }

            if !run.thinking.isEmpty {
                DisclosureGroup("Thinking (\(run.thinking.count)c)", isExpanded: $showThinking) {
                    ScrollView {
                        Text(run.thinking)
                            .font(.system(.caption2, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 64)
                }
                .font(.caption2)
            }

            if !run.content.isEmpty {
                ScrollView {
                    Text(run.content)
                        .font(.caption)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 80)
            }

            HStack {
                Text("tools: \(run.toolCalls)")
                Spacer()
                Text("\(run.completionTokens) tok")
            }
            .font(.caption2.monospacedDigit())
            .foregroundStyle(.secondary)
        }
        .padding(9)
        .frame(width: 280, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .stroke(Color.secondary.opacity(0.2), lineWidth: 1)
        )
    }
}
