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
