// Small helpers shared by every screen.
export const $ = (id) => document.getElementById(id);

// Text always goes in through textContent, so nothing a user typed can run as code.
export const make = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};

export const MAX_BYTES = 20 * 1024 * 1024;
export const session = { askToSignIn: () => {} }; // filled in by app.js
export const count = (number, word, many = `${word}s`) => `${number.toLocaleString()} ${number === 1 ? word : many}`;

export function problem(id, message) {
  $(id).textContent = message || "";
  $(id).hidden = !message;
}

export function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $("toast").classList.remove("show"), 3500);
}

/** Runs a form action once at a time, showing any problem next to it. */
export function onSubmit(form, problemId, action) {
  $(form).addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $(form).querySelector("button:not([type=button])");
    if (button.disabled) return;
    button.disabled = true;
    problem(problemId, "");
    try {
      await action();
    } catch (error) {
      if (error.status === 401 && form !== "form-sign") session.askToSignIn(() => $(form).requestSubmit());
      else problem(problemId, error.message);
    } finally {
      button.disabled = false;
    }
  });
}

/** A file picker that also takes a dropped file. */
export function onFile(input, drop, take) {
  $(input).addEventListener("change", (event) => take(event.target.files[0]));
  for (const type of ["dragover", "dragleave", "drop"]) {
    $(drop).addEventListener(type, (event) => {
      event.preventDefault();
      $(drop).classList.toggle("over", type === "dragover");
      if (type === "drop") take(event.dataTransfer.files[0]);
    });
  }
}

/** Asks for a job again and again until it is finished. `alive` turns false when the user has moved on. */
export async function follow({ get, alive, show, again }) {
  for (let wait = 500; alive(); wait = Math.min(wait * 1.3, 3000)) {
    let job;
    try {
      job = await get();
    } catch (error) {
      if (!alive()) return;
      if (error.status === 401) return session.askToSignIn(again);
      if (error.status) return show({ name: "Not found", status: "failed", error: error.message, missing: true });
    }
    if (!alive()) return;
    if (job) {
      show(job);
      if (["ready", "failed"].includes(job.status)) return;
    }
    await new Promise((done) => setTimeout(done, wait));
  }
}

/** Pictures of the finished pages, side by side. The address carries the revision, so none is ever out of date. */
export function showPages(target, base, job) {
  const pages = job.report.pages;
  $(target).replaceChildren(...Array.from({ length: pages }, (_, index) => make("figure", {},
    make("img", { loading: "lazy", width: 900, height: 1273, alt: `Page ${index + 1}`, src: `${base}/pages/${index + 1}?r=${job.revision}` }),
    make("figcaption", { textContent: `Page ${index + 1} of ${pages}` }))));
  $(target).scrollLeft = 0;
}
