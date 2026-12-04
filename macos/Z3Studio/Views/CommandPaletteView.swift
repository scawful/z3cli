import AppKit
import SwiftUI
import ZeldaRemoteCore

/// One action in the Cmd+K palette.
struct PaletteCommand: Identifiable {
    let id: String
    let title: String
    var subtitle: String?
    var symbol: String = "command"
    var shortcut: String?
    let action: () -> Void
}

/// Searchable list of commands. Enter runs the first match; Escape closes.
struct CommandPaletteView: View {
    let commands: [PaletteCommand]
    let onDismiss: () -> Void

    @Environment(\.studioTheme) private var theme
    @State private var query = ""
    @State private var highlighted = 0
    @FocusState private var queryFocused: Bool

    private var matches: [PaletteCommand] {
        CommandPaletteFilter.filter(commands, query: query) { command in
            [command.title, command.subtitle ?? ""].joined(separator: " ")
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "magnifyingglass")
                    .foregroundStyle(theme.textMuted)
                TextField("Type a command", text: $query)
                    .textFieldStyle(.plain)
                    .font(.system(size: 15))
                    .foregroundStyle(theme.textPrimary)
                    .focused($queryFocused)
                    .onSubmit { runHighlighted() }
                    .onChange(of: query) { _, _ in highlighted = 0 }
                    .onKeyPress(.downArrow) {
                        highlighted = min(highlighted + 1, max(matches.count - 1, 0))
                        return .handled
                    }
                    .onKeyPress(.upArrow) {
                        highlighted = max(highlighted - 1, 0)
                        return .handled
                    }
                    .onKeyPress(.escape) {
                        onDismiss()
                        return .handled
                    }
            }
            .padding(14)

            Divider().overlay(theme.border)

            if matches.isEmpty {
                Text("No matching commands")
                    .font(.system(size: 13))
                    .foregroundStyle(theme.textMuted)
                    .frame(maxWidth: .infinity, minHeight: 120)
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 2) {
                            ForEach(Array(matches.enumerated()), id: \.element.id) { index, command in
                                row(command, isHighlighted: index == highlighted)
                                    .id(command.id)
                                    .onTapGesture { run(command) }
                            }
                        }
                        .padding(8)
                    }
                    .frame(maxHeight: 360)
                    .onChange(of: highlighted) { _, newValue in
                        guard matches.indices.contains(newValue) else { return }
                        proxy.scrollTo(matches[newValue].id, anchor: .center)
                    }
                }
            }
        }
        .frame(width: 560)
        .background(theme.surfaceElevated)
        .onAppear { queryFocused = true }
    }

    private func row(_ command: PaletteCommand, isHighlighted: Bool) -> some View {
        HStack(spacing: 10) {
            Image(systemName: command.symbol)
                .font(.system(size: 13))
                .foregroundStyle(theme.primary)
                .frame(width: 20)
            VStack(alignment: .leading, spacing: 1) {
                Text(command.title)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(theme.textPrimary)
                if let subtitle = command.subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.system(size: 11))
                        .foregroundStyle(theme.textMuted)
                        .lineLimit(1)
                }
            }
            Spacer()
            if let shortcut = command.shortcut {
                Text(shortcut)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(theme.textMuted)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(
            isHighlighted ? theme.primary.opacity(0.16) : Color.clear,
            in: RoundedRectangle(cornerRadius: 7)
        )
        .contentShape(Rectangle())
    }

    private func runHighlighted() {
        guard matches.indices.contains(highlighted) else { return }
        run(matches[highlighted])
    }

    private func run(_ command: PaletteCommand) {
        onDismiss()
        // Run after the sheet closes so actions that open sheets are not blocked.
        DispatchQueue.main.async { command.action() }
    }
}
