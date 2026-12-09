import AppKit
import SwiftUI
import ZeldaRemoteCore

struct TaskLanesView: View {
    @ObservedObject var taskStore: ZRTaskLaneStore
    let onRunTask: (ZRTaskLaneItem) -> Void
    let onQueueTask: (ZRTaskLaneItem) -> Void
    let onResumeSession: (String) -> Void

    @Environment(\.studioTheme) private var theme
    @State private var selectedLane: String = "all"
    @State private var showNewTaskSheet = false
    @State private var copiedId: String?

    private var filteredTasks: [ZRTaskLaneItem] {
        if selectedLane == "all" { return taskStore.items }
        return taskStore.items.filter { $0.lane == selectedLane }
    }

    var body: some View {
        VStack(spacing: 0) {
            headerBar
            Divider().overlay(theme.border)

            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    ForEach(filteredTasks) { task in
                        taskCard(task)
                    }
                }
                .padding(20)
                .frame(maxWidth: 920, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
        }
        .background(theme.canvas)
        .sheet(isPresented: $showNewTaskSheet) {
            NewTaskLaneSheet { title, lane, prompt, files, handoff in
                taskStore.addTask(
                    title: title,
                    lane: lane,
                    initialPrompt: prompt,
                    contextFiles: files,
                    handoffPath: handoff
                )
                showNewTaskSheet = false
            } onCancel: {
                showNewTaskSheet = false
            }
            .environment(\.studioTheme, theme)
        }
    }

    private var headerBar: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Oracle Task & Handoff Lanes")
                    .font(.system(size: 16, weight: .bold, design: .rounded))
                    .foregroundStyle(theme.textPrimary)
                Text("Each lane injects its upstream or previous-run handoff + context files automatically.")
                    .font(.system(size: 11.5))
                    .foregroundStyle(theme.textSecondary)
            }
            Spacer()
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    laneFilterChip("all", label: "All (\(taskStore.items.count))")
                    ForEach(taskStore.lanes, id: \.self) { lane in
                        laneFilterChip(lane, label: lane)
                    }
                }
            }
            .frame(maxWidth: 360)

            Button {
                taskStore.reload()
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .help("Reload task_lanes.json")

            Button {
                showNewTaskSheet = true
            } label: {
                Label("New Task", systemImage: "plus")
            }
            .buttonStyle(.borderedProminent)
            .tint(theme.primary)
            .foregroundStyle(Color.black)
            .controlSize(.small)
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 12)
        .background(theme.sidebar)
    }

    private func laneFilterChip(_ lane: String, label: String) -> some View {
        let active = selectedLane == lane
        return Button(label) {
            selectedLane = lane
        }
        .buttonStyle(.plain)
        .font(.system(size: 11, weight: active ? .semibold : .medium, design: .monospaced))
        .foregroundStyle(active ? Color.black : theme.textSecondary)
        .padding(.horizontal, 9)
        .padding(.vertical, 4)
        .background(active ? theme.primary : theme.surface, in: Capsule())
        .overlay(Capsule().stroke(active ? Color.clear : theme.border, lineWidth: 1))
    }

    private func statusColor(_ status: ZRTaskLaneStatus) -> Color {
        switch status {
        case .queued: return theme.textSecondary
        case .running: return theme.primary
        case .needsReview: return theme.warning
        case .done: return theme.success
        case .blocked: return theme.danger
        }
    }

    private func taskCard(_ task: ZRTaskLaneItem) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        StudioBadge(text: task.lane, color: theme.accent)
                        StudioBadge(text: task.status.label, color: statusColor(task.status))
                        if task.runCount > 0 {
                            Text("\(task.runCount) run\(task.runCount == 1 ? "" : "s")")
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(theme.textMuted)
                        }
                        if !task.handoffPath.isEmpty {
                            StudioBadge(text: "Handoff linked", color: theme.navi)
                        }
                    }
                    Text(task.title)
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(theme.textPrimary)
                }
                Spacer()
                HStack(spacing: 6) {
                    Menu {
                        ForEach(ZRTaskLaneStatus.allCases) { st in
                            Button(st.label) {
                                taskStore.setStatus(id: task.id, status: st)
                            }
                        }
                    } label: {
                        Image(systemName: "flag")
                            .font(.system(size: 11))
                    }
                    .menuStyle(.borderlessButton)
                    .help("Change task status")

                    Button {
                        onQueueTask(task)
                    } label: {
                        Label("Queue", systemImage: "plus.circle")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)

                    Button {
                        onRunTask(task)
                    } label: {
                        Label("Run", systemImage: "play.fill")
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(theme.primary)
                    .foregroundStyle(Color.black)
                    .controlSize(.small)
                }
            }

            Text(task.initialPrompt)
                .font(.system(size: 12))
                .foregroundStyle(theme.textSecondary)
                .textSelection(.enabled)

            if !task.contextFiles.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(task.contextFiles, id: \.self) { file in
                            Text(file)
                                .font(.system(size: 10.5, design: .monospaced))
                                .foregroundStyle(theme.textSecondary)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2.5)
                                .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 5))
                                .overlay(RoundedRectangle(cornerRadius: 5).stroke(theme.border, lineWidth: 1))
                        }
                    }
                }
            }

            if !task.lastHandoff.isEmpty {
                DisclosureGroup("Latest Handoff Summary") {
                    Text(task.lastHandoff)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(theme.textPrimary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8)
                        .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 7))
                }
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(theme.primary)
            }

            if let latestSid = task.sessionIds.last {
                HStack(spacing: 8) {
                    Text("Last Chat: \(latestSid)")
                        .font(.system(size: 10.5, design: .monospaced))
                        .foregroundStyle(theme.textMuted)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer()
                    Button(copiedId == latestSid ? "Copied" : "Copy ID") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(latestSid, forType: .string)
                        copiedId = latestSid
                        DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) {
                            if copiedId == latestSid { copiedId = nil }
                        }
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(copiedId == latestSid ? theme.success : theme.textSecondary)

                    Button("Resume") {
                        onResumeSession(latestSid)
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(theme.primary)
                }
            }
        }
        .padding(14)
        .background(theme.surface, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(theme.border, lineWidth: 1))
    }
}

private struct NewTaskLaneSheet: View {
    let onSave: (String, String, String, [String], String) -> Void
    let onCancel: () -> Void

    @Environment(\.studioTheme) private var theme
    @State private var title = ""
    @State private var lane = "asm-banks"
    @State private var prompt = ""
    @State private var contextFilesText = ""
    @State private var handoffPath = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("New Tracked Oracle Task")
                .font(.system(size: 15, weight: .bold, design: .rounded))
                .foregroundStyle(theme.textPrimary)

            HStack(spacing: 10) {
                TextField("Task title", text: $title)
                TextField("Lane (e.g. asm-banks)", text: $lane)
                    .frame(width: 150)
            }
            .textFieldStyle(.roundedBorder)

            Text("Initial Prompt")
                .font(.caption.weight(.semibold))
                .foregroundStyle(theme.textSecondary)
            TextEditor(text: $prompt)
                .font(.system(size: 12.5))
                .frame(height: 110)
                .padding(6)
                .background(theme.codeBackground, in: RoundedRectangle(cornerRadius: 8))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(theme.border, lineWidth: 1))

            TextField("Context files (comma-separated, e.g. Core/oam_alloc_guard.asm, Items/portal_rod.asm)", text: $contextFilesText)
                .textFieldStyle(.roundedBorder)
            TextField("Optional upstream handoff .md path", text: $handoffPath)
                .textFieldStyle(.roundedBorder)

            HStack {
                Spacer()
                Button("Cancel", action: onCancel)
                Button("Save Task") {
                    let files = contextFilesText
                        .split(separator: ",")
                        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                        .filter { !$0.isEmpty }
                    onSave(title, lane, prompt, files, handoffPath)
                }
                .buttonStyle(.borderedProminent)
                .tint(theme.primary)
                .foregroundStyle(Color.black)
                .disabled(title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(18)
        .frame(width: 560)
        .background(theme.canvas)
    }
}
