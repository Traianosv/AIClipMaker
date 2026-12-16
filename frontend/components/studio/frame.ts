import { Box, Clip, Frame, FrameTpl } from "@/lib/api";
import { clamp } from "./model";

/** A rectangle in pixels: x, y, w, h. */
export type Rect = [number, number, number, number];
export type Geometry = { cam: [Rect, Rect] | null; game: [Rect, Rect] | null; full: [Rect, Rect] };

export const TEMPLATES: FrameTpl[] = ["split", "split_rev", "pip", "game", "cam"];

/** The largest part of a source box with the given shape (w/h), centred in it. Same rule as render._cover. */
export function coverBox(b: Box, sw: number, sh: number, aspect: number): Rect {
  let x = b.x * sw, y = b.y * sh, w = b.w * sw, h = b.h * sh;
  if (w / h > aspect) { x += (w - h * aspect) / 2; w = h * aspect; }
  else { y += (h - w / aspect) / 2; h = w / aspect; }
  return [x, y, w, h];
}

/** Where each source box lands on a W x H frame. Mirrors render.frame_geometry (without the even-pixel rounding). */
export function frameGeometry(fr: Frame, sw: number, sh: number, W: number, H: number): Geometry {
  const g = fr.game;
  const fw = Math.min(sw, (sh * W) / H);
  const fx = clamp((g.x + g.w / 2) * sw - fw / 2, 0, sw - fw);
  const out: Geometry = { cam: null, game: null, full: [[fx, 0, fw, sh], [0, 0, W, H]] };
  if (fr.tpl === "split" || fr.tpl === "split_rev") {
    const ch = H * fr.split, gh = H - ch;
    const [camY, gameY] = fr.tpl === "split" ? [0, ch] : [gh, 0];
    out.cam = [coverBox(fr.cam, sw, sh, W / ch), [0, camY, W, ch]];
    out.game = [coverBox(g, sw, sh, W / gh), [0, gameY, W, gh]];
  } else if (fr.tpl === "pip") {
    const aspect = (fr.cam.w * sw) / (fr.cam.h * sh);
    const pw = fr.pip.w * W, ph = Math.min(pw / aspect, H * 0.9);
    const px = clamp(fr.pip.x * W - pw / 2, 0, W - pw), py = clamp(fr.pip.y * H - ph / 2, 0, H - ph);
    out.game = [coverBox(g, sw, sh, W / H), [0, 0, W, H]];
    out.cam = [coverBox(fr.cam, sw, sh, pw / ph), [px, py, pw, ph]];
  } else if (fr.tpl === "game") out.game = [coverBox(g, sw, sh, W / H), [0, 0, W, H]];
  else out.cam = [coverBox(fr.cam, sw, sh, W / H), [0, 0, W, H]];
  return out;
}

/** Is the facecam on screen at output time T? */
export const camShown = (fr: Frame, T: number) =>
  fr.tpl !== "game" && (fr.cam_start === null || fr.cam_end === null || (T >= fr.cam_start && T < fr.cam_end));

/** Draw one frame of the layout from the source video onto a canvas of W x H pixels. */
export function drawFrame(g: CanvasRenderingContext2D, v: HTMLVideoElement, fr: Frame, T: number, W: number, H: number) {
  const sw = v.videoWidth, sh = v.videoHeight;
  if (!sw || !sh) return;
  const geo = frameGeometry(fr, sw, sh, W, H);
  const blit = ([s, d]: [Rect, Rect]) => g.drawImage(v, s[0], s[1], s[2], s[3], d[0], d[1], d[2], d[3]);
  g.fillStyle = "#000";
  g.fillRect(0, 0, W, H);
  if (!camShown(fr, T) && fr.tpl !== "pip") { blit(geo.full); return; }
  if (geo.game) blit(geo.game);
  if (geo.cam && camShown(fr, T)) {
    if (fr.tpl === "pip" && fr.border) {
      const b = Math.max(2, W * 0.006), [, d] = geo.cam;
      g.fillStyle = "#fff";
      g.fillRect(d[0] - b, d[1] - b, d[2] + 2 * b, d[3] + 2 * b);
    }
    blit(geo.cam);
  }
}

/** The shape (w/h in source pixels) a box must have for the template, or null when it is free. */
export function boxAspect(fr: Frame, which: "cam" | "game"): number | null {
  const out = 9 / 16;
  if (fr.tpl === "split" || fr.tpl === "split_rev") return which === "cam" ? out / fr.split : out / (1 - fr.split);
  if (fr.tpl === "pip") return which === "game" ? out : null;
  if (fr.tpl === "game") return which === "game" ? out : null;
  return which === "cam" ? out : null;
}

/** Reshape a box to an aspect (source pixels), keeping its centre and, where it fits, its height. */
export function fitBox(b: Box, aspect: number | null, sw: number, sh: number): Box {
  if (!aspect) return b;
  const cx = b.x + b.w / 2, cy = b.y + b.h / 2;
  let h = b.h, w = (h * sh * aspect) / sw;
  if (w > 1) { w = 1; h = (sw / aspect) / sh; }
  if (h > 1) { h = 1; w = (sh * aspect) / sw; }
  return { x: clamp(cx - w / 2, 0, 1 - w), y: clamp(cy - h / 2, 0, 1 - h), w, h };
}

/** Make the boxes fit the template's panels. */
export function fitFrame(fr: Frame, sw: number, sh: number): Frame {
  return { ...fr, cam: fitBox(fr.cam, boxAspect(fr, "cam"), sw, sh), game: fitBox(fr.game, boxAspect(fr, "game"), sw, sh) };
}

/** A starting layout: the detected webcam (if any) on top, gameplay from the middle of the picture. */
export function defaultFrame(clip: Clip): Frame {
  const sw = clip.source.width, sh = clip.source.height;
  const cam = clip.layout?.facecam ?? clip.edits.facecam ?? null;
  const fr: Frame = {
    tpl: cam ? "split" : "game", cam: cam ?? { x: 0.7, y: 0.05, w: 0.26, h: 0.3 }, game: { x: 0.25, y: 0, w: 0.5, h: 1 },
    split: 0.38, pip: { x: 0.72, y: 0.15, w: 0.4 }, border: true, cam_start: null, cam_end: null,
  };
  return fitFrame(fr, sw, sh);
}
