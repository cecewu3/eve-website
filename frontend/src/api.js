export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || "请求失败");
    this.status = status;
  }
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    method: options.method || "GET",
    credentials: "same-origin",
    headers: options.body ? { "Content-Type": "application/json" } : undefined,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (response.status === 204) {
    return null;
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    const detail = data && typeof data.detail === "string" ? data.detail : "请求失败";
    throw new ApiError(response.status, detail);
  }
  return data;
}

export function login(username, password) {
  return request("/api/login", { method: "POST", body: { username, password } });
}

export function logout() {
  return request("/api/logout", { method: "POST" });
}

export function getMe() {
  return request("/api/me");
}

export function getLabs() {
  return request("/api/labs");
}

export function getTopology(labId) {
  return request(`/api/labs/${encodeURIComponent(labId)}/topology`);
}
