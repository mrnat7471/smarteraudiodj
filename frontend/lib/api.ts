const browserHost = typeof window !== "undefined" ? window.location.hostname : "localhost";
export const API = process.env.NEXT_PUBLIC_API_URL || `http://${browserHost}:8001/api`;
export const STREAM = process.env.NEXT_PUBLIC_STREAM_URL || `http://${browserHost}:8000/radio.mp3`;

const TOKEN_KEY = "smarter-token";

export function getToken(): string {
  if (typeof window === "undefined") return "";
  try { return localStorage.getItem(TOKEN_KEY) || ""; } catch { return ""; }
}
export function setToken(token: string) {
  try { localStorage.setItem(TOKEN_KEY, token); localStorage.removeItem("smarter-auth"); } catch { /* private mode */ }
}
export function signOut() {
  try { localStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ }
  window.location.href = "/login";
}

export function authHeaders(): Record<string, string> {
  const token = getToken();
  return token ? {Authorization: `Bearer ${token}`} : {};
}

/** Audio elements cannot send headers: add the session as ?token=. */
export function withToken(url: string): string {
  const token = getToken();
  if (!token || !url) return url;
  return `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
}

function onUnauthorised(status: number) {
  if (status === 401 && typeof window !== "undefined" && !window.location.pathname.startsWith("/login") && !window.location.pathname.startsWith("/auth")) {
    signOut();
  }
}

export async function getJSON<T>(path: string): Promise<T> {
  const r = await fetch(`${API}${path}`, {headers: authHeaders(), cache: "no-store"});
  if (!r.ok) { onUnauthorised(r.status); throw new Error(`${r.status} ${r.statusText}`); }
  return r.json();
}

export async function sendJSON<T>(path: string, body: unknown, method = "POST"): Promise<T> {
  const r = await fetch(`${API}${path}`, {method, headers: {"Content-Type": "application/json", ...authHeaders()}, body: JSON.stringify(body)});
  if (!r.ok) {
    onUnauthorised(r.status);
    const data = await r.json().catch(() => ({}));
    const first = Object.values(data)[0];
    const detail = data.detail || (Array.isArray(first) ? first[0] : first) || r.statusText;
    throw new Error(String(detail));
  }
  return r.json();
}
