import { api } from "./api.js";

const $ = (id) => document.getElementById(id);
// Text always goes in through textContent, so nothing a user typed can run as code.
const make = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const MAX_BYTES = 20 * 1024 * 1024;
const EXAMPLES = [
  ["Final-year project", "Times New Roman 12, double spacing, justified. Headings bold 14, chapter titles centred in capital letters. 1 inch margins on A4. Number the pages at the bottom with roman numerals for preliminary pages. Add a table of contents. Full borders on tables."],
  ["APA 7", "APA 7th edition"],
  ["Business report", "Calibri 11, 1.15 line spacing. Headings dark blue and bold, main headings 18. Page numbers bottom right. Table of contents. Full borders on tables and bold table headers."],
  ["Clean and simple", "Arial 11, 1.5 line spacing, left aligned, 2.5 cm margins, headings bold 13, page numbers bottom centre"],
];
const state = { user: null, file: null, mode: "file", current: null, afterSignIn: null, signUp: true, visit: 0 };

// ---- small helpers ---------------------------------------------------------------------------

function problem(id, message) {
  $(id).textContent = message || "";
  $(id).hidden = !message;
}

function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $("toast").classList.remove("show"), 3500);
}

/** Runs a form action once at a time, showing any problem next to it. */
function onSubmit(form, problemId, action) {
  $(form).addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $(form).querySelector("button:not([type=button])");
    if (button.disabled) return;
    button.disabled = true;
    problem(problemId, "");
    try {
      await action();
    } catch (error) {
      if (error.status === 401 && form !== "form-sign") askToSignIn(() => $(form).requestSubmit());
      else problem(problemId, error.message);
    } finally {
      button.disabled = false;
    }
  });
}

function showReading(target, { understood, not_understood: missed }) {
  const marks = understood.flatMap((text) => [make("mark", { textContent: text }), " "]);
  target.replaceChildren(...marks);
  if (missed.length) {
    target.append(make("p", { className: "problem", textContent: `We can't do this yet: ${missed.map((m) => `“${m}”`).join(", ")}` }));
  }
}

const later = (action, wait) => {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => action(...args), wait); };
};

// ---- account -----------------------------------------------------------------------------------

function setUser(user) {
  state.user = user;
  $("nav-documents").hidden = !user;
  $("nav-account").textContent = user ? "Account" : "Sign in";
  loadFormats();
}

function signMode(signUp) {
  state.signUp = signUp;
  $("sign-title").textContent = signUp ? "Create your free account" : "Sign in";
  $("sign-go").textContent = signUp ? "Create account" : "Sign in";
  $("sign-switch").textContent = signUp ? "I already have an account" : "Create a new account";
  $("sign-name-row").hidden = $("sign-hint").hidden = !signUp;
  $("sign-password").autocomplete = signUp ? "new-password" : "current-password";
  problem("sign-problem", "");
}

function askToSignIn(then) {
  state.afterSignIn = then || null;
  signMode(Boolean(then) && !localStorageSafe("returning"));
  $("sign").showModal();
}

function localStorageSafe(key, value) {
  try {
    if (value !== undefined) localStorage.setItem(key, value);
    return localStorage.getItem(key);
  } catch { return null; }
}

onSubmit("form-sign", "sign-problem", async () => {
  const details = { email: $("sign-email").value, password: $("sign-password").value };
  setUser(state.signUp ? await api.register({ ...details, name: $("sign-name").value }) : await api.login(details));
  localStorageSafe("returning", "1");
  $("form-sign").reset();
  $("sign").close();
  const next = state.afterSignIn;
  state.afterSignIn = null;
  if (next) next(); else route();
});
$("sign-switch").addEventListener("click", () => signMode(!state.signUp));
$("nav-account").addEventListener("click", () => {
  if (!state.user) return askToSignIn();
  $("account-email").textContent = `${state.user.name}, ${state.user.email}`;
  problem("pw-problem", "");
  $("account").showModal();
});
$("sign-out").addEventListener("click", async () => {
  await api.logout().catch(() => {});
  leave("You are signed out.");
});
onSubmit("form-password", "pw-problem", async () => {
  await api.changePassword({ current: $("pw-current").value, new: $("pw-new").value });
  $("form-password").reset();
  $("account").close();
  toast("Password changed. Other devices are signed out.");
});
$("delete-account").addEventListener("click", async () => {
  if (!$("pw-current").value) return problem("pw-problem", "Enter your current password first.");
  if (!confirm("Delete your account and all your documents? This cannot be undone.")) return;
  try {
    await api.deleteAccount($("pw-current").value);
    leave("Your account has been deleted.");
  } catch (error) { problem("pw-problem", error.message); }
});
function leave(message) {
  $("form-password").reset();
  $("account").close();
  setUser(null);
  location.hash = "#/";
  toast(message);
}
document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));

// ---- new document ----------------------------------------------------------------------------------

function chooseTab(mode) {
  state.mode = mode;
  for (const name of ["file", "text"]) {
    const on = name === mode;
    $(`tab-${name}`).setAttribute("aria-selected", on);
    $(`tab-${name}`).tabIndex = on ? 0 : -1;
    $(`panel-${name}`).hidden = !on;
  }
}
for (const name of ["file", "text"]) {
  $(`tab-${name}`).addEventListener("click", () => chooseTab(name));
  $(`tab-${name}`).addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    chooseTab(name === "file" ? "text" : "file");
    $(`tab-${state.mode}`).focus();
  });
}

function chooseFile(file) {
  if (!file) return;
  problem("new-problem", "");
  if (file.size > MAX_BYTES) return problem("new-problem", "That file is larger than 20 MB.");
  state.file = file;
  $("file-name").textContent = file.name;
  $("file-note").textContent = "Tap to choose a different file";
  $("drop").classList.add("chosen");
}
$("file").addEventListener("change", (event) => chooseFile(event.target.files[0]));
for (const type of ["dragover", "dragleave", "drop"]) {
  $("drop").addEventListener(type, (event) => {
    event.preventDefault();
    $("drop").classList.toggle("over", type === "dragover");
    if (type === "drop") chooseFile(event.dataTransfer.files[0]);
  });
}

const preview = later(async () => {
  const asked = $("ask").value.trim();
  if (asked.length < 3) return $("reading").replaceChildren();
  try {
    const reading = await api.check(asked);
    if (asked === $("ask").value.trim()) showReading($("reading"), reading);
  } catch { /* only a preview: the real answer comes with the document */ }
}, 350);
$("ask").addEventListener("input", preview);

function useInstructions(text) {
  $("ask").value = text;
  preview();
}

async function loadFormats() {
  const buttons = EXAMPLES.map(([name, text]) => make("button", { type: "button", textContent: name, onclick: () => useInstructions(text) }));
  const saved = state.user ? await api.formats().catch(() => []) : [];
  const mine = saved.map((item) => make("span", {},
    make("button", { type: "button", textContent: item.name, onclick: () => useInstructions(item.instructions) }),
    make("button", { type: "button", className: "x", textContent: "×", ariaLabel: `Delete saved format ${item.name}`, onclick: async () => {
      if (!confirm(`Delete the saved format “${item.name}”?`)) return;
      await api.removeFormat(item.id).catch((error) => toast(error.message));
      loadFormats();
    } })));
  $("examples").replaceChildren(...mine, ...buttons);
}

onSubmit("form-new", "new-problem", async () => {
  const form = new FormData();
  if (state.mode === "file") {
    if (!state.file) throw new Error("Choose a document first, or paste your text.");
    form.append("file", state.file);
  } else {
    if (!$("text").value.trim()) throw new Error("Paste your text first.");
    form.append("text", $("text").value);
  }
  if ($("ask").value.trim().length < 2) throw new Error("Tell us how the document should look, or pick a ready format.");
  form.append("instructions", $("ask").value.trim());
  if (!state.user) return askToSignIn(() => $("form-new").requestSubmit());
  const job = await api.create(form);
  location.hash = `#/document/${job.id}`;
});

// ---- one document -----------------------------------------------------------------------------------

async function openDocument(id) {
  const visit = ++state.visit;
  show("document");
  $("doc-name").textContent = "";
  for (const part of ["doc-ready", "doc-failed", "form-refine", "doc-progress"]) $(part).hidden = true;
  for (let wait = 500; visit === state.visit; wait = Math.min(wait * 1.3, 3000)) {
    let job;
    try {
      job = await api.document(id);
    } catch (error) {
      if (visit !== state.visit) return;
      if (error.status === 401) return askToSignIn(() => openDocument(id));
      if (error.status) return showDocument({ name: "Document", status: "failed", error: error.message, missing: true });
    }
    if (visit !== state.visit) return;
    if (job) {
      showDocument(job);
      if (["ready", "failed"].includes(job.status)) return;
    }
    await new Promise((done) => setTimeout(done, wait));
  }
}

function showDocument(job) {
  state.current = job;
  const busy = ["queued", "working"].includes(job.status);
  $("doc-name").textContent = job.name;
  $("doc-progress").hidden = !busy;
  $("doc-failed").hidden = job.status !== "failed";
  $("doc-ready").hidden = job.status !== "ready";
  $("form-refine").hidden = busy || Boolean(job.missing);
  $("doc-error").textContent = job.error || "";
  if (job.missing || busy) return;
  showReading($("doc-reading"), job);
  if (job.status !== "ready") return;
  const base = `/api/documents/${job.id}`;
  $("get-docx").href = `${base}/download/docx`;
  $("get-pdf").href = `${base}/download/pdf`;
  const { pages, words, headings, tables, fixes, warnings } = job.report;
  $("doc-warnings").replaceChildren(...warnings.map((textContent) => make("li", { textContent })));
  $("pages").replaceChildren(...Array.from({ length: pages }, (_, index) => make("figure", {},
    make("img", { loading: "lazy", width: 900, height: 1273, alt: `Page ${index + 1}`, src: `${base}/pages/${index + 1}?r=${job.revision}` }),
    make("figcaption", { textContent: `Page ${index + 1} of ${pages}` }))));
  $("pages").scrollLeft = 0;
  const count = (number, word) => `${number.toLocaleString()} ${word}${number === 1 ? "" : "s"}`;
  $("facts").textContent = [
    `${count(pages, "page")}, ${count(words, "word")}, ${count(headings, "heading")}, ${count(tables, "table")}.`,
    "Every word checked against your original.",
    fixes.length ? `Cleaned up: ${fixes.join(", ")}.` : "",
  ].join(" ");
}

onSubmit("form-refine", "refine-problem", async () => {
  const wish = $("refine").value.trim();
  if (wish.length < 2) throw new Error("Say what should change, such as “make the headings bigger”.");
  const job = await api.refine(state.current.id, wish);
  $("refine").value = "";
  openDocument(job.id);
  scrollTo({ top: 0 });
});

$("save-format").addEventListener("click", () => $("naming").showModal());
onSubmit("form-naming", "naming-problem", async () => {
  const instructions = state.current.instructions.slice(-2000);
  await api.saveFormat({ name: $("naming-name").value, instructions });
  $("form-naming").reset();
  $("naming").close();
  loadFormats();
  toast("Saved. You will find it when you format your next document.");
});

// ---- my documents --------------------------------------------------------------------------------------

async function openDocuments() {
  show("documents");
  let jobs;
  try {
    jobs = await api.documents();
  } catch (error) {
    if (error.status === 401) return askToSignIn(openDocuments);
    return toast(error.message);
  }
  const labels = { queued: "Waiting", working: "Formatting", ready: "Ready", failed: "Needs attention" };
  $("documents-empty").hidden = jobs.length > 0;
  $("documents").replaceChildren(...jobs.map((job) => make("li", {},
    make("a", { href: `#/document/${job.id}` },
      make("strong", { textContent: job.name }),
      make("small", { textContent: `${labels[job.status]}, ${new Date(job.created_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` })),
    make("button", { type: "button", className: "quiet", textContent: "Delete", ariaLabel: `Delete ${job.name}`, onclick: async () => {
      if (!confirm(`Delete “${job.name}”? This cannot be undone.`)) return;
      await api.remove(job.id).catch((error) => toast(error.message));
      openDocuments();
    } }))));
}

// ---- moving between views ------------------------------------------------------------------------------

function show(name) {
  for (const view of ["new", "document", "documents"]) $(`view-${view}`).hidden = view !== name;
}

function route() {
  const [, page, id] = location.hash.split("/");
  state.visit += 1;
  if (page === "document" && /^[0-9a-f]{32}$/.test(id || "")) openDocument(id);
  else if (page === "documents") openDocuments();
  else show("new");
}
addEventListener("hashchange", () => { route(); scrollTo({ top: 0 }); $("main").focus({ preventScroll: true }); });

setUser(await api.me().catch(() => null));
route();
