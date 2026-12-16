"use client";
import { PointerEvent as RPointerEvent, useEffect, useRef, useState } from "react";
import { Box, Clip, Frame, FrameTpl } from "@/lib/api";
import { useT } from "@/lib/i18n";
import { boxAspect, defaultFrame, fitFrame, TEMPLATES } from "./frame";
import { clamp } from "./model";

const CAM = "#ff3d8b", GAME = "#3d9bff";

/** Tiny drawing of a template: pink = facecam, blue = gameplay. */
function TplIcon({ tpl }: { tpl: FrameTpl }) {
  const shapes: Record<FrameTpl, React.ReactNode> = {
    split: <><rect x="0" y="0" width="18" height="12" fill={CAM} /><rect x="0" y="12" width="18" height="20" fill={GAME} /></>,
    split_rev: <><rect x="0" y="0" width="18" height="20" fill={GAME} /><rect x="0" y="20" width="18" height="12" fill={CAM} /></>,
    pip: <><rect x="0" y="0" width="18" height="32" fill={GAME} /><rect x="9" y="2" width="8" height="6" fill={CAM} stroke="#fff" strokeWidth="0.8" /></>,
    game: <rect x="0" y="0" width="18" height="32" fill={GAME} />,
    cam: <rect x="0" y="0" width="18" height="32" fill={CAM} />,
  };
  return <svg viewBox="0 0 18 32" className="h-12 w-[27px] overflow-hidden rounded-sm" aria-hidden>{shapes[tpl]}</svg>;
}

/** Left panel: pick a template and tune it. */
export function LayoutPanel({ clip, frame, onChange }: { clip: Clip; frame: Frame | null; onChange: (f: Frame | null, commit: boolean, key?: string) => void }) {
  const t = useT();
  const sw = clip.source.width, sh = clip.source.height;
  const names: Record<FrameTpl, string> = { split: t("stTplSplit"), split_rev: t("stTplSplitRev"), pip: t("stTplPip"), game: t("stTplGame"), cam: t("stTplCam") };
  const pick = (tpl: FrameTpl) => onChange(fitFrame({ ...(frame ?? defaultFrame(clip)), tpl }, sw, sh), true);
  return (
    <div className="space-y-3">
      <p className="text-xs leading-relaxed text-mute">{t("stLayoutHelp")}</p>
      <div className="grid grid-cols-3 gap-2">
        <button type="button" aria-pressed={!frame} onClick={() => onChange(null, true)}
          className={`flex flex-col items-center gap-1 rounded-lg border p-2 text-[11px] font-semibold ${!frame ? "border-accent text-accent" : "border-line text-mute hover:text-ink"}`}>
          <span className="flex h-12 items-center text-lg">✨</span>{t("stAutoLayout")}
        </button>
        {TEMPLATES.map((tpl) => (
          <button key={tpl} type="button" aria-pressed={frame?.tpl === tpl} onClick={() => pick(tpl)}
            className={`flex flex-col items-center gap-1 rounded-lg border p-2 text-center text-[11px] font-semibold leading-tight ${frame?.tpl === tpl ? "border-accent text-accent" : "border-line text-mute hover:text-ink"}`}>
            <TplIcon tpl={tpl} />{names[tpl]}
          </button>
        ))}
      </div>
      {frame && (frame.tpl === "split" || frame.tpl === "split_rev") && (
        <label className="block text-xs"><span className="flex justify-between"><span>{t("stSplitAt")}</span><span className="tabular-nums text-mute">{Math.round(frame.split * 100)}%</span></span>
          <input type="range" className="range mt-1.5 w-full" min={0.2} max={0.7} step={0.01} value={frame.split}
            onChange={(e) => onChange(fitFrame({ ...frame, split: Number(e.target.value) }, sw, sh), false)}
            onPointerUp={(e) => onChange(fitFrame({ ...frame, split: Number((e.target as HTMLInputElement).value) }, sw, sh), true)}
            onKeyUp={(e) => onChange(fitFrame({ ...frame, split: Number((e.target as HTMLInputElement).value) }, sw, sh), true, "split")} /></label>
      )}
      {frame?.tpl === "pip" && (
        <>
          <label className="block text-xs"><span className="flex justify-between"><span>{t("stCamSize")}</span><span className="tabular-nums text-mute">{Math.round(frame.pip.w * 100)}%</span></span>
            <input type="range" className="range mt-1.5 w-full" min={0.15} max={0.95} step={0.01} value={frame.pip.w}
              onChange={(e) => onChange({ ...frame, pip: { ...frame.pip, w: Number(e.target.value) } }, false)}
              onPointerUp={(e) => onChange({ ...frame, pip: { ...frame.pip, w: Number((e.target as HTMLInputElement).value) } }, true)}
              onKeyUp={(e) => onChange({ ...frame, pip: { ...frame.pip, w: Number((e.target as HTMLInputElement).value) } }, true, "pipw")} /></label>
          <label className="flex items-center justify-between text-xs">{t("stBorder")}
            <input type="checkbox" className="h-4 w-4 accent-[#ffe600]" checked={frame.border} onChange={(e) => onChange({ ...frame, border: e.target.checked }, true)} /></label>
          <p className="text-[11px] text-mute">{t("stPipDrag")}</p>
        </>
      )}
      {frame && frame.tpl !== "game" && (
        <div className="rounded-lg border border-line p-2.5 text-[11px] leading-relaxed text-mute">
          {t("stCamTimed")}
          {frame.cam_start !== null && (
            <button type="button" className="btn mt-2 w-full py-1 text-xs" onClick={() => onChange({ ...frame, cam_start: null, cam_end: null }, true)}>{t("stCamWhole")}</button>
          )}
        </div>
      )}
    </div>
  );
}

type BDrag = { which: "cam" | "game"; mode: "move" | "tl" | "br"; px: number; py: number; b0: Box };

/**
 * The original 16:9 (or any shape) picture with the facecam and gameplay boxes on it. Drag a box to move it,
 * a corner to resize; boxes keep the shape of the panel they fill so what you frame is what you get.
 */
export function SourceView({ video, frame, sw, sh, onChange }: {
  video: HTMLVideoElement | null; frame: Frame; sw: number; sh: number; onChange: (f: Frame, commit: boolean) => void;
}) {
  const t = useT();
  const wrap = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const area = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 480, h: 270 });
  const [drag, setDrag] = useState<BDrag | null>(null);

  useEffect(() => {
    if (!wrap.current) return;
    const ro = new ResizeObserver(([e]) => {
      const { width, height } = e.contentRect;
      const w = Math.max(160, Math.min(width, (height * sw) / sh));
      setSize({ w, h: (w * sh) / sw });
    });
    ro.observe(wrap.current);
    return () => ro.disconnect();
  }, [sw, sh]);

  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const c = canvas.current;
      if (c && video && video.readyState >= 2) c.getContext("2d")?.drawImage(video, 0, 0, c.width, c.height);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [video]);

  const next = (e: RPointerEvent, d: BDrag): Frame => {
    const r = area.current!.getBoundingClientRect();
    const dx = (e.clientX - d.px) / r.width, dy = (e.clientY - d.py) / r.height;
    const a = boxAspect(frame, d.which);
    const b0 = d.b0;
    let b: Box;
    if (d.mode === "move") b = { ...b0, x: clamp(b0.x + dx, 0, 1 - b0.w), y: clamp(b0.y + dy, 0, 1 - b0.h) };
    else {
      // resize from one corner, the opposite corner stays put
      const right = b0.x + b0.w, bottom = b0.y + b0.h;
      let w = d.mode === "br" ? b0.w + dx : b0.w - dx;
      let h = a ? (w * sw) / a / sh : d.mode === "br" ? b0.h + dy : b0.h - dy;
      const maxW = d.mode === "br" ? 1 - b0.x : right, maxH = d.mode === "br" ? 1 - b0.y : bottom;
      if (w > maxW) { w = maxW; if (a) h = (w * sw) / a / sh; }
      if (h > maxH) { h = maxH; if (a) w = (h * sh * a) / sw; }
      w = Math.max(0.04, w); h = Math.max(0.04, h);
      b = d.mode === "br" ? { x: b0.x, y: b0.y, w, h } : { x: right - w, y: bottom - h, w, h };
    }
    return { ...frame, [d.which]: b };
  };
  const down = (which: "cam" | "game", mode: BDrag["mode"]) => (e: RPointerEvent) => {
    e.stopPropagation(); e.preventDefault();
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    setDrag({ which, mode, px: e.clientX, py: e.clientY, b0: frame[which] });
  };
  const move = (e: RPointerEvent) => { if (drag) onChange(next(e, drag), false); };
  const up = (e: RPointerEvent) => {
    if (!drag) return;
    if (Math.hypot(e.clientX - drag.px, e.clientY - drag.py) > 1) onChange(next(e, drag), true);
    setDrag(null);
  };

  const boxes: ("cam" | "game")[] = frame.tpl === "game" ? ["game"] : frame.tpl === "cam" ? ["cam"] : ["game", "cam"];
  return (
    <div className="flex h-full w-full flex-col">
      <div className="mb-2 flex items-center gap-3 text-[11px] font-semibold text-mute">
        <span>{t("stSourceTitle")}</span>
        {boxes.includes("cam") && <span className="flex items-center gap-1"><i className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: CAM }} />{t("stFacecam")}</span>}
        {boxes.includes("game") && <span className="flex items-center gap-1"><i className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: GAME }} />{t("stGameplay")}</span>}
      </div>
      <div ref={wrap} className="flex min-h-0 flex-1 items-center justify-center">
        <div ref={area} className="relative select-none overflow-hidden rounded-lg bg-black" style={{ width: size.w, height: size.h }}>
          <canvas ref={canvas} width={Math.round(size.w * 1.5)} height={Math.round(size.h * 1.5)} className="h-full w-full" />
          <div className="pointer-events-none absolute inset-0 bg-black/35" />
          {boxes.map((which) => {
            const b = frame[which], col = which === "cam" ? CAM : GAME;
            return (
              <div key={which} className="absolute" onPointerDown={down(which, "move")} onPointerMove={move} onPointerUp={up}
                style={{ left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%`, border: `2px solid ${col}`,
                  background: `${col}14`, cursor: drag ? "grabbing" : "grab", touchAction: "none", zIndex: which === "cam" ? 2 : 1 }}
                aria-label={which === "cam" ? t("stFacecam") : t("stGameplay")}>
                <span className="absolute left-0 top-0 px-1 text-[10px] font-bold text-white" style={{ background: col }}>{which === "cam" ? t("stFacecam") : t("stGameplay")}</span>
                {(["tl", "br"] as const).map((m) => (
                  <span key={m} onPointerDown={down(which, m)} onPointerMove={move} onPointerUp={up} role="slider" aria-label="Resize" aria-valuenow={b.w}
                    className={`absolute h-3.5 w-3.5 rounded-sm border-2 border-black ${m === "tl" ? "-left-2 -top-2" : "-bottom-2 -right-2"}`}
                    style={{ background: col, cursor: "nwse-resize" }} />
                ))}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
