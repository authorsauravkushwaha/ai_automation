/* HINATA browser UI logic. Same-origin fetch only; the session token comes
 * from the meta tag injected by the local server. All rendered text goes
 * through textContent — never innerHTML — so model output cannot inject HTML. */
"use strict";

const TOKEN = document.querySelector('meta[name="hinata-token"]').content;

const el = {
  messages: document.getElementById("messages"),
  chatScroll: document.getElementById("chat-scroll"),
  typing: document.getElementById("typing"),
  form: document.getElementById("composer-form"),
  input: document.getElementById("input"),
  send: document.getElementById("send"),
  approval: document.getElementById("approval"),
  approvalTitle: document.getElementById("approval-title"),
  approvalSub: document.getElementById("approval-sub"),
  approvalBody: document.getElementById("approval-body"),
  pinRow: document.getElementById("pin-row"),
  pinInput: document.getElementById("pin-input"),
  approveYes: document.getElementById("approve-yes"),
  approveNo: document.getElementById("approve-no"),
  badgeModel: document.getElementById("badge-model"),
  badgeLocal: document.getElementById("badge-local"),
  thinkSelect: document.getElementById("think-select"),
  ownerLine: document.getElementById("owner-line"),
  chips: document.getElementById("chips"),
  runtimeView: document.getElementById("runtime-view"),
  runtimeGoal: document.getElementById("runtime-goal"),
  runtimeCheckpoint: document.getElementById("runtime-checkpoint"),
  goalRuns: document.getElementById("goal-runs"),
};

let busy = false;
let pendingGate = false;

/* ------------------------------------------------------------- helpers */

async function api(path, options = {}) {
  const response = await fetch(path, {
    method: options.method || "GET",
    headers: {
      "X-HINATA-Token": TOKEN,
      ...(options.body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  let payload = null;
  try { payload = await response.json(); } catch { /* non-JSON error page */ }
  return { status: response.status, payload };
}

function scrollDown() {
  el.chatScroll.scrollTop = el.chatScroll.scrollHeight;
}

function setBusy(value) {
  busy = value;
  el.typing.classList.toggle("hidden", !value);
  refreshComposer();
  if (value) scrollDown();
}

function refreshComposer() {
  const locked = busy || pendingGate;
  el.input.disabled = locked;
  el.send.disabled = locked;
  el.input.placeholder = pendingGate
    ? "Resolve the approval above to continue…"
    : "Ask HINATA…  (Enter to send, Shift+Enter for a new line)";
  if (!locked) el.input.focus();
}

function makeBubble(role, text, opts = {}) {
  const wrap = document.createElement("div");
  wrap.className = `msg ${role}` + (opts.failed ? " failed" : "");
  const who = document.createElement("div");
  who.className = "who";
  who.textContent = role === "user" ? "YOU" : "HINATA";
  const bubble = document.createElement("div");
  bubble.className = "bubble";

  const trimmed = (text || "").trim();
  if ((trimmed.startsWith("{") && trimmed.endsWith("}")) || (trimmed.startsWith("[") && trimmed.endsWith("]"))) {
    try {
      const pretty = JSON.stringify(JSON.parse(trimmed), null, 2);
      const pre = document.createElement("pre");
      pre.textContent = pretty;
      bubble.appendChild(pre);
    } catch { bubble.textContent = text; }
  } else {
    bubble.textContent = text;
  }
  wrap.appendChild(who);
  wrap.appendChild(bubble);

  if (opts.tags && opts.tags.length) {
    const row = document.createElement("div");
    row.className = "meta-row";
    for (const tag of opts.tags) {
      const chip = document.createElement("span");
      chip.className = `tag ${tag.kind || ""}`;
      chip.textContent = tag.label;
      row.appendChild(chip);
    }
    wrap.appendChild(row);
  }
  el.messages.appendChild(wrap);
  scrollDown();
  return wrap;
}

function makeNotice(text) {
  const note = document.createElement("div");
  note.className = "notice";
  note.textContent = text;
  el.messages.appendChild(note);
  scrollDown();
}

function responseTags(result) {
  const tags = [];
  if (result.status && result.status !== "completed") {
    const kind = result.needs_confirmation || result.needs_plan_confirmation || result.needs_pin
      ? "tag-wait" : (result.success ? "tag-ok" : "tag-bad");
    tags.push({ label: result.status.replaceAll("_", " ").toUpperCase(), kind });
  } else if (!result.success) {
    tags.push({ label: "FAILED", kind: "tag-bad" });
  }
  if (result.thinking && result.thinking.engaged) {
    tags.push({ label: `THINKING · ${result.thinking.badge || "engaged"}`, kind: "tag-think" });
  }
  return tags;
}

/* ------------------------------------------------------------ approvals */

function showApproval(result) {
  pendingGate = true;
  el.approval.classList.remove("hidden");
  el.approvalBody.replaceChildren();
  el.pinInput.value = "";

  if (result.needs_plan_confirmation) {
    el.approvalTitle.textContent = "Plan approval required";
    el.approvalSub.textContent = "HINATA proposed this plan. No step runs until you approve the whole plan.";
    const pre = document.createElement("pre");
    pre.textContent = (result.plan_actions || [])
      .map((action, index) => `${index + 1}. ${action.tool}  ${JSON.stringify(action.arguments)}`)
      .join("\n") || "(empty plan)";
    el.approvalBody.appendChild(pre);
  } else if (result.action) {
    el.approvalTitle.textContent = result.needs_pin ? "PIN required" : "Approval required";
    el.approvalSub.textContent = result.needs_pin
      ? "This sensitive action needs your HINATA PIN."
      : "HINATA wants to run this tool. Review the exact arguments before approving.";
    const pre = document.createElement("pre");
    pre.textContent = `${result.action.tool}\n${JSON.stringify(result.action.arguments, null, 2)}`;
    el.approvalBody.appendChild(pre);
  }
  el.pinRow.classList.toggle("hidden", !result.needs_pin);
  refreshComposer();
  (result.needs_pin ? el.pinInput : el.approveYes).focus();
}

function hideApproval() {
  pendingGate = false;
  el.approval.classList.add("hidden");
  el.pinInput.value = "";
  refreshComposer();
}

function renderResult(result) {
  makeBubble("assistant", result.text || "(no reply)", {
    failed: !result.success && !result.needs_confirmation && !result.needs_plan_confirmation && !result.needs_pin,
    tags: responseTags(result),
  });
  if (result.needs_confirmation || result.needs_plan_confirmation || result.needs_pin) {
    showApproval(result);
  } else {
    hideApproval();
  }
  loadState();
}

async function decide(approved) {
  if (busy) return;
  const pin = el.pinInput.value;
  if (approved && !el.pinRow.classList.contains("hidden") && !pin) {
    el.pinInput.focus();
    return;
  }
  setBusy(true);
  el.approveYes.disabled = true;
  el.approveNo.disabled = true;
  try {
    const body = { approved };
    if (approved && pin) body.pin = pin;
    const { status, payload } = await api("api/approve", { method: "POST", body });
    el.pinInput.value = "";
    if (status === 200 && payload) {
      renderResult(payload);
    } else if (status === 400 && payload && payload.error === "pin_required") {
      makeNotice(payload.message || "A PIN is required for this action.");
    } else {
      makeNotice((payload && payload.message) || `Approval failed (HTTP ${status}).`);
      hideApproval();
    }
  } catch {
    makeNotice("Connection lost. Is the HINATA web server still running?");
  } finally {
    el.approveYes.disabled = false;
    el.approveNo.disabled = false;
    setBusy(false);
  }
}

/* ----------------------------------------------------------------- chat */

async function send(text) {
  const trimmed = text.trim();
  if (!trimmed || busy || pendingGate) return;
  makeBubble("user", trimmed);
  el.input.value = "";
  autoGrow();
  setBusy(true);
  try {
    const { status, payload } = await api("api/ask", { method: "POST", body: { text: trimmed } });
    if (status === 200 && payload) {
      renderResult(payload);
    } else if (status === 409 && payload && payload.error === "approval_pending") {
      makeNotice(payload.message);
    } else {
      makeNotice((payload && payload.message) || `Request failed (HTTP ${status}).`);
    }
  } catch {
    makeNotice("Connection lost. Is the HINATA web server still running?");
  } finally {
    setBusy(false);
  }
}

function autoGrow() {
  el.input.style.height = "auto";
  el.input.style.height = Math.min(el.input.scrollHeight, 140) + "px";
}

/* ---------------------------------------------------------------- state */

async function loadState() {
  try {
    const { status, payload } = await api("api/state");
    if (status !== 200 || !payload) return;
    if (payload.llm_enabled) {
      el.badgeModel.textContent = `MODEL · ${payload.model}`;
      el.badgeModel.classList.remove("pill-warn");
      el.badgeModel.title = "Requests use your local Ollama model; structured commands work regardless.";
    } else {
      el.badgeModel.textContent = "STRUCTURED MODE · LLM OFF";
      el.badgeModel.classList.add("pill-warn");
      el.badgeModel.title = "This session runs deterministic tools only. Start without --no-llm to use your local model.";
    }
    if (payload.strict_offline) {
      el.badgeLocal.textContent = "● STRICT OFFLINE";
    }
    if (payload.thinking && payload.thinking.mode) {
      el.thinkSelect.value = payload.thinking.mode;
    }
    el.ownerLine.textContent = payload.owner ? `owner: ${payload.owner}` : "local session";
    if (el.runtimeView && payload.runtime) {
      el.runtimeView.textContent = JSON.stringify(payload.runtime, null, 2).slice(0, 24000);
      renderGoalRuns(payload.runtime.goal_runs || []);
    }
    if (payload.approval_pending) {
      makeNotice("An approval is still pending from a previous session action. Send any request to see it, or restart the server to discard it.");
    }
  } catch { /* server may still be warming up */ }
}

function renderGoalRuns(runs) {
  if (!el.goalRuns || !Array.isArray(runs)) return;
  el.goalRuns.replaceChildren();
  const heading = document.createElement("h3");
  heading.textContent = "Autonomous goal runs";
  el.goalRuns.append(heading);
  if (!runs.length) {
    const empty = document.createElement("p");
    empty.textContent = "No background goal runs yet.";
    el.goalRuns.append(empty);
    return;
  }
  for (const run of runs.slice(0, 12)) {
    const item = document.createElement("article");
    item.className = "goal-run";
    const title = document.createElement("strong");
    title.textContent = `${run.state} · ${String(run.user_goal || "").slice(0, 180)}`;
    const summary = document.createElement("p");
    summary.textContent = String(run.summary || run.run_id || "").slice(0, 300);
    const meta = document.createElement("small");
    meta.textContent = `run ${run.run_id}${run.worker_alive ? " · worker active" : ""}`;
    item.append(title, summary, meta);
    const actions = document.createElement("div");
    actions.className = "runtime-actions";
    const addAction = (label, action, approved) => {
      const button = document.createElement("button");
      button.className = "btn";
      button.type = "button";
      button.textContent = label;
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const endpoint = action === "cancel" ? "api/goal/cancel" : "api/goal/approve";
          const body = action === "cancel" ? { run_id: run.run_id } : { run_id: run.run_id, approved };
          const { status, payload } = await api(endpoint, { method: "POST", body });
          makeNotice(status < 300 ? `${label}: ${payload.state || "request accepted"}.` :
            ((payload && payload.message) || `${label} failed (HTTP ${status}).`));
          await loadState();
        } catch {
          makeNotice(`Connection lost while attempting to ${label.toLowerCase()} this goal.`);
        } finally {
          button.disabled = false;
        }
      });
      actions.append(button);
    };
    if (run.state === "AWAITING_APPROVAL" && run.pending_gate && run.pending_gate.kind === "plan_approval") {
      addAction("Approve Plan", "approve", true);
      addAction("Deny Plan", "approve", false);
    } else if (run.worker_alive && ["QUEUED", "PLANNING", "EXECUTING", "VERIFYING", "REPLANNING"].includes(run.state)) {
      addAction("Cancel Goal", "cancel");
    }
    if (actions.childElementCount) item.append(actions);
    el.goalRuns.append(item);
  }
}

async function loadHistory() {
  try {
    const { status, payload } = await api("api/history");
    if (status !== 200 || !Array.isArray(payload)) return;
    if (payload.length === 0) {
      makeNotice("New local session. Try “help” for commands, or run the hero workflow: index sample docs → search docs (no model needed).");
      return;
    }
    for (const row of payload) {
      if (row.role === "user") makeBubble("user", row.content);
      else if (row.role === "assistant") makeBubble("assistant", row.content);
    }
    makeNotice("Earlier conversation restored from local memory.");
  } catch { /* history is optional */ }
}

/* --------------------------------------------------------------- events */

el.form.addEventListener("submit", (event) => {
  event.preventDefault();
  send(el.input.value);
});

el.input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    send(el.input.value);
  }
});

el.input.addEventListener("input", autoGrow);

el.chips.addEventListener("click", (event) => {
  const chip = event.target.closest(".chip");
  if (chip) send(chip.dataset.text || chip.textContent);
});

el.approveYes.addEventListener("click", () => decide(true));
el.approveNo.addEventListener("click", () => decide(false));

el.runtimeGoal.addEventListener("click", async () => {
  const objective = window.prompt("What should HINATA accomplish?");
  if (!objective || !objective.trim()) return;
  setBusy(true);
  try {
    const { status, payload } = await api("api/goal/start", {
      method: "POST", body: { text: objective.trim(), autonomy_mode: "LOW_RISK_AUTONOMY", max_cycles: 3 },
    });
    if (status === 202 && payload) {
      makeNotice(`Background goal queued: ${payload.goal_run.run_id}. Track or cancel it in Agent Runtime.`);
      await loadState();
    } else makeNotice((payload && payload.message) || `Goal request failed (HTTP ${status}).`);
  } catch {
    makeNotice("Connection lost while starting the autonomous goal.");
  } finally {
    setBusy(false);
  }
});

el.runtimeCheckpoint.addEventListener("click", async () => {
  setBusy(true);
  try {
    const { status, payload } = await api("api/audit-checkpoint", { method: "POST", body: {} });
    makeNotice(status === 200 ? `Signed audit checkpoint: ${JSON.stringify(payload.checkpoint)}` :
      ((payload && payload.message) || `Checkpoint failed (HTTP ${status}).`));
  } catch {
    makeNotice("Connection lost while signing the audit checkpoint.");
  } finally {
    setBusy(false);
  }
});
el.pinInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") { event.preventDefault(); decide(true); }
});

el.thinkSelect.addEventListener("change", async () => {
  try {
    const { status, payload } = await api("api/think", { method: "POST", body: { mode: el.thinkSelect.value } });
    if (status === 200 && payload) {
      makeNotice(`Thinking mode set to ${payload.resolved || el.thinkSelect.value}.`);
      if (payload.mode) el.thinkSelect.value = payload.mode;
    } else {
      makeNotice((payload && payload.message) || "Could not change thinking mode.");
    }
  } catch {
    makeNotice("Connection lost while changing thinking mode.");
  }
});

/* ----------------------------------------------------------------- boot */

(async function boot() {
  await loadState();
  await loadHistory();
  refreshComposer();
  window.setInterval(loadState, 10000);
})();
