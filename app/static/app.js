const tenantSelect = document.getElementById("tenant-select");
const sessionInput = document.getElementById("session-input");
const newSessionBtn = document.getElementById("new-session-btn");
const loadHistoryBtn = document.getElementById("load-history-btn");
const summaryBanner = document.getElementById("summary-banner");
const summaryText = document.getElementById("summary-text");
const compactionBadge = document.getElementById("compaction-badge");
const chatLog = document.getElementById("chat-log");
const chatForm = document.getElementById("chat-form");
const queryInput = document.getElementById("query-input");
const sendBtn = document.getElementById("send-btn");

const approvalPanel = document.getElementById("approval-panel");
const approvalIdBadge = document.getElementById("approval-id-badge");
const approvalDetails = document.getElementById("approval-details");
const approvalReviewer = document.getElementById("approval-reviewer");
const approvalComment = document.getElementById("approval-comment");
const approveBtn = document.getElementById("approve-btn");
const rejectBtn = document.getElementById("reject-btn");

let activeApprovalId = null;

function appendMessage(role, content, citations = []) {
  const card = document.createElement("div");
  card.className = `message ${role}`;

  const body = document.createElement("div");
  body.className = "message-body";
  body.textContent = content;
  card.appendChild(body);

  const citationsBox = document.createElement("details");
  citationsBox.className = "citations hidden";
  const summary = document.createElement("summary");
  summary.textContent = "Sources";
  const list = document.createElement("ul");
  citationsBox.appendChild(summary);
  citationsBox.appendChild(list);
  card.appendChild(citationsBox);

  if (citations.length > 0) {
    renderCitations(citationsBox, citations);
  }

  chatLog.appendChild(card);
  chatLog.scrollTop = chatLog.scrollHeight;
  return { card, body, citationsBox };
}

function renderCitations(container, citations) {
  const list = container.querySelector("ul");
  const summary = container.querySelector("summary");
  list.innerHTML = "";
  for (const cit of citations) {
    const item = document.createElement("li");
    const ver = cit.version ? ` v${cit.version}` : "";
    const sec = cit.section ? ` > ${cit.section}` : "";
    item.textContent = `${cit.doc_id}${sec}${ver} (${cit.chunk_id || "chunk"})`;
    list.appendChild(item);
  }
  summary.textContent = `Sources (${citations.length})`;
  container.classList.remove("hidden");
}

function updateSummary(summary, compactionCount = 0) {
  if (summary && summary.trim()) {
    summaryText.textContent = summary;
    compactionBadge.textContent = `${compactionCount} compaction(s)`;
    summaryBanner.classList.remove("hidden");
  } else {
    summaryBanner.classList.add("hidden");
  }
}

async function loadPendingApprovals(tenantId, sessionId) {
  try {
    const resp = await fetch(
      `/approvals?session_id=${encodeURIComponent(sessionId)}`,
      { headers: { "X-Tenant-ID": tenantId } },
    );
    if (!resp.ok) return;
    const data = await resp.json();
    const pending = Array.isArray(data.approvals) ? data.approvals : [];
    if (pending.length > 0) {
      showApprovalPanel(pending[0]);
    } else {
      approvalPanel.classList.add("hidden");
      activeApprovalId = null;
    }
  } catch {
    // Ignore transient poll errors on UI refresh
  }
}

async function loadHistory() {
  const tenantId = tenantSelect.value;
  const sessionId = sessionInput.value.trim() || "session-1";
  chatLog.innerHTML = "";

  const resp = await fetch(`/sessions/${encodeURIComponent(sessionId)}`, {
    headers: { "X-Tenant-ID": tenantId },
  });
  if (!resp.ok) {
    appendMessage("assistant", `Failed to load session history (${resp.status}).`);
    return;
  }
  const data = await resp.json();
  updateSummary(data.summary || "", data.compacted_count ?? data.compaction_count ?? 0);
  for (const msg of data.messages || []) {
    if (msg.role === "user" || msg.role === "assistant") {
      const msgCitations = Array.isArray(msg.metadata?.citations) ? msg.metadata.citations : [];
      appendMessage(msg.role, msg.content, msgCitations);
    }
  }
  await loadPendingApprovals(tenantId, sessionId);
}

function showApprovalPanel(payload) {
  activeApprovalId =
    payload.approval_id || (payload.pending_action && payload.pending_action.approval_id) || null;
  if (!activeApprovalId) return;
  approvalIdBadge.textContent = activeApprovalId;
  approvalDetails.textContent = JSON.stringify(payload, null, 2);
  approvalPanel.classList.remove("hidden");
  approvalPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function submitApprovalDecision(decision) {
  if (!activeApprovalId) return;
  const tenantId = tenantSelect.value;
  const resp = await fetch(`/approvals/${encodeURIComponent(activeApprovalId)}/decision`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Tenant-ID": tenantId,
    },
    body: JSON.stringify({
      tenant_id: tenantId,
      decision,
      reviewer_id: approvalReviewer.value.trim() || "web-reviewer",
      description: approvalComment.value.trim() || `${decision} via Web UI`,
    }),
  });
  const data = await resp.json();
  if (!resp.ok) {
    appendMessage("assistant", `Approval error (${resp.status}): ${data.detail || JSON.stringify(data)}`);
    return;
  }
  approvalPanel.classList.add("hidden");
  activeApprovalId = null;
  const draftPart = data.draft_id ? `, draft_id=${data.draft_id}` : "";
  appendMessage(
    "assistant",
    data.answer ||
      `Approval ${data.decision} (${data.status}${draftPart}) by ${data.reviewer_id}: ${data.description}`,
  );
}

async function sendStreamingQuery(query) {
  const tenantId = tenantSelect.value;
  const sessionId = sessionInput.value.trim() || "session-1";

  appendMessage("user", query);
  const assistantView = appendMessage("assistant", "");

  sendBtn.disabled = true;
  try {
    const resp = await fetch("/chat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenantId,
      },
      body: JSON.stringify({
        tenant_id: tenantId,
        session_id: sessionId,
        query,
        mode: "agent",
        stream: true,
      }),
    });

    if (!resp.ok || !resp.body) {
      const errText = await resp.text();
      assistantView.body.textContent = `Request failed (${resp.status}): ${errText}`;
      return;
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let eventName = "message";
    let dataLines = [];

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let newlineIdx;
      while ((newlineIdx = buffer.indexOf("\n")) !== -1) {
        const line = buffer.slice(0, newlineIdx).replace(/\r$/, "");
        buffer = buffer.slice(newlineIdx + 1);

        if (line === "") {
          if (dataLines.length > 0) {
            const rawData = dataLines.join("\n");
            let parsed = rawData;
            try {
              parsed = JSON.parse(rawData);
            } catch {
              // keep raw text
            }
            if (eventName === "token" && parsed.delta) {
              assistantView.body.textContent += parsed.delta;
            } else if (eventName === "approval_required") {
              showApprovalPanel(parsed);
            } else if (eventName === "done") {
              if (parsed.answer) {
                assistantView.body.textContent = parsed.answer;
              }
              if (parsed.status === "awaiting_approval" && parsed.pending_action) {
                showApprovalPanel(parsed.pending_action);
              }
              if (Array.isArray(parsed.citations) && parsed.citations.length > 0) {
                renderCitations(assistantView.citationsBox, parsed.citations);
              }
              if (parsed.session_summary) {
                updateSummary(parsed.session_summary, parsed.compacted ? 1 : 0);
              }
            } else if (eventName === "error") {
              assistantView.body.textContent = `Error: ${parsed.detail || parsed.message || rawData}`;
            }
          }
          eventName = "message";
          dataLines = [];
        } else if (line.startsWith("event:")) {
          eventName = line.slice(6).trim() || "message";
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trimStart());
        }
      }
      chatLog.scrollTop = chatLog.scrollHeight;
    }
  } finally {
    sendBtn.disabled = false;
  }
}

chatForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = queryInput.value.trim();
  if (!query) return;
  queryInput.value = "";
  await sendStreamingQuery(query);
});

newSessionBtn.addEventListener("click", () => {
  sessionInput.value = `session-${Date.now()}`;
  chatLog.innerHTML = "";
  updateSummary("", 0);
  approvalPanel.classList.add("hidden");
});

loadHistoryBtn.addEventListener("click", () => {
  void loadHistory();
});

approveBtn.addEventListener("click", () => {
  void submitApprovalDecision("approve");
});

rejectBtn.addEventListener("click", () => {
  void submitApprovalDecision("reject");
});
