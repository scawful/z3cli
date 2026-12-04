import SwiftUI
import ZeldaRemoteCore

struct HarnessProfileEditorSheet: View {
    let isNew: Bool
    let onSave: (HarnessProfile) -> Void
    let onCancel: () -> Void

    @Environment(\.studioTheme) private var theme
    @State private var profile: HarnessProfile
    @State private var argumentsText: String
    @State private var environmentText: String
    @Environment(\.dismiss) private var dismiss

    init(
        profile: HarnessProfile,
        isNew: Bool,
        onSave: @escaping (HarnessProfile) -> Void,
        onCancel: @escaping () -> Void
    ) {
        self.isNew = isNew
        self.onSave = onSave
        self.onCancel = onCancel
        _profile = State(initialValue: profile)
        _argumentsText = State(initialValue: profile.arguments.joined(separator: "\n"))
        let envLines = profile.environment.keys.sorted().map { "\($0)=\(profile.environment[$0] ?? "")" }
        _environmentText = State(initialValue: envLines.joined(separator: "\n"))
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                TriforceEmblem(size: 16, color: theme.primary)
                Text(isNew ? "New Harness Profile" : "Edit Harness Profile")
                    .font(.system(size: 15, weight: .bold, design: .rounded))
                    .foregroundStyle(theme.textPrimary)
                Spacer()
                Menu("Templates") {
                    Button("z3cli Worktree (stdio)") {
                        applyTemplate(.z3cliStdio)
                    }
                    Button("Direct OpenAI SSE") {
                        applyTemplate(.openAICompatibleHTTP)
                    }
                    Button("Custom JSON-RPC Binary") {
                        applyTemplate(.customJSONRPCStdio)
                    }
                    Button("WebSocket Bridge") {
                        applyTemplate(.webSocketBridge)
                    }
                }
                .controlSize(.small)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 12)
            .background(theme.sidebar)

            Divider().overlay(theme.border)

            Form {
                Section("Identity") {
                    TextField("Name", text: $profile.name)
                    TextField("Notes", text: $profile.notes, axis: .vertical)
                        .lineLimit(2 ... 3)
                    Picker("Transport", selection: $profile.kind) {
                        ForEach(HarnessTransportKind.allCases) { kind in
                            Text(kind.displayName).tag(kind)
                        }
                    }
                }

                if profile.kind.usesSubprocess {
                    Section("Stdio Subprocess") {
                        TextField("Executable Path", text: $profile.executablePath)
                            .font(.system(.body, design: .monospaced))
                        TextField("Working Directory", text: $profile.workingDirectory)
                            .font(.system(.body, design: .monospaced))
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Arguments (one flag or value per line)")
                                .font(.caption)
                                .foregroundStyle(theme.textSecondary)
                            TextEditor(text: $argumentsText)
                                .font(.system(.caption, design: .monospaced))
                                .frame(height: 110)
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Environment (KEY=VALUE per line)")
                                .font(.caption)
                                .foregroundStyle(theme.textSecondary)
                            TextEditor(text: $environmentText)
                                .font(.system(.caption, design: .monospaced))
                                .frame(height: 68)
                        }
                    }
                }

                Section("Model & Endpoint (used for Evals & HTTP/WS)") {
                    TextField("Endpoint URL", text: $profile.endpointURL)
                        .font(.system(.body, design: .monospaced))
                    TextField("Model Name", text: $profile.modelName)
                        .font(.system(.body, design: .monospaced))
                    SecureField("API Key / Bearer Token (optional)", text: $profile.apiKey)
                }
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .background(theme.canvas)

            Divider().overlay(theme.border)

            HStack {
                Spacer()
                Button("Cancel") {
                    onCancel()
                    dismiss()
                }
                Button("Save Harness") {
                    saveProfile()
                }
                .buttonStyle(.borderedProminent)
                .tint(theme.primary)
                .foregroundStyle(Color.black)
                .disabled(profile.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 12)
            .background(theme.sidebar)
        }
        .frame(width: 600, height: profile.kind.usesSubprocess ? 640 : 440)
    }

    private func applyTemplate(_ kind: HarnessTransportKind) {
        profile.kind = kind
        switch kind {
        case .z3cliStdio:
            profile.executablePath = StudioPaths.pythonExecutable
            argumentsText = ["-m", "z3cli", "--serve", "--backend", "llamacpp", "--llamacpp-node", "qwen4-mac-local", "--mode", "orchestrator", "--tools", "--no-auto-start-server", "--no-auto-load"].joined(separator: "\n")
            profile.workingDirectory = StudioPaths.repoRoot
            profile.endpointURL = "http://127.0.0.1:8080/v1"
            profile.modelName = "qwen4-35b-a3b-mac"
        case .customJSONRPCStdio:
            profile.executablePath = "/usr/bin/env"
            argumentsText = ["python3", "my_harness.py", "--serve"].joined(separator: "\n")
            profile.workingDirectory = (StudioPaths.homeDirectory as NSString).appendingPathComponent("src")
        case .openAICompatibleHTTP:
            profile.endpointURL = "http://127.0.0.1:8080/v1"
            profile.modelName = "qwen4-35b-a3b-mac"
        case .webSocketBridge:
            profile.endpointURL = "ws://127.0.0.1:8765"
            profile.modelName = "oracle-orchestrator"
        }
    }

    private func saveProfile() {
        var updated = profile
        updated.arguments = argumentsText
            .split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        var parsedEnv: [String: String] = [:]
        for rawLine in environmentText.split(whereSeparator: \.isNewline) {
            let line = String(rawLine).trimmingCharacters(in: .whitespaces)
            if let eqIdx = line.firstIndex(of: "=") {
                let k = String(line[..<eqIdx]).trimmingCharacters(in: .whitespaces)
                let v = String(line[line.index(after: eqIdx)...]).trimmingCharacters(in: .whitespaces)
                if !k.isEmpty {
                    parsedEnv[k] = v
                }
            }
        }
        updated.environment = parsedEnv
        onSave(updated)
        dismiss()
    }
}
