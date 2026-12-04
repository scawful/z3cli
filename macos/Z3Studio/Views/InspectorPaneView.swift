import SwiftUI
import ZeldaRemoteCore

struct InspectorPaneView: View {
    @ObservedObject var backendStore: BackendStore

    var body: some View {
        List {
            if let profile = backendStore.activeProfile {
                Section("Active Harness") {
                    LabeledContent("Profile", value: profile.name)
                    LabeledContent("Transport", value: profile.kind.displayName)
                    if !profile.endpointURL.isEmpty {
                        LabeledContent("Endpoint", value: profile.endpointURL)
                    }
                    if !profile.modelName.isEmpty {
                        LabeledContent("Target Model", value: profile.modelName)
                    }
                }
            }

            if let cfg = backendStore.config {
                Section("Runtime State") {
                    LabeledContent("Backend", value: cfg.backend)
                    LabeledContent("Active Model", value: cfg.activeModel)
                    LabeledContent("Mode", value: cfg.mode)
                    if let orch = cfg.orchestratorModel, !orch.isEmpty {
                        LabeledContent("Orchestrator", value: orch)
                    }
                    if let node = cfg.llamacppNode, !node.isEmpty {
                        LabeledContent("llama.cpp Node", value: node)
                    }
                    LabeledContent("Workspace", value: cfg.workspace)
                    LabeledContent("ROM", value: cfg.romPath)
                }

                Section("Telemetry") {
                    LabeledContent("Prompt Tokens", value: "\(backendStore.promptTokens)")
                    LabeledContent("Completion Tokens", value: "\(backendStore.completionTokens)")
                    if let tokS = backendStore.lastTurnTokensPerSec {
                        LabeledContent("Last Turn Speed", value: String(format: "%.1f tok/s", tokS))
                    }
                    if let ms = backendStore.lastTurnDurationMs {
                        LabeledContent("Last Turn Wall", value: String(format: "%.2fs", Double(ms) / 1000.0))
                    }
                }

                Section("MCP & Tools (\(cfg.toolCount))") {
                    LabeledContent("Tools Enabled", value: cfg.toolsEnabled ? "Yes" : "No")
                    LabeledContent("Write Tools", value: (cfg.toolsWrite ?? false) ? "Yes" : "Read-only")
                    if cfg.servers.isEmpty {
                        Text("No MCP servers connected")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else {
                        ForEach(cfg.servers, id: \.self) { srv in
                            Label(srv, systemImage: "server.rack")
                                .font(.caption.monospaced())
                        }
                    }
                }

                if !cfg.warnings.isEmpty {
                    Section("Warnings") {
                        ForEach(cfg.warnings, id: \.self) { warn in
                            Text(warn)
                                .font(.caption)
                                .foregroundStyle(.orange)
                        }
                    }
                }
            } else {
                Section("Runtime") {
                    Text("Connect a harness to inspect workspace, ROM, MCP servers, and token telemetry.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            if !backendStore.toolEvents.isEmpty {
                Section("Recent Tools (\(backendStore.toolEvents.count))") {
                    ForEach(backendStore.toolEvents.suffix(8).reversed()) { ev in
                        VStack(alignment: .leading, spacing: 2) {
                            HStack {
                                Text(ev.name)
                                    .font(.caption.monospaced().weight(.semibold))
                                Spacer()
                                Text(ev.finishedAt == nil ? "running" : "done")
                                    .font(.caption2)
                                    .foregroundStyle(ev.finishedAt == nil ? .blue : .green)
                            }
                            if !ev.server.isEmpty {
                                Text(ev.server)
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }

            Section("Actions") {
                Button("Refresh /status") {
                    Task { _ = try? await backendStore.fetchStatusRPC() }
                }
                .disabled(backendStore.connectionState != "ready" && backendStore.connectionState != "connected")

                Button("Reset Session") {
                    Task { try? await backendStore.newSession() }
                }
                .disabled(backendStore.connectionState != "ready" && backendStore.connectionState != "connected")
            }
        }
    }
}
