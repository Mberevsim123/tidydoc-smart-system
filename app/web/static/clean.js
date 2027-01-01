// "Clean my data": upload, review, check again, download.
import { api } from "./api.js";
import { $, MAX_BYTES, count, make, onFile, onSubmit, problem, session, toast } from "./ui.js";

const PAGE = 20;
const MEASURES = [
  ["completeness", "Complete", "nothing is missing"], ["validity", "Valid", "values are possible"],
  ["consistency", "Consistent", "written in one way"], ["uniqueness", "Unique", "no row twice"],
];
const KIND_WORDS = { phone: "phone number", email: "email address", date: "date", money: "amount", number: "number", state: "state", identifier: "code" };
const clean = { file: null, job: null, visit: 0, pending: new Map() };

// ---- upload --------------------------------------------------------------------------------------

onFile("clean-file", "clean-drop", (file) => {
  if (!file) return;
  problem("clean-problem", "");
  if (file.size > MAX_BYTES) return problem("clean-problem", "That file is larger than 20 MB.");
  clean.file = file;
  $("clean-file-name").textContent = file.name;
  $("clean-file-note").textContent = "Tap to choose a different file";
  $("clean-drop").classList.add("chosen");
});

onSubmit("form-clean", "clean-problem", async () => {
  if (!clean.file) throw new Error("Choose an Excel or CSV file first.");
  if (!session.user) return session.askToSignIn(() => $("form-clean").requestSubmit());
  const form = new FormData();
  form.append("file", clean.file);
  const job = await api.cleanings.create(form);
  location.hash = `#/cleaning/${job.id}`;
});

// ---- one file ------------------------------------------------------------------------------------

export function leaveCleaning() {
  clean.visit += 1;
}

export async function openCleaning(id) {
  const visit = ++clean.visit;
  clean.pending.clear();
  paintPending();
  if (clean.job?.id !== id) {
    clean.job = null;
    $("cl-name").textContent = "";
    for (const details of document.querySelectorAll("#view-cleaning details")) details.open = false;
    for (const part of ["cl-ready", "cl-failed", "cl-sheets", "cl-progress"]) $(part).hidden = true;
  }
  for (let wait = 400; visit === clean.visit; wait = Math.min(wait * 1.3, 3000)) {
    let job;
    try {
      job = await api.cleanings.get(id);
    } catch (error) {
      if (visit !== clean.visit) return;
      if (error.status === 401) return session.askToSignIn(() => openCleaning(id));
      if (error.status) return show({ id, name: "File", status: "failed", error: error.message, missing: true });
    }
    if (visit !== clean.visit) return;
    if (job) {
      show(job);
      if (["ready", "failed"].includes(job.status)) return;
    }
    await new Promise((done) => setTimeout(done, wait));
  }
}

function show(job) {
  const busy = ["queued", "working"].includes(job.status);
  const summary = job.summary || {};
  const choosing = job.status === "ready" && Boolean(summary.choose_sheet);
  const ready = job.status === "ready" && Boolean(summary.after || summary.columns);
  clean.job = job;
  $("cl-name").textContent = job.name;
  $("cl-progress").hidden = !busy;
  $("cl-progress-text").textContent = job.task === "training" ? "Preparing your training data…" : "Checking your data… A large file can take a minute or two.";
  $("cl-failed").hidden = job.status !== "failed";
  $("cl-error").textContent = job.error || "";
  $("cl-retry").hidden = !summary.after;
  $("cl-sheets").hidden = !choosing;
  $("cl-ready").hidden = !ready;
  $("cl-ready").dataset.shows = ready ? `${job.id} ${job.revision}` : "";
  $("cl-delete").hidden = busy || Boolean(job.missing);
  if (choosing) {
    $("cl-sheet-list").replaceChildren(...summary.sheets.map((name) => make("button", { type: "button", className: "secondary", textContent: name, onclick: () => change({ sheet: name }) })));
  }
  if (!ready) return;
  paintScore(summary);
  paintNotes(summary);
  paintSettings(summary);
  paintGroups("suggested", summary.suggested);
  paintGroups("unknown", summary.unknown);
  paintGroups("fixed", summary.fixed);
  paintTraining(job);
  for (const link of document.querySelectorAll("[data-download]")) link.href = `/api/cleanings/${job.id}/download/${link.dataset.download}`;
}

// ---- score and notes -------------------------------------------------------------------------------

function paintScore({ before, after, best, rows, rows_now: now, suggested, unknown }) {
  $("cl-before").textContent = before ? before.overall : "–";
  $("cl-after").textContent = after ? after.overall : "–";
  $("cl-measures").replaceChildren(...(after ? MEASURES : []).map(([key, title, meaning]) => make("li", {},
    make("span", {}, make("strong", { textContent: title }), make("small", { textContent: meaning })),
    make("meter", { min: 0, max: 100, value: after[key], ariaLabel: title }),
    make("b", { textContent: after[key] }))));
  const total = (groups) => groups.reduce((sum, group) => sum + group.count, 0);
  const waiting = total(suggested);
  const open = total(unknown);
  const lines = [`${count(rows, "row")} checked${now < rows ? `, ${count(rows - now, "row")} removed` : ""}.`];
  if (waiting) lines.push(`${count(waiting, "suggestion")} for you to decide.`);
  else if (open) lines.push(`Nothing more can be fixed automatically. Highest score reached: ${best}. Only you can settle the ${count(open, "remaining point")} below.`);
  else lines.push("Nothing is left to fix. Your file is ready.");
  $("cl-state").textContent = lines.join(" ");
}

function paintNotes({ notes, rows_left_out: left, missed }) {
  const lines = [];
  if (notes.formulas) lines.push(`${count(notes.formulas, "formula")} will be saved as ${notes.formulas === 1 ? "its" : "their"} last result, not as a formula. Your original file is not changed.`);
  if (notes.formulas_without_value) lines.push(`${count(notes.formulas_without_value, "formula")} had no saved result, so the cell is empty here. Open the file in Excel, save it, and upload it again.`);
  if (notes.long_numbers) lines.push(`${count(notes.long_numbers, "long number")} may have lost the last digits in Excel. Compare them with the source.`);
  if (notes.merged_ranges) lines.push(`${count(notes.merged_ranges, "merged cell")} found. Only the first cell of each holds a value.`);
  if (notes.encoding_guessed) lines.push("This file does not say how its letters were saved. Check that names with accents look right.");
  if (notes.uneven_rows) lines.push(`${count(notes.uneven_rows, "row")} had more cells than the header.`);
  if (left) lines.push(`${count(left, "row")} left out: empty rows, or titles above the table. They are listed in the change log.`);
  if (missed) lines.push(`${count(missed, "decision")} no longer fitted and changed nothing.`);
  $("cl-notes").replaceChildren(...lines.map((textContent) => make("li", { textContent })));
}

// ---- how the file is read ------------------------------------------------------------------------------

function paintSettings({ profiles, profile, suggested_profile: suggested, sheets, sheet, notes, columns }) {
  $("cl-profile").replaceChildren(...profiles.map(([key, title]) => new Option(key === suggested ? `${title} (suggested)` : title, key, false, key === profile)));
  $("cl-bank").hidden = profile !== "bank";
  $("cl-sheet-row").hidden = sheets.length < 2;
  $("cl-sheet").replaceChildren(...sheets.map((name) => new Option(name, name, false, name === (sheet || sheets[0]))));
  $("cl-header").checked = notes.has_header;
  $("cl-optional").replaceChildren(...columns.filter((c) => c.kind !== "empty").map((c) => make("label", { className: "check" },
    make("input", { type: "checkbox", value: c.id, checked: c.optional }), c.name)));
}

async function change(settings) {
  if (clean.pending.size && !confirm("Your decisions have not been applied yet. Continue without them?")) return show(clean.job);
  await send(() => api.cleanings.settings(clean.job.id, { revision: clean.job.revision, ...settings }));
}
$("cl-profile").addEventListener("change", (event) => restart({ profile: event.target.value }));
$("cl-sheet").addEventListener("change", (event) => restart({ sheet: event.target.value }));
$("cl-header").addEventListener("change", (event) => restart({ has_header: event.target.checked }));
$("cl-save-optional").addEventListener("click", () => change({ optional: [...$("cl-optional").querySelectorAll(":checked")].map((box) => box.value) }));

/** Another reading of the file makes earlier decisions meaningless, so ask before losing them. */
function restart(settings) {
  const decided = clean.job.summary.fixed.some((group) => group.how !== "automatic");
  if (decided && !confirm("This starts again from your original file. Your earlier decisions will be lost. Continue?")) return show(clean.job);
  return change(settings);
}

async function send(request) {
  try {
    const job = await request();
    show(job); // shows at once that something is happening
    scrollTo({ top: 0 });
    openCleaning(job.id).then(() => { if (clean.job?.status === "ready" && clean.job.summary.after) toast(`Checked. Data quality is now ${clean.job.summary.after.overall}.`); });
  } catch (error) {
    if (error.status === 401) return session.askToSignIn(() => send(request));
    toast(error.message);
  }
}

// ---- groups of findings -----------------------------------------------------------------------------------

function paintGroups(list, groups) {
  $(`cl-${list}-empty`).hidden = groups.length > 0;
  $(`cl-${list}-count`).textContent = groups.length ? groups.reduce((sum, g) => sum + g.count, 0).toLocaleString() : "";
  $(`cl-${list}`).replaceChildren(...groups.map((group) => card(list, group)));
}

function card(list, group) {
  const column = clean.job.summary.columns.find((c) => c.id === group.column);
  const node = make("li", { className: "card" });
  const places = group.removes_rows || !group.column ? count(group.count, "row") : count(group.count, KIND_WORDS[column?.kind] || "value", plural(column?.kind));
  node.append(
    make("h3", { textContent: group.title }),
    make("p", { className: "where", textContent: group.name ? `${places} in “${group.name}”` : places }));
  const buttons = make("div", { className: "choices" });
  if (list === "suggested") {
    buttons.append(
      choice(node, group, { action: "accept", key: group.key }, group.removes_rows ? "Remove all" : "Accept all"),
      choice(node, group, { action: "decline", key: group.key }, "Keep as it is"));
  } else if (list === "fixed") {
    buttons.append(choice(node, group, { action: "undo", group: Number(group.key) }, "Undo"));
  } else if (group.key.split("|")[0] !== "missing") {
    buttons.append(choice(node, group, { action: "decline", key: group.key }, "These are right"));
  }
  const places_list = make("ul", { className: "places" });
  places_list.append(...entries(group.samples).map((item) => place(list, group, column, item)));
  node.append(places_list, buttons);
  if (group.count > group.samples.rows.length || list === "suggested" || (list === "unknown" && column && !column.locked)) {
    node.append(make("button", { type: "button", className: "quiet", textContent: list === "fixed" ? "See all" : "Go through one by one", onclick: (event) => openPlaces(list, group, column, places_list, event.target) }));
  }
  return node;
}

const plural = (kind) => ({ email: "email addresses" })[kind];
const entries = (columns) => columns.rows.map((_, index) => Object.fromEntries(Object.entries(columns).map(([name, values]) => [name, values[index]])));

/** A button that stays pressed until "Check again" sends everything together. */
function choice(holder, group, decision, label) {
  const id = decision.action === "undo" ? `undo|${decision.group}` : `group|${decision.key}`;
  const button = make("button", { type: "button", className: "secondary", textContent: label, ariaPressed: "false" });
  button.setAttribute("aria-label", `${label}: ${group.title}${group.name ? `, ${group.name}` : ""}`);
  button.addEventListener("click", () => toggle(holder, button, id, decision));
  return button;
}

function toggle(holder, button, id, decision) {
  const off = button.getAttribute("aria-pressed") === "true";
  for (const other of button.parentElement.querySelectorAll("[aria-pressed]")) other.setAttribute("aria-pressed", "false");
  if (off) clean.pending.delete(id);
  else {
    clean.pending.set(id, decision);
    button.setAttribute("aria-pressed", "true");
  }
  holder.classList.toggle("decided", !off);
  paintPending();
}

function place(list, group, column, item, single = false) {
  const node = make("li", {});
  const row = make("span", { className: "rownumber", textContent: `Row ${item.file_rows}` });
  const value = make("span", { className: "value" });
  if (item.new !== undefined) value.append(make("del", { textContent: item.old || "(empty)" }), " → ", make("ins", { textContent: item.new || "(empty)" }));
  else if (group.column) value.append(make("span", { textContent: item.old || "(empty)" }));
  node.append(row, value);
  if (item.label && (single || !group.column)) node.append(make("small", { textContent: item.label }));
  if (item.like) node.append(make("small", { textContent: `Compare row ${item.like_row}: ${item.like}` }));
  if (!single || list === "fixed") return node;

  const id = `cell|${group.column}|${item.rows}`;
  const choices = make("div", { className: "choices" });
  const one = (decision, label) => {
    const button = make("button", { type: "button", className: "secondary", textContent: label, ariaPressed: "false" });
    button.setAttribute("aria-label", `${label}, row ${item.file_rows}`);
    button.addEventListener("click", () => toggle(node, button, id, decision));
    const now = clean.pending.get(id);
    if (now?.action === decision.action) { button.setAttribute("aria-pressed", "true"); node.classList.add("decided"); }
    return button;
  };
  if (list === "suggested") choices.append(
    one({ action: "accept", key: group.key, rows: [item.rows] }, group.removes_rows ? "Remove" : "Accept"),
    one({ action: "decline", key: group.key, rows: [item.rows] }, "Keep"));
  else if (group.key.split("|")[0] !== "missing") choices.append(one({ action: "decline", key: group.key, rows: [item.rows] }, "It is right"));
  if (column && !column.locked) {
    const now = clean.pending.get(id);
    const input = make("input", { type: "text", maxLength: 2000, placeholder: "Type the right value", ariaLabel: `Right value for ${column.name}, row ${item.file_rows}`, value: now?.action === "write" ? now.value : "" });
    input.addEventListener("input", () => {
      for (const button of choices.querySelectorAll("[aria-pressed]")) button.setAttribute("aria-pressed", "false");
      if (input.value.trim()) clean.pending.set(id, { action: "write", rows: [item.rows], column: column.id, value: input.value.trim() });
      else clean.pending.delete(id);
      node.classList.toggle("decided", Boolean(input.value.trim()));
      paintPending();
    });
    choices.append(input);
  }
  node.append(choices);
  return node;
}

async function openPlaces(list, group, column, target, button) {
  const from = Number(button.dataset.next || 0);
  button.disabled = true;
  try {
    const page = await api.cleanings.items(clean.job.id, list, group.key, from);
    if (page.revision !== clean.job.revision) return openCleaning(clean.job.id);
    if (!from) target.replaceChildren();
    const fresh = page.items.map((item) => place(list, group, column, item, true));
    target.append(...fresh);
    button.dataset.next = from + PAGE;
    button.textContent = `Show more (${Math.min(from + PAGE, page.total).toLocaleString()} of ${page.total.toLocaleString()})`;
    button.hidden = from + PAGE >= page.total;
    fresh[0]?.querySelector("button, input")?.focus({ preventScroll: true });
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

// ---- check again ------------------------------------------------------------------------------------------

function paintPending() {
  const number = clean.pending.size;
  $("cl-pending").hidden = !number;
  $("cl-pending-text").textContent = `${count(number, "decision")} to apply`;
}
$("cl-check").addEventListener("click", () => {
  const decisions = [...clean.pending.values()];
  send(() => api.cleanings.check(clean.job.id, { revision: clean.job.revision, decisions }));
});
$("cl-retry").addEventListener("click", () => send(() => api.cleanings.check(clean.job.id, { revision: clean.job.revision, decisions: [] })));
addEventListener("beforeunload", (event) => { if (clean.pending.size) event.preventDefault(); });

$("cl-delete").addEventListener("click", async () => {
  if (!confirm(`Delete “${clean.job.name}” and everything made from it? This cannot be undone.`)) return;
  try {
    await api.cleanings.remove(clean.job.id);
    clean.pending.clear();
    location.hash = "#/files";
    toast("Deleted.");
  } catch (error) { toast(error.message); }
});

// ---- AI training --------------------------------------------------------------------------------------------

function paintTraining({ summary: { columns }, training }) {
  $("tr-target").replaceChildren(new Option("None, or I am not sure", ""), ...columns.map((c) => new Option(c.name, c.id)));
  $("tr-columns").replaceChildren(...columns.map((c) => make("label", { className: "check" },
    make("input", { type: "checkbox", value: c.id, checked: c.personal }), c.name, c.personal ? make("small", { textContent: " personal data" }) : "")));
  $("tr-done").hidden = !training;
  if (!training) return;
  $("cl-training").open = true;
  const missing = training.columns.reduce((sum, c) => sum + c.missing, 0);
  const constant = training.columns.filter((c) => c.constant).map((c) => c.name);
  const personal = training.columns.filter((c) => c.personal).map((c) => c.name);
  const lines = [`${count(training.rows, "row")}, ${count(training.columns.length, "column")}, ${count(missing, "missing value")}, ${count(training.duplicates, "repeated row")}.`];
  if (constant.length) lines.push(`Always the same value: ${constant.join(", ")}.`);
  if (personal.length) lines.push(`Still holds personal data: ${personal.join(", ")}.`);
  if (training.target) {
    const { name, classes, different, unbalanced } = training.target;
    lines.push(classes.length ? `${name}: ${classes.slice(0, 6).map(([label, number]) => `${label} ${number.toLocaleString()}`).join(", ")}.` : `${name} has ${different.toLocaleString()} different values.`);
    if (unbalanced) lines.push("The smallest class has less than 10% of the rows, which makes training harder.");
  }
  $("tr-report").replaceChildren(...lines.map((textContent) => make("li", { textContent })));
}
onSubmit("form-training", "tr-problem", async () => {
  if (clean.pending.size) throw new Error("Press “Check again” first, so that your decisions are included.");
  const leave_out = [...$("tr-columns").querySelectorAll(":checked")].map((box) => box.value);
  const job = await api.cleanings.training(clean.job.id, { revision: clean.job.revision, leave_out, target: $("tr-target").value || null });
  await openCleaning(job.id);
  $("cl-training").scrollIntoView();
});
