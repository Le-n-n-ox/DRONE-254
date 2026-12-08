export const API_BASE =
  typeof window !== "undefined" && window.location.protocol === "file:"
    ? "http://127.0.0.1:2540"
    : "";

export interface Status {
  eleven: boolean;
}

export interface Info {
  amount: number;
  env: string;
}

export interface StkResponse {
  ok: boolean;
  id?: string;
  phone?: string;
  error?: string;
}

export interface CheckResponse {
  state: "waiting" | "paid" | "failed";
  desc?: string;
}

export async function apiGet<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(API_BASE + path, {
    ...init,
    headers: { Accept: "application/json", ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    const text = await response.text().catch(() => "");
    throw new Error(text || `HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

export async function apiPost<T>(path: string, body: unknown): Promise<T> {
  return apiGet<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}