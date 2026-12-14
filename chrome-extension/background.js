/**
 * Hush background service worker (Manifest V3)
 *
 * Responsibilities
 * ----------------
 * 1. Receive HUSH_SEGMENT messages from the content script.
 * 2. POST them to the configured Hush backend (/api/wingman).
 * 3. Forward the response back to the in-meeting HUD and popup.
 * 4. Maintain session state (decision history, notes, transcript, session id).
 *
 * MV3 service workers are suspended after ~30s idle, so all session state lives in
 * chrome.storage.session (in-memory, cleared when the browser closes) and is reloaded
 * on wake-up via `stateReady`.
 */

"use strict";

// Shared keyword heuristics (also loaded by the content script).
importScripts("heuristics.js");

const DEFAULT_BACKEND = "https://hush-meeting-copilot.onrender.com";
const MAX_HISTORY = 60;
const MAX_NOTES = 300;
const MAX_TRANSCRIPT = 500;
// Render free instances cold-start slowly, so allow a generous first-byte window.
const BACKEND_TIMEOUT_MS = 10000;
// After a failed backend call, skip the network for a while and use the local fallback.
const BACKEND_RETRY_AFTER_MS = 30000;

const STATE_KEY = "hush_state";

/** @type {{sessionId: string, history: object[], notes: object[], transcript: object[]}} */
let state = {
  sessionId: "gmeet-" + Date.now(),
  history: [],
  notes: [],
  transcript: [],
};
let backendDownUntil = 0;

// ── state persistence ─────────────────────────────────────────────────
const stateReady = (async () => {
  try {
    const data = await chrome.storage.session.get(STATE_KEY);
    if (data[STATE_KEY]) state = { ...state, ...data[STATE_KEY] };
  } catch (e) {
    console.warn("Hush: could not restore session state", e);
  }
})();

function persistState() {
  return chrome.storage.session.set({ [STATE_KEY]: state }).catch((e) => {
    console.warn("Hush: could not persist session state", e);
  });
}

function nowTime(withSeconds = false) {
  const opts = withSeconds
    ? { hour: "2-digit", minute: "2-digit", second: "2-digit" }
    : { hour: "2-digit", minute: "2-digit" };
  return new Date().toLocaleTimeString([], opts);
}

// ── storage helpers ───────────────────────────────────────────────────
async function getBackendUrl() {
  const data = await chrome.storage.local.get("hush_backend_url");
  return (data.hush_backend_url || DEFAULT_BACKEND).replace(/\/+$/, "");
}

async function getGoal() {
  const data = await chrome.storage.local.get("meeting_goal");
  return data.meeting_goal || "";
}

// ── message routing ───────────────────────────────────────────────────
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  switch (msg.type) {
    case "HUSH_SEGMENT":
      handleSegment(msg.segment, msg.ts, msg.goal).catch(console.error);
      return false;

    case "HUSH_SET_GOAL":
      chrome.storage.local.set({ meeting_goal: msg.goal || "" }, () => {
        broadcastToMeetTabs({ type: "WINGMAN_GOAL_UPDATED", goal: msg.goal });
        broadcastToPopup({ type: "WINGMAN_GOAL_UPDATED", goal: msg.goal });
        // Best-effort: keep the backend's fallback goal in sync.
        getBackendUrl().then((url) => {
          fetch(`${url}/api/goal`, {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ goal: msg.goal || "" }),
          }).catch(() => {});
        });
        sendResponse({ ok: true });
      });
      return true;

    case "HUSH_GET_GOAL":
      getGoal().then((goal) => sendResponse({ goal }));
      return true;

    case "HUSH_GET_HISTORY":
      stateReady.then(() => sendResponse({
        history: state.history,
        notes: state.notes,
        transcript: state.transcript,
      }));
      return true;

    case "HUSH_SAVE_NOTE":
      stateReady.then(async () => {
        if (msg.note) {
          state.notes.push(msg.note);
          trim(state.notes, MAX_NOTES);
          await persistState();
        }
        sendResponse({ ok: true, notes: state.notes });
      });
      return true;

    case "HUSH_SET_BACKEND":
      backendDownUntil = 0;
      chrome.storage.local.set({ hush_backend_url: msg.url }, () => sendResponse({ ok: true }));
      return true;

    case "HUSH_CONTENT_READY":
      Promise.all([getGoal(), stateReady]).then(([goal]) => {
        if (sender && sender.tab && sender.tab.id) {
          chrome.tabs.sendMessage(sender.tab.id, {
            type: "WINGMAN_GOAL_UPDATED",
            goal,
            notes: state.notes,
            transcript: state.transcript,
          }).catch(() => {});
        }
      });
      return false;

    case "HUSH_CONTENT_STATUS":
      broadcastToPopup({ type: "HUSH_STATUS_UPDATE", status: msg.status });
      return false;

    default:
      return false;
  }
});

/** Keep only the newest `max` items of an array, in place. */
function trim(arr, max) {
  if (arr.length > max) arr.splice(0, arr.length - max);
}

// ── backend call ──────────────────────────────────────────────────────
/**
 * POST a segment to the configured backend. Returns the parsed result, or null when the
 * backend is unreachable, slow, or returns an error (caller then uses the local fallback).
 */
async function callBackend(segment, goal) {
  if (Date.now() < backendDownUntil) return null;

  const url = await getBackendUrl();
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), BACKEND_TIMEOUT_MS);
  try {
    const res = await fetch(`${url}/api/wingman`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ segment, goal, session_id: state.sessionId }),
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(`backend returned ${res.status}`);
    const body = await res.json();
    if (!body || body.error || !body.nudge_type) throw new Error(body && body.error ? body.error : "malformed response");
    return { ...body, source: "backend" };
  } catch (e) {
    console.warn("Hush: backend unavailable, using local fallback:", e.message || e);
    backendDownUntil = Date.now() + BACKEND_RETRY_AFTER_MS;
    return null;
  } finally {
    clearTimeout(timeoutId);
  }
}

// ── core: handle one transcript segment ───────────────────────────────
async function handleSegment(segment, ts, explicitGoal) {
  if (!segment || !segment.trim()) return;
  await stateReady;

  const goal = explicitGoal !== undefined ? explicitGoal : await getGoal();

  const cleanLines = segment.split("\n").filter((l) => l.trim().length > 0);
  for (const line of cleanLines) {
    state.transcript.push({ time: nowTime(true), text: line });
  }
  trim(state.transcript, MAX_TRANSCRIPT);

  const result = (await callBackend(segment, goal)) || self.HushHeuristics.evaluate(segment, goal);

  if (Array.isArray(result.extracted_notes)) {
    for (const n of result.extracted_notes) {
      if (!state.notes.some((existing) => existing.text === n.text)) {
        state.notes.push({ ...n, time: n.time || nowTime() });
      }
    }
    trim(state.notes, MAX_NOTES);
  }

  const record = {
    ts: ts || Date.now(),
    segment,
    goal,
    source: result.source || "backend",
    wingman: result,
    nudge_type: result.nudge_type || "STAY_SILENT",
    wake_up_summary: result.wake_up_summary || "",
    suggested_doubt: result.suggested_doubt || "",
    doubt_tip: result.doubt_tip || "",
    suggested_questions: result.suggested_questions || [],
    extracted_notes: result.extracted_notes || [],
    speaker: result.speaker || "",
    reason: result.reason || "",
    goal_status: result.goal_status || "pending",
    decisions: result.decisions || [],
  };

  state.history.push(record);
  trim(state.history, MAX_HISTORY);
  await persistState();

  const payload = {
    type: "WINGMAN_NUDGE",
    record,
    sessionNotes: state.notes,
    latestLines: cleanLines,
  };
  broadcastToMeetTabs(payload);
  broadcastToPopup(payload);
  broadcastToPopup({ type: "HUSH_RESULT", record });
}

// ── broadcast helpers ─────────────────────────────────────────────────
function broadcastToPopup(msg) {
  chrome.runtime.sendMessage(msg).catch(() => {});
}

function broadcastToMeetTabs(msg) {
  chrome.tabs.query({ url: "https://meet.google.com/*" }, (tabs) => {
    for (const tab of tabs || []) {
      if (tab.id) {
        chrome.tabs.sendMessage(tab.id, msg).catch(() => {});
      }
    }
  });
}
