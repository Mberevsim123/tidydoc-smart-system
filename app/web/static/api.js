// The only file that talks to the server.
export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

async function call(method, path, { json, form } = {}) {
  const headers = { "X-Requested-With": "tidydoc" };
  if (json) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(`/api${path}`, { method, headers, body: json ? JSON.stringify(json) : form });
  } catch {
    throw new ApiError("We could not reach the server. Check your connection and try again.", 0);
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(data.detail || "Something went wrong. Please try again.", response.status);
  return data;
}

export const api = {
  me: () => call("GET", "/auth/me"),
  register: (json) => call("POST", "/auth/register", { json }),
  login: (json) => call("POST", "/auth/login", { json }),
  logout: () => call("POST", "/auth/logout"),
  changePassword: (json) => call("POST", "/auth/password", { json }),
  deleteAccount: (password) => call("POST", "/auth/delete", { json: { password } }),
  check: (instructions) => call("POST", "/instructions/check", { json: { instructions } }),
  create: (form) => call("POST", "/documents", { form }),
  documents: () => call("GET", "/documents"),
  document: (id) => call("GET", `/documents/${id}`),
  refine: (id, instructions) => call("POST", `/documents/${id}/refine`, { json: { instructions } }),
  remove: (id) => call("DELETE", `/documents/${id}`),
  cleanings: {
    create: (form) => call("POST", "/cleanings", { form }),
    list: () => call("GET", "/cleanings"),
    get: (id) => call("GET", `/cleanings/${id}`),
    items: (id, list, key, offset) => call("GET", `/cleanings/${id}/items?${new URLSearchParams({ list, key, offset })}`),
    check: (id, json) => call("POST", `/cleanings/${id}/check`, { json }),
    settings: (id, json) => call("POST", `/cleanings/${id}/settings`, { json }),
    training: (id, json) => call("POST", `/cleanings/${id}/training`, { json }),
    remove: (id) => call("DELETE", `/cleanings/${id}`),
  },
  letters: {
    templates: () => call("GET", "/letters/templates"),
    arrange: (json) => call("POST", "/letters/arrange", { json }),
    create: (json) => call("POST", "/letters", { json }),
    change: (id, json) => call("PUT", `/letters/${id}`, { json }),
    list: () => call("GET", "/letters"),
    get: (id) => call("GET", `/letters/${id}`),
    remove: (id) => call("DELETE", `/letters/${id}`),
  },
  letterheads: {
    list: () => call("GET", "/letterheads"),
    add: (form) => call("POST", "/letterheads", { form }),
    remove: (id) => call("DELETE", `/letterheads/${id}`),
  },
  formats: () => call("GET", "/formats"),
  saveFormat: (json) => call("POST", "/formats", { json }),
  removeFormat: (id) => call("DELETE", `/formats/${id}`),
};
