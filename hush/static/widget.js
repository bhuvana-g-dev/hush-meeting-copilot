// The Hush widget: one DOM tree that lives on the page or inside the floating window.
// It makes no sound on purpose. A chime would play through your speakers and be sent into the call.

const MAX_LINES = 8;
const MAX_NOTES = 20;
const NUDGE_SECONDS = 45;
const NOTE_LABELS = { action: "Action", decision: "Decision", risk: "Risk" };

export function createWidget(template) {
  const root = template.content.firstElementChild.cloneNode(true);
  const part = (id) => root.querySelector(`#${id}`);
  const dot = part("dot");
  const goal = part("w-goal");
  const status = part("w-status");
  const nudge = part("nudge");
  const title = part("n-title");
  const detail = part("n-detail");
  const question = part("n-question");
  const copy = part("n-copy");
  const quiet = part("w-quiet");
  const notes = part("w-notes");
  const lines = part("w-lines");
  let hideTimer;

  function hideNudge() {
    clearTimeout(hideTimer);
    nudge.hidden = true;
    quiet.hidden = false;
  }

  part("n-dismiss").addEventListener("click", hideNudge);
  copy.addEventListener("click", async () => {
    // Use the clipboard of the window that owns the button, which may be the floating one.
    await root.ownerDocument.defaultView.navigator.clipboard.writeText(question.textContent);
    copy.textContent = "Copied";
    setTimeout(() => (copy.textContent = "Copy question"), 1500);
  });

  function setQuestion(text) {
    question.textContent = text;
    question.hidden = copy.hidden = !text;
  }

  return {
    element: root,

    setGoal(text) {
      goal.textContent = text;
      goal.hidden = !text;
    },

    setStatus(text, state = "idle") {
      status.textContent = text;
      dot.className = `dot ${state === "live" || state === "error" ? state : ""}`;
    },

    addLine(time, text) {
      const row = document.createElement("div");
      const stamp = document.createElement("time");
      stamp.textContent = time;
      row.append(stamp, text);
      lines.append(row);
      while (lines.childElementCount > MAX_LINES) lines.firstElementChild.remove();
      lines.scrollTop = lines.scrollHeight;
    },

    addNotes(items) {
      for (const note of items) {
        const row = document.createElement("li");
        row.dataset.kind = note.kind;
        const kind = document.createElement("span");
        kind.className = "kind";
        kind.textContent = NOTE_LABELS[note.kind] ?? note.kind;
        row.append(kind, note.text);
        notes.prepend(row);
      }
      while (notes.childElementCount > MAX_NOTES) notes.lastElementChild.remove();
    },

    showNudge(item) {
      clearTimeout(hideTimer);
      nudge.dataset.kind = item.kind;
      title.textContent = item.title;
      detail.textContent = item.detail;
      setQuestion(item.question);
      nudge.hidden = false;
      quiet.hidden = true;
      nudge.classList.remove("fresh");
      void nudge.offsetWidth; // restart the highlight animation
      nudge.classList.add("fresh");
      hideTimer = setTimeout(hideNudge, NUDGE_SECONDS * 1000);
    },

    /** Swap in a better question from the local model, if the nudge is still showing. */
    refineQuestion(text, kind) {
      if (!nudge.hidden && nudge.dataset.kind === kind) setQuestion(text);
    },

    reset() {
      hideNudge();
      notes.replaceChildren();
      lines.replaceChildren();
    },
  };
}
