"use client";
import { CSSProperties, useEffect, useRef } from "react";
import { API, Layer, TextLayer, VideoLayer } from "@/lib/api";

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

/** Where a picture or video layer sits on the 9:16 frame. */
export const boxStyle = (ly: { x: number; y: number; w: number; rotation: number }): CSSProperties => ({
  left: `${ly.x * 100}%`, top: `${ly.y * 100}%`, width: `${ly.w * 100}%`, transform: `translate(-50%,-50%) rotate(${ly.rotation}deg)`,
});

/** A silent video layer that follows the output time T; footage that is too short loops, as in the export. */
export function LayerVideo({ ly, T, playing }: { ly: VideoLayer; T: number; playing: boolean }) {
  const ref = useRef<HTMLVideoElement>(null);
  const sync = () => {
    const v = ref.current;
    if (!v || !v.duration) return;
    const want = (ly.in + Math.max(0, T - ly.start)) % v.duration;
    const off = Math.abs(v.currentTime - want);
    if (Math.min(off, v.duration - off) > (playing ? 0.25 : 0.04)) v.currentTime = want;
    if (playing && v.paused) v.play().catch(() => {});
    else if (!playing && !v.paused) v.pause();
  };
  useEffect(sync);
  return <video ref={ref} src={`${API}/v1/assets/${ly.asset}/file`} muted playsInline loop preload="auto" onLoadedMetadata={sync}
    className="pointer-events-none block w-full" style={{ opacity: ly.opacity }} />;
}

/** The Studio's layers on a player that only shows them: kind "video" goes under the captions, the rest on top. */
export function StaticLayers({ layers, under, T, playing, width }: { layers: Layer[]; under: boolean; T: number; playing: boolean; width: number }) {
  return (
    <>
      {layers.filter((l) => (l.kind === "video") === under && T >= l.start && T < l.end).map((ly) => ly.kind === "text" ? (
        <div key={ly.id} className="pointer-events-none absolute" style={textStyle(ly, width / 1080)}><TextBody ly={ly} k={width / 1080} /></div>
      ) : (
        <div key={ly.id} className="pointer-events-none absolute" style={boxStyle(ly)}>
          {ly.kind === "video" ? <LayerVideo ly={ly} T={T} playing={playing} />
            // eslint-disable-next-line @next/next/no-img-element
            : <img src={`${API}/v1/assets/${ly.asset}/file`} alt="" draggable={false} className="block w-full" style={{ opacity: ly.opacity }} />}
        </div>
      ))}
    </>
  );
}
