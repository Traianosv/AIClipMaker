"use client";
import { memo, PointerEvent as RPointerEvent, useEffect, useRef, useState } from "react";
import { API, Asset, Clip, Layer, Peaks, Piece, Sound } from "@/lib/api";
import { useT } from "@/lib/i18n";
import { clamp, Doc, fmt, mapSrc, Span, spans, totalLen } from "./model";
import { Sel } from "./Stage";

export const LABEL = 76;
const ROW = 34, MAIN = 58, CAP = 24, RULER = 24;
const STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120];

type DragKind = "move" | "trim-l" | "trim-r";
type Drag = { kind: "layer" | "sound" | "piece" | "cam"; id: string; mode: DragKind; x0: number; y0: number; base: Doc; moved: boolean };

/** Loads an image once (the filmstrip sprite). */
function useImage(src: string | null) {
  const [img, setImg] = useState<HTMLImageElement | null>(null);
  useEffect(() => {
    if (!src) return;
    const i = new Image();
    i.crossOrigin = "anonymous";
    i.onload = () => setImg(i);
    i.src = src;
  }, [src]);
  return img;
}

const PieceCanvas = memo(function PieceCanvas({ p, width, pps, ps, strip, peaks }: {
  p: Piece; width: number; pps: number; ps: number; strip: HTMLImageElement | null; peaks: Peaks | null;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.min(16000, Math.round(width)));
    c.width = w * dpr; c.height = MAIN * dpr;
    const g = c.getContext("2d")!;
    g.scale(dpr, dpr);
    g.fillStyle = "#1c1f26"; g.fillRect(0, 0, w, MAIN);
    const fh = 38;
    if (strip) {
      const fw0 = strip.naturalHeight ? (strip.naturalHeight * 9) / 16 : 54;
      const tile = (fh * 9) / 16;
      const n = Math.floor(strip.naturalWidth / fw0);
      for (let x = 0; x < w; x += tile) {
        const src = p.a + (x / pps) * p.speed;
        const idx = clamp(Math.round(src - ps), 0, n - 1);
        g.drawImage(strip, idx * fw0, 0, fw0, strip.naturalHeight, x, 0, tile, fh);
      }
    }
    g.fillStyle = "#0b0c0f"; g.fillRect(0, fh, w, MAIN - fh);
    if (peaks) {
      g.fillStyle = "#3dff7a";
      const mid = fh + (MAIN - fh) / 2, amp = (MAIN - fh) / 2 - 1;
      for (let x = 0; x < w; x++) {
        const src = p.a + (x / pps) * p.speed;
        const v = peaks.peaks[Math.floor((src - ps) * peaks.per_s)] ?? 0;
        g.fillRect(x, mid - v * amp, 1, Math.max(1, v * amp * 2));
      }
    }
  }, [p.a, p.b, p.speed, width, pps, ps, strip, peaks]);
  return <canvas ref={ref} className="pointer-events-none absolute inset-0 h-full" style={{ width: Math.min(16000, width) }} />;
});

const SoundCanvas = memo(function SoundCanvas({ s, width, pps, peaks }: { s: Sound; width: number; pps: number; peaks: Peaks | undefined }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.min(16000, Math.round(width)));
    c.width = w * dpr; c.height = ROW * dpr;
    const g = c.getContext("2d")!;
    g.scale(dpr, dpr);
    if (!peaks) return;
    g.fillStyle = "rgba(255,255,255,0.55)";
    const mid = ROW / 2 + 4, amp = ROW / 2 - 8;
    for (let x = 0; x < w; x++) {
      const v = peaks.peaks[Math.floor((s.in + x / pps) * peaks.per_s)] ?? 0;
      g.fillRect(x, mid - v * amp, 1, Math.max(1, v * amp * 2));
    }
  }, [s.in, s.dur, width, pps, peaks]);
  return <canvas ref={ref} className="pointer-events-none absolute inset-0 h-full" style={{ width: Math.min(16000, width) }} />;
});

/**
 * Multi-track timeline. Overlay tracks on top (higher = drawn on top), captions, the main video track
 * (filmstrip + waveform), then music/sound tracks. Drag to move, drag edges to trim, drag main-track
 * pieces to reorder. Snaps to the playhead and to other edges.
 */
export default function Timeline({ clip, doc, T, setT, pps, setPps, sel, onSelect, change, assets, snap, peaks }: {
  clip: Clip; doc: Doc; T: number; setT: (t: number) => void; pps: number; setPps: (v: number) => void;
  sel: Sel; onSelect: (s: Sel) => void; change: (fn: (d: Doc) => Doc, commit: boolean) => void;
  assets: Asset[]; snap: boolean; peaks: { main: Peaks | null; sounds: Record<string, Peaks> };
}) {
  const t = useT();
  const scroller = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [insertAt, setInsertAt] = useState<number | null>(null);
  const [scrub, setScrub] = useState(false);
  const [stripV, setStripV] = useState(0);
  useEffect(() => { if (clip.preview_status === "ready") setStripV(Date.now()); }, [clip.preview_status]);
  const strip = useImage(clip.preview_status === "ready" && stripV ? `${API}/v1/clips/${clip.id}/filmstrip.jpg?v=${stripV}` : null);
  const sp: Span[] = spans(doc.pieces);
  const total = totalLen(doc.pieces);
  const [lo, hi] = clip.preview_window;
  const x = (s: number) => LABEL + s * pps;

  const overlayRows = Math.max(1, ...doc.layers.map((l) => l.track + 2));
  const soundRows = Math.max(1, ...doc.audio.map((s) => s.track + 2));
  const end = Math.max(total, ...doc.layers.map((l) => l.end), ...doc.audio.map((s) => s.start + s.dur), T) + 6;
  const [viewW, setViewW] = useState(800);
  useEffect(() => {
    if (!scroller.current) return;
    const ro = new ResizeObserver(([e]) => setViewW(e.contentRect.width));
    ro.observe(scroller.current);
    return () => ro.disconnect();
  }, []);
  const contentW = Math.max(viewW, x(end));

  // keep the playhead in view while it moves
  useEffect(() => {
    const el = scroller.current;
    if (!el || drag) return;
    const px = x(T);
    if (px > el.scrollLeft + el.clientWidth - 40) el.scrollLeft = px - LABEL - 60;
    else if (px < el.scrollLeft + LABEL) el.scrollLeft = Math.max(0, px - LABEL - 20);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [T, pps]);

  // Cmd/Ctrl + wheel zooms around the pointer
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const on = (e: WheelEvent) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const at = (el.scrollLeft + e.clientX - r.left - LABEL) / pps;
      const next = clamp(pps * Math.exp(-e.deltaY * 0.004), 6, 400);
      setPps(next);
      requestAnimationFrame(() => { el.scrollLeft = at * next - (e.clientX - r.left - LABEL); });
    };
    el.addEventListener("wheel", on, { passive: false });
    return () => el.removeEventListener("wheel", on);
  }, [pps, setPps]);

  // ---------------------------------------------------------------- snapping
  const snapTo = (v: number, self: string, base: Doc) => {
    if (!snap) return v;
    const pts = [0, T, totalLen(base.pieces), ...spans(base.pieces).map((s) => s.off)];
    for (const l of base.layers) if (l.id !== self) pts.push(l.start, l.end);
    for (const s of base.audio) if (s.id !== self) pts.push(s.start, s.start + s.dur);
    const tol = 8 / pps;
    let best = v, bd = tol;
    for (const p of pts) if (Math.abs(p - v) < bd) { best = p; bd = Math.abs(p - v); }
    return best;
  };

  // ---------------------------------------------------------------- dragging items
  const begin = (kind: Drag["kind"], id: string, mode: DragKind) => (e: RPointerEvent) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    onSelect(kind === "cam" ? null : { kind: kind === "layer" ? "layer" : kind === "sound" ? "sound" : "piece", id });
    setDrag({ kind, id, mode, x0: e.clientX, y0: e.clientY, base: doc, moved: false });
  };
  const apply = (e: RPointerEvent, d: Drag, commit: boolean) => {
    const dt = (e.clientX - d.x0) / pps;
    const rows = Math.round((e.clientY - d.y0) / ROW);
    const b = d.base;
    if (d.kind === "cam") {
      const f = b.frame!;
      const full = totalLen(b.pieces);
      const s0 = f.cam_start ?? 0, e0 = Math.min(full, f.cam_end ?? full), len = e0 - s0;
      let s = s0, e2 = e0;
      if (d.mode === "move") { s = clamp(snapTo(s0 + dt, d.id, b), 0, full - len); e2 = s + len; }
      else if (d.mode === "trim-l") s = clamp(snapTo(s0 + dt, d.id, b), 0, e0 - 0.2);
      else e2 = clamp(snapTo(e0 + dt, d.id, b), s0 + 0.2, full);
      const whole = s <= 0.02 && e2 >= full - 0.02;
      const r = (v: number) => Math.round(v * 1000) / 1000;
      change(() => ({ ...b, frame: { ...f, cam_start: whole ? null : r(s), cam_end: whole ? null : r(e2) } }), commit);
      return;
    }
    if (d.kind === "layer") {
      const l0 = b.layers.find((l) => l.id === d.id)!;
      const len = l0.end - l0.start;
      let next: Partial<Layer>;
      if (d.mode === "move") {
        let s = Math.max(0, l0.start + dt);
        const s2 = snapTo(s, d.id, b), e2 = snapTo(s + len, d.id, b);
        s = Math.abs(s2 - s) <= Math.abs(e2 - (s + len)) ? s2 : e2 - len;
        next = { start: Math.max(0, s), end: Math.max(0, s) + len, track: clamp(l0.track - rows, 0, 19) };
      } else if (d.mode === "trim-l") {
        const s = clamp(snapTo(l0.start + dt, d.id, b), 0, l0.end - 0.1);
        next = { start: s, ...(l0.kind === "video" ? { in: Math.max(0, l0.in + s - l0.start) } : {}) };      // the picture under the edge stays the same
      }
      else next = { end: Math.max(l0.start + 0.1, snapTo(l0.end + dt, d.id, b)) };
      change(() => ({ ...b, layers: b.layers.map((l) => (l.id === d.id ? ({ ...l, ...next } as Layer) : l)) }), commit);
    } else if (d.kind === "sound") {
      const s0 = b.audio.find((s) => s.id === d.id)!;
      const full = assets.find((a) => a.id === s0.asset)?.duration_s ?? s0.in + s0.dur;
      let next: Partial<Sound>;
      if (d.mode === "move") {
        let s = Math.max(0, s0.start + dt);
        const s2 = snapTo(s, d.id, b), e2 = snapTo(s + s0.dur, d.id, b);
        s = Math.abs(s2 - s) <= Math.abs(e2 - (s + s0.dur)) ? s2 : e2 - s0.dur;
        next = { start: Math.max(0, s), track: clamp(s0.track + rows, 0, 19) };
      } else if (d.mode === "trim-l") {
        const dd = clamp(snapTo(s0.start + dt, d.id, b) - s0.start, -Math.min(s0.in, s0.start), s0.dur - 0.1);
        next = { start: s0.start + dd, in: s0.in + dd, dur: s0.dur - dd };
      } else next = { dur: clamp(snapTo(s0.start + s0.dur + dt, d.id, b) - s0.start, 0.1, full - s0.in) };
      change(() => ({ ...b, audio: b.audio.map((s) => (s.id === d.id ? { ...s, ...next } : s)) }), commit);
    } else {
      const i = b.pieces.findIndex((p) => p.id === d.id);
      const p0 = b.pieces[i];
      if (d.mode === "move") {
        // reorder: drop before the piece whose middle is right of the pointer
        const sp0 = spans(b.pieces);
        const at = (e.clientX - scroller.current!.getBoundingClientRect().left + scroller.current!.scrollLeft - LABEL) / pps;
        let k = sp0.findIndex((s) => at < s.off + s.len / 2);
        if (k < 0) k = sp0.length;
        if (!commit) { setInsertAt(k === i || k === i + 1 ? null : k); return; }
        setInsertAt(null);
        if (k === i || k === i + 1) return;
        const out = [...b.pieces];
        out.splice(i, 1);
        out.splice(k > i ? k - 1 : k, 0, p0);
        change(() => ({ ...b, pieces: out, auto: false }), true);
        return;
      }
      const ds = dt * p0.speed;
      const next = d.mode === "trim-l" ? { a: clamp(p0.a + ds, lo, p0.b - 0.1) } : { b: clamp(p0.b + ds, p0.a + 0.1, hi) };
      change(() => ({ ...b, auto: false, pieces: b.pieces.map((p) => (p.id === d.id ? { ...p, ...next } : p)) }), commit);
    }
  };
  const onMove = (e: RPointerEvent) => {
    if (!drag) return;
    if (!drag.moved && Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < 3) return;
    if (!drag.moved) setDrag({ ...drag, moved: true });
    apply(e, drag, false);
  };
  const onUp = (e: RPointerEvent) => {
    if (!drag) return;
    if (drag.moved) apply(e, drag, true);
    setDrag(null);
    setInsertAt(null);
  };

  // ---------------------------------------------------------------- seeking on the ruler / empty space
  const seekAt = (clientX: number) => {
    const el = scroller.current!;
    const s = (clientX - el.getBoundingClientRect().left + el.scrollLeft - LABEL) / pps;
    setT(clamp(Math.round(s * 30) / 30, 0, total));
  };

  const step = STEPS.find((s) => s * pps >= 64) ?? 120;
  const ticks: number[] = [];
  for (let s = 0; s <= end; s += step) ticks.push(Math.round(s * 100) / 100);
  const isSel = (kind: string, id: string) => sel?.kind === kind && sel.id === id;
  const edge = (kind: Drag["kind"], id: string, side: "l" | "r") => (
    <span onPointerDown={begin(kind, id, side === "l" ? "trim-l" : "trim-r")} onPointerMove={onMove} onPointerUp={onUp}
      className={`absolute inset-y-0 z-10 w-2 cursor-ew-resize ${side === "l" ? "left-0 rounded-l" : "right-0 rounded-r"} bg-white/0 hover:bg-white/40`}
      style={{ touchAction: "none" }} aria-label={side === "l" ? t("stTrimStart") : t("stTrimEnd")} />
  );
  const label = (text: string, extra?: React.ReactNode) => (
    <div className="sticky left-0 z-20 flex h-full shrink-0 items-center justify-between gap-1 border-r border-line bg-panel px-2 text-[11px] font-semibold text-mute"
      style={{ width: LABEL }}>{text}{extra}</div>
  );

  return (
    <div ref={scroller} className="relative h-full overflow-auto overscroll-contain" onPointerMove={(e) => { if (scrub) seekAt(e.clientX); }}
      onPointerUp={() => setScrub(false)}>
      <div className="relative" style={{ width: contentW, minHeight: "100%" }}>
        {/* ruler */}
        <div className="sticky top-0 z-30 flex border-b border-line bg-panel" style={{ height: RULER }}>
          {label("")}
          <div className="relative flex-1 cursor-pointer" onPointerDown={(e) => { (e.currentTarget as Element).setPointerCapture(e.pointerId); setScrub(true); seekAt(e.clientX); }}
            onPointerMove={(e) => { if (scrub) seekAt(e.clientX); }} onPointerUp={() => setScrub(false)}>
            {ticks.map((s) => (
              <div key={s} className="absolute top-0 h-full border-l border-line/80 pl-1 text-[10px] tabular-nums text-mute" style={{ left: s * pps }}>
                {s >= 60 ? fmt(s).replace(/\.0$/, "") : `${s}s`}
              </div>
            ))}
            <div className="absolute inset-y-0 bg-white/5" style={{ left: 0, width: total * pps }} />
          </div>
        </div>

        {/* overlay tracks (top row = highest track) */}
        {Array.from({ length: overlayRows }, (_, r) => overlayRows - 1 - r).map((track) => (
          <div key={`o${track}`} className="relative flex border-b border-line/60" style={{ height: ROW }}>
            {label(track === overlayRows - 1 && !doc.layers.some((l) => l.track === track) ? "" : `${t("stOverlay")} ${track + 1}`)}
            <div className="relative flex-1" onPointerDown={(e) => { onSelect(null); seekAt(e.clientX); }}>
              {doc.layers.filter((l) => l.track === track).map((l) => {
                const asset = l.kind !== "text" ? assets.find((a) => a.id === l.asset) : undefined;
                return (
                  <div key={l.id} onPointerDown={begin("layer", l.id, "move")} onPointerMove={onMove} onPointerUp={onUp}
                    className={`absolute inset-y-1 flex items-center gap-1.5 overflow-hidden rounded-md px-2 text-xs font-semibold text-white ${l.kind === "text" ? "bg-[#7c4dff]" : l.kind === "video" ? "bg-[#2f7d4f]" : "bg-[#0e9fb8]"} ${isSel("layer", l.id) ? "ring-2 ring-accent" : ""}`}
                    style={{ left: l.start * pps, width: Math.max(6, (l.end - l.start) * pps), touchAction: "none", cursor: drag ? "grabbing" : "grab" }}
                    title={l.kind === "text" ? l.text : asset?.name}>
                    {l.kind !== "text" && (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img src={`${API}/v1/assets/${l.asset}/${l.kind === "video" ? "thumb.jpg" : "file"}`} alt="" className="h-5 w-5 shrink-0 rounded object-cover" draggable={false} />
                    )}
                    <span className="truncate">{l.kind === "text" ? `T  ${l.text.split("\n")[0]}` : asset?.name.replace(/\.\w+$/, "") ?? l.kind}</span>
                    {edge("layer", l.id, "l")}{edge("layer", l.id, "r")}
                  </div>
                );
              })}
            </div>
          </div>
        ))}

        {/* captions */}
        <div className="relative flex border-b border-line/60" style={{ height: CAP }}>
          {label(t("stCaptions"))}
          <div className="relative flex-1" onPointerDown={(e) => { onSelect({ kind: "caption", id: "all" }); seekAt(e.clientX); }}>
            {clip.toggles.captions && clip.chunks.map((c, n) => {
              const a = mapSrc(sp, c.start), b = mapSrc(sp, c.end);
              if (b - a < 0.02) return null;
              return (
                <div key={n} className={`absolute inset-y-0.5 overflow-hidden rounded bg-[#ffe600]/15 px-1 text-[10px] leading-5 text-accent ${sel?.kind === "caption" ? "ring-1 ring-accent/60" : ""}`}
                  style={{ left: a * pps, width: Math.max(2, (b - a) * pps - 1) }} title={c.words.map((w) => w.text).join(" ")}>
                  <span className="whitespace-nowrap">{c.words.map((w) => w.text).join(" ")}</span>
                </div>
              );
            })}
          </div>
        </div>

        {/* facecam (hand-made layouts): when the webcam is on screen */}
        {doc.frame && doc.frame.tpl !== "game" && (() => {
          const f = doc.frame;
          const a = f.cam_start ?? 0, b = Math.min(total, f.cam_end ?? total);
          return (
            <div className="relative flex border-b border-line/60" style={{ height: ROW }}>
              {label(t("stFacecam"))}
              <div className="relative flex-1" onPointerDown={(e) => { onSelect(null); seekAt(e.clientX); }}>
                <div onPointerDown={begin("cam", "cam", "move")} onPointerMove={onMove} onPointerUp={onUp} title={t("stCamTimed")}
                  className="absolute inset-y-1 flex items-center overflow-hidden rounded-md bg-[#ff3d8b] px-2 text-xs font-semibold text-white"
                  style={{ left: a * pps, width: Math.max(6, (b - a) * pps), touchAction: "none", cursor: drag ? "grabbing" : "grab" }}>
                  <span className="truncate">◉ {t("stFacecam")}</span>
                  {edge("cam", "cam", "l")}{edge("cam", "cam", "r")}
                </div>
              </div>
            </div>
          );
        })()}

        {/* main video track */}
        <div className="relative flex border-b border-line" style={{ height: MAIN + 8 }}>
          {label(t("stMain"), (
            <button type="button" className="rounded px-1 text-sm hover:bg-panel2" title={doc.volume > 0 ? t("stMute") : t("stUnmute")}
              aria-label={doc.volume > 0 ? t("stMute") : t("stUnmute")} onPointerDown={(e) => e.stopPropagation()}
              onClick={() => change((d) => ({ ...d, volume: d.volume > 0 ? 0 : 1 }), true)}>{doc.volume > 0 ? "🔊" : "🔇"}</button>
          ))}
          <div className="relative flex-1 py-1" onPointerDown={(e) => { onSelect(null); seekAt(e.clientX); }}>
            {sp.map((s) => (
              <div key={s.p.id} onPointerDown={begin("piece", s.p.id, "move")} onPointerMove={onMove} onPointerUp={onUp}
                className={`absolute top-1 overflow-hidden rounded-md border ${isSel("piece", s.p.id) ? "border-accent ring-2 ring-accent" : "border-black/60"} ${drag?.kind === "piece" && drag.id === s.p.id && drag.mode === "move" && drag.moved ? "opacity-50" : ""}`}
                style={{ left: s.off * pps, width: Math.max(4, s.len * pps), height: MAIN, touchAction: "none", cursor: "grab" }}>
                <PieceCanvas p={s.p} width={s.len * pps} pps={pps} ps={clip.preview_start} strip={strip} peaks={peaks.main} />
                {s.p.speed !== 1 && <span className="absolute left-1 top-1 rounded bg-black/70 px-1 text-[10px] font-bold text-accent">{s.p.speed}×</span>}
                {edge("piece", s.p.id, "l")}{edge("piece", s.p.id, "r")}
              </div>
            ))}
            {insertAt !== null && (
              <div className="absolute top-0 z-20 h-full w-1 rounded bg-accent" style={{ left: (insertAt < sp.length ? sp[insertAt].off : total) * pps - 2 }} />
            )}
          </div>
        </div>

        {/* music & sound tracks */}
        {Array.from({ length: soundRows }, (_, track) => (
          <div key={`s${track}`} className="relative flex border-b border-line/60" style={{ height: ROW }}>
            {label(track === soundRows - 1 && !doc.audio.some((s) => s.track === track) ? "" : `${t("stAudio")} ${track + 1}`)}
            <div className="relative flex-1" onPointerDown={(e) => { onSelect(null); seekAt(e.clientX); }}>
              {doc.audio.filter((s) => s.track === track).map((s) => (
                <div key={s.id} onPointerDown={begin("sound", s.id, "move")} onPointerMove={onMove} onPointerUp={onUp}
                  className={`absolute inset-y-1 overflow-hidden rounded-md bg-[#1f7a4a] ${isSel("sound", s.id) ? "ring-2 ring-accent" : ""}`}
                  style={{ left: s.start * pps, width: Math.max(6, s.dur * pps), touchAction: "none", cursor: "grab" }}>
                  <SoundCanvas s={s} width={s.dur * pps} pps={pps} peaks={peaks.sounds[s.asset]} />
                  <span className="relative truncate px-2 text-[11px] font-semibold text-white">♪ {assets.find((a) => a.id === s.asset)?.name ?? ""}</span>
                  {s.fade_in > 0 && <span className="pointer-events-none absolute inset-y-0 left-0 bg-gradient-to-r from-black/60 to-transparent" style={{ width: s.fade_in * pps }} />}
                  {s.fade_out > 0 && <span className="pointer-events-none absolute inset-y-0 right-0 bg-gradient-to-l from-black/60 to-transparent" style={{ width: s.fade_out * pps }} />}
                  {edge("sound", s.id, "l")}{edge("sound", s.id, "r")}
                </div>
              ))}
            </div>
          </div>
        ))}

        {/* playhead */}
        <div className="pointer-events-none absolute top-0 z-40 h-full" style={{ left: x(T) - 1 }}>
          <div className="h-full w-0.5 bg-accent" />
          <div className="absolute -left-[5px] top-0 h-3 w-3 rotate-45 bg-accent" />
        </div>
      </div>
    </div>
  );
}
