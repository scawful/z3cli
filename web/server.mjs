#!/usr/bin/env node
/**
 * z3studio-web: Local HTTP + WebSocket bridge for `z3cli --serve`.
 *
 * Zero external npm dependencies (uses Node built-ins + RFC 6455 WebSocket).
 * Spawns `z3cli --serve` over stdio and proxies NDJSON lines 1-to-1 to the
 * browser UI, plus serves a read-only workspace file browser scoped to --workspace.
 */

import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PUBLIC_DIR = path.join(__dirname, "public");
const REPO_ROOT = path.resolve(__dirname, "..");

function parseArgs(argv) {
  const opts = {
    host: process.env.Z3STUDIO_WEB_HOST || "127.0.0.1",
    port: Number(process.env.Z3STUDIO_WEB_PORT || 4173),
    python: process.env.Z3CLI_PYTHON || "",
    workspace: process.env.Z3CLI_WORKSPACE || "",
    rom: process.env.Z3CLI_ROM || "",
    serveArgs: [],
  };

  let inServe = false;
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--") {
      inServe = true;
      continue;
    }
    if (inServe) {
      opts.serveArgs.push(a);
      continue;
    }
    if (a === "--host" && argv[i + 1]) opts.host = argv[++i];
    else if (a === "--port" && argv[i + 1]) opts.port = Number(argv[++i]);
    else if (a === "--python" && argv[i + 1]) opts.python = argv[++i];
    else if (a === "--workspace" && argv[i + 1]) opts.workspace = argv[++i];
    else if (a === "--rom" && argv[i + 1]) opts.rom = argv[++i];
    else opts.serveArgs.push(a);
  }

  if (!opts.python) {
    const winPy = path.join(REPO_ROOT, ".venv-win", "Scripts", "python.exe");
    const macPy = path.join(REPO_ROOT, "venv", "bin", "python");
    if (fs.existsSync(winPy)) opts.python = winPy;
    else if (fs.existsSync(macPy)) opts.python = macPy;
    else opts.python = process.platform === "win32" ? "python" : "python3";
  }

  return opts;
}

const OPTS = parseArgs(process.argv.slice(2));
const WORKSPACE_ROOT = OPTS.workspace ? path.resolve(OPTS.workspace) : REPO_ROOT;

// ---------------------------------------------------------------------------
// Minimal RFC 6455 WebSocket implementation (text frames, ping/pong, close)
// ---------------------------------------------------------------------------
const WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

function encodeFrame(opcode, payloadBuf) {
  const len = payloadBuf.length;
  let header;
  if (len < 126) {
    header = Buffer.alloc(2);
    header[0] = 0x80 | opcode;
    header[1] = len;
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payloadBuf]);
}

function attachWebSocket(socket, onMessage, onClose) {
  let buf = Buffer.alloc(0);
  let closed = false;
  let fragmented = null;

  const sendText = (text) => {
    if (closed || socket.destroyed) return;
    try {
      socket.write(encodeFrame(0x1, Buffer.from(text, "utf8")));
    } catch {
      // ignore write-after-close
    }
  };

  const close = () => {
    if (closed) return;
    closed = true;
    try {
      socket.write(encodeFrame(0x8, Buffer.alloc(0)));
      socket.end();
    } catch {
      // ignore
    }
    onClose();
  };

  socket.on("data", (chunk) => {
    buf = Buffer.concat([buf, chunk]);
    while (buf.length >= 2) {
      const b0 = buf[0];
      const b1 = buf[1];
      const fin = (b0 & 0x80) !== 0;
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
      let payloadLen = b1 & 0x7f;
      let offset = 2;

      if (payloadLen === 126) {
        if (buf.length < 4) return;
        payloadLen = buf.readUInt16BE(2);
        offset = 4;
      } else if (payloadLen === 127) {
        if (buf.length < 10) return;
        payloadLen = Number(buf.readBigUInt64BE(2));
        offset = 10;
      }

      const maskLen = masked ? 4 : 0;
      if (buf.length < offset + maskLen + payloadLen) return;

      const mask = masked ? buf.subarray(offset, offset + 4) : null;
      offset += maskLen;
      const payload = Buffer.from(buf.subarray(offset, offset + payloadLen));
      buf = buf.subarray(offset + payloadLen);

      if (mask) {
        for (let i = 0; i < payload.length; i++) {
          payload[i] ^= mask[i & 3];
        }
      }

      if (opcode === 0x8) {
        close();
        return;
      } else if (opcode === 0x9) {
        if (!closed && !socket.destroyed) socket.write(encodeFrame(0xA, payload));
      } else if (opcode === 0xA) {
        // pong
      } else if (opcode === 0x1 || opcode === 0x0) {
        if (!fin) {
          fragmented = fragmented ? Buffer.concat([fragmented, payload]) : payload;
        } else {
          const full = fragmented ? Buffer.concat([fragmented, payload]) : payload;
          fragmented = null;
          onMessage(full.toString("utf8"));
        }
      }
    }
  });

  socket.on("close", () => {
    if (!closed) {
      closed = true;
      onClose();
    }
  });
  socket.on("error", () => {
    if (!closed) {
      closed = true;
      onClose();
    }
  });

  return { sendText, close };
}

// ---------------------------------------------------------------------------
// Workspace read-only browser helpers (strictly confined to WORKSPACE_ROOT)
// ---------------------------------------------------------------------------
const IGNORED_DIRS = new Set([
  ".git",
  "node_modules",
  ".venv",
  ".venv-win",
  "venv",
  "__pycache__",
  ".pytest_cache",
  ".ruff_cache",
  "build",
  "dist",
]);

function safeResolveWorkspace(relPath) {
  const cleaned = String(relPath || "").replace(/\\/g, "/").replace(/^\/+/, "");
  const full = path.resolve(WORKSPACE_ROOT, cleaned);
  if (full !== WORKSPACE_ROOT && !full.startsWith(WORKSPACE_ROOT + path.sep)) {
    return null;
  }
  return full;
}

function listWorkspaceDir(relPath) {
  const full = safeResolveWorkspace(relPath);
  if (!full || !fs.existsSync(full) || !fs.statSync(full).isDirectory()) {
    return { error: "Directory not found" };
  }
  const entries = fs.readdirSync(full, { withFileTypes: true })
    .filter((d) => !IGNORED_DIRS.has(d.name) && !d.name.startsWith("._"))
    .map((d) => {
      const childRel = relPath ? `${relPath.replace(/\/+$/, "")}/${d.name}` : d.name;
      return {
        name: d.name,
        path: childRel,
        isDir: d.isDirectory(),
      };
    })
    .sort((a, b) => Number(b.isDir) - Number(a.isDir) || a.name.localeCompare(b.name));
  return { root: WORKSPACE_ROOT, path: relPath || "", entries };
}

function readWorkspaceFile(relPath) {
  const full = safeResolveWorkspace(relPath);
  if (!full || !fs.existsSync(full) || !fs.statSync(full).isFile()) {
    return { error: "File not found" };
  }
  const stat = fs.statSync(full);
  if (stat.size > 512 * 1024) {
    return { error: `File too large to preview (${Math.round(stat.size / 1024)} KB)` };
  }
  const content = fs.readFileSync(full, "utf8");
  return { path: relPath, size: stat.size, content };
}

// ---------------------------------------------------------------------------
// Static file server + API + WS upgrade
// ---------------------------------------------------------------------------
const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || "/", `http://${req.headers.host || "127.0.0.1"}`);

  if (url.pathname === "/api/meta") {
    res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
    res.end(JSON.stringify({
      workspace: WORKSPACE_ROOT,
      rom: OPTS.rom,
      serveArgs: OPTS.serveArgs,
      python: OPTS.python,
      platform: process.platform,
    }));
    return;
  }

  if (url.pathname === "/api/files") {
    const data = listWorkspaceDir(url.searchParams.get("dir") || "");
    res.writeHead(data.error ? 400 : 200, { "Content-Type": "application/json; charset=utf-8" });
    res.end(JSON.stringify(data));
    return;
  }

  if (url.pathname === "/api/file") {
    const data = readWorkspaceFile(url.searchParams.get("path") || "");
    res.writeHead(data.error ? 400 : 200, { "Content-Type": "application/json; charset=utf-8" });
    res.end(JSON.stringify(data));
    return;
  }

  if (url.pathname === "/api/health") {
    res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
    res.end(JSON.stringify({ ok: true, workspace: WORKSPACE_ROOT }));
    return;
  }

  let filePath = url.pathname === "/" ? "/index.html" : url.pathname;
  const resolved = path.resolve(PUBLIC_DIR, "." + filePath);
  if (!resolved.startsWith(PUBLIC_DIR) || !fs.existsSync(resolved) || fs.statSync(resolved).isDirectory()) {
    res.writeHead(404, { "Content-Type": "text/plain" });
    res.end("Not found");
    return;
  }
  const ext = path.extname(resolved);
  res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
  fs.createReadStream(resolved).pipe(res);
});

server.on("upgrade", (req, socket) => {
  const url = new URL(req.url || "/", `http://${req.headers.host || "127.0.0.1"}`);
  if (url.pathname !== "/ws") {
    socket.destroy();
    return;
  }
  const key = req.headers["sec-websocket-key"];
  if (!key) {
    socket.destroy();
    return;
  }
  const accept = crypto.createHash("sha1").update(key + WS_MAGIC).digest("base64");
  socket.write(
    "HTTP/1.1 101 Switching Protocols\r\n" +
    "Upgrade: websocket\r\n" +
    "Connection: Upgrade\r\n" +
    `Sec-WebSocket-Accept: ${accept}\r\n\r\n`
  );

  const args = ["-m", "z3cli", "--serve", ...OPTS.serveArgs];
  if (OPTS.workspace && !args.includes("--workspace")) {
    args.push("--workspace", WORKSPACE_ROOT);
  }
  if (OPTS.rom && !args.includes("--rom")) {
    args.push("--rom", OPTS.rom);
  }

  console.log(`[z3studio-web] spawning: ${OPTS.python} ${args.join(" ")}`);
  const proc = spawn(OPTS.python, args, {
    cwd: REPO_ROOT,
    env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUNBUFFERED: "1" },
    stdio: ["pipe", "pipe", "pipe"],
  });

  let stdoutBuf = "";
  let ws;

  const cleanup = () => {
    try {
      if (!proc.killed) {
        proc.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "shutdown" }) + "\n");
        proc.stdin.end();
        setTimeout(() => {
          if (!proc.killed) proc.kill();
        }, 1200);
      }
    } catch {
      try { proc.kill(); } catch {}
    }
  };

  ws = attachWebSocket(
    socket,
    (text) => {
      if (!proc.killed && proc.stdin.writable) {
        proc.stdin.write(text.endsWith("\n") ? text : text + "\n");
      }
    },
    cleanup
  );

  proc.stdout.on("data", (chunk) => {
    stdoutBuf += chunk.toString("utf8");
    const lines = stdoutBuf.split(/\r?\n/);
    stdoutBuf = lines.pop() || "";
    for (const line of lines) {
      if (line.trim()) ws.sendText(line);
    }
  });

  proc.stderr.on("data", (chunk) => {
    const text = chunk.toString("utf8").trim();
    if (text) {
      console.error("[z3cli stderr]", text);
      ws.sendText(JSON.stringify({ jsonrpc: "2.0", method: "studio/stderr", params: { text } }));
    }
  });

  proc.on("exit", (code) => {
    ws.sendText(JSON.stringify({ jsonrpc: "2.0", method: "studio/exit", params: { code } }));
    ws.close();
  });
});

server.listen(OPTS.port, OPTS.host, () => {
  console.log(`[z3studio-web] listening on http://${OPTS.host}:${OPTS.port}`);
  console.log(`[z3studio-web] workspace: ${WORKSPACE_ROOT}`);
});
