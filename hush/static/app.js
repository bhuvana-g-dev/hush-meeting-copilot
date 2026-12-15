import { CaptureError, captureTabAudio } from "/capture.js";
import { createWidget } from "/widget.js";

const $ = (id) => document.getElementById(id);
const screens = { setup: $("setup"), stage: $("stage"), summary: $("summary") };
const canFloat = "documentPictureInPicture" in window;
const canCapture = Boolean(navigator.mediaDevices?.getDisplayMedia);

const widget = createWidget($("widget-template"));
$("widget-slot").append(widget.element);

let socket = null;
let capture = null;
let floatingWindow = null;
let ending = false;
let notes = "";

// ---- screens -------------------------------------------------------------------------------

function show(name) {
  for (const [key, element] of Object.entries(screens)) element.hidden = key !== name;
}

function showError(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

function refreshFloatControls() {
  $("floating-note").hidden = !floatingWindow;
  $("widget-slot").hidden = Boolean(floatingWindow);
  $("float").hidden = !canFloat || Boolean(floatingWindow);
}

// ---- floating window -----------------------------------------------------------------------

async function openFloating() {
  if (!canFloat || floatingWindow) return;
  const win = await documentPictureInPicture.requestWindow({ width: 380, height: 540 });
  win.document.title = "Hush";
  for (const link of document.querySelectorAll('link[rel="stylesheet"]')) {
    const copy = win.document.createElement("link");
    copy.rel = "stylesheet";
    copy.href = link.href;
    win.document.head.append(copy);
  }
  win.document.body.className = "pip-body";
  win.document.body.append(widget.element);
  win.addEventListener("pagehide", () => {
    $("widget-slot").append(widget.element);
    floatingWindow = null;
    refreshFloatControls();
  }, { once: true });
  floatingWindow = win;
  refreshFloatControls();
}

// ---- server connection ---------------------------------------------------------------------

function openSocket(goal, name) {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${scheme}://${location.host}/ws`);
  socket.binaryType = "arraybuffer";
  socket.addEventListener("open", () => send({ type: "start", goal, name }));
  socket.addEventListener("message", (event) => handle(JSON.parse(event.data)));
  socket.addEventListener("close", () => {
    if (ending) finish("The connection closed before the notes were ready.");
    else if (!screens.stage.hidden) widget.setStatus("Disconnected", "error");
  });
}

function send(message) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}

function sendAudio(block) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(block);
}

function handle(message) {
  switch (message.type) {
    case "status":
      if (message.stt === "loading") widget.setStatus("Loading speech model…");
      else if (message.stt === "error") widget.setStatus(message.detail, "error");
      else widget.setStatus(message.llm === "rules" ? "Listening" : `Listening · ${message.llm}`, "live");
      break;
    case "transcript":
      widget.addLine(message.time, message.text);
      break;
    case "insight":
      widget.addNotes(message.notes);
      if (message.nudge) widget.showNudge(message.nudge);
      break;
    case "refine":
      widget.refineQuestion(message.question, message.for);
      break;
    case "summary":
      finish(message.markdown);
      break;
    default:
      console.warn("Unexpected message from Hush", message);
  }
}

// ---- meeting lifecycle ---------------------------------------------------------------------

async function start() {
  showError("");
  const goal = $("goal").value.trim();
  const name = $("name").value.trim();
  localStorage.setItem("hush.goal", goal);
  localStorage.setItem("hush.name", name);
  $("start").disabled = true;

  widget.reset();
  widget.setGoal(goal);
  widget.setStatus("Connecting…");

  // Both browser prompts need this click, so request them before awaiting either one.
  const capturing = captureTabAudio(sendAudio, endMeeting);
  const floating = openFloating().catch(() => {}); // optional: "Float over Meet" retries later
  openSocket(goal, name);

  try {
    capture = await capturing;
  } catch (error) {
    floatingWindow?.close();
    socket?.close();
    showError(error instanceof CaptureError ? error.message : `Could not capture audio: ${error.message}`);
    $("start").disabled = false;
    return;
  }
  await floating;
  show("stage");
  refreshFloatControls();
}

function endMeeting() {
  if (ending || screens.stage.hidden) return;
  ending = true;
  capture?.stop();
  capture = null;
  widget.setStatus("Writing your notes…");
  send({ type: "stop" });
}

function finish(markdown) {
  ending = false;
  notes = markdown;
  floatingWindow?.close();
  socket?.close();
  $("notes-md").textContent = markdown;
  $("start").disabled = false;
  show("summary");
}

// ---- wiring --------------------------------------------------------------------------------

$("goal").value = localStorage.getItem("hush.goal") ?? "";
$("name").value = localStorage.getItem("hush.name") ?? "";

if (!canCapture) {
  $("start").disabled = true;
  $("compat").textContent = "This browser cannot share a tab's audio. Open Hush in Chrome or Edge.";
  $("compat").hidden = false;
} else if (!canFloat) {
  $("compat").textContent =
    "This browser cannot float a window over Meet, so Hush will stay on this tab. Chrome or Edge can float it.";
  $("compat").hidden = false;
}

$("start").addEventListener("click", start);
$("end").addEventListener("click", endMeeting);
$("float").addEventListener("click", () => openFloating().catch((error) => showError(error.message)));
$("try").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = $("try-text").value.trim();
  if (text) send({ type: "segment", text });
  $("try-text").value = "";
});
$("copy").addEventListener("click", () => navigator.clipboard.writeText(notes));
$("download").addEventListener("click", () => {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([notes], { type: "text/markdown" }));
  link.download = `hush-notes-${new Date().toISOString().slice(0, 10)}.md`;
  link.click();
  URL.revokeObjectURL(link.href);
});
$("again").addEventListener("click", () => show("setup"));
