import Foundation

/// Machine-specific locations used by Z3Studio.
///
/// Every value can be overridden with an environment variable so the app is not
/// tied to one checkout or account. Defaults are resolved relative to the home
/// directory, never to a literal user path.
public enum StudioPaths {
    private static var env: [String: String] { ProcessInfo.processInfo.environment }

    private static func value(_ key: String, default fallback: @autoclosure () -> String) -> String {
        if let raw = env[key]?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty {
            return (raw as NSString).expandingTildeInPath
        }
        return fallback()
    }

    public static var homeDirectory: String {
        #if os(macOS)
        return FileManager.default.homeDirectoryForCurrentUser.path
        #else
        return NSHomeDirectory()
        #endif
    }

    /// z3cli checkout. Override with `Z3CLI_REPO_ROOT`.
    public static var repoRoot: String {
        value("Z3CLI_REPO_ROOT", default: "\(homeDirectory)/src/hobby/z3cli")
    }

    /// Python used to launch `z3cli --serve`. Override with `Z3CLI_PYTHON`.
    public static var pythonExecutable: String {
        value("Z3CLI_PYTHON", default: "\(repoRoot)/venv/bin/python")
    }

    /// Oracle of Secrets workspace (ROM project). Override with `Z3CLI_WORKSPACE`.
    public static var oracleWorkspace: String {
        value("Z3CLI_WORKSPACE", default: "\(homeDirectory)/src/hobby/oracle-of-secrets")
    }

    /// Zelda worktree that holds the external Oracle eval scripts. Override with `Z3STUDIO_ZELDA_EVAL_ROOT`.
    public static var zeldaEvalRoot: String {
        value("Z3STUDIO_ZELDA_EVAL_ROOT", default: "\(homeDirectory)/src/worktrees/zelda-v2-reset-20261120")
    }

    /// Directory containing the `asar` binary. Override with `Z3STUDIO_ASAR_BIN_DIR`.
    public static var asarBinDirectory: String {
        value("Z3STUDIO_ASAR_BIN_DIR", default: "\(homeDirectory)/src/third_party/asar-repo/build/asar/bin")
    }

    /// Path to a `llama-server` binary. Override with `Z3STUDIO_LLAMA_SERVER`.
    public static var llamaServerBinary: String {
        value("Z3STUDIO_LLAMA_SERVER", default: "\(homeDirectory)/tools/llama.cpp-b12973-arm64/llama-b12973/llama-server")
    }

    /// GGUF model served by the managed local server. Override with `Z3STUDIO_LLAMA_MODEL`.
    public static var llamaModelPath: String {
        value("Z3STUDIO_LLAMA_MODEL", default: "\(homeDirectory)/models/gguf/base/Qwen4-35B-A3B-Q4_K_M.gguf")
    }

    /// Prefix written into profiles by earlier builds. Profiles that still carry it are rewritten on load.
    static let legacyRepoRoot = "/Users/scawful/src/hobby/z3cli"

    /// Extra PATH entries for subprocesses (harnesses and evals).
    public static var extraToolPaths: [String] {
        [
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "\(homeDirectory)/.local/bin",
            asarBinDirectory,
        ]
    }
}
