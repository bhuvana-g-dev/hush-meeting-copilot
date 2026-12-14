/**
 * Hush local heuristics — shared by the service worker (importScripts) and the
 * Google Meet content script (listed before content.js in the manifest).
 *
 * A conservative, keyword-based stand-in for the backend decider. It is used for the
 * instant in-page response and as the fallback when the backend is unreachable.
 * With no goal set it never raises goal alerts, and every result is tagged
 * `source: "local-fallback"` so the UI can tell it apart from a real decision.
 */
(function (root) {
  "use strict";

  const STOP_WORDS = new Set([
    "the", "a", "an", "is", "are", "was", "were", "in", "on", "at", "to", "for", "of", "with",
    "by", "from", "and", "or", "but", "so", "as", "if", "when", "how", "what", "which", "who",
    "whom", "this", "that", "these", "those", "my", "your", "our", "their", "his", "her", "its",
    "i", "you", "we", "they", "it", "me", "us", "them", "be", "been", "being", "have", "has", "had",
    "do", "does", "did", "can", "could", "should", "would", "will", "shall", "may", "might", "must",
    "about", "please", "since", "hello", "good", "morning", "afternoon", "students", "team",
  ]);

  const DOUBT_TRIGGERS = [
    "any question", "any doubt", "what do you think", "does anyone", "who wants to",
    "anyone have", "any thoughts", "feedback", "make sense", "is that clear",
    "do you agree", "any concerns",
  ];

  const RESOLUTION_TRIGGERS = ["approved", "agreed", "resolved", "completed", "finalized", "all set", "done"];

  const ACTION_TRIGGERS = [
    "deadline", "submit", "submission", "tomorrow", "must", "need to",
    "will deliver", "assigned", "action item", "finish", "complete",
  ];

  /** Current time as HH:MM (or HH:MM:SS). */
  function nowTime(withSeconds) {
    const opts = withSeconds
      ? { hour: "2-digit", minute: "2-digit", second: "2-digit" }
      : { hour: "2-digit", minute: "2-digit" };
    return new Date().toLocaleTimeString([], opts);
  }

  /** True when `phrase` occurs in `text` as a whole word/phrase, not inside another word. */
  function hasPhrase(text, phrase) {
    const escaped = phrase.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp("(^|[^a-z0-9])" + escaped + "($|[^a-z0-9])").test(text);
  }

  /**
   * @param {string} segment  Transcript text, optionally prefixed with "[Speaker]: ".
   * @param {string} userGoal The attendee's meeting goal ("" when none is set).
   * @returns {object} A wingman result in the same shape the backend returns.
   */
  function evaluate(segment, userGoal) {
    const normSeg = (segment || "").toLowerCase();
    const goalWords = (userGoal || "")
      .toLowerCase()
      .replace(/[^\w\s]/g, " ")
      .split(/\s+/)
      .filter((w) => w.length > 2 && !STOP_WORDS.has(w));

    const matchedGoalWord = goalWords.find((w) => hasPhrase(normSeg, w));
    const isDoubt = normSeg.includes("?") || DOUBT_TRIGGERS.some((d) => normSeg.includes(d));
    const isResolved = RESOLUTION_TRIGGERS.some((r) => hasPhrase(normSeg, r));

    const cleanText = (segment || "").replace(/^\[[^\]]+\]:\s*/, "").trim();
    const speakerMatch = (segment || "").match(/^\[([^\]]+)\]/);
    const speaker = speakerMatch ? speakerMatch[1] : "The speaker";

    const extractedNotes = [];
    if (ACTION_TRIGGERS.some((a) => hasPhrase(normSeg, a))) {
      extractedNotes.push({ category: "Action Item", icon: "action", text: cleanText, speaker, time: nowTime(false) });
    } else if (isResolved) {
      extractedNotes.push({ category: "Decision", icon: "decision", text: cleanText, speaker, time: nowTime(false) });
    }

    const base = { speaker, extracted_notes: extractedNotes, source: "local-fallback" };
    const decision = (cue, conf) => [{ pattern: "#local-fallback", cue, conf }];

    // Resolution is checked before the generic alert so it is reachable.
    if (matchedGoalWord && isResolved) {
      return {
        ...base,
        nudge_type: "GOAL_RESOLVED",
        goal_relevance: "HIGH",
        wake_up_summary: 'Goal item addressed: "' + cleanText + '"',
        reason: "Discussion indicates your topic was finalized or agreed upon.",
        goal_status: "resolved",
        decisions: decision("GOAL_RESOLVED", 0.6),
      };
    }

    if (matchedGoalWord && isDoubt) {
      return {
        ...base,
        nudge_type: "ASK_DOUBT",
        goal_relevance: "HIGH",
        wake_up_summary: 'Discussion window open: "' + cleanText + '"',
        suggested_doubt: "Could you clarify what this means for " + matchedGoalWord + "?",
        doubt_tip: "The floor looks open. Unmute now to ask your question.",
        suggested_questions: [],
        reason: "Questions or feedback were invited on your topic.",
        goal_status: "in_progress",
        decisions: decision("ASK_DOUBT", 0.6),
      };
    }

    if (matchedGoalWord) {
      return {
        ...base,
        nudge_type: "FOCUS_ALERT",
        goal_relevance: "HIGH",
        wake_up_summary: 'The speaker just mentioned "' + matchedGoalWord + '": "' + cleanText + '"',
        reason: '"' + matchedGoalWord + '" matches your meeting goal.',
        goal_status: "in_progress",
        decisions: decision("FOCUS_ALERT", 0.6),
      };
    }

    return {
      ...base,
      nudge_type: "STAY_SILENT",
      goal_relevance: "LOW",
      wake_up_summary: "",
      reason: "General discussion in progress.",
      goal_status: "in_progress",
      decisions: decision("STAY_SILENT", 0.5),
    };
  }

  root.HushHeuristics = { evaluate, nowTime };
})(typeof self !== "undefined" ? self : globalThis);
