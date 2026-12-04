import Foundation

/// One file or folder shown in the workspace browser.
public struct WorkspaceEntry: Identifiable, Equatable, Sendable {
    public enum Kind: String, Sendable, Equatable {
        case directory
        case rom
        case source
        case document
        case other
    }

    public var id: String { path }
    public let path: String
    public let name: String
    public let kind: Kind
    public let byteCount: Int64?

    public var isDirectory: Bool { kind == .directory }

    public var sizeLabel: String? {
        guard let byteCount else { return nil }
        return ByteCountFormatter.string(fromByteCount: byteCount, countStyle: .file)
    }

    public static func classify(name: String, isDirectory: Bool) -> Kind {
        if isDirectory { return .directory }
        let ext = (name as NSString).pathExtension.lowercased()
        switch ext {
        case "sfc", "smc", "fig", "swc":
            return .rom
        case "asm", "inc", "s", "lua", "py", "swift", "c", "h", "cpp", "hpp", "json", "toml", "cfg", "ts", "tsx":
            return .source
        case "md", "org", "txt", "yaml", "yml":
            return .document
        default:
            return .other
        }
    }
}

/// Lists workspace folders for the sidebar. Hidden files and generated or vendored folders are skipped
/// so the browser stays fast on a real ROM hack checkout.
public enum WorkspaceBrowser {
    public static let skippedDirectoryNames: Set<String> = [
        ".git", ".hg", ".svn", "node_modules", "venv", ".venv", "__pycache__", "build", "dist",
        "DerivedData", ".build", ".swiftpm", "target", ".cache", "Pods", ".idea", ".vscode",
    ]

    /// Returns children of `directory`: folders first, then files, each sorted case-insensitively.
    /// Results are capped at `limit`; `truncated` tells the caller to say so.
    public static func children(
        of directory: URL,
        limit: Int = 300,
        fileManager: FileManager = .default
    ) -> (entries: [WorkspaceEntry], truncated: Bool) {
        guard let urls = try? fileManager.contentsOfDirectory(
            at: directory,
            includingPropertiesForKeys: [.isDirectoryKey, .fileSizeKey],
            options: [.skipsHiddenFiles]
        ) else {
            return ([], false)
        }

        var entries: [WorkspaceEntry] = []
        for url in urls {
            let values = try? url.resourceValues(forKeys: [.isDirectoryKey, .fileSizeKey])
            let isDirectory = values?.isDirectory ?? false
            let name = url.lastPathComponent
            if isDirectory && skippedDirectoryNames.contains(name) { continue }
            let kind = WorkspaceEntry.classify(name: name, isDirectory: isDirectory)
            let size: Int64? = isDirectory ? nil : values?.fileSize.map(Int64.init)
            entries.append(WorkspaceEntry(path: url.path, name: name, kind: kind, byteCount: size))
        }

        entries.sort { lhs, rhs in
            if lhs.isDirectory != rhs.isDirectory { return lhs.isDirectory }
            return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
        }
        let truncated = entries.count > limit
        return (Array(entries.prefix(limit)), truncated)
    }

    /// ROM files directly inside `directory` or its `Roms/` child, for the ROM section.
    public static func romFiles(in workspace: URL, fileManager: FileManager = .default) -> [WorkspaceEntry] {
        var found: [WorkspaceEntry] = []
        for dir in [workspace, workspace.appendingPathComponent("Roms", isDirectory: true)] {
            let (entries, _) = children(of: dir, limit: 500, fileManager: fileManager)
            found.append(contentsOf: entries.filter { $0.kind == .rom })
        }
        var seen = Set<String>()
        return found.filter { seen.insert($0.path).inserted }
    }

    /// Path text to insert into the composer. Relative to the workspace when possible.
    public static func composerReference(for entry: WorkspaceEntry, workspace: URL) -> String {
        let root = workspace.standardizedFileURL.path + "/"
        let path = URL(fileURLWithPath: entry.path).standardizedFileURL.path
        if path.hasPrefix(root) {
            return String(path.dropFirst(root.count))
        }
        return path
    }
}
