import XCTest
@testable import ZeldaRemoteCore

@MainActor
final class StudioUXCoreTests: XCTestCase {
    // MARK: Session tabs

    func testSessionStoreAlwaysKeepsOneActiveTab() {
        let sessions = StudioSessionStore()
        XCTAssertEqual(sessions.tabs.count, 1)
        let first = sessions.activeTab.id

        let second = sessions.addTab()
        XCTAssertEqual(sessions.tabs.count, 2)
        XCTAssertEqual(sessions.activeTab.id, second.id)

        sessions.activate(first)
        XCTAssertEqual(sessions.activeTab.id, first)

        sessions.closeTab(first)
        XCTAssertEqual(sessions.tabs.count, 1)
        XCTAssertEqual(sessions.activeTab.id, second.id)

        // Closing the last tab replaces it rather than leaving the window empty.
        sessions.closeTab(second.id)
        XCTAssertEqual(sessions.tabs.count, 1)
        XCTAssertNotEqual(sessions.activeTab.id, second.id)
    }

    func testSessionStoreTabsHaveIndependentBackends() {
        let sessions = StudioSessionStore()
        let first = sessions.activeBackend
        sessions.addTab()
        XCTAssertFalse(first === sessions.activeBackend)
    }

    func testActivateNextWrapsAround() {
        let sessions = StudioSessionStore()
        let first = sessions.activeTab.id
        let second = sessions.addTab(activate: false).id
        sessions.activate(first)
        sessions.activateNext()
        XCTAssertEqual(sessions.activeTab.id, second)
        sessions.activateNext()
        XCTAssertEqual(sessions.activeTab.id, first)
    }

    func testTabTitleComesFromFirstUserMessage() {
        XCTAssertEqual(StudioSessionTab.title(forFirstUserMessage: nil), "New chat")
        XCTAssertEqual(StudioSessionTab.title(forFirstUserMessage: "   "), "New chat")
        XCTAssertEqual(
            StudioSessionTab.title(forFirstUserMessage: "  Fix   the\nsanctuary  door "),
            "Fix the sanctuary door"
        )
        let long = String(repeating: "word ", count: 20)
        let title = StudioSessionTab.title(forFirstUserMessage: long)
        XCTAssertLessThanOrEqual(title.count, 32)
        XCTAssertTrue(title.hasSuffix("…"))
    }

    // MARK: Command palette

    func testPaletteFilterRequiresEveryToken() {
        let items = ["Switch to Chat", "Set permission mode: Plan", "Close Tab", "Toggle Inspector"]
        XCTAssertEqual(
            CommandPaletteFilter.filter(items, query: "") { $0 },
            items
        )
        XCTAssertEqual(
            CommandPaletteFilter.filter(items, query: "PERM plan") { $0 },
            ["Set permission mode: Plan"]
        )
        XCTAssertEqual(
            CommandPaletteFilter.filter(items, query: "tab") { $0 },
            ["Close Tab"]
        )
        XCTAssertTrue(CommandPaletteFilter.filter(items, query: "zzz") { $0 }.isEmpty)
    }

    // MARK: Workspace browser

    func testWorkspaceBrowserSortsSkipsAndClassifies() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("z3_ws_\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        try fm.createDirectory(at: root.appendingPathComponent("src"), withIntermediateDirectories: true)
        try fm.createDirectory(at: root.appendingPathComponent("node_modules"), withIntermediateDirectories: true)
        try fm.createDirectory(at: root.appendingPathComponent("Roms"), withIntermediateDirectories: true)
        try "lorom".write(to: root.appendingPathComponent("main.asm"), atomically: true, encoding: .utf8)
        try "x".write(to: root.appendingPathComponent(".hidden"), atomically: true, encoding: .utf8)
        try Data(count: 16).write(to: root.appendingPathComponent("oos.sfc"))
        try Data(count: 16).write(to: root.appendingPathComponent("Roms/alt.smc"))

        let (entries, truncated) = WorkspaceBrowser.children(of: root)
        XCTAssertFalse(truncated)
        XCTAssertEqual(entries.map(\.name), ["Roms", "src", "main.asm", "oos.sfc"])
        XCTAssertEqual(entries[0].kind, .directory)
        XCTAssertEqual(entries[2].kind, .source)
        XCTAssertEqual(entries[3].kind, .rom)
        XCTAssertNotNil(entries[3].sizeLabel)

        let roms = WorkspaceBrowser.romFiles(in: root)
        XCTAssertEqual(Set(roms.map(\.name)), ["oos.sfc", "alt.smc"])

        let ref = WorkspaceBrowser.composerReference(for: entries[2], workspace: root)
        XCTAssertEqual(ref, "main.asm")
    }

    func testWorkspaceBrowserTruncatesLargeFolders() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("z3_ws_\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: root) }
        try fm.createDirectory(at: root, withIntermediateDirectories: true)
        for index in 0..<5 {
            try "x".write(to: root.appendingPathComponent("f\(index).txt"), atomically: true, encoding: .utf8)
        }
        let (entries, truncated) = WorkspaceBrowser.children(of: root, limit: 3)
        XCTAssertEqual(entries.count, 3)
        XCTAssertTrue(truncated)
    }

    func testWorkspaceBrowserMissingDirectoryIsEmpty() {
        let missing = URL(fileURLWithPath: "/nonexistent/z3studio/\(UUID().uuidString)")
        let (entries, truncated) = WorkspaceBrowser.children(of: missing)
        XCTAssertTrue(entries.isEmpty)
        XCTAssertFalse(truncated)
    }

    // MARK: Review records

    func testReviewRecordTracksOutcomeAndCountsDiffLines() {
        let review = ZRPendingReview(
            reviewId: "rev-1",
            name: "edit_file",
            server: "z3",
            summary: "1 file",
            paths: ["a.asm"],
            diffLines: ["--- a.asm", "+++ a.asm", "@@ -1 +1 @@", "-lda #$00", "+lda #$01", " rts"],
            omitted: 0,
            verificationCommands: [],
            timeoutSeconds: nil,
            decision: nil
        )
        let record = ZRReviewRecord(review: review)
        XCTAssertEqual(record.outcome, .pending)
        XCTAssertEqual(record.addedCount, 1)
        XCTAssertEqual(record.removedCount, 1)
        XCTAssertEqual(ZRReviewRecord.lineKind("+++ a.asm"), .context)
        XCTAssertEqual(ZRReviewRecord.lineKind("@@ -1 +1 @@"), .hunk)
        XCTAssertEqual(ZRReviewRecord.lineKind("+lda"), .added)
        XCTAssertEqual(ZRReviewRecord.lineKind("-lda"), .removed)
        XCTAssertEqual(ZRReviewRecord.lineKind(" rts"), .context)
    }

    func testStoreRecordsReviewOutcomesAndExpiresUnresolvedOnDone() {
        let store = BackendStore()
        store.ingestNotificationForTesting(.notification(method: "tool/review_request", params: [
            "review_id": "auto-1", "name": "write_file", "server": "z3", "summary": "s",
            "paths": ["x.asm"], "diff_lines": ["+a"], "omitted": 0, "decision": "accept",
        ]))
        store.ingestNotificationForTesting(.notification(method: "tool/review_request", params: [
            "review_id": "manual-1", "name": "edit_file", "server": "z3", "summary": "s",
            "paths": ["y.asm"], "diff_lines": ["-b"], "omitted": 0, "timeout_s": 60.0,
        ]))
        XCTAssertEqual(store.reviewHistory.map(\.outcome), [.accepted, .pending])
        XCTAssertNotNil(store.pendingReview)

        store.ingestNotificationForTesting(.notification(method: "done", params: [
            "prompt_tokens": 1, "completion_tokens": 1,
        ]))
        XCTAssertEqual(store.reviewHistory.map(\.outcome), [.accepted, .expired])

        store.clearTranscript()
        XCTAssertTrue(store.reviewHistory.isEmpty)
    }
}

@MainActor
final class WriteTimelineTests: XCTestCase {
    private func review(_ id: String) -> ZRReviewRecord {
        ZRReviewRecord(review: ZRPendingReview(
            reviewId: id, name: "edit_file", server: "z3", summary: "s", paths: ["a.asm"],
            diffLines: ["+x"], omitted: 0, verificationCommands: [], timeoutSeconds: nil, decision: "accept"
        ))
    }

    private func run(_ id: String) -> ZRVerificationRun {
        ZRVerificationRun(reviewId: id, toolName: "edit_file", server: "z3", ok: true, steps: [])
    }

    func testPairsVerificationWithItsReviewAndKeepsStandaloneRuns() {
        let events = ZRWriteTimelineEvent.build(
            reviews: [review("r1"), review("r2")],
            runs: [run("r2"), run("orphan")]
        )
        XCTAssertEqual(events.map(\.id), ["review-r1", "review-r2", "verify-orphan"])
        XCTAssertNil(events[0].verification)
        XCTAssertEqual(events[1].verification?.reviewId, "r2")
        XCTAssertNil(events[2].review)
    }

    func testLatestRunWinsWhenReviewHasSeveralRuns() {
        let events = ZRWriteTimelineEvent.build(
            reviews: [review("r1")],
            runs: [
                ZRVerificationRun(reviewId: "r1", toolName: "t", server: "z", ok: false, steps: []),
                ZRVerificationRun(reviewId: "r1", toolName: "t", server: "z", ok: true, steps: []),
            ]
        )
        XCTAssertEqual(events.count, 1)
        XCTAssertEqual(events[0].verification?.ok, true)
    }
}

@MainActor
final class OutcomeSuiteWiringTests: XCTestCase {
    func testOutcomeSuiteIsBuiltInAndCountsPackRows() {
        let suite = EvalSuiteSpec.builtInSuites().first { $0.id == "z3cli-outcome-v1" }
        XCTAssertNotNil(suite)
        XCTAssertEqual(suite?.runnerMode, .outcomeTaskEval)
        XCTAssertTrue(suite?.scriptPath.hasSuffix("scripts/run_z3cli_outcome_eval.py") ?? false)
        XCTAssertEqual(suite?.totalCases, 3)
    }
}

@MainActor
final class HybridProfileTests: XCTestCase {
    func testHybridProfilesUseHybridModeWithFrontierPlanners() {
        let profiles = HarnessProfile.builtInDefaults().filter { $0.name.hasPrefix("Hybrid") }
        XCTAssertEqual(profiles.count, 2)
        for profile in profiles {
            XCTAssertEqual(profile.kind, .z3cliStdio)
            XCTAssertTrue(profile.isBuiltIn)
            XCTAssertNotNil(profile.arguments.firstIndex(of: "hybrid"))
            XCTAssertNotNil(profile.arguments.firstIndex(of: "--orchestrator"))
        }
        XCTAssertEqual(profiles.map(\.modelName), ["claude-sonnet", "gpt-4o"])
        XCTAssertEqual(Set(profiles.map(\.id)).count, 2)
    }

    func testNewBuiltInsMergeOnceIntoSavedLists() {
        let key = HarnessProfileStore.builtInSeedVersionKey
        let previous = UserDefaults.standard.object(forKey: key)
        defer {
            if let previous { UserDefaults.standard.set(previous, forKey: key) } else { UserDefaults.standard.removeObject(forKey: key) }
        }
        let defaults = HarnessProfile.builtInDefaults()
        let saved = Array(defaults.prefix(2))

        UserDefaults.standard.set(1, forKey: key)
        let merged = HarnessProfileStore.mergingNewBuiltIns(into: saved, defaults: defaults)
        XCTAssertEqual(merged.count, defaults.count)

        UserDefaults.standard.set(HarnessProfileStore.builtInSeedVersion, forKey: key)
        let untouched = HarnessProfileStore.mergingNewBuiltIns(into: saved, defaults: defaults)
        XCTAssertEqual(untouched.count, saved.count, "a deleted built-in must not come back after seeding")
    }
}

@MainActor
final class RoutingDecisionTests: XCTestCase {
    func testParsesHybridDecisionAndSummarizesTarget() throws {
        let decision = try XCTUnwrap(ZRRoutingDecision.from(params: [
            "request_id": "req-9",
            "mode": "hybrid",
            "target": "oracle-mythic",
            "reason": "hybrid-asm: local specialist",
        ]))
        XCTAssertEqual(decision.requestId, "req-9")
        XCTAssertEqual(decision.summary, "Routed to oracle-mythic (hybrid): hybrid-asm: local specialist")
    }

    func testEmptyTargetReadsAsNoModelAvailable() throws {
        let decision = try XCTUnwrap(ZRRoutingDecision.from(params: [
            "request_id": "req-10",
            "mode": "hybrid",
            "target": "",
            "reason": "hybrid-general: no planner or local specialist",
        ]))
        XCTAssertTrue(decision.summary.hasPrefix("No model available (hybrid)"))
    }

    func testMissingRequestIdOrModeIsRejected() {
        XCTAssertNil(ZRRoutingDecision.from(params: ["mode": "hybrid", "target": "x"]))
        XCTAssertNil(ZRRoutingDecision.from(params: ["request_id": "r", "target": "x"]))
    }

    func testStoreRecordsRoutingAsLastDecisionAndTranscriptLine() {
        let store = BackendStore()
        store.ingestNotificationForTesting(.notification(method: "routing/decision", params: [
            "request_id": "req-11",
            "mode": "hybrid",
            "target": "claude-sonnet",
            "reason": "hybrid-planning: frontier planner",
        ]))
        XCTAssertEqual(store.lastRouting?.target, "claude-sonnet")
        XCTAssertEqual(store.messages.last?.role, "system")
        XCTAssertTrue(store.messages.last?.content.contains("Routed to claude-sonnet") ?? false)
    }
}
