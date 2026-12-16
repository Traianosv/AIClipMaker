export const API = process.env.NEXT_PUBLIC_API ?? "http://localhost:8000";

export type Word = { i: number; text: string; start: number; end: number; key?: boolean };
export type Chunk = { start: number; end: number; words: Word[]; br?: number[] };
export type Style = {
  label: string; font: string; size: number; upper: boolean; bold: boolean; color: string; active: string; accent: string;
  outline: number; box: boolean; y: number; anchor: "middle" | "bottom"; animate: boolean; scale: number;
  max_chars: number; lines: number;
  // per-clip overrides (edits.cap), merged in by the server
  x: number; cap_scale: number; outline_color: string; box_color: string; box_opacity: number;
  hook_x: number; hook_y: number; hook_scale: number; hook_bg: string; hook_color: string;
};
export type Logo = { brand: string; x: number; y: number; scale: number; opacity: number; v?: number };
export type Brand = { id: string; name: string; caption_style: string; cap: Partial<Style>; adjust: Adjust;
  logo: Omit<Logo, "brand">; has_logo: boolean; logo_v: number };
export type KeyInfo = { name: string; group: string; label: string; url: string; need: string; help: string; set: boolean; hint: string; choices?: string[]; value?: string };
export type SocialStatus = Record<"youtube" | "tiktok" | "instagram", { configured: boolean; connected: boolean; account: string | null; redirect_uri: string | null }>;
export type Post = { id: string; render_id: string; clip_id: string; platform: string; status: string; progress: number; url: string | null; error: string | null };
export type Adjust = Partial<Record<"brightness" | "contrast" | "saturation" | "warmth" | "tint" | "sharpen" | "vignette", number>> & { look?: string | null };
export type Scores = Record<"hook" | "clarity" | "payoff" | "emotion" | "pacing" | "value" | "loop" | "visual", number>;
export type Render = { id: string; status: string; progress: number; duration_s?: number; size_bytes?: number; error?: string; saved_to?: string | null };
export type ExportOptions = { height: number; audio_kbps: number; container: string };
export type Clip = {
  id: string; job_id: string; start: number; end: number; rank: number; duration_s: number;
  caption_style: string; caption_lang: string; preview_status: string; preview_start: number; preview_end: number;
  layout: { mode?: string; face_ratio?: number };
  edits: { deleted: number[]; text: Record<string, string>; layout: string; crop_x: number | null; translated: unknown;
    cap?: Partial<Style>; adjust?: Adjust; brand?: string | null; logo?: Logo | null };
  meta: {
    title: string; hook_line: string; hashtags: string[]; scores?: Scores; total?: number; confidence: number;
    why: string; risks: string[]; platform_fit: Record<string, number>; source_lang: string; raw?: boolean;
  };
  has_transcript: boolean;
  renders: Render[];
  words: Word[]; segments: [number, number][]; out_duration_s: number; chunks: Chunk[];
  toggles: Record<string, boolean>; hook_text: string | null; style: Style; adjust: Adjust; fonts: string[];
  brand: string | null; logo: Logo | null;
  source: { duration_s: number; width: number; height: number; name: string };
};
export type Stage = { name: string; status: string; progress: number; seconds?: number; model?: string; engine?: string; count?: number;
  started_at?: number; note?: string; estimate?: boolean; expect_s?: number };
export type Job = {
  id: string; status: string; stage: string; error?: string; message?: string; created_at: number;
  options: Record<string, unknown>; stage_list: Stage[]; overall?: number; started_at?: number | null; disk_bytes?: number;
  source: { id: string; name: string; origin: string; duration_s?: number; language?: string; has_file: boolean; youtube_url?: string;
    moments?: { start: number; end: number; reason: string }[] };
};

export async function api<T>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const { json, ...rest } = init ?? {};
  let res: Response;
  try {
    res = await fetch(API + path, {
      ...rest,
      headers: json !== undefined ? { "content-type": "application/json", ...(rest.headers ?? {}) } : rest.headers,
      body: json !== undefined ? JSON.stringify(json) : rest.body,
    });
  } catch {
    throw new Error("Cannot reach the backend on " + API + ". Is it running?");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

/** Resumable chunked upload: the server reports how much it has, we continue from there. */
export async function uploadFile(file: File, onProgress: (p: number) => void): Promise<string> {
  const up = await api<{ id: string; received: number }>("/v1/uploads", { method: "POST", json: { filename: file.name, size: file.size } });
  const CHUNK = 16 * 1024 * 1024;
  let offset = up.received;
  let failures = 0;
  while (offset < file.size) {
    try {
      const r = await fetch(`${API}/v1/uploads/${up.id}?offset=${offset}`, { method: "PUT", body: file.slice(offset, offset + CHUNK) });
      if (!r.ok) throw new Error(await r.text());
      offset = (await r.json()).received;
      failures = 0;
    } catch (e) {
      if (++failures > 5) throw e;
      await new Promise((ok) => setTimeout(ok, 1500 * failures));
      offset = (await api<{ received: number }>(`/v1/uploads/${up.id}`)).received;
    }
    onProgress(offset / file.size);
  }
  return up.id;
}

/** Opens the macOS chooser on this computer and returns the picked path (null if cancelled). */
export async function pickPath(kind: "file" | "folder"): Promise<string | null> {
  return (await api<{ path: string | null }>(`/v1/pick?kind=${kind}`, { method: "POST" })).path;
}

export const fmtBytes = (b: number) =>
  b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b >= 1e6 ? `${Math.round(b / 1e6)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`;

export const fmtTime = (s: number) => {
  const m = Math.floor(s / 60);
  const r = Math.floor(s % 60);
  return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
};
