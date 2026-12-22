"use client";
import { PointerEvent as RPointerEvent, useEffect, useId, useRef, useState } from "react";
import { Adjust, API, Clip, Logo, Style } from "@/lib/api";
import { useT } from "@/lib/i18n";
import Icon from "./Icons";
import { StaticLayers } from "./studio/Layers";
import { GradeFilter, isNeutral, vignetteStyle } from "@/lib/grade";

/** Source time -> output time (after jump cuts). */
function mapTime(segs: [number, number][], t: number) {
  let off = 0;
  for (const [a, b] of segs) {
    if (t < a) return off;
    if (t <= b) return off + (t - a);
    off += b - a;
  }
  return off;
}

/** Greek all-caps drops the tonos but keeps the diaeresis (same rule the renderer uses);
 *  the lone word "ή" keeps its accent. CSS text-transform cannot do this. */
export const greekUpper = (s: string) =>
  s.split(/(\s+)/).map((tok) =>
    tok === "ή" || tok === "Ή" ? "Ή"
      : Array.from(tok).map((ch) => {
          const d = ch.normalize("NFD");
          const base = d.codePointAt(0) ?? 0;
          return (base >= 0x370 && base <= 0x3ff ? d.replace(/́/g, "") : d).toUpperCase().normalize("NFC");
        }).join("")).join("");

const SAFE_W = 850;
/** Widest a caption line may get before its font shrinks (same rule as captions.fit_width). */
const fitWidth = (scale: number) => Math.min(1000, SAFE_W * Math.max(1, scale / 100));
const hexA = (hex: string, a: number) => {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
};
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

export type Target = "cap" | "hook" | "logo";
type Drag = { kind: Target; mode: "move" | "size"; px: number; py: number; x0: number; y0: number; s0: number; d0: number };

/** Where a drag has brought the captions, hook or logo. r is the video's box on screen; snap = held on the centre line. */
function dragPatch(e: RPointerEvent, d: Drag, r: DOMRect): { patch: Partial<Style> & Partial<Logo>; snap: boolean } {
  if (d.mode === "size") {
    const cx = r.left + d.x0 * r.width, cy = r.top + d.y0 * r.height;
    const f = Math.hypot(e.clientX - cx, e.clientY - cy) / d.d0;
    if (d.kind === "logo") return { patch: { scale: Math.round(clamp(d.s0 * f, 4, 60)) / 100 }, snap: false };
    const s = Math.round(clamp(d.s0 * f, 40, 250));
    return { patch: d.kind === "cap" ? { cap_scale: s } : { hook_scale: s }, snap: false };
  }
  let x = clamp(d.x0 + (e.clientX - d.px) / r.width, 0.05, 0.95);
  const snap = Math.abs(x - 0.5) < 0.02;
  if (snap) x = 0.5;
  x = Math.round(x * 1000) / 1000;
  const y = Math.round(clamp(d.y0 + (e.clientY - d.py) / r.height, 0.05, 0.95) * 1000) / 1000;
  return { patch: d.kind === "hook" ? { hook_x: x, hook_y: y } : { x, y }, snap };
}

/** Red button on the selected hook headline. */
function DeleteHook({ st, onClick }: { st: Style; onClick: () => void }) {
  const tr = useT();
  return (
    <button type="button" onClick={onClick} onPointerDown={(e) => e.stopPropagation()}
      aria-label={tr("deleteHook")} title={tr("deleteHook")}
      className={`absolute flex h-7 w-7 items-center justify-center rounded-full border-2 border-black bg-bad text-white shadow-lg hover:brightness-110 ${
        st.hook_y < 0.12 ? "-bottom-5 left-1/2 -translate-x-1/2" : st.hook_x > 0.55 ? "-left-4 -top-5" : "-right-4 -top-5"}`}
      style={{ pointerEvents: "auto", cursor: "pointer" }}>
      <Icon name="trash" size={14} />
    </button>
  );
}

/**
 * Plays the clean 540p preview and draws captions, hook headline and progress bar on top,
 * skipping cut segments live — so every edit shows instantly and matches the final render.
 * In editor mode the captions and hook can be dragged and resized on the video.
 */
export default function Player({
  clip, safeZones = false, autoPlay = false, className = "", version = 0,
  style, adjust, compare = false, editable = false, selected = null, onSelect, onStyle, onDeleteHook, logo, onLogo,
}: {
  clip: Clip; safeZones?: boolean; autoPlay?: boolean; className?: string; version?: number;
  style?: Style; adjust?: Adjust; compare?: boolean; editable?: boolean;
  selected?: Target | null; onSelect?: (t: Target | null) => void;
  onStyle?: (patch: Partial<Style>, commit: boolean) => void;
  onDeleteHook?: () => void;
  logo?: Logo | null; onLogo?: (patch: Partial<Logo>, commit: boolean) => void;
}) {
  const video = useRef<HTMLVideoElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const sync = useRef<() => void>(() => {});
  const [t, setT] = useState(clip.start);
  const [playing, setPlaying] = useState(false);
  const [width, setWidth] = useState(270);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [guide, setGuide] = useState(false);
  const fid = "grade" + useId().replace(/[^a-zA-Z0-9]/g, "");
  const segs = clip.segments;
  const ready = clip.preview_status === "ready";

  useEffect(() => {
    if (!box.current) return;
    const ro = new ResizeObserver(([e]) => setWidth(e.contentRect.width));
    ro.observe(box.current);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const step = () => {
      const v = video.current;
      if (v && segs.length) {
        const src = clip.preview_start + v.currentTime;
        const first = segs[0][0];
        const last = segs[segs.length - 1][1];
        let target: number | null = null;
        if (src < first - 0.05) target = first;
        else if (src >= last) {
          target = first;
        } else {
          for (let k = 0; k < segs.length - 1; k++) {
            if (src > segs[k][1] && src < segs[k + 1][0] - 0.02) target = segs[k + 1][0];
          }
        }
        if (target !== null) v.currentTime = Math.max(0, target - clip.preview_start);
        setT(target ?? src);
      }
    };
    sync.current = step;
    step();
    if (!playing) return;        // a paused clip only updates when it is seeked or edited
    let raf = 0;
    const loop = () => { step(); raf = requestAnimationFrame(loop); };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [segs, clip.preview_start, playing]);

  const toggle = () => {
    const v = video.current;
    if (!v) return;
    if (v.paused) v.play().catch(() => {});
    else v.pause();
  };

  const st = style ?? clip.style;
  const adj = adjust ?? clip.adjust;
  const polish = !!clip.toggles.color;
  const graded = !compare && !isNeutral(adj, polish);
  const k = width / 1080;
  const out = mapTime(segs, t);
  const live = clip.chunks.find((c) => t >= c.start && t < c.end);
  // While editing a paused clip, keep a caption on screen so there is always something to grab.
  const chunk = live ?? (editable && !playing ? clip.chunks[0] : undefined);
  const ghost = !live && !!chunk;
  const activeIdx = live ? live.words.reduce((acc, w, i) => (t >= w.start ? i : acc), 0) : -1;
  const capK = st.cap_scale / 100;
  const limit = fitWidth(st.cap_scale);
  // Same line breaks and font fitting as the ASS writer (captions.build_ass).
  const breaks = new Set(chunk?.br ?? []);
  let longest = 0, run = -1;
  chunk?.words.forEach((w, i) => {
    run += w.text.length + 1;
    if (breaks.has(i) || i === chunk.words.length - 1) { longest = Math.max(longest, run); run = -1; }
  });
  const est = longest * st.size * capK * (st.upper ? 0.66 : 0.56);
  const fs = (est > limit ? Math.max(30, (st.size * capK * limit) / est) : st.size * capK) * k;
  const stroke = st.box ? 0 : st.outline * capK * k * 2;
  const font = `"${st.font}", Arial, Helvetica, sans-serif`;
  const showHook = !!(clip.toggles.hook_text && clip.hook_text && (out < 3 || (editable && !playing)));
  const hookK = st.hook_scale / 100;
  const lg = logo === undefined ? clip.logo : logo;
  const [logoAspect, setLogoAspect] = useState(1);

  // ---------------------------------------------------------------- drag & resize
  const start = (kind: Target, mode: "move" | "size") => (e: RPointerEvent) => {
    if (!editable || (kind === "logo" ? !onLogo || !lg : !onStyle)) return;
    e.stopPropagation();
    e.preventDefault();
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    onSelect?.(kind);
    const r = box.current!.getBoundingClientRect();
    const x0 = kind === "cap" ? st.x : kind === "hook" ? st.hook_x : lg!.x;
    const y0 = kind === "cap" ? st.y : kind === "hook" ? st.hook_y : lg!.y;
    const cx = r.left + x0 * r.width, cy = r.top + y0 * r.height;
    setDrag({ kind, mode, px: e.clientX, py: e.clientY, x0, y0, s0: kind === "cap" ? st.cap_scale : kind === "hook" ? st.hook_scale : lg!.scale * 100,
      d0: Math.max(8, Math.hypot(e.clientX - cx, e.clientY - cy)) });
  };
  const patchFor = (e: RPointerEvent, d: Drag): Partial<Style> & Partial<Logo> => {
    const { patch, snap } = dragPatch(e, d, box.current!.getBoundingClientRect());
    setGuide(snap);
    return patch;
  };
  const emit = (d: Drag, p: Partial<Style> & Partial<Logo>, commit: boolean) =>
    d.kind === "logo" ? onLogo?.(p as Partial<Logo>, commit) : onStyle?.(p as Partial<Style>, commit);
  const move = (e: RPointerEvent) => { if (drag) emit(drag, patchFor(e, drag), false); };
  const end = (e: RPointerEvent) => {
    if (!drag) return;
    const moved = Math.hypot(e.clientX - drag.px, e.clientY - drag.py) > 2;
    if (moved) emit(drag, patchFor(e, drag), true);
    setDrag(null);
    setGuide(false);
  };

  const frame = (kind: Target) => editable ? {
    outline: selected === kind ? "1.5px solid #ffe600" : "1px dashed rgba(255,255,255,0.45)",
    outlineOffset: 4, cursor: drag ? "grabbing" : "grab", pointerEvents: "auto" as const, touchAction: "none" as const,
  } : {};
  const handle = (kind: Target) => editable && selected === kind && (
    <span onPointerDown={start(kind, "size")} onPointerMove={move} onPointerUp={end}
      aria-label="Resize" role="slider" aria-valuenow={kind === "cap" ? st.cap_scale : kind === "hook" ? st.hook_scale : Math.round((lg?.scale ?? 0) * 100)}
      className="absolute -bottom-3 -right-3 h-3.5 w-3.5 rounded-sm border-2 border-black bg-accent"
      style={{ cursor: "nwse-resize", pointerEvents: "auto", touchAction: "none" }} />
  );

  return (
    <div ref={box} className={`relative aspect-[9/16] overflow-hidden rounded-2xl bg-black select-none ${className}`}
      onPointerDown={() => editable && onSelect?.(null)}>
      <GradeFilter id={fid} adjust={adj} polish={polish} sharpenScale={540 / Math.max(200, width)} />
      {ready ? (
        <video
          ref={video}
          key={`${clip.id}-${clip.preview_start}-${version}-${clip.edits.scenes_v ?? 0}`}
          src={`${API}/v1/clips/${clip.id}/preview.mp4?v=${clip.preview_start}-${version}-${clip.edits.scenes_v ?? 0}`}
          poster={`${API}/v1/clips/${clip.id}/thumb.jpg?v=${clip.preview_start}-${version}-${clip.edits.scenes_v ?? 0}`}
          className="h-full w-full object-cover"
          style={graded ? { filter: `url(#${fid})` } : undefined}
          playsInline
          autoPlay={autoPlay}
          preload="metadata"
          data-clip-player
          onPlay={(e) => {
            const me = e.currentTarget;      // one clip at a time
            document.querySelectorAll<HTMLVideoElement>("video[data-clip-player]").forEach((o) => { if (o !== me) o.pause(); });
            setPlaying(true);
          }}
          onSeeked={() => sync.current()}
          onPause={() => setPlaying(false)}
          onLoadedMetadata={(e) => { e.currentTarget.currentTime = Math.max(0, (segs[0]?.[0] ?? clip.start) - clip.preview_start); }}
          onClick={toggle}
        />
      ) : (
        <div className="flex h-full w-full items-center justify-center text-sm text-mute">
          <span className="animate-pulse">…</span>
        </div>
      )}
      {!compare && (adj?.vignette ?? 0) > 0 && <div className="pointer-events-none absolute inset-0" style={vignetteStyle((adj?.vignette ?? 0) / 100)} />}

      {!compare && <StaticLayers layers={clip.studio?.layers ?? []} under T={out} playing={playing} width={width} />}

      {safeZones && (
        <div className="pointer-events-none absolute inset-0" aria-hidden>
          <div className="absolute inset-x-0 top-0 h-[25%] border-b border-dashed border-bad/70 bg-bad/15" />
          <div className="absolute inset-x-0 bottom-0 h-[30%] border-t border-dashed border-bad/70 bg-bad/15" />
          <div className="absolute inset-y-0 right-0 w-[15%] border-l border-dashed border-bad/70 bg-bad/15" />
        </div>
      )}
      {guide && <div className="pointer-events-none absolute inset-y-0 left-1/2 w-px bg-accent/80" aria-hidden />}

      {clip.toggles.progress_bar && (
        <div className="pointer-events-none absolute left-0 top-0 h-[0.5%] bg-accent" style={{ width: `${(100 * out) / Math.max(0.1, clip.out_duration_s)}%` }} />
      )}

      {lg?.brand && !compare && (() => {
        // same placement as render.logo_overlay: centre at (x, y), width = scale × frame, kept inside the frame
        const w = lg.scale * 100, h = (lg.scale * 9 / 16) * logoAspect * 100;
        const left = clamp(lg.x * 100 - w / 2, 0, 100 - w), top = clamp(lg.y * 100 - h / 2, 0, 100 - h);
        return (
          <div className="pointer-events-none absolute" style={{ left: `${left}%`, top: `${top}%`, width: `${w}%`, opacity: lg.opacity }}>
            <span className="relative block" style={frame("logo")} onPointerDown={start("logo", "move")} onPointerMove={move} onPointerUp={end}>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={`${API}/v1/brands/${lg.brand}/logo.png?v=${lg.v ?? 0}`} alt="" draggable={false} className="block w-full"
                onLoad={(e) => setLogoAspect(e.currentTarget.naturalHeight / Math.max(1, e.currentTarget.naturalWidth))} />
              {handle("logo")}
            </span>
          </div>
        );
      })()}

      {showHook && (
        <div className="pointer-events-none absolute text-center font-extrabold leading-tight"
          style={{ left: `${st.hook_x * 100}%`, top: `${st.hook_y * 100}%`, transform: "translate(-50%,-50%)", width: "76%",
            fontSize: 68 * hookK * k, fontFamily: font, opacity: out < 3 || drag?.kind === "hook" || selected === "hook" ? 1 : 0.6 }}>
          <span className="relative inline-block" style={frame("hook")} onPointerDown={start("hook", "move")} onPointerMove={move} onPointerUp={end}>
            <span style={{ background: st.hook_bg, color: st.hook_color, padding: `${10 * hookK * k}px ${18 * hookK * k}px`,
              boxDecorationBreak: "clone", WebkitBoxDecorationBreak: "clone" }}>
              {greekUpper(clip.hook_text ?? "")}
            </span>
            {handle("hook")}
            {editable && selected === "hook" && onDeleteHook && !drag && <DeleteHook st={st} onClick={onDeleteHook} />}
          </span>
        </div>
      )}

      {chunk && (
        <div className="pointer-events-none absolute text-center leading-[1.12]"
          style={{
            left: `${st.x * 100}%`, top: `${st.y * 100}%`, width: `${(limit / 1080) * 100}%`,
            transform: `translate(-50%, ${st.anchor === "middle" ? "-50%" : "-100%"})`,
            fontSize: fs, fontWeight: st.bold ? 800 : 500, fontFamily: font, opacity: ghost ? 0.75 : 1,
          }}>
          <span className="relative inline-block" style={frame("cap")} onPointerDown={start("cap", "move")} onPointerMove={move} onPointerUp={end}>
            <span style={st.box ? { background: hexA(st.box_color, st.box_opacity), padding: `${8 * capK * k}px ${14 * capK * k}px`, boxDecorationBreak: "clone", WebkitBoxDecorationBreak: "clone" } : undefined}>
              {chunk.words.map((w, i) => (
                <span key={i}
                  style={{
                    color: st.animate && i === activeIdx ? st.active : w.key ? st.accent : st.color,
                    display: "inline-block",
                    transform: st.animate && i === activeIdx && st.scale > 100 ? `scale(${st.scale / 100})` : undefined,
                    WebkitTextStroke: stroke ? `${stroke}px ${st.outline_color}` : undefined, paintOrder: "stroke fill",
                    margin: `0 ${0.14}em`,
                  }}>
                  {st.upper ? greekUpper(w.text) : w.text}
                </span>
              )).flatMap((el, i) => (breaks.has(i) ? [el, <br key={`br${i}`} />] : [el]))}
            </span>
            {handle("cap")}
          </span>
        </div>
      )}

      {!compare && <StaticLayers layers={clip.studio?.layers ?? []} under={false} T={out} playing={playing} width={width} />}

      {ready && !playing && !drag && (
        <button onClick={toggle} onPointerDown={(e) => e.stopPropagation()} aria-label="Play"
          className="absolute left-1/2 top-1/2 flex h-14 w-14 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full bg-black/55 text-white backdrop-blur">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z" /></svg>
        </button>
      )}
    </div>
  );
}

/**
 * Captions, hook headline, brand logo and progress bar for a given moment, for the Studio preview.
 * The captions and the hook can be dragged and resized; moves are reported through onStyle. t is source time (captions follow the footage), out is output time.
 */
export function StaticOverlays({ clip, st, t, out, width, playing, selected, onSelect, onStyle, onDeleteHook }: {
  clip: Clip; st: Style; t: number; out: number; width: number; playing: boolean;
  selected: "cap" | "hook" | null; onSelect: (t: "cap" | "hook") => void;
  onStyle: (patch: Partial<Style>, commit: boolean) => void; onDeleteHook: () => void;
}) {
  const layer = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [guide, setGuide] = useState(false);
  const [logoAspect, setLogoAspect] = useState(1);
  const k = width / 1080;
  const live = clip.toggles.captions ? clip.chunks.find((c) => t >= c.start && t < c.end) : undefined;
  const chunk = live ?? (selected === "cap" && !playing && clip.toggles.captions ? clip.chunks[0] : undefined);
  const activeIdx = live ? live.words.reduce((acc, w, i) => (t >= w.start ? i : acc), 0) : -1;
  const capK = st.cap_scale / 100;
  const limit = fitWidth(st.cap_scale);
  const breaks = new Set(chunk?.br ?? []);
  let longest = 0, run = -1;
  chunk?.words.forEach((w, i) => {
    run += w.text.length + 1;
    if (breaks.has(i) || i === chunk.words.length - 1) { longest = Math.max(longest, run); run = -1; }
  });
  const est = longest * st.size * capK * (st.upper ? 0.66 : 0.56);
  const fs = (est > limit ? Math.max(30, (st.size * capK * limit) / est) : st.size * capK) * k;
  const stroke = st.box ? 0 : st.outline * capK * k * 2;
  const font = `"${st.font}", Arial, Helvetica, sans-serif`;
  const hookK = st.hook_scale / 100;
  const lg = clip.logo;

  const start = (kind: "cap" | "hook", mode: Drag["mode"]) => (e: RPointerEvent) => {
    e.stopPropagation();
    e.preventDefault();
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    onSelect(kind);
    const r = layer.current!.getBoundingClientRect();
    const [x0, y0, s0] = kind === "cap" ? [st.x, st.y, st.cap_scale] : [st.hook_x, st.hook_y, st.hook_scale];
    setDrag({ kind, mode, px: e.clientX, py: e.clientY, x0, y0, s0,
      d0: Math.max(8, Math.hypot(e.clientX - r.left - x0 * r.width, e.clientY - r.top - y0 * r.height)) });
  };
  const emit = (e: RPointerEvent, commit: boolean) => {
    const { patch, snap } = dragPatch(e, drag!, layer.current!.getBoundingClientRect());
    setGuide(snap && !commit);
    onStyle(patch, commit);
  };
  const moved = (e: RPointerEvent) => !!drag && Math.hypot(e.clientX - drag.px, e.clientY - drag.py) > 2;
  const wasMoved = useRef(false);
  const move = (e: RPointerEvent) => { if (moved(e)) wasMoved.current = true; if (drag && wasMoved.current) emit(e, false); };
  const end = (e: RPointerEvent) => {
    if (drag && wasMoved.current) emit(e, true);
    wasMoved.current = false;
    setDrag(null);
    setGuide(false);
  };
  const grab = (kind: "cap" | "hook") => ({
    className: "relative inline-block", onPointerDown: start(kind, "move"), onPointerMove: move, onPointerUp: end, onPointerCancel: end,
    style: { outline: selected === kind ? "1.5px solid #ffe600" : playing ? undefined : "1px dashed rgba(255,255,255,0.35)", outlineOffset: 4,
      cursor: drag ? "grabbing" : "grab", pointerEvents: "auto" as const, touchAction: "none" as const },
  });
  const handle = (kind: "cap" | "hook") => selected === kind && (
    <span onPointerDown={start(kind, "size")} onPointerMove={move} onPointerUp={end} onPointerCancel={end}
      aria-label="Resize" role="slider" aria-valuenow={kind === "cap" ? st.cap_scale : st.hook_scale}
      className="absolute -bottom-3 -right-3 h-3.5 w-3.5 rounded-sm border-2 border-black bg-accent"
      style={{ cursor: "nwse-resize", pointerEvents: "auto", touchAction: "none" }} />
  );
  return (
    <div ref={layer} className="pointer-events-none absolute inset-0">
      {guide && <div className="absolute inset-y-0 left-1/2 w-px bg-accent/80" aria-hidden />}
      {clip.toggles.progress_bar && (
        <div className="pointer-events-none absolute left-0 top-0 h-[0.5%] bg-accent" style={{ width: `${(100 * out) / Math.max(0.1, clip.out_duration_s)}%` }} />
      )}
      {lg?.brand && (() => {
        const w = lg.scale * 100, h = (lg.scale * 9 / 16) * logoAspect * 100;
        const left = clamp(lg.x * 100 - w / 2, 0, 100 - w), top = clamp(lg.y * 100 - h / 2, 0, 100 - h);
        return (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={`${API}/v1/brands/${lg.brand}/logo.png?v=${lg.v ?? 0}`} alt="" draggable={false} className="pointer-events-none absolute"
            style={{ left: `${left}%`, top: `${top}%`, width: `${w}%`, opacity: lg.opacity }}
            onLoad={(e) => setLogoAspect(e.currentTarget.naturalHeight / Math.max(1, e.currentTarget.naturalWidth))} />
        );
      })()}
      {clip.toggles.hook_text && clip.hook_text && (out < 3 || (selected === "hook" && !playing)) && (
        <div className="pointer-events-none absolute text-center font-extrabold leading-tight"
          style={{ left: `${st.hook_x * 100}%`, top: `${st.hook_y * 100}%`, transform: "translate(-50%,-50%)", width: "76%", fontSize: 68 * hookK * k, fontFamily: font }}>
          <span {...grab("hook")}>
          <span style={{ background: st.hook_bg, color: st.hook_color, padding: `${10 * hookK * k}px ${18 * hookK * k}px`, boxDecorationBreak: "clone", WebkitBoxDecorationBreak: "clone" }}>
            {greekUpper(clip.hook_text)}
          </span>
          {handle("hook")}
          {selected === "hook" && !drag && <DeleteHook st={st} onClick={onDeleteHook} />}
          </span>
        </div>
      )}
      {chunk && (
        <div className="pointer-events-none absolute text-center leading-[1.12]"
          style={{ left: `${st.x * 100}%`, top: `${st.y * 100}%`, width: `${(limit / 1080) * 100}%`,
            transform: `translate(-50%, ${st.anchor === "middle" ? "-50%" : "-100%"})`, fontSize: fs, fontWeight: st.bold ? 800 : 500, fontFamily: font,
            opacity: live ? 1 : 0.6 }}>
          <span {...grab("cap")}>
          <span style={st.box ? { background: hexA(st.box_color, st.box_opacity), padding: `${8 * capK * k}px ${14 * capK * k}px`, boxDecorationBreak: "clone", WebkitBoxDecorationBreak: "clone" } : undefined}>
            {chunk.words.map((w, i) => (
              <span key={i} style={{ color: st.animate && i === activeIdx ? st.active : w.key ? st.accent : st.color, display: "inline-block",
                transform: st.animate && i === activeIdx && st.scale > 100 ? `scale(${st.scale / 100})` : undefined,
                WebkitTextStroke: stroke ? `${stroke}px ${st.outline_color}` : undefined, paintOrder: "stroke fill", margin: "0 0.14em" }}>
                {st.upper ? greekUpper(w.text) : w.text}
              </span>
            )).flatMap((el, i) => (breaks.has(i) ? [el, <br key={`br${i}`} />] : [el]))}
          </span>
          {handle("cap")}
          </span>
        </div>
      )}
    </div>
  );
}
