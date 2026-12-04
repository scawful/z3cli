import AppKit
import SwiftUI
import ZeldaRemoteCore

/// Sidebar file and ROM browser rooted at the Oracle workspace. Clicking a file puts its
/// workspace-relative path into the active composer.
struct WorkspaceBrowserView: View {
    let root: URL
    let onInsert: (String) -> Void

    @Environment(\.studioTheme) private var theme
    @State private var roms: [WorkspaceEntry] = []
    @State private var topLevel: [WorkspaceEntry] = []
    @State private var truncated = false
    @State private var reloadToken = 0

    private var rootExists: Bool {
        FileManager.default.fileExists(atPath: root.path)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Text("WORKSPACE")
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .foregroundStyle(theme.textMuted)
                Spacer()
                Button {
                    reloadToken += 1
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 10.5))
                        .foregroundStyle(theme.textSecondary)
                }
                .buttonStyle(.plain)
                .help("Refresh workspace listing")
            }

            if !rootExists {
                Text("No workspace at \(root.path). Set Z3CLI_WORKSPACE to point at it.")
                    .font(.system(size: 11))
                    .foregroundStyle(theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text(root.lastPathComponent)
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(theme.textPrimary)
                    .lineLimit(1)

                VStack(alignment: .leading, spacing: 1) {
                    ForEach(topLevel) { entry in
                        WorkspaceTreeRow(entry: entry, root: root, depth: 0, onInsert: onInsert)
                    }
                    if truncated {
                        Text("Listing truncated")
                            .font(.system(size: 10))
                            .foregroundStyle(theme.textMuted)
                            .padding(.leading, 4)
                    }
                }

                if !roms.isEmpty {
                    Text("ROMS")
                        .font(.system(size: 10, weight: .bold, design: .rounded))
                        .foregroundStyle(theme.textMuted)
                        .padding(.top, 6)
                    ForEach(roms) { rom in
                        WorkspaceFileRow(entry: rom, root: root, onInsert: onInsert)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task(id: reloadToken) { reload() }
    }

    private func reload() {
        guard rootExists else {
            topLevel = []
            roms = []
            return
        }
        let listing = WorkspaceBrowser.children(of: root)
        topLevel = listing.entries
        truncated = listing.truncated
        roms = WorkspaceBrowser.romFiles(in: root)
    }
}

/// A folder (lazily expanded) or file row in the workspace tree.
private struct WorkspaceTreeRow: View {
    let entry: WorkspaceEntry
    let root: URL
    let depth: Int
    let onInsert: (String) -> Void

    @Environment(\.studioTheme) private var theme
    @State private var isOpen = false

    private static let maxDepth = 4

    var body: some View {
        if entry.isDirectory {
            if depth >= Self.maxDepth {
                label
            } else {
                DisclosureGroup(isExpanded: $isOpen) {
                    if isOpen {
                        let listing = WorkspaceBrowser.children(of: URL(fileURLWithPath: entry.path), limit: 200)
                        ForEach(listing.entries) { child in
                            WorkspaceTreeRow(entry: child, root: root, depth: depth + 1, onInsert: onInsert)
                        }
                    }
                } label: {
                    label
                }
                .font(.system(size: 11.5))
                .padding(.leading, 2)
            }
        } else {
            WorkspaceFileRow(entry: entry, root: root, onInsert: onInsert)
        }
    }

    private var label: some View {
        HStack(spacing: 6) {
            Image(systemName: entry.isDirectory ? "folder" : "doc.text")
                .font(.system(size: 10.5))
                .foregroundStyle(theme.textMuted)
                .frame(width: 14)
            Text(entry.name)
                .font(.system(size: 11.5))
                .foregroundStyle(theme.textSecondary)
                .lineLimit(1)
                .truncationMode(.middle)
            Spacer(minLength: 0)
        }
        .contentShape(Rectangle())
        .contextMenu { revealMenu }
    }

    @ViewBuilder
    private var revealMenu: some View {
        Button("Reveal in Finder") {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: entry.path)])
        }
        Button("Copy Path") {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(entry.path, forType: .string)
        }
    }
}

private struct WorkspaceFileRow: View {
    let entry: WorkspaceEntry
    let root: URL
    let onInsert: (String) -> Void

    @Environment(\.studioTheme) private var theme

    var body: some View {
        Button {
            onInsert(WorkspaceBrowser.composerReference(for: entry, workspace: root) + " ")
        } label: {
            HStack(spacing: 6) {
                Image(systemName: entry.kind == .rom ? "gamecontroller" : "doc.text")
                    .font(.system(size: 10.5))
                    .foregroundStyle(entry.kind == .rom ? theme.primary : theme.textMuted)
                    .frame(width: 14)
                Text(entry.name)
                    .font(.system(size: 11.5))
                    .foregroundStyle(theme.textSecondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 0)
                if let size = entry.sizeLabel {
                    Text(size)
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundStyle(theme.textMuted)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Insert \(WorkspaceBrowser.composerReference(for: entry, workspace: root)) into the composer")
        .contextMenu {
            Button("Insert Path") {
                onInsert(WorkspaceBrowser.composerReference(for: entry, workspace: root) + " ")
            }
            Button("Reveal in Finder") {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: entry.path)])
            }
            Button("Copy Path") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(entry.path, forType: .string)
            }
        }
    }
}
