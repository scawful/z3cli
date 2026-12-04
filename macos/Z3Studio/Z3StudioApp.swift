import AppKit
import SwiftUI
import ZeldaRemoteCore

@main
struct Z3StudioApp: App {
    @StateObject private var profileStore = HarnessProfileStore()
    @StateObject private var backendStore = BackendStore()
    @StateObject private var evalStore = EvalRunnerStore()
    @State private var selectedSection: WorkspaceSection = .chat
    @State private var showInspector = true

    var body: some Scene {
        WindowGroup("Z3Studio · Oracle Harness") {
            MainWorkspaceView(
                profileStore: profileStore,
                backendStore: backendStore,
                evalStore: evalStore,
                selectedSection: $selectedSection,
                showInspector: $showInspector
            )
            .frame(minWidth: 1020, minHeight: 680)
            .onReceive(NotificationCenter.default.publisher(for: NSApplication.willTerminateNotification)) { _ in
                backendStore.disconnect()
                evalStore.cancel()
            }
        }
        .defaultSize(width: 1340, height: 860)
        .commands {
            CommandMenu("Workspace") {
                Button("Chat") { selectedSection = .chat }
                    .keyboardShortcut("1", modifiers: .command)
                Button("Eval Runner") { selectedSection = .evals }
                    .keyboardShortcut("2", modifiers: .command)
                Button("Protocol & Stderr Logs") { selectedSection = .logs }
                    .keyboardShortcut("3", modifiers: .command)
                Divider()
                Button("New Session") {
                    Task { try? await backendStore.newSession() }
                }
                .keyboardShortcut("n", modifiers: .command)
                Button("Restart Active Harness") {
                    Task { await backendStore.restartActiveHarness() }
                }
                .keyboardShortcut("r", modifiers: .command)
                Button("Toggle Inspector") {
                    showInspector.toggle()
                }
                .keyboardShortcut("i", modifiers: [.command, .option])
            }
        }
    }
}
