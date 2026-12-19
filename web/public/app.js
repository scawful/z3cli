(() => {
  const $ = (id) => document.getElementById(id);

  const statusDot = $("status-dot");
  const statusLabel = $("status-label");
  const metaModel = $("meta-model");
  const metaBackend = $("meta-backend");
  const metaWorkspace = $("meta-workspace");
  const metaRom = $("meta-rom");
  const topbarModel = $("topbar-model");
  const topbarRoute = $("topbar-route");
  const chatScroll = $("chat-scroll");
  const chatColumn = $("chat-column");
  const emptyHero = $("empty-hero");
  const composerInput = $("composer-input");
  const btnSend = $("btn-send");
  const btnStop = $("btn-stop");
  const permBanner = $("permission-banner");
  const permDetail = $("perm-detail");
  const permArgs = $("perm-args");
  const fileBreadcrumb = $("file-breadcrumb");
  const fileList = $("file-list");
  const fileModal = $("file-modal");
  const modalFilePath = $("modal-file-path");
  const modalFileContent = $("modal-file-content");

  let ws = null;
  let rpcId = 1;
  const pendingRpc = new Map();
  let isStreaming = false;
  let activeTurn = null;
  let currentDir = "";
  let previewedFilePath = "";
  let taskQueue = [];
  let queueRunning = false;

  const REAL_OOS_TASKS = [
    {
      id: "bank-headroom",
      title: "Audit Bank $31/$2B/$76/$79 Headroom",
      desc: "Bank $31 (~70 B left), Bank $2B ($2BF000), freed $76/$79/$7E",
      prompt: "Inspect Config/allocation_ownership.json and report remaining headroom in Bank $31 (near 70 B left after Core/oam_alloc_guard.asm), Bank $2B (ganondorf_cinema.asm near $2BF000), and newly freed Banks $76, $79, and $7E. Recommend the safest spill targets.",
    },
    {
      id: "gauntlet-triage",
      title: "Triage Wayward & Ranch Gauntlet Fails",
      desc: "ranch_epona_and_ow11 (lag00=3) & wayward_villager_collision",
      prompt: "Inspect Tests/test_ranch_npcs_and_powder_malon.py, Tests/test_town_sprite_thinning_guard.py, and Scripts/QA/lakesnes_gauntlet.py to diagnose why ranch_epona_and_ow11 (lag00=3) and wayward_villager_collision (48 vs 50 talks) fail on master.",
    },
    {
      id: "oam-overrun",
      title: "Audit OAM Guard & Helmet ChuChu ($79)",
      desc: "SoldierPrep $06902A guard + Bank $79 subtype >= $04",
      prompt: "Inspect Core/oam_alloc_guard.asm and Sprites/Enemies/helmet_chuchu.asm (recently moved to Bank $79). Verify the SoldierPrep $06902A OAM window reallocation and subtype >= $04 fallback have no bank or DBR hazards.",
    },
    {
      id: "msg-overflow",
      title: "Verify Bank $76 Message Overflow",
      desc: "13 spilled messages ($28B, $2B8-$2C3) & $76F060 boundary",
      prompt: "Inspect Data/dialogue/expanded_messages.json and Scripts/Build/validate_expanded_message_source.py for the 13 spilled messages ($28B, $2B8-$2C3) in $768000-$76EFFF. Confirm Bank $2F tail reserve and $76F060 (Manta_CarryRiderOrbs_Long) boundary safety.",
    },
    {
      id: "glacier-igloo",
      title: "Debug Glacier Igloo ($BE/$BF W4 $FC)",
      desc: "Trace z3ed save side effect on $BE/$BF placement",
      prompt: "Inspect Scripts/Build/special_overworld_resources.py and Data/graphics/glacier_igloo/gFC_slot0.txt to trace why W4 $FC Glacier Igloo placement on maps $BE/$BF hits a z3ed save side effect.",
    },
    {
      id: "ganon-cinema",
      title: "Review Ganondorf Cinema & Keep $012C",
      desc: "CineFx_FrameTick CGADSUB $23 & Entrance $75 camera clamp",
      prompt: "Inspect Sprites/Bosses/ganondorf_cinema.asm and Tests/test_ganondorf_cinema.py. Verify CineFx_FrameTick CGADSUB $23 vs LayerEffect_Ganon, hit-stop re-arming, and what Entrance $75 needs for the 512x512 Keep $012C camera.",
    },
  ];

  // -------------------------------------------------------------------------
  // Theme switcher
  // -------------------------------------------------------------------------
  const savedTheme = localStorage.getItem("z3studio.theme") || "hyrule";
  setTheme(savedTheme);

  function setTheme(name) {
    document.documentElement.setAttribute("data-theme", name);
    localStorage.setItem("z3studio.theme", name);
    document.querySelectorAll(".palette-dots .dot").forEach((b) => {
      b.classList.toggle("active", b.dataset.palette === name);
    });
  }

  document.querySelectorAll(".palette-dots .dot").forEach((btn) => {
    btn.addEventListener("click", () => setTheme(btn.dataset.palette));
  });

  // -------------------------------------------------------------------------
  // Markdown + 65816 ASM renderer
  // -------------------------------------------------------------------------
  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function highlight65816(code) {
    return code
      .split("\n")
      .map((line) => {
        const escaped = escapeHtml(line);
        const cmtIdx = escaped.indexOf(";");
        let body = cmtIdx >= 0 ? escaped.slice(0, cmtIdx) : escaped;
        const cmt = cmtIdx >= 0 ? `<span class="tok-cmt">${escaped.slice(cmtIdx)}</span>` : "";

        body = body
          .replace(/(^|\s)(\.[A-Za-z_][\w]*|[A-Za-z_][\w]*:)/g, '$1<span class="tok-lbl">$2</span>')
          .replace(/(![A-Za-z_][\w]*)/g, '<span class="tok-def">$1</span>')
          .replace(/(#?\$[0-9A-Fa-f]{2,6})/g, '<span class="tok-hex">$1</span>')
          .replace(
            /\b(LDA|LDX|LDY|STA|STX|STY|STZ|REP|SEP|JSL|JSR|RTL|RTS|JML|JMP|BRA|BRL|BEQ|BNE|BCC|BCS|BMI|BPL|PHP|PLP|PHA|PLA|PHX|PLX|PHY|PLY|PHB|PLB|PHK|PHD|PLD|ADC|SBC|CMP|CPX|CPY|AND|ORA|EOR|BIT|INC|DEC|INX|INY|DEX|DEY|ASL|LSR|ROL|ROR|TAX|TXA|TAY|TYA|TCD|TDC|XBA|CLC|SEC|NOP|WAI|RTI|MVN|MVP)(\.[bwlBWL])?\b/g,
            '<span class="tok-op">$1$2</span>'
          );
        return body + cmt;
      })
      .join("\n");
  }

  function renderMarkdown(raw) {
    if (!raw) return "";
    const parts = raw.split(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g);
    let html = "";
    for (let i = 0; i < parts.length; i++) {
      if (i % 3 === 0) {
        const prose = parts[i];
        if (!prose) continue;
        const escaped = escapeHtml(prose)
          .replace(/`([^`\n]+)`/g, '<code class="inline-code">$1</code>')
          .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
          .replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
        const paragraphs = escaped.split(/\n{2,}/).map((p) => {
          const trimmed = p.trim();
          if (!trimmed) return "";
          if (/^[-*] /m.test(trimmed)) {
            const items = trimmed
              .split("\n")
              .map((l) => `<li>${l.replace(/^[-*] /, "")}</li>`)
              .join("");
            return `<ul>${items}</ul>`;
          }
          return `<p>${trimmed.replace(/\n/g, "<br/>")}</p>`;
        });
        html += paragraphs.join("");
      } else if (i % 3 === 1) {
        const lang = (parts[i] || "").toLowerCase();
        const code = (parts[i + 1] || "").replace(/\n$/, "");
        const lines = code.split("\n").length;
        const isAsm = ["asm", "65816", "snes", "asar", "x65816"].includes(lang) || /\b(LDA|STA|REP|SEP|JSL|RTL)\b/.test(code);
        const highlighted = isAsm ? highlight65816(code) : escapeHtml(code);
        const label = isAsm && !lang ? "65816 ASM" : (lang || "code");
        const encoded = encodeURIComponent(code);
        html += `
          <div class="code-block">
            <div class="code-header">
              <span class="code-lang">${escapeHtml(label)} · ${lines} lines</span>
              <button class="btn-ghost btn-xs copy-code-btn" data-code="${encoded}">Copy</button>
            </div>
            <pre class="code-pre mono">${highlighted}</pre>
          </div>`;
        i++;
      }
    }
    return html;
  }

  chatColumn.addEventListener("click", (e) => {
    const btn = e.target.closest(".copy-code-btn");
    if (!btn) return;
    const text = decodeURIComponent(btn.dataset.code || "");
    navigator.clipboard.writeText(text).then(() => {
      const old = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => (btn.textContent = old), 1200);
    });
  });

  // -------------------------------------------------------------------------
  // Chat turn rendering
  // -------------------------------------------------------------------------
  function scrollToBottom() {
    chatScroll.scrollTop = chatScroll.scrollHeight;
  }

  function hideHero() {
    if (emptyHero) emptyHero.classList.add("hidden");
  }

  function appendUserBubble(text) {
    hideHero();
    const div = document.createElement("div");
    div.className = "msg-user";
    div.textContent = text;
    chatColumn.appendChild(div);
    scrollToBottom();
  }

  function appendSystemNote(text) {
    hideHero();
    const div = document.createElement("div");
    div.className = "msg-system mono";
    div.textContent = text;
    chatColumn.appendChild(div);
    scrollToBottom();
  }

  function ensureAssistantTurn() {
    if (activeTurn) return activeTurn;
    hideHero();
    const root = document.createElement("div");
    root.className = "msg-assistant";

    const meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.innerHTML = `<span class="msg-author">${escapeHtml(topbarModel.textContent)}</span><span class="turn-status">Thinking…</span>`;
    root.appendChild(meta);

    const thinkDetails = document.createElement("details");
    thinkDetails.className = "thinking-box hidden";
    thinkDetails.innerHTML = `<summary>Reasoning</summary><div class="thinking-body mono"></div>`;
    root.appendChild(thinkDetails);

    const toolsWrap = document.createElement("div");
    toolsWrap.className = "tools-wrap";
    root.appendChild(toolsWrap);

    const body = document.createElement("div");
    body.className = "md-body";
    root.appendChild(body);

    chatColumn.appendChild(root);
    activeTurn = {
      root,
      statusEl: meta.querySelector(".turn-status"),
      thinkDetails,
      thinkBody: thinkDetails.querySelector(".thinking-body"),
      toolsWrap,
      body,
      thinking: "",
      content: "",
      tools: new Map(),
    };
    scrollToBottom();
    return activeTurn;
  }

  function setStreaming(flag) {
    isStreaming = flag;
    btnStop.classList.toggle("hidden", !flag);
    btnSend.disabled = flag;
  }

  // -------------------------------------------------------------------------
  // WebSocket JSON-RPC 2.0 client
  // -------------------------------------------------------------------------
  function setStatus(state, label) {
    statusDot.className = `status-dot ${state}`;
    statusLabel.textContent = label;
  }

  function sendRpc(method, params = {}) {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      appendSystemNote("Not connected to z3cli --serve.");
      return Promise.reject(new Error("disconnected"));
    }
    const id = rpcId++;
    ws.send(JSON.stringify({ jsonrpc: "2.0", id, method, params }));
    return new Promise((resolve, reject) => {
      pendingRpc.set(id, { resolve, reject });
    });
  }

  function connect() {
    if (ws) {
      try { ws.close(); } catch {}
    }
    setStatus("connecting", "Starting z3cli…");
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws`);

    ws.onopen = () => setStatus("connecting", "Handshaking…");
    ws.onclose = () => {
      setStatus("error", "Disconnected");
      setStreaming(false);
    };
    ws.onerror = () => setStatus("error", "Socket error");

    ws.onmessage = (evt) => {
      let msg;
      try {
        msg = JSON.parse(evt.data);
      } catch {
        return;
      }

      if (msg.id !== undefined && pendingRpc.has(msg.id)) {
        const { resolve, reject } = pendingRpc.get(msg.id);
        pendingRpc.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message || JSON.stringify(msg.error)));
        else resolve(msg.result);
        return;
      }

      handleNotification(msg.method, msg.params || {});
    };
  }

  function handleNotification(method, p) {
    if (method === "ready") {
      setStatus("ready", "Ready");
      const model = p.llamacpp_model || p.active_model || p.model || "somaria-27b-v2p7";
      const backend = p.backend || "llamacpp";
      metaModel.textContent = model;
      topbarModel.textContent = model;
      metaBackend.textContent = p.llamacpp_node ? `${backend} (${p.llamacpp_node})` : backend;
      if (p.workspace) {
        metaWorkspace.textContent = p.workspace.split(/[\\/]/).pop() || p.workspace;
        metaWorkspace.title = p.workspace;
      }
      if (p.rom_path) {
        metaRom.textContent = p.rom_path.split(/[\\/]/).pop() || p.rom_path;
        metaRom.title = p.rom_path;
      }
      if (p.permission_mode) {
        if (p.permission_mode === "manual") {
          sendRpc("command", { cmd: "/permission-mode", args: ["auto-read"] }).catch(() => {});
          highlightPermMode("auto-read");
        } else {
          highlightPermMode(p.permission_mode);
        }
      }
      return;
    }

    if (method === "routing/decision") {
      if (p.target) topbarRoute.textContent = `routed → ${p.target} (${p.reason || "direct"})`;
      return;
    }

    if (method === "thinking") {
      const turn = ensureAssistantTurn();
      turn.thinking += p.delta || "";
      turn.thinkDetails.classList.remove("hidden");
      turn.thinkBody.textContent = turn.thinking;
      turn.statusEl.textContent = "Reasoning…";
      scrollToBottom();
      return;
    }

    if (method === "text") {
      const turn = ensureAssistantTurn();
      turn.content += p.delta || "";
      turn.body.innerHTML = renderMarkdown(turn.content);
      turn.statusEl.textContent = "Streaming…";
      scrollToBottom();
      return;
    }

    if (method === "tool_call") {
      const turn = ensureAssistantTurn();
      const key = p.call_id || `${p.name}-${turn.tools.size}`;
      const details = document.createElement("details");
      details.className = "tool-card";
      const srv = p.server ? `${p.server} · ` : "";
      details.innerHTML = `
        <summary>
          <span class="tool-pill">RUNNING</span>
          <span>${escapeHtml(srv + (p.name || "tool"))}</span>
        </summary>
        <div class="tool-detail mono">${escapeHtml(typeof p.arguments === "string" ? p.arguments : JSON.stringify(p.arguments || {}, null, 2))}</div>
      `;
      turn.toolsWrap.appendChild(details);
      turn.tools.set(key, details);
      turn.statusEl.textContent = `Running ${p.name || "tool"}…`;
      scrollToBottom();
      return;
    }

    if (method === "tool_result") {
      const turn = ensureAssistantTurn();
      const card = (p.call_id && turn.tools.get(p.call_id)) || Array.from(turn.tools.values()).pop();
      if (card) {
        const pill = card.querySelector(".tool-pill");
        if (pill) {
          pill.textContent = "DONE";
          pill.classList.add("done");
        }
        const resDiv = document.createElement("div");
        resDiv.className = "tool-detail mono";
        const raw = typeof p.result === "string" ? p.result : JSON.stringify(p.result, null, 2);
        resDiv.textContent = raw.length > 4000 ? raw.slice(0, 4000) + "\n… [truncated]" : raw;
        card.appendChild(resDiv);
      }
      scrollToBottom();
      return;
    }

    if (method === "tool/permission_request") {
      if (p.is_auto_decided) {
        if (p.decision === "deny") {
          appendSystemNote(`Blocked tool: ${p.server ? p.server + " · " : ""}${p.name}`);
        }
        return;
      }
      permDetail.textContent = `${p.server ? p.server + " · " : ""}${p.name || "tool"}`;
      permArgs.textContent = typeof p.arguments === "string" ? p.arguments : JSON.stringify(p.arguments || {}, null, 2);
      permArgs.classList.add("hidden");
      permBanner.classList.remove("hidden");
      return;
    }

    if (method === "done") {
      if (activeTurn) {
        activeTurn.statusEl.textContent = "Done";
        if (!activeTurn.content && activeTurn.thinking) {
          activeTurn.thinkDetails.open = true;
        }
        activeTurn = null;
      }
      permBanner.classList.add("hidden");
      setStreaming(false);
      scrollToBottom();
      if (queueRunning && taskQueue.length > 0) {
        setTimeout(runNextQueued, 250);
      } else if (queueRunning && taskQueue.length === 0) {
        queueRunning = false;
        renderQueue();
      }
      return;
    }

    if (method === "error") {
      appendSystemNote(`Error: ${p.message || JSON.stringify(p)}`);
      activeTurn = null;
      setStreaming(false);
      return;
    }

    if (method === "studio/exit") {
      setStatus("error", `Exited (${p.code})`);
      setStreaming(false);
    }
  }

  // -------------------------------------------------------------------------
  // User actions
  // -------------------------------------------------------------------------
  async function sendMessage(text) {
    const trimmed = text.trim();
    if (!trimmed || isStreaming) return;
    composerInput.value = "";
    autoResize();

    if (trimmed.startsWith("/")) {
      const [cmd, ...args] = trimmed.split(/\s+/);
      appendUserBubble(trimmed);
      try {
        const res = await sendRpc("command", { cmd, args });
        if (cmd === "/clear") {
          chatColumn.innerHTML = "";
          chatColumn.appendChild(emptyHero);
          emptyHero.classList.remove("hidden");
        } else {
          appendSystemNote(typeof res === "string" ? res : JSON.stringify(res, null, 2));
        }
      } catch (err) {
        appendSystemNote(`Command failed: ${err.message}`);
      }
      return;
    }

    appendUserBubble(trimmed);
    setStreaming(true);
    ensureAssistantTurn();
    try {
      await sendRpc("chat", { message: trimmed });
    } catch (err) {
      appendSystemNote(`Chat error: ${err.message}`);
      activeTurn = null;
      setStreaming(false);
    }
  }

  function autoResize() {
    composerInput.style.height = "auto";
    composerInput.style.height = Math.min(composerInput.scrollHeight, 180) + "px";
  }

  composerInput.addEventListener("input", autoResize);
  composerInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      sendMessage(composerInput.value);
    }
  });

  btnSend.addEventListener("click", () => sendMessage(composerInput.value));
  btnStop.addEventListener("click", () => {
    sendRpc("cancel").catch(() => {});
    setStreaming(false);
  });

  $("btn-reconnect").addEventListener("click", connect);
  $("btn-new-chat").addEventListener("click", () => sendMessage("/clear"));

  $("btn-toggle-perm-args").addEventListener("click", () => {
    permArgs.classList.toggle("hidden");
  });

  // Real Oracle of Secrets Task Queue
  const starterGrid = $("starter-grid");
  const sidebarTaskList = $("sidebar-task-list");
  const queueStrip = $("queue-strip");
  const queueStatus = $("queue-status");
  const queueChips = $("queue-chips");
  const btnRunQueue = $("btn-run-queue");
  const btnPauseQueue = $("btn-pause-queue");

  function renderQueue() {
    queueStrip.classList.toggle("hidden", taskQueue.length === 0);
    queueStatus.textContent = queueRunning
      ? `Running Queue · ${taskQueue.length} remaining`
      : `Task Queue · ${taskQueue.length} pending`;
    btnRunQueue.classList.toggle("hidden", queueRunning);
    btnPauseQueue.classList.toggle("hidden", !queueRunning);
    queueChips.innerHTML = "";
    taskQueue.forEach((t, idx) => {
      const chip = document.createElement("span");
      chip.className = "queue-chip";
      chip.innerHTML = `<span>${idx + 1}. ${escapeHtml(t.title)}</span><button title="Remove">×</button>`;
      chip.querySelector("button").addEventListener("click", () => {
        taskQueue.splice(idx, 1);
        if (taskQueue.length === 0) queueRunning = false;
        renderQueue();
      });
      queueChips.appendChild(chip);
    });
  }

  function enqueueTask(task) {
    taskQueue.push({ title: task.title, prompt: task.prompt });
    renderQueue();
  }

  function runNextQueued() {
    if (!queueRunning || isStreaming || taskQueue.length === 0) return;
    const next = taskQueue.shift();
    renderQueue();
    sendMessage(next.prompt);
  }

  btnRunQueue.addEventListener("click", () => {
    queueRunning = true;
    renderQueue();
    runNextQueued();
  });
  btnPauseQueue.addEventListener("click", () => {
    queueRunning = false;
    renderQueue();
  });
  $("btn-clear-queue").addEventListener("click", () => {
    queueRunning = false;
    taskQueue = [];
    renderQueue();
  });
  $("btn-queue-all").addEventListener("click", () => {
    REAL_OOS_TASKS.forEach(enqueueTask);
  });

  REAL_OOS_TASKS.forEach((task) => {
    const card = document.createElement("div");
    card.className = "starter-card";
    card.innerHTML = `
      <div class="starter-title">${escapeHtml(task.title)}</div>
      <div class="starter-desc">${escapeHtml(task.desc)}</div>
      <div class="starter-actions">
        <button class="btn-primary btn-xs btn-run-now">Run</button>
        <button class="btn-secondary btn-xs btn-add-q">+ Queue</button>
      </div>
    `;
    card.querySelector(".btn-run-now").addEventListener("click", () => sendMessage(task.prompt));
    card.querySelector(".btn-add-q").addEventListener("click", () => enqueueTask(task));
    starterGrid.appendChild(card);

    const sbtn = document.createElement("button");
    sbtn.className = "sidebar-task-btn";
    sbtn.innerHTML = `<span class="truncate">${escapeHtml(task.title)}</span><span style="color:var(--accent)">+Q</span>`;
    sbtn.title = task.desc;
    sbtn.addEventListener("click", () => enqueueTask(task));
    sidebarTaskList.appendChild(sbtn);
  });

  document.querySelectorAll(".btn-chip").forEach((chip) => {
    chip.addEventListener("click", () => sendMessage(chip.dataset.cmd));
  });

  // Permission mode buttons
  function highlightPermMode(mode) {
    document.querySelectorAll("#perm-mode-group button").forEach((b) => {
      b.classList.toggle("active", b.dataset.mode === mode);
    });
  }

  document.querySelectorAll("#perm-mode-group button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const mode = btn.dataset.mode;
      highlightPermMode(mode);
      try {
        await sendRpc("command", { cmd: "/permission-mode", args: [mode] });
      } catch (err) {
        appendSystemNote(`Permission mode change failed: ${err.message}`);
      }
    });
  });

  // Permission decision buttons
  document.querySelectorAll("#permission-banner [data-decision]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const decision = btn.dataset.decision;
      permBanner.classList.add("hidden");
      try {
        await sendRpc("command", { cmd: "tool/decision", args: [decision] });
      } catch (err) {
        appendSystemNote(`Tool decision failed: ${err.message}`);
      }
    });
  });

  // -------------------------------------------------------------------------
  // Workspace File Browser
  // -------------------------------------------------------------------------
  async function loadDir(dir = "") {
    currentDir = dir;
    fileBreadcrumb.textContent = dir ? `/${dir}` : "/";
    const res = await fetch(`/api/files?dir=${encodeURIComponent(dir)}`);
    const data = await res.json();
    fileList.innerHTML = "";
    if (data.error) {
      fileList.textContent = data.error;
      return;
    }

    if (dir) {
      const parent = dir.includes("/") ? dir.slice(0, dir.lastIndexOf("/")) : "";
      const upBtn = document.createElement("button");
      upBtn.className = "file-row is-dir";
      upBtn.textContent = "↩ ..";
      upBtn.addEventListener("click", () => loadDir(parent));
      fileList.appendChild(upBtn);
    }

    for (const entry of data.entries || []) {
      const row = document.createElement("button");
      row.className = "file-row" + (entry.isDir ? " is-dir" : "");
      row.textContent = (entry.isDir ? "▸ " : "  ") + entry.name;
      row.addEventListener("click", () => {
        if (entry.isDir) loadDir(entry.path);
        else openFilePreview(entry.path);
      });
      fileList.appendChild(row);
    }
  }

  async function openFilePreview(relPath) {
    previewedFilePath = relPath;
    modalFilePath.textContent = relPath;
    modalFileContent.textContent = "Loading…";
    fileModal.classList.remove("hidden");
    const res = await fetch(`/api/file?path=${encodeURIComponent(relPath)}`);
    const data = await res.json();
    modalFileContent.textContent = data.error ? data.error : data.content;
  }

  $("btn-refresh-files").addEventListener("click", () => loadDir(currentDir));
  $("btn-close-modal").addEventListener("click", () => fileModal.classList.add("hidden"));
  fileModal.addEventListener("click", (e) => {
    if (e.target === fileModal) fileModal.classList.add("hidden");
  });
  $("btn-insert-file-ref").addEventListener("click", () => {
    fileModal.classList.add("hidden");
    const cur = composerInput.value;
    composerInput.value = (cur ? cur + " " : "") + previewedFilePath + " ";
    composerInput.focus();
    autoResize();
  });

  // Boot
  fetch("/api/meta")
    .then((r) => r.json())
    .then((m) => {
      if (m.workspace) {
        metaWorkspace.textContent = m.workspace.split(/[\\/]/).pop() || m.workspace;
        metaWorkspace.title = m.workspace;
      }
      if (m.rom) {
        metaRom.textContent = m.rom.split(/[\\/]/).pop() || m.rom;
        metaRom.title = m.rom;
      }
    })
    .catch(() => {});

  loadDir("");
  connect();
})();
