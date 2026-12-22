import { Clip, Frame, ImageLayer, Layer, Piece, Sound, StudioDoc, Style, TextLayer, VideoLayer } from "@/lib/api";

export const uid = () => Math.random().toString(36).slice(2, 12);
export const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
export const FPS = 30;

/** The document as the Studio edits it: the main track is always explicit here (auto pieces filled in). */
export type Doc = { pieces: Piece[]; auto: boolean; volume: number; layers: Layer[]; audio: Sound[]; frame: Frame | null; look: Look };

/** Place and size of the captions and the hook headline. They live in the clip's caption settings (shared with
 *  Quick edit), but are part of the document here so Undo covers them. A missing key means the style's own value. */
export const LOOK_KEYS = ["x", "y", "cap_scale", "hook_x", "hook_y", "hook_scale"] as const;
export type Look = { cap: Partial<Pick<Style, (typeof LOOK_KEYS)[number]>>; hook: boolean };
const lookOf = (clip: Clip): Look => ({
  cap: Object.fromEntries(LOOK_KEYS.filter((k) => clip.edits.cap?.[k] != null).map((k) => [k, clip.edits.cap![k]])),
  hook: !!clip.toggles.hook_text,
});
/** The look as an edit: keys without a value go back to the style's own. */
export const lookEdits = (l: Look) => ({
  cap: Object.fromEntries(LOOK_KEYS.map((k) => [k, l.cap[k] ?? null])), toggles: { hook_text: l.hook },
});

export function fromClip(clip: Clip): Doc {
  const s = clip.studio;
  const auto = !s?.pieces?.length;
  return {
    pieces: auto ? clip.segments.map(([a, b]) => ({ id: uid(), a, b, speed: 1 })) : s!.pieces!.map((p) => ({ ...p })),
    auto, volume: s?.volume ?? 1, layers: (s?.layers ?? []).map((l) => ({ ...l })), audio: (s?.audio ?? []).map((a) => ({ ...a })),
    frame: s?.frame ? { ...s.frame } : null, look: lookOf(clip),
  };
}

/** What is saved on the clip. Layers are sorted so higher tracks draw on top. */
export function toServer(d: Doc): StudioDoc {
  return {
    pieces: d.auto ? null : d.pieces, volume: d.volume,
    layers: [...d.layers].sort((a, b) => a.track - b.track), audio: d.audio, frame: d.frame,
  };
}

// ---------------------------------------------------------------- main-track time maths

export type Span = { p: Piece; i: number; off: number; len: number };

export function spans(pieces: Piece[]): Span[] {
  let off = 0;
  return pieces.map((p, i) => {
    const len = (p.b - p.a) / p.speed;
    const s = { p, i, off, len };
    off += len;
    return s;
  });
}
export const totalLen = (pieces: Piece[]) => pieces.reduce((acc, p) => acc + (p.b - p.a) / p.speed, 0);

/** Output time -> the piece playing and the source time in it. */
export function at(sp: Span[], T: number): { s: Span; src: number } | null {
  if (!sp.length) return null;
  const s = sp.find((x) => T < x.off + x.len - 1e-6) ?? sp[sp.length - 1];
  const src = s.p.a + clamp(T - s.off, 0, s.len) * s.p.speed;
  return { s, src };
}

/** Source time -> output time (same rule as captions.Timeline.map on the server). */
export function mapSrc(sp: Span[], t: number): number {
  for (const s of sp) if (t >= s.p.a && t <= s.p.b) return s.off + (t - s.p.a) / s.p.speed;
  const before = sp.filter((s) => s.p.b <= t).sort((x, y) => y.p.b - x.p.b)[0];
  if (before) return before.off + before.len;
  const after = sp.filter((s) => s.p.a >= t).sort((x, y) => x.p.a - y.p.a)[0];
  return after ? after.off : totalLen(sp.map((s) => s.p));
}

/** Split the piece under output time T. Returns null when T is too close to an edge. */
export function splitPieces(pieces: Piece[], T: number): Piece[] | null {
  const hit = at(spans(pieces), T);
  if (!hit) return null;
  const { s, src } = hit;
  if (src - s.p.a < 0.1 || s.p.b - src < 0.1) return null;
  const out = [...pieces];
  out.splice(s.i, 1, { ...s.p, b: src }, { ...s.p, id: uid(), a: src });
  return out;
}

// ---------------------------------------------------------------- layers

export const TEXT_PRESETS: { id: string; label: string; make: () => Partial<TextLayer> }[] = [
  { id: "title", label: "Title", make: () => ({ text: "Your title", size: 120, bold: true, color: "#FFFFFF", outline: 8, y: 0.3 }) },
  { id: "subtitle", label: "Subtitle", make: () => ({ text: "Subtitle", size: 70, bold: true, color: "#FFFFFF", outline: 5, shadow: true, y: 0.4 }) },
  { id: "label", label: "Label", make: () => ({ text: "LABEL", size: 64, bold: true, color: "#111111", outline: 0, bg: "#FFE600", bg_opacity: 1, y: 0.2 }) },
  { id: "callout", label: "Callout", make: () => ({ text: "Wait for it…", size: 76, bold: true, color: "#FFFFFF", outline: 0, bg: "#111111", bg_opacity: 0.8, y: 0.78 }) },
  { id: "neon", label: "Neon", make: () => ({ text: "NEON", size: 110, bold: true, color: "#3DFF7A", outline: 3, outline_color: "#003311", shadow: true, y: 0.35 }) },
  { id: "plain", label: "Plain", make: () => ({ text: "Text", size: 60, bold: false, color: "#FFFFFF", outline: 0, shadow: true, y: 0.5 }) },
];

export function newText(start: number, end: number, track: number, p: Partial<TextLayer> = {}): TextLayer {
  return { id: uid(), kind: "text", start, end, track, text: "Text", font: "Arial", size: 90, color: "#FFFFFF", bold: true, italic: false,
    align: "center", outline: 6, outline_color: "#000000", shadow: false, bg: null, bg_opacity: 0.85, x: 0.5, y: 0.4, rotation: 0, opacity: 1, ...p };
}
export function newImage(start: number, end: number, track: number, asset: string, aspect: number): ImageLayer {
  const w = aspect > 1.6 ? 0.8 : 0.5;
  return { id: uid(), kind: "image", start, end, track, asset, x: 0.5, y: 0.5, w, rotation: 0, opacity: 1 };
}

/** Footage that fills the whole 9:16 frame. */
export const coverWidth = (aspect: number) => Math.max(1, Math.ceil(aspect * (16 / 9) * 1000) / 1000);
export function newVideo(start: number, end: number, track: number, asset: string, aspect: number): VideoLayer {
  return { id: uid(), kind: "video", start, end, track, asset, in: 0, auto: false, x: 0.5, y: 0.5, w: coverWidth(aspect), rotation: 0, opacity: 1 };
}

/** Lowest track with room for [start, end) among the given items (overlays or sounds). */
export function freeTrack(items: { start: number; track: number; end?: number; dur?: number }[], start: number, end: number): number {
  for (let tr = 0; tr < 20; tr++) {
    const clash = items.some((x) => x.track === tr && start < (x.end ?? x.start + (x.dur ?? 0)) - 1e-3 && end > x.start + 1e-3);
    if (!clash) return tr;
  }
  return 0;
}

export const fmt = (s: number) => {
  const m = Math.floor(Math.max(0, s) / 60);
  const r = Math.max(0, s) - m * 60;
  return `${String(m).padStart(2, "0")}:${r.toFixed(1).padStart(4, "0")}`;
};
