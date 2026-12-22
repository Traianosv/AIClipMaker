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
export type Voice = { id: string; name: string; engine: "gemini" | "mac"; gender: "f" | "m" | null; langs: string[] };
/** A few seconds of a video made from a script, with the stock footage it shows. */
export type Scene = { n: number; start: number; end: number; text: string; query: string; v: number; video: { id: number; by?: string; url?: string } | null };
export type SocialStatus = Record<"youtube" | "tiktok" | "instagram", { configured: boolean; connected: boolean; account: string | null; redirect_uri: string | null }>;
export type Post = { id: string; render_id: string; clip_id: string; platform: string; status: string; progress: number; url: string | null; error: string | null;
  due_at: number | null; published_at: number | null; title: string | null; caption: string | null; privacy: string | null; retry_at: number | null;
  meta: { score?: number | null; duration_s?: number; style?: string; project?: string | null } | null;
  views: number | null; likes: number | null; comments: number | null; shares: number | null; stats_at: number | null; gone: number | null;
  render_status?: string | null; render_progress?: number | null; has_clip?: number };
export type PostSettings = { days: number[]; times: string[]; platforms: string[]; privacy: string; yt_early: boolean };
export type Posting = { waiting: { clips: { id: string; job_id: string; project: string; length: string; lift: number | null }[]; channels: number; all: number }; planned: Post[];
  settings: PostSettings; next: number[]; accounts: SocialStatus; awake: boolean; can_awake: boolean };
export type Stats = { posts: Post[]; totals: Record<"posts" | "views" | "likes" | "comments" | "shares", number>; checked_at: number | null;
  trend: { day: string; views: number }[]; problems?: string[];
  compare: { measured: number; needed: number; score_match: number | null; groups: Record<string, { name: string; n: number; lift: number }[]> } };
export type Adjust = Partial<Record<"brightness" | "contrast" | "saturation" | "warmth" | "tint" | "sharpen" | "vignette", number>> & { look?: string | null };
export type Scores = Record<"hook" | "clarity" | "payoff" | "emotion" | "pacing" | "value" | "loop" | "visual", number>;
export type Render = { id: string; status: string; progress: number; duration_s?: number; size_bytes?: number; error?: string; saved_to?: string | null; current?: boolean | null };
export type ExportOptions = { height: number; audio_kbps: number; container: string };
export type Clip = {
  id: string; job_id: string; start: number; end: number; rank: number; duration_s: number;
  caption_style: string; caption_lang: string; preview_status: string; preview_start: number; preview_end: number;
  layout: { mode?: string; face_ratio?: number; facecam?: Box | null };
  edits: { deleted: number[]; text: Record<string, string>; layout: string; crop_x: number | null; facecam?: Box | null; translated: unknown;
    cap?: Partial<Style>; adjust?: Adjust; brand?: string | null; logo?: Logo | null; scenes_v?: number };
  meta: {
    title: string; hook_line: string; hashtags: string[]; scores?: Scores; total?: number; confidence: number;
    why: string; risks: string[]; platform_fit: Record<string, number>; source_lang: string; raw?: boolean; script?: boolean;
  };
  has_transcript: boolean;
  renders: Render[];
  words: Word[]; segments: [number, number][]; out_duration_s: number; chunks: Chunk[];
  toggles: Record<string, boolean>; hook_text: string | null; style: Style; adjust: Adjust; fonts: string[];
  brand: string | null; logo: Logo | null;
  source: { duration_s: number; width: number; height: number; name: string };
  studio: StudioDoc | null; preview_window: [number, number];
};

// ---------------------------------------------------------------- Studio editor document (edits.studio)
/** A piece of the main video track: source seconds a..b, played at speed. Pieces play in array order. */
export type Piece = { id: string; a: number; b: number; speed: number };
export type TextLayer = {
  id: string; kind: "text"; start: number; end: number; track: number; text: string; font: string; size: number; color: string;
  bold: boolean; italic: boolean; align: "left" | "center" | "right"; outline: number; outline_color: string; shadow: boolean;
  bg: string | null; bg_opacity: number; x: number; y: number; rotation: number; opacity: number;
};
export type ImageLayer = { id: string; kind: "image"; start: number; end: number; track: number; asset: string;
  x: number; y: number; w: number; rotation: number; opacity: number };
/** Silent footage (B-roll), drawn under the captions. "in" is where the footage starts. */
export type VideoLayer = Omit<ImageLayer, "kind"> & { kind: "video"; in: number; auto: boolean };
export type Layer = TextLayer | ImageLayer | VideoLayer;
export type Sound = { id: string; asset: string; start: number; in: number; dur: number; volume: number;
  fade_in: number; fade_out: number; track: number };
/** A rectangle on the source picture, 0-1 of its width and height. */
export type Box = { x: number; y: number; w: number; h: number };
export type FrameTpl = "split" | "split_rev" | "pip" | "game" | "cam";
/** Hand-made layout: a template plus facecam and gameplay boxes drawn on the source picture (see studio.clean_frame). */
export type Frame = { tpl: FrameTpl; cam: Box; game: Box; split: number; pip: { x: number; y: number; w: number }; border: boolean;
  cam_start: number | null; cam_end: number | null };
export type StudioDoc = { pieces: Piece[] | null; volume: number; layers: Layer[]; audio: Sound[]; frame?: Frame | null };
export type Asset = { id: string; kind: "image" | "audio" | "video"; name: string; file: string; size_bytes: number;
  width?: number; height?: number; duration_s?: number; stock?: { id: number; by?: string; url?: string } };
export type Peaks = { per_s: number; peaks: number[] };

/** Upload a file's raw bytes (assets, fonts). */
export async function upload<T>(path: string, file: File): Promise<T> {
  return api<T>(`${path}${path.includes("?") ? "&" : "?"}name=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
}
export type Stage = { name: string; status: string; progress: number; seconds?: number; model?: string; engine?: string; count?: number;
  started_at?: number; note?: string; estimate?: boolean; expect_s?: number;
  // live streams only
  state?: string; recorded?: number; analysed?: number; behind?: number; stopping?: boolean; no_past?: boolean; bytes?: number; disk_free?: number };
export type Job = {
  id: string; status: string; stage: string; error?: string; message?: string; created_at: number;
  options: Record<string, unknown>; stage_list: Stage[]; overall?: number; started_at?: number | null; disk_bytes?: number;
  source: { id: string; name: string; origin: string; duration_s?: number; language?: string; has_file: boolean; youtube_url?: string;
    moments?: { start: number; end: number; reason: string }[] };
};

export type ClipOptions = { content: "talk" | "gaming"; language: string; caption_lang: string; length_preset: string; max_clips: number;
  caption_style: string; topic: string | null; private: boolean; broll: boolean };
export type ChannelVideo = { id: string; url: string; title: string; duration_s: number | null; note: string | null; found_at: number;
  state: "waiting" | "project" | "skipped" | "failed" | "removed"; job_id: string | null; job_status: string | null; job_stage: string | null;
  job_error: string | null; clips: number; is_live: boolean };
export type Channel = { id: string; url: string; platform: string; handle: string; name: string; avatar: string | null; options: ClipOptions;
  live: boolean; enabled: boolean; is_live: boolean; error: string | null; checked_at: number | null; next_check: number | null;
  projects: number; clips: number; videos: ChannelVideo[]; latest: { id: string; title: string } | null };
export type ChannelList = { channels: Channel[]; awake: boolean; can_awake: boolean; disk_free: number; every_s: number };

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
