import SwiftUI
import ZeldaRemoteCore

enum WorkspaceSection: String, CaseIterable, Identifiable {
    case chat
    case evals
    case logs

    var id: String { rawValue }

    var title: String {
        switch self {
        case .chat: return "Chat & Subagents"
        case .evals: return "Eval Runner"
        case .logs: return "Stderr & Logs"
        }
    }

    var systemImage: String {
        switch self {
        case .chat: return "bubble.left.and.text.bubble.right"
        case .evals: return "checkmark.seal"
        case .logs: return "terminal"
        }
    }
}

struct MainWorkspaceView: View {
    @ObservedObject var profileStore: HarnessProfileStore
    @ObservedObject var backendStore: BackendStore
    @ObservedObject var evalStore: EvalRunnerStore
    @Binding var selectedSection: WorkspaceSection
    @Binding var showInspector: Bool

    @State private var editingProfile: HarnessProfile?
    @State private var isCreatingProfile = false

    var body: some View {
        NavigationSplitView {
            sidebarContent
                .navigationSplitViewColumnWidth(min: 250, ideal: 280, max: 340)
        } detail: {
            detailContent
        }
        .inspector(isPresented: $showInspector) {
            InspectorPaneView(backendStore: backendStore)
                .inspectorColumnWidth(min: 260, ideal: 300, max: 380)
        }
        .sheet(item: $editingProfile) { profile in
            HarnessProfileEditorSheet(
                profile: profile,
                isNew: isCreatingProfile
            ) { saved in
                profileStore.upsert(saved)
                isCreatingProfile = false
                if backendStore.activeProfile?.id == saved.id {
                    Task { await backendStore.connect(profile: saved) }
                }
            } onCancel: {
                isCreatingProfile = false
            }
        }
        .sheet(isPresented: Binding(
            get: { backendStore.pendingPermission != nil },
            set: { presented in
                if !presented, backendStore.pendingPermission != nil {
                    Task { try? await backendStore.denyTool() }
                }
            }
        )) {
            if let perm = backendStore.pendingPermission {
                PermissionApprovalSheet(permission: perm, store: backendStore)
            }
        }
        .sheet(isPresented: Binding(
            get: { backendStore.pendingReview != nil },
            set: { presented in
                if !presented, backendStore.pendingReview != nil {
                    Task { try? await backendStore.rejectReview() }
                }
            }
        )) {
            if let review = backendStore.pendingReview {
                WriteReviewSheet(review: review, store: backendStore)
            }
        }
        .toolbar {
            ToolbarItemGroup(placement: .navigation) {
                statusPill
            }
            ToolbarItemGroup(placement: .primaryAction) {
                if let selected = profileStore.selectedProfile {
                    if backendStore.connectionState == "ready" || backendStore.connectionState == "connected" || backendStore.connectionState == "connecting" {
                        Button {
                            Task { await backendStore.restartActiveHarness() }
                        } label: {
                            Label("Restart", systemImage: "arrow.clockwise")
                        }
                        .help("Restart active harness")

                        Button {
                            backendStore.disconnect()
                        } label: {
                            Label("Disconnect", systemImage: "eject")
                        }
                        .help("Disconnect harness")
                    } else {
                        Button {
                            Task { await backendStore.connect(profile: selected) }
                        } label: {
                            Label("Connect", systemImage: "bolt.fill")
                        }
                        .buttonStyle(.borderedProminent)
                    }
                }

                Button {
                    showInspector.toggle()
                } label: {
                    Label("Inspector", systemImage: "sidebar.right")
                }
            }
        }
    }

    private var sidebarContent: some View {
        List {
            Section("Workspace") {
                ForEach(WorkspaceSection.allCases) { section in
                    Button {
                        selectedSection = section
                    } label: {
                        HStack {
                            Label(section.title, systemImage: section.systemImage)
                            Spacer()
                            if section == .logs && !backendStore.stderrLog.isEmpty {
                                Text("\(backendStore.stderrLog.count)")
                                    .font(.caption2.monospacedDigit())
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(.secondary.opacity(0.2), in: Capsule())
                            }
                        }
                        .padding(.vertical, 3)
                        .padding(.horizontal, 6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            selectedSection == section ? Color.accentColor.opacity(0.16) : Color.clear,
                            in: RoundedRectangle(cornerRadius: 6)
                        )
                    }
                    .buttonStyle(.plain)
                }
            }

            Section("Harness Profiles") {
                ForEach(profileStore.profiles) { profile in
                    harnessRow(profile)
                }

                HStack(spacing: 8) {
                    Button {
                        isCreatingProfile = true
                        editingProfile = HarnessProfile(
                            name: "New Harness Profile",
                            kind: .customJSONRPCStdio,
                            executablePath: "/Users/scawful/src/hobby/z3cli/venv/bin/python",
                            arguments: ["-m", "z3cli", "--serve", "--no-auto-start-server"],
                            workingDirectory: "/Users/scawful/src/hobby/z3cli",
                            endpointURL: "http://127.0.0.1:8080/v1",
                            modelName: "qwen4-35b-a3b-mac"
                        )
                    } label: {
                        Label("Add Profile", systemImage: "plus")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)

                    Button("Reset Defaults") {
                        profileStore.resetBuiltIns()
                    }
                    .buttonStyle(.borderless)
                    .controlSize(.small)
                    .foregroundStyle(.secondary)
                }
                .padding(.top, 4)
            }
        }
        .listStyle(.sidebar)
    }

    private func harnessRow(_ profile: HarnessProfile) -> some View {
        let isSelected = profileStore.selectedProfileID == profile.id
        let isActive = backendStore.activeProfile?.id == profile.id
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Circle()
                    .fill(statusColor(isActive: isActive))
                    .frame(width: 8, height: 8)
                Text(profile.name)
                    .font(.subheadline.weight(isSelected ? .semibold : .regular))
                    .lineLimit(2)
                Spacer()
            }
            HStack(spacing: 6) {
                Text(profile.kind.displayName)
                    .font(.caption2)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1)
                    .background(.secondary.opacity(0.15), in: RoundedRectangle(cornerRadius: 4))
                if !profile.modelName.isEmpty {
                    Text(profile.modelName)
                        .font(.caption2.monospaced())
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }
        }
        .padding(.vertical, 4)
        .padding(.horizontal, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            isSelected ? Color.accentColor.opacity(0.14) : Color.clear,
            in: RoundedRectangle(cornerRadius: 6)
        )
        .contentShape(Rectangle())
        .onTapGesture {
            profileStore.select(profile.id)
        }
        .onTapGesture(count: 2) {
            profileStore.select(profile.id)
            Task { await backendStore.connect(profile: profile) }
        }
        .contextMenu {
            Button("Connect Now") {
                profileStore.select(profile.id)
                Task { await backendStore.connect(profile: profile) }
            }
            Button("Edit Profile...") {
                isCreatingProfile = false
                editingProfile = profile
            }
            Button("Duplicate") {
                let copy = profileStore.duplicate(profile)
                isCreatingProfile = false
                editingProfile = copy
            }
            if profileStore.profiles.count > 1 {
                Divider()
                Button("Delete", role: .destructive) {
                    profileStore.delete(id: profile.id)
                }
            }
        }
    }

    @ViewBuilder
    private var detailContent: some View {
        switch selectedSection {
        case .chat:
            ChatWorkspaceView(
                profileStore: profileStore,
                backendStore: backendStore
            )
        case .evals:
            EvalRunnerView(
                profileStore: profileStore,
                evalStore: evalStore
            )
        case .logs:
            LogConsoleView(backendStore: backendStore)
        }
    }

    private var statusPill: some View {
        HStack(spacing: 6) {
            Circle()
                .fill(statusColor(isActive: backendStore.activeProfile != nil))
                .frame(width: 8, height: 8)
            Text(backendStore.activeProfile?.name ?? "No Harness Active")
                .font(.caption.weight(.medium))
            Text("· \(backendStore.connectionState)")
                .font(.caption)
                .foregroundStyle(.secondary)
            if let tokS = backendStore.lastTurnTokensPerSec {
                Text(String(format: "· %.1f tok/s", tokS))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 4)
        .background(.secondary.opacity(0.12), in: Capsule())
    }

    private func statusColor(isActive: Bool) -> Color {
        guard isActive else { return .secondary.opacity(0.45) }
        switch backendStore.connectionState {
        case "ready", "connected": return .green
        case "connecting": return .orange
        case "error": return .red
        default: return .secondary.opacity(0.5)
        }
    }
}

struct LogConsoleView: View {
    @ObservedObject var backendStore: BackendStore

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Harness Stderr & Diagnostics")
                    .font(.headline)
                Spacer()
                Button("Clear") {
                    backendStore.clearStderrLog()
                }
                .disabled(backendStore.stderrLog.isEmpty)
            }
            .padding([.top, .horizontal])

            Divider()

            if backendStore.stderrLog.isEmpty {
                ContentUnavailableView(
                    "No Stderr Output",
                    systemImage: "terminal",
                    description: Text("Diagnostics, tool telemetry, and non-JSON lines from stdio harnesses appear here.")
                )
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 3) {
                        ForEach(Array(backendStore.stderrLog.enumerated()), id: \.offset) { _, line in
                            Text(line)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    .padding()
                }
            }
        }
    }
}
