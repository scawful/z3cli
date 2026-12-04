import SwiftUI
import ZeldaRemoteCore

struct HarnessProfileEditorSheet: View {
    let isNew: Bool
    let onSave: (HarnessProfile) -> Void
    let onCancel: () -> Void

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
        NavigationStack {
            Form {
                Section("Identity") {
                    TextField("Name", text: $profile.name)
                    TextField("Notes", text: $profile.notes, axis: .vertical)
                        .lineLimit(2 ... 4)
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
                            Text("Arguments (one flag/value per line)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            TextEditor(text: $argumentsText)
                                .font(.system(.caption, design: .monospaced))
                                .frame(height: 110)
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Environment (KEY=VALUE per line)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            TextEditor(text: $environmentText)
                                .font(.system(.caption, design: .monospaced))
                                .frame(height: 70)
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
            .frame(width: 580, height: profile.kind.usesSubprocess ? 620 : 420)
            .navigationTitle(isNew ? "New Harness Profile" : "Edit Harness Profile")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        onCancel()
                        dismiss()
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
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
                    .disabled(profile.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
    }
}
