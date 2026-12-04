import SwiftUI
import ZeldaRemoteCore

struct InspectorPaneView: View {
    @ObservedObject var backendStore: BackendStore
    @ObservedObject var localServer: LocalQwenServerManager

    @Environment(\.studioTheme) private var theme

    private var isConnected: Bool {
        backendStore.connectionState == "ready" || backendStore.connectionState == "connected"
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                inspectorCard(title: "M5 Local Server (:8080)") {
                    row("State", value: localServer.state.label)
                    row("Alias", value: localServer.modelAlias, mono: true)
                    if !localServer.lastLogLine.isEmpty {
                        Text(localServer.lastLogLine)
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(theme.textMuted)
                            .lineLimit(2)
                    }
                }

                if let profile = backendStore.activeProfile {
                    inspectorCard(title: "Active Harness") {
                        row("Profile", value: profile.name)
                        row("Transport", value: profile.kind.displayName)
                        if !profile.endpointURL.isEmpty {
                            row("Endpoint", value: profile.endpointURL, mono: true)
                        }
                        if !profile.modelName.isEmpty {
                            row("Target Model", value: profile.modelName, mono: true)
                        }
                    }
                }

                if let cfg = backendStore.config {
                    inspectorCard(title: "Runtime Environment") {
                        row("Backend", value: cfg.backend, mono: true)
                        row("Active Model", value: cfg.activeModel, mono: true)
                        row("Mode", value: cfg.mode)
                        if let orch = cfg.orchestratorModel, !orch.isEmpty {
                            row("Orchestrator", value: orch, mono: true)
                        }
                        if let node = cfg.llamacppNode, !node.isEmpty {
                            row("llama.cpp Node", value: node, mono: true)
                        }
                        if !cfg.workspace.isEmpty {
                            row("Workspace", value: shortenHome(cfg.workspace), mono: true)
                        }
                        if !cfg.romPath.isEmpty {
                            row("ROM", value: shortenHome(cfg.romPath), mono: true)
                        }
                    }

                    inspectorCard(title: "Turn Telemetry") {
                        row("Prompt Tokens", value: "\(backendStore.promptTokens)", mono: true)
                        row("Completion Tokens", value: "\(backendStore.completionTokens)", mono: true)
                        if let tokS = backendStore.lastTurnTokensPerSec {
                            row("Speed", value: String(format: "%.1f tok/s", tokS), mono: true)
                        }
                        if let ms = backendStore.lastTurnDurationMs {
                            row("Wall Time", value: String(format: "%.2fs", Double(ms) / 1000.0), mono: true)
                        }
                    }

                    inspectorCard(title: "MCP Servers (\(cfg.toolCount) Tools)") {
                        row("Tools", value: cfg.toolsEnabled ? "Enabled" : "Disabled")
                        row("Writes", value: (cfg.toolsWrite ?? false) ? "Allowed" : "Read-Only")
                        if cfg.servers.isEmpty {
                            Text("No MCP servers connected")
                                .font(.caption)
                                .foregroundStyle(theme.textMuted)
                        } else {
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(cfg.servers, id: \.self) { srv in
                                    HStack(spacing: 6) {
                                        Circle().fill(theme.farore).frame(width: 6, height: 6)
                                        Text(srv)
                                            .font(.system(size: 11.5, design: .monospaced))
                                            .foregroundStyle(theme.textPrimary)
                                    }
                                }
                            }
                            .padding(.top, 2)
                        }
                    }

                    if !cfg.warnings.isEmpty {
                        inspectorCard(title: "Startup Warnings") {
                            ForEach(cfg.warnings, id: \.self) { warn in
                                Text(warn)
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(theme.warning)
                                    .textSelection(.enabled)
                            }
                        }
                    }
                } else {
                    inspectorCard(title: "Runtime Environment") {
                        Text("Connect any harness profile from the sidebar to inspect ROM paths, MCP servers, and token speed.")
                            .font(.caption)
                            .foregroundStyle(theme.textSecondary)
                    }
                }

                if !backendStore.toolEvents.isEmpty {
                    inspectorCard(title: "Recent Tool Calls (\(backendStore.toolEvents.count))") {
                        ForEach(backendStore.toolEvents.suffix(6).reversed()) { ev in
                            HStack {
                                Text(ev.name)
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundStyle(theme.textPrimary)
                                Spacer()
                                StudioBadge(
                                    text: ev.finishedAt == nil ? "running" : "ok",
                                    color: ev.finishedAt == nil ? theme.navi : theme.success
                                )
                            }
                        }
                    }
                }

                HStack(spacing: 8) {
                    Button {
                        Task { _ = try? await backendStore.fetchStatusRPC() }
                    } label: {
                        Label("Refresh", systemImage: "arrow.clockwise")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!isConnected)

                    Button {
                        Task { try? await backendStore.newSession() }
                    } label: {
                        Label("Reset", systemImage: "trash")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!isConnected)
                }
            }
            .padding(14)
        }
        .background(theme.sidebar)
    }

    private func inspectorCard<Content: View>(
        title: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title.uppercased())
                .font(.system(size: 10, weight: .bold, design: .rounded))
                .foregroundStyle(theme.textMuted)
            VStack(alignment: .leading, spacing: 6) {
                content()
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(theme.surface, in: RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(theme.border, lineWidth: 1))
        }
    }

    private func row(_ label: String, value: String, mono: Bool = false) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label)
                .font(.system(size: 11.5))
                .foregroundStyle(theme.textSecondary)
            Spacer(minLength: 8)
            Text(value)
                .font(mono ? .system(size: 11.5, design: .monospaced) : .system(size: 11.5, weight: .medium))
                .foregroundStyle(theme.textPrimary)
                .multilineTextAlignment(.trailing)
                .textSelection(.enabled)
        }
    }

    private func shortenHome(_ path: String) -> String {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        if path.hasPrefix(home) {
            return "~" + String(path.dropFirst(home.count))
        }
        return path
    }
}
