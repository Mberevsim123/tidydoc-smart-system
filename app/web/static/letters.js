// "Write a letter": one form for every type, built from what the server says the type needs.
import { api } from "./api.js";
import { $, MAX_BYTES, follow, make, onSubmit, problem, session, showPages, toast } from "./ui.js";

const letter = { kinds: null, fonts: [], kind: null, values: {}, look: {}, heads: [], head: "", editing: null, job: null, visit: 0 };

export function leaveLetter() {
  letter.visit += 1;
}

// ---- the form ------------------------------------------------------------------------------------

export async function openWriting(id) {
  const visit = ++letter.visit;
  problem("letter-problem", "");
  try {
    if (!letter.kinds) {
      const { templates, fonts } = await api.letters.templates();
      letter.kinds = templates;
      letter.fonts = fonts;
      $("lt-type").replaceChildren(...templates.map((t) => make("option", { value: t.key, textContent: t.title })));
    }
    if (id) {
      const job = await api.letters.get(id);
      if (visit !== letter.visit) return;
      letter.editing = job;
      letter.values = { ...job.details.fields };
      letter.head = job.details.letterhead || "";
      choose(job.template, job.details.look);
    } else if (letter.editing || !letter.kind) {
      startAfresh();
    }
    await loadHeads();
  } catch (error) {
    if (visit !== letter.visit) return;
    if (error.status === 401) return session.askToSignIn(() => openWriting(id));
    problem("letter-problem", error.message);
  }
}

function startAfresh() {
  letter.editing = null;
  letter.values = {};
  letter.head = "";
  $("lt-text").value = "";
  $("lt-paste").open = false;
  choose(letter.kind?.key || letter.kinds[0].key);
}

function choose(key, look) {
  const before = letter.kind;
  letter.kind = letter.kinds.find((t) => t.key === key);
  // What was typed stays when the type changes; only an untouched suggestion is exchanged.
  for (const field of before?.fields || []) if (letter.values[field.key] === field.default) delete letter.values[field.key];
  if (!letter.editing) for (const field of letter.kind.fields) if (field.default && !letter.values[field.key]) letter.values[field.key] = field.default;
  letter.look = { ...letter.kind.look, ...look };
  $("lt-type").value = key;
  $("lt-about").textContent = letter.kind.about;
  $("lt-go").textContent = letter.editing ? "Update my letter" : "Make my letter";
  paintFields();
  paintLook();
  paintHeads();
}
$("lt-type").addEventListener("change", (event) => choose(event.target.value));

function paintFields() {
  const today = new Date().toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
  $("lt-fields").replaceChildren(...letter.kind.fields.flatMap((field) => {
    const box = make(field.lines > 1 ? "textarea" : "input", { id: `lt-${field.key}`, value: letter.values[field.key] || "", maxLength: field.key === "body" ? 50000 : field.lines * 300 });
    if (field.lines > 1) box.rows = field.lines;
    box.addEventListener("input", () => { letter.values[field.key] = box.value; });
    const label = make("label", { className: "field" }, field.required ? field.label : `${field.label} (optional)`, box);
    if (field.hint) label.append(make("small", { textContent: field.hint }));
    if (field.key !== "date") return [label];
    const now = make("button", { type: "button", className: "secondary", textContent: "Use today's date", onclick: () => { box.value = letter.values.date = today; } });
    return [label, make("div", { className: "beside" }, now)];
  }));
  hideOwnAddress();
}

function hideOwnAddress() {
  const box = $("lt-sender_address");
  if (box) box.parentElement.hidden = letter.kind.letterhead !== "none" && Boolean(letter.head);
}

const SIDES = [["left", "Left"], ["right", "Right"]];
function paintLook() {
  const has = (key) => letter.kind.fields.some((f) => f.key === key);
  const choices = [
    ["font", "Font", letter.fonts.map((f) => [f, f])],
    ["size", "Size", [10, 11, 12, 13, 14].map((n) => [n, `${n}`])],
    ["spacing", "Line spacing", [[1, "Single"], [1.15, "1.15"], [1.5, "1.5"], [2, "Double"]]],
    ["paragraphs", "Paragraphs", [["block", "Space between them"], ["indented", "First line indented"]]],
    letter.kind.sides.includes("sender_side") && ["sender_side", "Your address and the date", SIDES],
    letter.kind.sides.includes("close_side") && ["close_side", "Closing and name", SIDES],
    has("subject") && has("salutation") && ["subject_align", "Subject line", [["center", "In the middle"], ["left", "Left"]]],
    has("subject") && has("salutation") && ["subject_capitals", "Subject in capital letters", [[true, "Yes"], [false, "No"]]],
  ].filter(Boolean);
  $("lt-look").replaceChildren(...choices.map(([key, title, options]) => {
    const select = make("select", {}, ...options.map(([value, textContent], index) => make("option", { value: index, textContent, selected: letter.look[key] === value })));
    select.addEventListener("change", () => { letter.look[key] = options[select.value][0]; });
    return make("label", { className: "field" }, title, select);
  }));
}

$("lt-arrange").addEventListener("click", async () => {
  const text = $("lt-text").value;
  problem("lt-paste-problem", "");
  if (!text.trim()) return problem("lt-paste-problem", "Paste your text first.");
  const filled = letter.kind.fields.some((f) => (letter.values[f.key] || "").trim() && letter.values[f.key] !== f.default);
  if (filled && !confirm("Replace what is in the form now?")) return;
  try {
    const found = await api.letters.arrange({ template: letter.kind.key, text });
    letter.values = {};
    for (const field of letter.kind.fields) letter.values[field.key] = found[field.key] || field.default;
    paintFields();
    $("lt-paste").open = false;
    toast("Sorted. Please check each part.");
    $("lt-fields").querySelector("input, textarea").focus();
  } catch (error) { problem("lt-paste-problem", error.message); }
});

onSubmit("form-letter", "letter-problem", async () => {
  const keys = letter.kind.fields.map((f) => f.key);
  if (!(letter.values.body || "").trim()) { $("lt-body").focus(); throw new Error("Write your message first."); }
  if (!session.user) return session.askToSignIn(async () => { await loadHeads(); $("form-letter").requestSubmit(); });
  if (letter.kind.letterhead === "required" && !letter.head) throw new Error("Add your letterhead first, or choose “Formal letter”.");
  const json = {
    template: letter.kind.key, look: letter.look, letterhead: letter.kind.letterhead === "none" ? null : letter.head || null,
    fields: Object.fromEntries(keys.filter((key) => letter.values[key]).map((key) => [key, letter.values[key]])),
  };
  const was = letter.editing;
  const job = was ? await api.letters.change(was.id, { ...json, revision: was.revision }) : await api.letters.create(json);
  startAfresh();
  location.hash = `#/letter/${job.id}`;
});

// ---- letterheads ---------------------------------------------------------------------------------

async function loadHeads() {
  letter.heads = session.user ? await api.letterheads.list() : [];
  if (!letter.heads.some((h) => h.id === letter.head)) letter.head = "";
  if (!letter.head && letter.kind.letterhead === "required" && letter.heads.length) letter.head = letter.heads[0].id;
  paintHeads();
}

function paintHeads() {
  const required = letter.kind.letterhead === "required";
  if (required && !letter.head && letter.heads.length) letter.head = letter.heads[0].id;
  $("lt-head-row").hidden = letter.kind.letterhead === "none";
  const none = make("option", { value: "", textContent: required ? "None added yet" : "No letterhead" });
  $("lt-head").replaceChildren(...(required && letter.heads.length ? [] : [none]), ...letter.heads.map((h) => make("option", { value: h.id, textContent: h.contact.name })));
  $("lt-head").value = letter.head;
  $("lt-head-delete").hidden = !letter.head;
  hideOwnAddress();
}
$("lt-head").addEventListener("change", (event) => { letter.head = event.target.value; paintHeads(); });

$("lt-head-add").addEventListener("click", () => {
  if (!session.user) return session.askToSignIn(async () => { await loadHeads(); $("heading").showModal(); });
  problem("heading-problem", "");
  $("heading").showModal();
});
$("lh-way").addEventListener("change", () => {
  $("lh-word").hidden = $("lh-way").value !== "word";
  $("lh-details").hidden = $("lh-way").value === "word";
});
$("lt-head-delete").addEventListener("click", async () => {
  const head = letter.heads.find((h) => h.id === letter.head);
  if (!confirm(`Delete the letterhead “${head.contact.name}”? Letters you have made keep it.`)) return;
  await api.letterheads.remove(head.id).catch((error) => toast(error.message));
  await loadHeads().catch((error) => toast(error.message));
});

onSubmit("form-heading", "heading-problem", async () => {
  const form = new FormData();
  const word = $("lh-way").value === "word";
  const file = $(word ? "lh-file" : "lh-logo").files[0];
  if (word && !file) throw new Error("Choose your Word file first.");
  if (!word && !$("lh-name").value.trim()) throw new Error("Enter the name of your organisation.");
  if (file?.size > MAX_BYTES) throw new Error("That file is larger than 20 MB.");
  if (!$("lh-confirm").checked) throw new Error("Please confirm that you may use this letterhead.");
  if (file) form.append(word ? "word_file" : "logo", file);
  if (!word) for (const key of ["name", "address", "phone", "email", "colour"]) form.append(key, $(`lh-${key}`).value);
  form.append("confirmed", "true");
  const saved = await api.letterheads.add(form);
  $("form-heading").reset();
  $("lh-way").dispatchEvent(new Event("change"));
  $("heading").close();
  letter.head = saved.id;
  await loadHeads();
  toast("Letterhead saved.");
});

// ---- the finished letter -------------------------------------------------------------------------

export async function openLetter(id) {
  const visit = ++letter.visit;
  $("lr-name").textContent = "";
  for (const part of ["lr-ready", "lr-progress", "lr-error", "lr-actions"]) $(part).hidden = true;
  await follow({ get: () => api.letters.get(id), alive: () => visit === letter.visit, show: showLetter, again: () => openLetter(id) });
}

function showLetter(job) {
  const busy = ["queued", "working"].includes(job.status);
  letter.job = job;
  $("lr-name").textContent = job.name;
  $("lr-progress").hidden = !busy;
  $("lr-ready").hidden = job.status !== "ready";
  $("lr-actions").hidden = busy || Boolean(job.missing);
  problem("lr-error", job.status === "failed" ? job.error : "");
  $("lr-change").href = `#/write/${job.id}`;
  if (job.status !== "ready") return;
  const base = `/api/letters/${job.id}`;
  $("lr-docx").href = `${base}/download/docx`;
  $("lr-pdf").href = `${base}/download/pdf`;
  const { blanks, close } = job.report;
  const notes = [];
  if (blanks.length) notes.push(`Still blank, and marked in yellow: ${blanks.join(", ")}. Press “Change this letter” to fill them in.`);
  if (close) notes.push(`We closed with “${close.replace(/,$/, "")}” to match your greeting. You can change it.`);
  $("lr-notes").replaceChildren(...notes.map((textContent) => make("li", { textContent })));
  showPages("lr-pages", base, job);
}

$("lr-delete").addEventListener("click", async () => {
  if (!confirm("Delete this letter? This cannot be undone.")) return;
  try {
    await api.letters.remove(letter.job.id);
    location.hash = "#/files";
    toast("Deleted.");
  } catch (error) { toast(error.message); }
});
