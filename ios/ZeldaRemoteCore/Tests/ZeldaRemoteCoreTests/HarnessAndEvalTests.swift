import XCTest
@testable import ZeldaRemoteCore

@MainActor
final class HarnessAndEvalTests: XCTestCase {
    func testHarnessProfileEndpointNormalizationAndPersistence() throws {
        let tmpDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("z3studio_profile_test_\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }
        let storageURL = tmpDir.appendingPathComponent("profiles.json")

        let store = HarnessProfileStore(storageURL: storageURL)
        XCTAssertGreaterThanOrEqual(store.profiles.count, 4)

        let raw = store.profiles.first { $0.kind == .openAICompatibleHTTP }
        XCTAssertEqual(raw?.normalizedEvalEndpoint, "http://127.0.0.1:8080")
        XCTAssertEqual(raw?.openAIBaseURLString, "http://127.0.0.1:8080/v1")

        let custom = HarnessProfile(
            name: "Custom Worktree",
            kind: .customJSONRPCStdio,
            executablePath: "/usr/bin/env",
            arguments: ["python3", "-m", "z3cli", "--serve"],
            workingDirectory: "/tmp",
            endpointURL: "http://127.0.0.1:18086/",
            modelName: "test-model"
        )
        XCTAssertEqual(custom.normalizedEvalEndpoint, "http://127.0.0.1:18086")
        store.upsert(custom)

        let reloaded = HarnessProfileStore(storageURL: storageURL)
        XCTAssertTrue(reloaded.profiles.contains(where: { $0.name == "Custom Worktree" }))
    }

    func testOpenAISSELineParsing() {
        let thinkingLine = #"data: {"id":"1","model":"qwen4","choices":[{"delta":{"reasoning_content":"check $7E"},"finish_reason":null}]}"#
        let tChunk = OpenAICompatibleHarnessTransport.parseSSELine(thinkingLine)
        XCTAssertEqual(tChunk?.reasoningDelta, "check $7E")
        XCTAssertNil(tChunk?.contentDelta)
        XCTAssertEqual(tChunk?.isDone, false)

        let contentLine = #"data: {"id":"1","choices":[{"delta":{"content":"RTL"},"finish_reason":"stop"}],"usage":{"prompt_tokens":40,"completion_tokens":12}}"#
        let cChunk = OpenAICompatibleHarnessTransport.parseSSELine(contentLine)
        XCTAssertEqual(cChunk?.contentDelta, "RTL")
        XCTAssertEqual(cChunk?.finishReason, "stop")
        XCTAssertEqual(cChunk?.promptTokens, 40)
        XCTAssertEqual(cChunk?.completionTokens, 12)

        let doneChunk = OpenAICompatibleHarnessTransport.parseSSELine("data: [DONE]")
        XCTAssertEqual(doneChunk?.isDone, true)
    }

    func testBackendStoreSubagentAndReviewNotifications() {
        let store = BackendStore()

        store.ingestNotificationForTesting(.notification(method: "ready", params: [
            "version": "0.2.0",
            "backend": "llamacpp",
            "active_model": "qwen4-35b-a3b-mac",
            "mode": "orchestrator",
            "workspace": "/Users/scawful/src/hobby/oracle-of-secrets",
            "rom_path": "/Users/scawful/src/hobby/oracle-of-secrets/Roms/oos168.sfc",
            "tools_enabled": true,
            "servers": ["z3dk", "mesen2"],
            "tool_count": 12,
            "warnings": [],
            "models": [],
            "session_path": "/tmp/session.jsonl",
        ]))
        XCTAssertEqual(store.connectionState, .ready)
        XCTAssertEqual(store.config?.mode, "orchestrator")
        XCTAssertEqual(store.config?.servers, ["z3dk", "mesen2"])

        store.ingestNotificationForTesting(.notification(method: "subagent/start", params: [
            "id": "sub-1",
            "name": "oracle-mythic",
            "model": "somaria-27b",
            "provider": "studio",
            "depth": 1,
        ]))
        store.ingestNotificationForTesting(.notification(method: "subagent/thinking", params: [
            "id": "sub-1",
            "delta": "checking DBR ",
        ]))
        store.ingestNotificationForTesting(.notification(method: "subagent/text", params: [
            "id": "sub-1",
            "delta": "Done.",
        ]))
        store.ingestNotificationForTesting(.notification(method: "subagent/done", params: [
            "id": "sub-1",
            "name": "oracle-mythic",
            "model": "somaria-27b",
            "text": "Verified 6/6 vectors.",
            "prompt_tokens": 120,
            "completion_tokens": 45,
            "tool_calls": 2,
        ]))

        XCTAssertEqual(store.subagentRuns.count, 1)
        XCTAssertEqual(store.subagentRuns[0].thinking, "checking DBR ")
        XCTAssertEqual(store.subagentRuns[0].content, "Verified 6/6 vectors.")
        XCTAssertEqual(store.subagentRuns[0].toolCalls, 2)
        XCTAssertTrue(store.subagentRuns[0].isDone)

        store.ingestNotificationForTesting(.notification(method: "tool/review_request", params: [
            "review_id": "rev-42",
            "name": "write_file",
            "server": "fs",
            "summary": "Edit clamp hook",
            "paths": ["Asm/clamp.asm"],
            "diff_lines": ["+    REP #$20"],
            "omitted": 0,
            "verification_commands": ["asar Asm/clamp.asm"],
        ]))
        XCTAssertEqual(store.pendingReview?.reviewId, "rev-42")
        XCTAssertEqual(store.pendingReview?.paths, ["Asm/clamp.asm"])
    }

    func testParseEvalReportsAcrossSchemas() throws {
        let suites = EvalSuiteSpec.builtInSuites()

        let coordJSON = Data("""
        {
          "suite": "oracle_coordinator_v1",
          "model": "qwen4-35b-a3b-q4km",
          "passed": 12,
          "total": 16,
          "by_pillar": {
            "delegation_routing": {"passed": 4, "total": 4},
            "receipt_synthesis_grounding": {"passed": 4, "total": 4}
          },
          "timing": {"completion_tokens": 8573, "wall_s": 48.25, "mean_tok_s": 177.68},
          "results": [
            {"task_id": "coord-route-65816-hook", "pillar": "delegation_routing", "passed": true, "duration_s": 1.8},
            {"task_id": "coord-audit-drift", "pillar": "contradiction_drift_audit", "passed": false, "duration_s": 2.4, "failed_checks": ["forbid_regex matched LakeSnes"]}
          ]
        }
        """.utf8)
        let coordRec = EvalRunRecord.parseReportJSON(
            coordJSON,
            suite: suites[1],
            harnessName: "Raw llama.cpp",
            endpointURL: "http://127.0.0.1:8080",
            modelName: "qwen4",
            dryRun: false,
            exitCode: 0,
            fallbackWallSeconds: 50.0,
            reportPath: "/tmp/coord.json"
        )
        XCTAssertEqual(coordRec.passed, 12)
        XCTAssertEqual(coordRec.total, 16)
        XCTAssertEqual(coordRec.passRate, 0.75, accuracy: 0.001)
        XCTAssertEqual(coordRec.meanTokPerSec ?? 0.0, 177.68, accuracy: 0.01)
        XCTAssertEqual(coordRec.categories.count, 2)
        XCTAssertEqual(coordRec.taskRows.count, 2)
        XCTAssertTrue(coordRec.taskRows[0].passed)
        XCTAssertFalse(coordRec.taskRows[1].passed)
        XCTAssertEqual(coordRec.taskRows[1].failureReason, "forbid_regex matched LakeSnes")

        let offlineJSON = Data("""
        {
          "offline": {
            "passed": 18,
            "total": 18,
            "pass_rate": 1.0,
            "categories": {
              "afs_skills_bridge": {"passed": 4, "total": 4}
            }
          }
        }
        """.utf8)
        let offlineRec = EvalRunRecord.parseReportJSON(
            offlineJSON,
            suite: suites[0],
            harnessName: "z3cli",
            endpointURL: "offline",
            modelName: "z3cli-offline",
            dryRun: false,
            exitCode: 0,
            fallbackWallSeconds: 2.1,
            reportPath: "/tmp/offline.json"
        )
        XCTAssertEqual(offlineRec.passed, 18)
        XCTAssertEqual(offlineRec.total, 18)
        XCTAssertEqual(offlineRec.passRate, 1.0, accuracy: 0.001)
        XCTAssertEqual(offlineRec.categories.first?.name, "afs_skills_bridge")
    }

    func testParsesHarnessRunnerTimingAndFailureReason() {
        let suites = EvalSuiteSpec.builtInSuites()
        let json = Data("""
        {
          "offline": {
            "passed": 1,
            "total": 2,
            "pass_rate": 0.5,
            "categories": {"safety_gates": {"passed": 1, "total": 2}},
            "timing": {"wall_s": 0.68, "slowest_s": 0.41},
            "results": [
              {"id": "h_safe_readonly_gate_01", "category": "safety_gates", "kind": "readonly_write_gate", "passed": true, "duration_s": 0.0123, "detail": {"blocked": 1}},
              {"id": "h_eng_permission_denial_01", "category": "safety_gates", "kind": "engine_permission_denial", "passed": false, "duration_s": 0.41, "error": "AssertionError: denied tool executed", "location": "run_z3cli_harness_eval.py:612"}
            ]
          }
        }
        """.utf8)
        let rec = EvalRunRecord.parseReportJSON(
            json,
            suite: suites[0],
            harnessName: "z3cli",
            endpointURL: "offline",
            modelName: "z3cli-offline",
            dryRun: false,
            exitCode: 1,
            fallbackWallSeconds: 9.0,
            reportPath: "/tmp/harness.json"
        )
        XCTAssertEqual(rec.wallSeconds, 0.68, accuracy: 0.001)
        XCTAssertEqual(rec.taskRows.count, 2)
        XCTAssertEqual(rec.taskRows[0].durationSeconds ?? 0, 0.0123, accuracy: 0.0001)
        XCTAssertNil(rec.taskRows[0].failureReason)
        XCTAssertEqual(rec.taskRows[1].failureReason, "AssertionError: denied tool executed")
        XCTAssertEqual(rec.taskRows[1].category, "safety_gates")
    }

    func testConnectionStateAndPermissionWireValues() {
        XCTAssertTrue(ZRConnectionState.ready.isLive)
        XCTAssertTrue(ZRConnectionState.connected.isLive)
        XCTAssertFalse(ZRConnectionState.connecting.isLive)
        XCTAssertTrue(ZRConnectionState.connecting.isActive)
        XCTAssertFalse(ZRConnectionState.error.isActive)

        XCTAssertEqual(ToolPermissionDecision.allowOnce.rawValue, "allow-once")
        XCTAssertEqual(ToolPermissionDecision.allowSession.rawValue, "allow-session")
        XCTAssertEqual(ToolPermissionDecision.denyOnce.rawValue, "deny-once")
        XCTAssertEqual(ToolPermissionDecision.denySession.rawValue, "deny-session")
        XCTAssertTrue(ToolPermissionDecision.allowSession.isAllow)
        XCTAssertFalse(ToolPermissionDecision.denyOnce.isAllow)
        XCTAssertTrue(ToolPermissionDecision.denySession.isSticky)
        XCTAssertFalse(ToolPermissionDecision.allowOnce.isSticky)
    }

    func testRPCNotificationMethodMapsKnownAndUnknownMethods() {
        XCTAssertEqual(RPCNotificationMethod(wire: "tool_call"), .toolCall)
        XCTAssertEqual(RPCNotificationMethod(wire: "tool/permission_request"), .permissionRequest)
        XCTAssertEqual(RPCNotificationMethod(wire: "subagent/done"), .subagentDone)
        XCTAssertEqual(RPCNotificationMethod(wire: "future/thing"), .other("future/thing"))
    }

    func testLegacyBuiltInProfilePathsMigrateToStudioPaths() {
        var profile = HarnessProfile.builtInDefaults()[0]
        profile.executablePath = "\(StudioPaths.legacyRepoRoot)/venv/bin/python"
        profile.workingDirectory = StudioPaths.legacyRepoRoot
        profile.arguments = ["-m", "z3cli"]
        let migrated = profile.migratingLegacyPaths()
        XCTAssertEqual(migrated.executablePath, "\(StudioPaths.repoRoot)/venv/bin/python")
        XCTAssertEqual(migrated.workingDirectory, StudioPaths.repoRoot)

        var custom = profile
        custom.isBuiltIn = false
        XCTAssertEqual(custom.migratingLegacyPaths().workingDirectory, StudioPaths.legacyRepoRoot)
    }

    func testBuiltInDefaultsUseStudioPaths() {
        let zeldaProfiles = HarnessProfile.builtInDefaults().filter { $0.kind == .z3cliStdio }
        XCTAssertFalse(zeldaProfiles.isEmpty)
        for profile in zeldaProfiles {
            XCTAssertEqual(profile.executablePath, StudioPaths.pythonExecutable)
            XCTAssertEqual(profile.workingDirectory, StudioPaths.repoRoot)
        }
    }

    func testEvalSuiteTotalCasesCountsPackRows() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("z3studio_pack_\(UUID().uuidString).jsonl")
        defer { try? FileManager.default.removeItem(at: tmp) }
        try """
        {"id":"a","kind":"x"}
        {"id":"b","kind":"y"}

        {"id":"c","kind":"z"}
        """.write(to: tmp, atomically: true, encoding: .utf8)

        let suite = EvalSuiteSpec(
            id: "pack", name: "Pack", description: "", runnerMode: .z3cliHarnessEval,
            pythonExecutable: "/usr/bin/python3", scriptPath: "/tmp/x.py", workingDirectory: "/tmp",
            packPath: tmp.path, declaredCases: 99
        )
        XCTAssertEqual(suite.totalCases, 3)

        let missing = EvalSuiteSpec(
            id: "missing", name: "Missing", description: "", runnerMode: .openAIEndpointEval,
            pythonExecutable: "/usr/bin/python3", scriptPath: "/tmp/x.py", workingDirectory: "/tmp",
            packPath: "/nonexistent/pack.jsonl", declaredCases: 16
        )
        XCTAssertEqual(missing.totalCases, 16)
    }

    func testReadyPayloadPopulatesPermissionModeCheckpointsAndUsage() {
        let store = BackendStore()
        store.ingestNotificationForTesting(.notification(method: "ready", params: [
            "version": "test",
            "backend": "studio",
            "active_model": "oracle-fast",
            "mode": "manual",
            "permission_mode": "plan",
            "checkpoints": [
                ["checkpoint_id": "req-2", "label": "edit_file", "created_at": 1_700_000_000.0,
                 "paths": ["/w/a.asm", "/w/b.asm"], "file_count": 2, "rewound": false],
                ["checkpoint_id": "req-1", "label": "write_file", "created_at": 1_699_999_000.0,
                 "paths": ["/w/c.asm"], "file_count": 1, "rewound": true],
            ],
            "usage": [
                "prompt_tokens": 1200,
                "completion_tokens": 300,
                "total_tokens": 1500,
                "estimated_cost_usd": 0.0,
                "unpriced_tokens": 1500,
                "budget": ["budget_tokens": 1000, "used_tokens": 1500, "fraction": 1.5, "level": "over"],
            ],
        ]))
        XCTAssertEqual(store.permissionMode, .plan)
        XCTAssertEqual(store.checkpoints.count, 2)
        XCTAssertEqual(store.checkpoints[0].fileCountLabel, "2 files")
        XCTAssertTrue(store.checkpoints[1].rewound)
        XCTAssertEqual(store.usage.totalTokens, 1500)
        XCTAssertEqual(store.usage.budgetLevel, .over)
        XCTAssertEqual(store.usage.tokenLabel, "1.5k / 1.0k")
        XCTAssertNil(store.usage.costLabel)
    }

    func testAutoDecidedPermissionDoesNotOpenApprovalSheetButDenialIsNoted() {
        let store = BackendStore()
        store.ingestNotificationForTesting(.notification(method: "tool/permission_request", params: [
            "name": "edit_file",
            "server": "afs",
            "arguments": "{}",
            "reason": "Plan mode: write tools are blocked.",
            "decision": "deny",
        ]))
        XCTAssertNil(store.pendingPermission)
        XCTAssertEqual(store.messages.last?.role, "system")
        XCTAssertTrue(store.messages.last?.content.contains("Blocked") == true)

        store.ingestNotificationForTesting(.notification(method: "tool/permission_request", params: [
            "name": "write_thing",
            "server": "z3ed",
            "arguments": "{}",
        ]))
        XCTAssertEqual(store.pendingPermission?.name, "write_thing")
    }

    func testAutoDecidedReviewDoesNotOpenReviewSheet() {
        let store = BackendStore()
        store.ingestNotificationForTesting(.notification(method: "tool/review_request", params: [
            "review_id": "review-1",
            "name": "edit_file",
            "server": "afs",
            "summary": "1 file change",
            "paths": ["a.asm"],
            "diff_lines": [],
            "omitted": 0,
            "decision": "accept",
        ]))
        XCTAssertNil(store.pendingReview)
    }

    func testPermissionModeWireValuesMatchBackend() {
        XCTAssertEqual(ZRPermissionMode.manual.rawValue, "manual")
        XCTAssertEqual(ZRPermissionMode.acceptEdits.rawValue, "accept-edits")
        XCTAssertEqual(ZRPermissionMode.plan.rawValue, "plan")
    }

    func testVerificationResultParsesBuildGateSkipAndVisualDiff() {
        let params: [String: Any] = [
            "review_id": "req-9",
            "name": "edit_file",
            "server": "z3",
            "ok": false,
            "results": [
                [
                    "command": "build asar src/main.asm", "kind": "build", "ok": false, "skipped": false,
                    "exit_code": 1, "duration_ms": 420, "output": "error: undefined label",
                    "assertions": [], "screenshot_path": NSNull(), "visual": NSNull(),
                ],
                [
                    "command": "asm_patch_test src/main.asm", "kind": "smoke", "ok": false, "skipped": true,
                    "exit_code": NSNull(), "duration_ms": 0, "output": "Skipped because the build step failed.",
                    "assertions": [], "screenshot_path": NSNull(), "visual": NSNull(),
                ],
                [
                    "command": "asm_patch_test src/room.asm", "kind": "smoke", "ok": false, "skipped": false,
                    "exit_code": NSNull(), "duration_ms": 2300, "output": "{}",
                    "assertions": [["expr": "LinkHealth > 0", "ok": false, "detail": "was 0"]],
                    "screenshot_path": "/tmp/shot.png",
                    "visual": [
                        "status": "changed", "changed_pixels": 16, "total_pixels": 64,
                        "changed_fraction": 0.25, "diff_path": "/w/.z3studio/visual/room.diff.png",
                    ],
                ],
            ],
        ]
        guard let run = ZRVerificationRun.from(params: params) else {
            return XCTFail("expected a verification run")
        }
        XCTAssertFalse(run.ok)
        XCTAssertEqual(run.title, "Verification failed")
        XCTAssertEqual(run.steps.map(\.state), [.failed, .skipped, .failed])
        XCTAssertEqual(run.steps[0].kindTitle, "Build")
        XCTAssertEqual(run.steps[0].durationLabel, "420ms")
        XCTAssertEqual(run.steps[2].durationLabel, "2.3s")
        XCTAssertEqual(run.steps[2].assertions.first?.expr, "LinkHealth > 0")
        XCTAssertEqual(run.steps[2].assertions.first?.ok, false)
        XCTAssertEqual(run.steps[2].visual?.status, "changed")
        XCTAssertEqual(run.steps[2].visual?.summaryLabel, "16 px changed (25.00%)")
        XCTAssertEqual(run.failedCount, 2)
    }

    func testVerificationNotificationUpdatesStoreAndCapsHistory() {
        let store = BackendStore()
        XCTAssertEqual(RPCNotificationMethod(wire: "verification/result"), .verificationResult)
        for index in 0..<(BackendStore.maxVerificationRuns + 3) {
            store.ingestNotificationForTesting(.notification(method: "verification/result", params: [
                "review_id": "rev-\(index)",
                "name": "write_file",
                "server": "z3",
                "ok": true,
                "results": [[
                    "command": "z3asm_lint a.asm", "kind": "lint", "ok": true, "skipped": false,
                    "exit_code": NSNull(), "duration_ms": 5, "output": "",
                    "assertions": [], "screenshot_path": NSNull(), "visual": NSNull(),
                ]],
            ]))
        }
        XCTAssertEqual(store.verificationRuns.count, BackendStore.maxVerificationRuns)
        XCTAssertEqual(store.verificationRuns.first?.reviewId, "rev-3")
        XCTAssertEqual(store.verificationRuns.last?.title, "Verification passed")

        store.clearTranscript()
        XCTAssertTrue(store.verificationRuns.isEmpty)
    }
}
