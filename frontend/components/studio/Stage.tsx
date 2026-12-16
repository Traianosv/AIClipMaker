"use client";
import { CSSProperties, PointerEvent as RPointerEvent, useEffect, useId, useRef, useState } from "react";
import { API, Asset, Clip, ImageLayer, Layer, TextLayer } from "@/lib/api";
import { GradeFilter, isNeutral, vignetteStyle } from "@/lib/grade";
import { StaticOverlays } from "../Player";
import { camShown, drawFrame, frameGeometry } from "./frame";
import { at, clamp, Doc, Span, spans, totalLen } from "./model";

export type Sel = { kind: "piece" | "layer" | "sound" | "caption"; id: string } | null;
type Drag = { id: string; mode: "move" | "scale" | "rotate"; px: number; py: number; l0: Layer; cx: number; cy: number; d0: number; a0: number };

const hexA = (hex: string, a: number) => {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
};

/** CSS for a text layer: the same placement rules as the ASS writer (render._ass_text_layers). */
export function textStyle(ly: TextLayer, k: number): CSSProperties {
  const tx = ly.align === "left" ? "0" : ly.align === "right" ? "-100%" : "-50%";
  return {
    left: `${ly.x * 100}%`, top: `${ly.y * 100}%`, transform: `translate(${tx},-50%) rotate(${ly.rotation}deg)`,
    transformOrigin: ly.align === "left" ? "0% 50%" : ly.align === "right" ? "100% 50%" : "50% 50%",
    fontFamily: `"${ly.font}", Arial, sans-serif`, fontSize: ly.size * k, fontWeight: ly.bold ? 700 : 400,
    fontStyle: ly.italic ? "italic" : "normal", color: ly.color, opacity: ly.opacity, textAlign: ly.align,
    whiteSpace: "pre", lineHeight: 1.18,
  };
}

export function TextBody({ ly, k }: { ly: TextLayer; k: number }) {
  const pad = ly.size * 0.18 * k;
  const sh = ly.size * 0.06 * k;
  return (
    <span style={{
      ...(ly.bg ? { background: hexA(ly.bg, ly.bg_opacity), padding: `${pad * 0.5}px ${pad}px`, boxDecorationBreak: "clone", WebkitBoxDecorationBreak: "clone" }
        : { WebkitTextStroke: ly.outline ? `${ly.outline * k * 2}px ${ly.outline_color}` : undefined, paintOrder: "stroke fill" }),
      textShadow: ly.shadow && !ly.bg ? `${sh}px ${sh}px 0 rgba(0,0,0,0.62)` : undefined,
    }}>{ly.text}</span>
  );
}

/**
 * The 9:16 preview. Plays the main track's pieces in order (seeking between them and setting each piece's speed),
 * keeps music in step, and draws text, pictures, captions, hook and logo on top. Layers can be dragged,
 * scaled and rotated on the picture.
 */
export default function Stage({ clip, doc, T, setT, playing, setPlaying, sel, onSelect, onLayer, assets, onEditText, onVideo, onPip }: {
  clip: Clip; doc: Doc; T: number; setT: (t: number) => void; playing: boolean; setPlaying: (p: boolean) => void;
  sel: Sel; onSelect: (s: Sel) => void; onLayer: (id: string, patch: Partial<Layer>, commit: boolean) => void;
  assets: Asset[]; onEditText: (id: string) => void;
  /** The playing video element (the layout editor draws the source picture from it). */
  onVideo?: (v: HTMLVideoElement | null) => void;
  /** Picture-in-picture facecam moved or resized on the picture. */
  onPip?: (pip: { x: number; y: number; w: number }, commit: boolean) => void;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const video = useRef<HTMLVideoElement | null>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const sounds = useRef<Record<string, HTMLAudioElement | null>>({});
  const [size, setSize] = useState({ w: 270, h: 480 });
  const [drag, setDrag] = useState<Drag | null>(null);
  const [guides, setGuides] = useState<{ x: boolean; y: boolean }>({ x: false, y: false });
  const fid = "sgrade" + useId().replace(/[^a-zA-Z0-9]/g, "");
  const ps = clip.preview_start;
  const sp: Span[] = spans(doc.pieces);
  const total = totalLen(doc.pieces);
  const engine = useRef({ T: 0, idx: 0 });
  const live = useRef({ sp, total, doc, playing, setT, setPlaying });
  live.current = { sp, total, doc, playing, setT, setPlaying };
  const custom = !!doc.frame;

  useEffect(() => {
    if (!wrap.current) return;
    const ro = new ResizeObserver(([e]) => {
      const { width, height } = e.contentRect;
      const w = Math.max(120, Math.min(width, (height * 9) / 16));
      setSize({ w, h: (w * 16) / 9 });
    });
    ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);

  /** Put the video (and sounds) on output time T. */
  const seek = (t: number) => {
    const v = video.current;
    const hit = at(live.current.sp, t);
    if (!v || !hit) return;
    engine.current = { T: t, idx: hit.s.i };
    const want = hit.src - ps;
    if (Math.abs(v.currentTime - want) > 0.03) v.currentTime = Math.max(0, want);
    v.playbackRate = hit.s.p.speed;
  };

  // A T that didn't come from the playback loop is a seek (timeline click, keyboard, edits).
  useEffect(() => {
    if (Math.abs(T - engine.current.T) > 1e-4 || !playing) seek(T);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [T, doc.pieces]);

  useEffect(() => {
    const v = video.current;
    if (!v) return;
    if (playing) {
      if (T >= total - 0.02) { seek(0); setT(0); }
      v.play().catch(() => setPlaying(false));
    } else v.pause();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing]);

  // Playback loop: follow the video, hop to the next piece at a piece's end, keep sounds in step.
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const v = video.current;
      const { sp, total, doc, playing, setT, setPlaying } = live.current;
      if (v && playing && sp.length) {
        let { idx } = engine.current;
        idx = Math.min(idx, sp.length - 1);
        let s = sp[idx];
        const src = ps + v.currentTime;
        if (src >= s.p.b - 0.005 || src < s.p.a - 0.3) {
          if (src >= s.p.b - 0.005) {
            if (idx + 1 >= sp.length) {
              v.pause();
              engine.current = { T: total, idx };
              setT(total);
              setPlaying(false);
              raf = requestAnimationFrame(tick);
              return;
            }
            idx += 1;
            s = sp[idx];
            if (Math.abs(s.p.a - src) > 0.06) v.currentTime = s.p.a - ps;
            v.playbackRate = s.p.speed;
          }
        }
        const T2 = s.off + clamp((ps + v.currentTime - s.p.a) / s.p.speed, 0, s.len);
        engine.current = { T: T2, idx };
        setT(T2);
      }
      // music and sounds
      const Tn = engine.current.T;
      for (const snd of doc.audio) {
        const el = sounds.current[snd.id];
        if (!el) continue;
        const local = Tn - snd.start;
        const on = playing && local >= 0 && local < snd.dur;
        if (on) {
          const want = snd.in + local;
          if (Math.abs(el.currentTime - want) > 0.2) el.currentTime = want;
          let g = snd.volume;
          if (snd.fade_in > 0) g *= Math.min(1, local / snd.fade_in);
          if (snd.fade_out > 0) g *= Math.min(1, (snd.dur - local) / snd.fade_out);
          el.volume = clamp(g, 0, 1);
          if (el.paused) el.play().catch(() => {});
        } else if (!el.paused) el.pause();
      }
      if (v) { v.volume = clamp(doc.volume, 0, 1); v.muted = doc.volume <= 0; }
      // hand-made layout: compose the source picture onto the canvas
      const c = canvas.current;
      if (v && c && doc.frame && v.readyState >= 2) {
        const g = c.getContext("2d");
        if (g) drawFrame(g, v, doc.frame, Tn, c.width, c.height);
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [ps]);

  // ---------------------------------------------------------------- layer dragging
  const k = size.w / 1080;
  const start = (ly: Layer, mode: Drag["mode"]) => (e: RPointerEvent) => {
    e.stopPropagation();
    e.preventDefault();
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    onSelect({ kind: "layer", id: ly.id });
    const r = box.current!.getBoundingClientRect();
    const cx = r.left + ly.x * r.width, cy = r.top + ly.y * r.height;
    setDrag({ id: ly.id, mode, px: e.clientX, py: e.clientY, l0: ly, cx, cy,
      d0: Math.max(8, Math.hypot(e.clientX - cx, e.clientY - cy)), a0: Math.atan2(e.clientY - cy, e.clientX - cx) });
  };
  const patchFor = (e: RPointerEvent, d: Drag): Partial<Layer> => {
    const r = box.current!.getBoundingClientRect();
    if (d.mode === "scale") {
      const f = Math.hypot(e.clientX - d.cx, e.clientY - d.cy) / d.d0;
      return d.l0.kind === "text" ? { size: Math.round(clamp(d.l0.size * f, 12, 400)) } : { w: Math.round(clamp(d.l0.w * f, 0.02, 3) * 1000) / 1000 };
    }
    if (d.mode === "rotate") {
      let a = d.l0.rotation + ((Math.atan2(e.clientY - d.cy, e.clientX - d.cx) - d.a0) * 180) / Math.PI;
      a = ((a + 540) % 360) - 180;
      for (const snap of [-180, -90, 0, 90, 180]) if (Math.abs(a - snap) < 4) a = snap;
      return { rotation: Math.round(a) };
    }
    let x = d.l0.x + (e.clientX - d.px) / r.width;
    let y = d.l0.y + (e.clientY - d.py) / r.height;
    const sx = Math.abs(x - 0.5) < 0.015, sy = Math.abs(y - 0.5) < 0.012;
    if (sx) x = 0.5;
    if (sy) y = 0.5;
    setGuides({ x: sx, y: sy });
    return { x: Math.round(clamp(x, -0.5, 1.5) * 1000) / 1000, y: Math.round(clamp(y, -0.5, 1.5) * 1000) / 1000 };
  };
  const move = (e: RPointerEvent) => { if (drag) onLayer(drag.id, patchFor(e, drag), false); };
  const end = (e: RPointerEvent) => {
    if (!drag) return;
    if (Math.hypot(e.clientX - drag.px, e.clientY - drag.py) > 2) onLayer(drag.id, patchFor(e, drag), true);
    setDrag(null);
    setGuides({ x: false, y: false });
  };

  const hit = at(sp, T);
  const src = hit?.src ?? clip.start;
  const visible = [...doc.layers].filter((l) => T >= l.start && T < l.end).sort((a, b) => a.track - b.track);
  const graded = !isNeutral(clip.adjust, !!clip.toggles.color);
  const handles = (ly: Layer) => sel?.kind === "layer" && sel.id === ly.id && (
    <>
      <span onPointerDown={start(ly, "scale")} onPointerMove={move} onPointerUp={end} aria-label="Resize" role="slider" aria-valuenow={ly.kind === "text" ? ly.size : ly.w}
        className="absolute -bottom-2 -right-2 h-3.5 w-3.5 rounded-sm border-2 border-black bg-accent" style={{ cursor: "nwse-resize", touchAction: "none" }} />
      <span onPointerDown={start(ly, "rotate")} onPointerMove={move} onPointerUp={end} aria-label="Rotate" role="slider" aria-valuenow={ly.rotation}
        className="absolute -top-7 left-1/2 h-3.5 w-3.5 -translate-x-1/2 rounded-full border-2 border-black bg-white" style={{ cursor: "grab", touchAction: "none" }} />
    </>
  );
  const frame = (ly: Layer): CSSProperties => ({
    outline: sel?.kind === "layer" && sel.id === ly.id ? "1.5px solid #ffe600" : "1px dashed rgba(255,255,255,0.35)",
    outlineOffset: 3, cursor: drag ? "grabbing" : "grab", touchAction: "none",
  });

  return (
    <div ref={wrap} className="flex h-full w-full items-center justify-center">
      <div ref={box} className="relative overflow-hidden rounded-xl bg-black shadow-2xl select-none" style={{ width: size.w, height: size.h }}
        onPointerDown={() => onSelect(null)}>
        <GradeFilter id={fid} adjust={clip.adjust} polish={!!clip.toggles.color} sharpenScale={540 / Math.max(200, size.w)} />
        {custom ? (
          <>
            {/* eslint-disable-next-line jsx-a11y/media-has-caption */}
            <video ref={(el) => { video.current = el; onVideo?.(el); }} key={`src-${clip.id}-${ps}`} src={`${API}/v1/clips/${clip.id}/source.mp4?v=${ps}`}
              playsInline preload="auto" className="pointer-events-none absolute h-px w-px opacity-0" onLoadedMetadata={() => seek(engine.current.T)} />
            <canvas ref={canvas} width={Math.round(size.w * 2)} height={Math.round(size.h * 2)} className="h-full w-full"
              style={graded ? { filter: `url(#${fid})` } : undefined} onClick={() => setPlaying(!playing)} />
            {doc.frame!.tpl === "pip" && onPip && <PipHandle fr={doc.frame!} T={T} boxEl={box} onPip={onPip} sw={clip.source.width} sh={clip.source.height} />}
          </>
        ) : clip.preview_status === "ready" ? (
          // eslint-disable-next-line jsx-a11y/media-has-caption
          <video ref={(el) => { video.current = el; onVideo?.(el); }} key={`${clip.id}-${ps}`} src={`${API}/v1/clips/${clip.id}/preview.mp4?v=${ps}`} playsInline preload="auto"
            className="h-full w-full object-cover" style={graded ? { filter: `url(#${fid})` } : undefined}
            onLoadedMetadata={() => seek(engine.current.T)} onClick={() => setPlaying(!playing)} />
        ) : <div className="flex h-full items-center justify-center text-sm text-mute"><span className="animate-pulse">…</span></div>}
        {(clip.adjust?.vignette ?? 0) > 0 && <div className="pointer-events-none absolute inset-0" style={vignetteStyle((clip.adjust.vignette ?? 0) / 100)} />}

        <StaticOverlays clip={clip} st={clip.style} t={src} out={T} width={size.w} showFirst={sel?.kind === "caption" && !playing} />

        {visible.map((ly) => ly.kind === "text" ? (
          <div key={ly.id} className="absolute" style={textStyle(ly, k)}>
            <span className="relative inline-block" style={frame(ly)} onPointerDown={start(ly, "move")} onPointerMove={move} onPointerUp={end}
              onDoubleClick={() => onEditText(ly.id)}>
              <TextBody ly={ly} k={k} />
              {handles(ly)}
            </span>
          </div>
        ) : (
          <ImageBox key={ly.id} ly={ly} asset={assets.find((a) => a.id === ly.asset)}>
            <span className="absolute inset-0" style={frame(ly)} onPointerDown={start(ly, "move")} onPointerMove={move} onPointerUp={end} />
            {handles(ly)}
          </ImageBox>
        ))}

        {guides.x && <div className="pointer-events-none absolute inset-y-0 left-1/2 w-px bg-accent/80" />}
        {guides.y && <div className="pointer-events-none absolute inset-x-0 top-1/2 h-px bg-accent/80" />}
        {doc.audio.map((s) => (
          <audio key={s.id} ref={(el) => { sounds.current[s.id] = el; }} src={`${API}/v1/assets/${s.asset}/file`} preload="auto" />
        ))}
      </div>
    </div>
  );
}

/** Drag the picture-in-picture facecam on the 9:16 frame; the corner resizes it. */
function PipHandle({ fr, T, boxEl, onPip, sw, sh }: {
  fr: NonNullable<Doc["frame"]>; T: number; boxEl: React.RefObject<HTMLDivElement | null>; sw: number; sh: number;
  onPip: (pip: { x: number; y: number; w: number }, commit: boolean) => void;
}) {
  const [d, setD] = useState<{ mode: "move" | "size"; px: number; py: number; p0: { x: number; y: number; w: number } } | null>(null);
  if (!camShown(fr, T)) return null;
  const geo = frameGeometry(fr, sw, sh, 1, 16 / 9);
  const [, r] = geo.cam!;
  const next = (e: RPointerEvent) => {
    const b = boxEl.current!.getBoundingClientRect();
    const dx = (e.clientX - d!.px) / b.width, dy = (e.clientY - d!.py) / b.height;
    return d!.mode === "move" ? { ...d!.p0, x: clamp(d!.p0.x + dx, 0, 1), y: clamp(d!.p0.y + dy, 0, 1) }
      : { ...d!.p0, w: clamp(d!.p0.w + dx * 2, 0.15, 0.95) };
  };
  const down = (mode: "move" | "size") => (e: RPointerEvent) => {
    e.stopPropagation(); e.preventDefault();
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    setD({ mode, px: e.clientX, py: e.clientY, p0: fr.pip });
  };
  const move = (e: RPointerEvent) => { if (d) onPip(next(e), false); };
  const up = (e: RPointerEvent) => { if (d) { onPip(next(e), true); setD(null); } };
  return (
    <div className="absolute" style={{ left: `${r[0] * 100}%`, top: `${(r[1] / (16 / 9)) * 100}%`, width: `${r[2] * 100}%`, height: `${(r[3] / (16 / 9)) * 100}%`,
      outline: "1px dashed rgba(255,230,0,0.7)", cursor: d ? "grabbing" : "grab", touchAction: "none" }}
      onPointerDown={down("move")} onPointerMove={move} onPointerUp={up} aria-label="Facecam">
      <span onPointerDown={down("size")} onPointerMove={move} onPointerUp={up} role="slider" aria-label="Resize" aria-valuenow={fr.pip.w}
        className="absolute -bottom-2 -right-2 h-3.5 w-3.5 rounded-sm border-2 border-black bg-accent" style={{ cursor: "nwse-resize" }} />
    </div>
  );
}

function ImageBox({ ly, asset, children }: { ly: ImageLayer; asset?: Asset; children: React.ReactNode }) {
  return (
    <div className="absolute" style={{ left: `${ly.x * 100}%`, top: `${ly.y * 100}%`, width: `${ly.w * 100}%`,
      transform: `translate(-50%,-50%) rotate(${ly.rotation}deg)` }}>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={`${API}/v1/assets/${ly.asset}/file`} alt={asset?.name ?? ""} draggable={false} className="block w-full" style={{ opacity: ly.opacity }} />
      {children}
    </div>
  );
}
