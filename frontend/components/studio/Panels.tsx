"use client";
import { ReactNode, useRef, useState } from "react";
import { api, API, Asset, Clip, ImageLayer, Layer, Piece, Sound, Style, TextLayer, upload, VideoLayer } from "@/lib/api";
import { FontInfo, useFonts } from "@/lib/fonts";
import { TKey, useT } from "@/lib/i18n";
import { go } from "../App";
import Icon from "../Icons";
import { Seg, STYLE_OPTIONS } from "../NewProject";
import { clamp, coverWidth, Doc, fmt, TEXT_PRESETS } from "./model";
import { Sel } from "./Stage";

const SWATCHES = ["#FFFFFF", "#111111", "#FFE600", "#3DFF7A", "#00E5FF", "#FF3DA5", "#FF8A00", "#FF3B30", "#8B5CF6"];

// ---------------------------------------------------------------- small controls

export function Row({ label, children }: { label: string; children: ReactNode }) {
  return <label className="block"><span className="mb-1 block text-xs font-semibold text-mute">{label}</span>{children}</label>;
}

export function Range({ label, value, min, max, step = 1, unit = "", onChange, reset }: {
  label: string; value: number; min: number; max: number; step?: number; unit?: string; onChange: (v: number, commit: boolean) => void; reset?: number;
}) {
  const pct = ((value - min) / (max - min)) * 100;
  return (
    <label className="block" onDoubleClick={() => reset !== undefined && onChange(reset, true)} title={reset !== undefined ? "Double-click to reset" : undefined}>
      <span className="mb-1 flex items-center justify-between text-xs"><span className="font-semibold text-mute">{label}</span>
        <span className="font-mono tabular-nums text-mute">{Number.isInteger(step) ? Math.round(value) : value.toFixed(2)}{unit}</span></span>
      <input type="range" className="range w-full" min={min} max={max} step={step} value={value}
        style={{ background: `linear-gradient(to right, #ffe600 ${pct}%, #2a2e38 ${pct}%)` }}
        onChange={(e) => onChange(Number(e.target.value), false)} onPointerUp={(e) => onChange(Number((e.target as HTMLInputElement).value), true)}
        onKeyUp={(e) => onChange(Number((e.target as HTMLInputElement).value), true)} />
    </label>
  );
}

export function Num({ label, value, min, max, step = 0.1, onChange }: { label: string; value: number; min: number; max: number; step?: number; onChange: (v: number) => void }) {
  return (
    <Row label={label}>
      <input type="number" className="field py-1.5 font-mono text-xs tabular-nums" min={min} max={max} step={step} value={Math.round(value * 100) / 100}
        onChange={(e) => { const v = Number(e.target.value); if (Number.isFinite(v)) onChange(clamp(v, min, max)); }} />
    </Row>
  );
}

export function Color({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-xs"><span className="font-semibold text-mute">{label}</span>
        <span className="font-mono text-mute">{value.toUpperCase()}</span></div>
      <div className="flex flex-wrap items-center gap-1">
        {SWATCHES.map((c) => (
          <button key={c} type="button" aria-label={c} aria-pressed={value.toUpperCase() === c} onClick={() => onChange(c)}
            className={`h-5 w-5 rounded border ${value.toUpperCase() === c ? "border-accent ring-2 ring-accent/60" : "border-white/15"}`} style={{ background: c }} />
        ))}
        <label className="relative h-5 w-5 cursor-pointer overflow-hidden rounded border border-white/15" title="Custom colour"
          style={{ background: "conic-gradient(red, yellow, lime, cyan, blue, magenta, red)" }}>
          <input type="color" className="absolute inset-0 cursor-pointer opacity-0" value={value} onChange={(e) => onChange(e.target.value.toUpperCase())} />
        </label>
      </div>
    </div>
  );
}

function Toggle({ label, on, onChange }: { label: string; on: boolean; onChange: (v: boolean) => void }) {
  return (
    <button type="button" aria-pressed={on} onClick={() => onChange(!on)}
      className={`rounded-lg border px-2.5 py-1.5 text-xs font-semibold ${on ? "border-accent bg-accent/10 text-accent" : "border-line text-mute hover:text-ink"}`}>{label}</button>
  );
}

function H({ children }: { children: ReactNode }) {
  return <h3 className="label mb-2 mt-1">{children}</h3>;
}

// ---------------------------------------------------------------- library (left)

export type LibTab = "text" | "media" | "audio" | "fonts" | "layout";

export function Library({ tab, setTab, assets, reloadAssets, onText, onImage, onBroll, onSound, layout }: {
  tab: LibTab; setTab: (t: LibTab) => void; assets: Asset[]; reloadAssets: () => void;
  onText: (p: Partial<TextLayer>) => void; onImage: (a: Asset) => void; onBroll: () => Promise<number>; onSound: (a: Asset) => void;
  /** The layout tab's content (templates, facecam and gameplay boxes). */
  layout: ReactNode;
}) {
  const t = useT();
  const fonts = useFonts();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [finding, setFinding] = useState(false);
  const [found, setFound] = useState<number | null>(null);
  const [hearing, setHearing] = useState<string | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);

  const send = async (files: FileList | File[] | null, kind: "asset" | "font") => {
    if (!files || !files.length) return;
    setBusy(true); setError("");
    try {
      for (const f of Array.from(files)) {
        if (kind === "font") await upload("/v1/fonts", f);
        else await upload("/v1/assets", f);
      }
      if (kind === "font") await fonts.reload(); else reloadAssets();
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const hear = (a: Asset) => {
    audio.current?.pause();
    if (hearing === a.id) { setHearing(null); return; }
    audio.current = new Audio(`${API}/v1/assets/${a.id}/file`);
    audio.current.onended = () => setHearing(null);
    audio.current.play().catch(() => {});
    setHearing(a.id);
  };
  const remove = async (a: Asset) => {
    if (!confirm(t("stDeleteFileQ").replace("{name}", a.name))) return;
    await api(`/v1/assets/${a.id}`, { method: "DELETE" });
    reloadAssets();
  };
  const picker = (accept: string, kind: "asset" | "font", label: string) => (
    <label className={`btn btn-primary w-full cursor-pointer ${busy ? "opacity-60" : ""}`}>
      {busy ? "…" : `+ ${label}`}
      <input type="file" className="sr-only" accept={accept} multiple disabled={busy} onChange={(e) => { send(e.target.files, kind); e.target.value = ""; }} />
    </label>
  );
  const findBroll = async () => {
    setFinding(true); setError(""); setFound(null);
    try { setFound(await onBroll()); } catch (e) { setError((e as Error).message); } finally { setFinding(false); }
  };
  const images = assets.filter((a) => a.kind !== "audio");
  const sounds = assets.filter((a) => a.kind === "audio");

  return (
    <div className="flex h-full flex-col" onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => { e.preventDefault(); const f = Array.from(e.dataTransfer.files); send(f, f.every((x) => /\.(ttf|otf)$/i.test(x.name)) ? "font" : "asset"); }}>
      <div className="grid grid-cols-5 border-b border-line text-[11px] font-semibold">
        {([["text", "T", t("stText")], ["media", "▣", t("stMedia")], ["audio", "♪", t("stAudio")], ["fonts", "Aa", t("stFonts")], ["layout", "◫", t("stLayout")]] as [LibTab, string, string][]).map(([k, icon, name]) => (
          <button key={k} type="button" aria-pressed={tab === k} onClick={() => setTab(k)}
            className={`flex flex-col items-center gap-0.5 py-2 ${tab === k ? "text-accent" : "text-mute hover:text-ink"}`}>
            <span className="text-base leading-none">{icon}</span>{name}
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
        {error && <p role="alert" className="rounded-lg border border-bad/40 bg-bad/10 px-2 py-1.5 text-xs text-bad">{error}</p>}
        {tab === "layout" && layout}
        {tab === "text" && (
          <>
            <p className="text-xs text-mute">{t("stTextHint")}</p>
            <div className="grid grid-cols-2 gap-2">
              {TEXT_PRESETS.map((p) => {
                const v = p.make();
                return (
                  <button key={p.id} type="button" onClick={() => onText(v)}
                    className="flex h-16 items-center justify-center overflow-hidden rounded-lg border border-line bg-[#2a2e38] px-1 hover:border-accent">
                    <span style={{ fontWeight: v.bold ? 800 : 400, color: v.color, fontSize: 13,
                      background: v.bg ?? undefined, padding: v.bg ? "2px 6px" : undefined,
                      WebkitTextStroke: v.outline && !v.bg ? `1.5px ${v.outline_color ?? "#000"}` : undefined, paintOrder: "stroke fill",
                      textShadow: v.shadow ? "1px 1px 0 rgba(0,0,0,.6)" : undefined }}>{t(("stPreset_" + p.id) as TKey)}</span>
                  </button>
                );
              })}
            </div>
          </>
        )}
        {tab === "media" && (
          <>
            <div className="space-y-2 rounded-xl border border-line bg-bg p-3">
              <button type="button" className="btn w-full" onClick={findBroll} disabled={finding}><Icon name="film" /> {t(finding ? "brFinding" : "brFind")}</button>
              <p className="text-xs text-mute" aria-live="polite">{found === null ? t("brHint") : found === 0 ? t("brNone") : t("brAdded").replace("{n}", String(found))}</p>
              {error.includes("Pexels") && <button type="button" className="link" onClick={() => go("/settings")}>{t("settings")} →</button>}
            </div>
            {picker("image/png,image/jpeg,image/webp,image/gif,video/mp4,video/quicktime,video/webm", "asset", t("stUploadImage"))}
            <p className="text-xs text-mute">{t("stMediaHint")}</p>
            <div className="grid grid-cols-3 gap-2">
              {images.map((a) => (
                <div key={a.id} className="group relative aspect-square overflow-hidden rounded-lg border border-line bg-black/40">
                  <button type="button" className="h-full w-full" onClick={() => onImage(a)} title={`${t("stAdd")}: ${a.name}`}>
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img src={`${API}/v1/assets/${a.id}/${a.kind === "video" ? "thumb.jpg" : "file"}`} alt={a.name} className={`h-full w-full ${a.kind === "video" ? "object-cover" : "object-contain"}`} />
                    {a.kind === "video" && <span className="absolute bottom-0.5 left-0.5 rounded bg-black/70 px-1 text-[10px] tabular-nums">▶ {Math.round(a.duration_s ?? 0)}s</span>}
                  </button>
                  <button type="button" onClick={() => remove(a)} aria-label={`${t("delete")} ${a.name}`}
                    className="absolute right-0.5 top-0.5 hidden h-5 w-5 items-center justify-center rounded bg-black/70 text-xs group-hover:flex">×</button>
                </div>
              ))}
            </div>
            {!images.length && <p className="text-center text-xs text-mute">{t("stNoImages")}</p>}
          </>
        )}
        {tab === "audio" && (
          <>
            {picker("audio/*,.mp3,.wav,.m4a,.aac,.ogg,.flac", "asset", t("stUploadAudio"))}
            <p className="text-xs text-mute">{t("stAudioHint")}</p>
            <ul className="space-y-1.5">
              {sounds.map((a) => (
                <li key={a.id} className="group flex items-center gap-2 rounded-lg border border-line bg-bg px-2 py-1.5">
                  <button type="button" className="h-7 w-7 shrink-0 rounded-full bg-panel2 text-xs" onClick={() => hear(a)} aria-label={t("stListen")}>{hearing === a.id ? "■" : "▶"}</button>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-xs font-semibold">{a.name}</div>
                    <div className="text-[10px] text-mute">{fmt(a.duration_s ?? 0)}</div>
                  </div>
                  <button type="button" className="btn px-2 py-1 text-xs" onClick={() => onSound(a)}>+ {t("stAdd")}</button>
                  <button type="button" className="hidden text-xs text-mute hover:text-bad group-hover:block" onClick={() => remove(a)} aria-label={`${t("delete")} ${a.name}`}>×</button>
                </li>
              ))}
            </ul>
            {!sounds.length && <p className="text-center text-xs text-mute">{t("stNoAudio")}</p>}
            <p className="text-[11px] text-mute">{t("stMusicRights")}</p>
          </>
        )}
        {tab === "fonts" && (
          <>
            {picker(".ttf,.otf,font/ttf,font/otf", "font", t("stUploadFont"))}
            <p className="text-xs text-mute">{t("stFontsHint")}</p>
            <FontList custom={fonts.custom} reload={fonts.reload} />
            <H>{t("stBuiltIn")}</H>
            <ul className="space-y-1">
              {fonts.builtin.map((f) => <li key={f} className="truncate text-sm" style={{ fontFamily: `"${f}"` }}>{f}</li>)}
            </ul>
          </>
        )}
      </div>
    </div>
  );
}

function FontList({ custom, reload }: { custom: FontInfo[]; reload: () => void }) {
  const t = useT();
  if (!custom.length) return <p className="text-center text-xs text-mute">{t("stNoFonts")}</p>;
  return (
    <ul className="space-y-1.5">
      {custom.map((f) => (
        <li key={f.file} className="group flex items-center gap-2 rounded-lg border border-line bg-bg px-2.5 py-2">
          <div className="min-w-0 flex-1">
            <div className="truncate text-lg leading-tight" style={{ fontFamily: `"${f.family}"` }}>Aa Γγ 123</div>
            <div className="truncate text-[10px] text-mute">{f.family}</div>
          </div>
          <button type="button" className="text-xs text-mute hover:text-bad" aria-label={`${t("delete")} ${f.family}`}
            onClick={async () => { if (confirm(t("stDeleteFileQ").replace("{name}", f.family))) { await api(`/v1/fonts/${f.file}`, { method: "DELETE" }); reload(); } }}>×</button>
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------- inspector (right)

export function Inspector({ clip, doc, sel, T, change, onSplit, onDelete, onDuplicate, patchClip, setLook, assets }: {
  clip: Clip; doc: Doc; sel: Sel; T: number;
  change: (fn: (d: Doc) => Doc, commit: boolean, key?: string) => void;
  onSplit: () => void; onDelete: () => void; onDuplicate: () => void;
  patchClip: (body: Record<string, unknown>) => void; assets: Asset[];
  /** Move or resize the captions or the hook headline. */
  setLook: (p: Partial<Style>, commit: boolean, key?: string) => void;
}) {
  const t = useT();
  const fonts = useFonts();
  const layer = sel?.kind === "layer" ? doc.layers.find((l) => l.id === sel.id) : undefined;
  const sound = sel?.kind === "sound" ? doc.audio.find((s) => s.id === sel.id) : undefined;
  const piece = sel?.kind === "piece" ? doc.pieces.find((p) => p.id === sel.id) : undefined;

  const setLayer = (p: Partial<TextLayer> | Partial<ImageLayer> | Partial<VideoLayer>, commit = true, key?: string) =>
    change((d) => ({ ...d, layers: d.layers.map((l) => (l.id === layer!.id ? ({ ...l, ...p } as Layer) : l)) }), commit, key ?? `${layer!.id}:${Object.keys(p).join()}`);
  const setSound = (p: Partial<Sound>, commit = true) =>
    change((d) => ({ ...d, audio: d.audio.map((s) => (s.id === sound!.id ? { ...s, ...p } : s)) }), commit, `${sound!.id}:${Object.keys(p).join()}`);
  const setPiece = (p: Partial<Piece>, commit = true) =>
    change((d) => ({ ...d, auto: false, pieces: d.pieces.map((x) => (x.id === piece!.id ? { ...x, ...p } : x)) }), commit, `${piece!.id}:${Object.keys(p).join()}`);
  const actions = (split = true) => (
    <div className="flex flex-wrap gap-1.5">
      {split && <button type="button" className="btn px-2.5 py-1.5 text-xs" onClick={onSplit} title="S">✂ {t("stSplit")}</button>}
      <button type="button" className="btn px-2.5 py-1.5 text-xs" onClick={onDuplicate} title="⌘D">⧉ {t("stDuplicate")}</button>
      <button type="button" className="btn px-2.5 py-1.5 text-xs text-bad" onClick={onDelete} title="Delete">🗑 {t("delete")}</button>
    </div>
  );
  const timing = (start: number, end: number, set: (s: number, e: number) => void) => (
    <div className="grid grid-cols-2 gap-2">
      <Num label={t("stStart")} value={start} min={0} max={3600} onChange={(v) => set(v, Math.max(v + 0.1, end))} />
      <Num label={t("stEnd")} value={end} min={0.1} max={3600} onChange={(v) => set(Math.min(start, v - 0.1), v)} />
    </div>
  );

  if (layer?.kind === "text") {
    const l = layer;
    return (
      <div className="space-y-4">
        <H>{t("stText")}</H>
        <textarea id="studio-text" className="field min-h-20 resize-y" value={l.text} aria-label={t("stText")}
          onChange={(e) => setLayer({ text: e.target.value }, true, `${l.id}:text`)} />
        <Row label={t("font")}>
          <select className="field" value={l.font} style={{ fontFamily: `"${l.font}"` }} onChange={(e) => setLayer({ font: e.target.value })}>
            {fonts.all.map((f) => <option key={f} value={f} style={{ fontFamily: `"${f}"` }}>{f}</option>)}
          </select>
        </Row>
        <Range label={t("size")} value={l.size} min={12} max={400} onChange={(v, c) => setLayer({ size: v }, c)} reset={90} />
        <div className="flex flex-wrap gap-1.5">
          <Toggle label="B" on={l.bold} onChange={(v) => setLayer({ bold: v })} />
          <Toggle label="I" on={l.italic} onChange={(v) => setLayer({ italic: v })} />
          <Seg label={t("stAlign")} value={l.align} onChange={(v) => setLayer({ align: v })} options={[["left", "⇤"], ["center", "≡"], ["right", "⇥"]]} />
        </div>
        <Color label={t("textColor")} value={l.color} onChange={(v) => setLayer({ color: v })} />
        <div className="space-y-3 rounded-xl border border-line p-3">
          <Seg label={t("outlineBox")} value={l.bg ? "box" : "outline"} onChange={(v) => setLayer({ bg: v === "box" ? (l.bg ?? "#111111") : null })}
            options={[["outline", t("outline")], ["box", t("box")]]} />
          {l.bg ? (
            <>
              <Color label={t("boxColor")} value={l.bg} onChange={(v) => setLayer({ bg: v })} />
              <Range label={t("opacity")} value={Math.round(l.bg_opacity * 100)} min={0} max={100} unit="%" onChange={(v, c) => setLayer({ bg_opacity: v / 100 }, c)} />
            </>
          ) : (
            <>
              <Color label={t("outlineColor")} value={l.outline_color} onChange={(v) => setLayer({ outline_color: v })} />
              <Range label={t("outlineWidth")} value={l.outline} min={0} max={30} onChange={(v, c) => setLayer({ outline: v }, c)} />
              <Toggle label={t("stShadow")} on={l.shadow} onChange={(v) => setLayer({ shadow: v })} />
            </>
          )}
        </div>
        <Range label={t("opacity")} value={Math.round(l.opacity * 100)} min={0} max={100} unit="%" onChange={(v, c) => setLayer({ opacity: v / 100 }, c)} reset={100} />
        <Range label={t("stRotation")} value={l.rotation} min={-180} max={180} unit="°" onChange={(v, c) => setLayer({ rotation: v }, c)} reset={0} />
        <div className="flex gap-1.5">
          <button type="button" className="btn px-2.5 py-1.5 text-xs" onClick={() => setLayer({ x: 0.5 })}>{t("centerX")}</button>
          <button type="button" className="btn px-2.5 py-1.5 text-xs" onClick={() => setLayer({ y: 0.5 })}>{t("stCenterY")}</button>
        </div>
        {timing(l.start, l.end, (s, e) => setLayer({ start: s, end: e }))}
        {actions()}
      </div>
    );
  }
  if (layer?.kind === "image" || layer?.kind === "video") {
    const l = layer;
    const a = assets.find((x) => x.id === l.asset);
    return (
      <div className="space-y-4">
        <H>{t(l.kind === "video" ? "brTitle" : "stImage")}</H>
        <p className="truncate text-xs text-mute">{a?.name}</p>
        {a?.stock && <p className="text-xs text-mute">{t("brBy")} <a className="underline hover:text-ink" href={a.stock.url} target="_blank" rel="noreferrer">{a.stock.by ?? "Pexels"} · Pexels</a></p>}
        {l.kind === "video" && <Range label={t("brFrom")} value={l.in} min={0} max={Math.max(0.1, (a?.duration_s ?? 1) - 0.1)} step={0.1} unit="s" onChange={(v, c) => setLayer({ in: v }, c)} reset={0} />}
        <Range label={t("size")} value={Math.round(l.w * 100)} min={2} max={l.kind === "video" ? 600 : 300} unit="%" onChange={(v, c) => setLayer({ w: v / 100 }, c)} />
        <Range label={t("opacity")} value={Math.round(l.opacity * 100)} min={0} max={100} unit="%" onChange={(v, c) => setLayer({ opacity: v / 100 }, c)} reset={100} />
        <Range label={t("stRotation")} value={l.rotation} min={-180} max={180} unit="°" onChange={(v, c) => setLayer({ rotation: v }, c)} reset={0} />
        <div className="flex flex-wrap gap-1.5">
          <button type="button" className="btn px-2.5 py-1.5 text-xs" onClick={() => setLayer({ x: 0.5, y: 0.5 })}>{t("stCenter")}</button>
          <button type="button" className="btn px-2.5 py-1.5 text-xs" onClick={() => setLayer({ x: 0.5, y: 0.5, w: l.kind === "video" ? coverWidth((a?.width ?? 9) / (a?.height ?? 16)) : 1 })}>{t(l.kind === "video" ? "brFill" : "stFillWidth")}</button>
        </div>
        {timing(l.start, l.end, (s, e) => setLayer({ start: s, end: e }))}
        {actions()}
      </div>
    );
  }
  if (sound) {
    const s = sound;
    const a = assets.find((x) => x.id === s.asset);
    const full = a?.duration_s ?? s.in + s.dur;
    return (
      <div className="space-y-4">
        <H>{t("stSound")}</H>
        <p className="truncate text-xs text-mute">♪ {a?.name}</p>
        <Range label={t("stVolume")} value={Math.round(s.volume * 100)} min={0} max={200} unit="%" onChange={(v, c) => setSound({ volume: v / 100 }, c)} reset={60} />
        <div className="grid grid-cols-2 gap-3">
          <Range label={t("stFadeIn")} value={s.fade_in} min={0} max={Math.min(10, s.dur)} step={0.1} unit="s" onChange={(v, c) => setSound({ fade_in: v }, c)} reset={0} />
          <Range label={t("stFadeOut")} value={s.fade_out} min={0} max={Math.min(10, s.dur)} step={0.1} unit="s" onChange={(v, c) => setSound({ fade_out: v }, c)} reset={0} />
        </div>
        <div className="grid grid-cols-3 gap-2">
          <Num label={t("stStart")} value={s.start} min={0} max={3600} onChange={(v) => setSound({ start: v })} />
          <Num label={t("stFrom")} value={s.in} min={0} max={Math.max(0, full - 0.1)} onChange={(v) => setSound({ in: v, dur: Math.min(s.dur, full - v) })} />
          <Num label={t("stLength")} value={s.dur} min={0.1} max={Math.max(0.1, full - s.in)} onChange={(v) => setSound({ dur: v })} />
        </div>
        {actions()}
      </div>
    );
  }
  if (piece) {
    const p = piece;
    return (
      <div className="space-y-4">
        <H>{t("stVideoPiece")}</H>
        <p className="text-xs text-mute tabular-nums">{t("stFromSource")} {fmt(p.a)} – {fmt(p.b)} · {((p.b - p.a) / p.speed).toFixed(1)}s</p>
        <div>
          <span className="mb-1 block text-xs font-semibold text-mute">{t("stSpeed")}</span>
          <div className="mb-2 flex flex-wrap gap-1">
            {[0.5, 0.75, 1, 1.25, 1.5, 2, 3].map((v) => <Toggle key={v} label={`${v}×`} on={p.speed === v} onChange={() => setPiece({ speed: v })} />)}
          </div>
          <Range label="" value={p.speed} min={0.25} max={4} step={0.05} unit="×" onChange={(v, c) => setPiece({ speed: Math.round(v * 100) / 100 }, c)} reset={1} />
        </div>
        <Range label={t("stMainVolume")} value={Math.round(doc.volume * 100)} min={0} max={200} unit="%" onChange={(v, c) => change((d) => ({ ...d, volume: v / 100 }), c, "volume")} reset={100} />
        {actions()}
        <p className="text-[11px] text-mute">{t("stPieceHint")}</p>
      </div>
    );
  }
  const hookSwitch = (
    <label className="flex items-center justify-between text-sm">
      <span>{t("t_hook_text")}</span>
      <input type="checkbox" className="h-4 w-4 accent-[#ffe600]" checked={!!clip.toggles.hook_text}
        onChange={(e) => { const hook = e.target.checked; change((d) => ({ ...d, look: { ...d.look, hook } }), true); }} />
    </label>
  );
  if (sel?.kind === "hook") {
    return (
      <div className="space-y-4">
        <H>{t("hookSection")}</H>
        {hookSwitch}
        <p className="text-xs text-mute">{t("stDragHint")}</p>
        <Range label={t("size")} value={clip.style.hook_scale} min={40} max={250} unit="%" onChange={(v, c) => setLook({ hook_scale: v }, c, "hook_scale")} reset={100} />
        <div className="flex flex-wrap gap-1.5">
          {([["top", 0.2], ["middle", 0.5], ["bottom", 0.8]] as const).map(([k, y]) => (
            <button key={k} type="button" className="btn px-2.5 py-1.5 text-xs" onClick={() => setLook({ hook_y: y }, true)}>{t(k as TKey)}</button>
          ))}
          <button type="button" className="btn px-2.5 py-1.5 text-xs" onClick={() => setLook({ hook_x: 0.5 }, true)}>{t("centerX")}</button>
        </div>
        <button type="button" className="btn w-full text-xs" onClick={() => go(`/clips/${clip.id}`)}>{t("stMoreCaption")} →</button>
      </div>
    );
  }
  if (sel?.kind === "caption") {
    const st = clip.style;
    return (
      <div className="space-y-4">
        <H>{t("stCaptions")}</H>
        <label className="flex items-center justify-between text-sm">
          <span>{t("cc")}</span>
          <input type="checkbox" className="h-4 w-4 accent-[#ffe600]" checked={!!clip.toggles.captions} onChange={(e) => patchClip({ edits: { toggles: { captions: e.target.checked } } })} />
        </label>
        {hookSwitch}
        <p className="text-xs text-mute">{t("stDragHint")}</p>
        <Seg label={t("style")} value={clip.caption_style} onChange={(v) => patchClip({ caption_style: v })} options={STYLE_OPTIONS} />
        <Row label={t("font")}>
          <select className="field" value={st.font} style={{ fontFamily: `"${st.font}"` }} onChange={(e) => patchClip({ edits: { cap: { font: e.target.value } } })}>
            {fonts.all.map((f) => <option key={f} value={f} style={{ fontFamily: `"${f}"` }}>{f}</option>)}
          </select>
        </Row>
        <Range label={t("size")} value={st.cap_scale} min={40} max={250} unit="%" onChange={(v, c) => setLook({ cap_scale: v }, c, "cap_scale")} reset={100} />
        <div className="grid grid-cols-2 gap-3">
          <Color label={t("textColor")} value={st.color} onChange={(v) => patchClip({ edits: { cap: { color: v } } })} />
          <Color label={t("highlight")} value={st.active} onChange={(v) => patchClip({ edits: { cap: { active: v } } })} />
        </div>
        <div className="flex flex-wrap gap-1.5">
          {([["top", 0.3], ["middle", 0.5], ["bottom", 0.69]] as const).map(([k, y]) => (
            <button key={k} type="button" className="btn px-2.5 py-1.5 text-xs" onClick={() => setLook({ y }, true)}>{t(k as TKey)}</button>
          ))}
          <button type="button" className="btn px-2.5 py-1.5 text-xs" onClick={() => setLook({ x: 0.5 }, true)}>{t("centerX")}</button>
        </div>
        <CaptionWords clip={clip} T={T} doc={doc} patchClip={patchClip} />
        <button type="button" className="btn w-full text-xs" onClick={() => go(`/clips/${clip.id}`)}>{t("stMoreCaption")} →</button>
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <H>{t("stProject")}</H>
      <Range label={t("stMainVolume")} value={Math.round(doc.volume * 100)} min={0} max={200} unit="%" onChange={(v, c) => change((d) => ({ ...d, volume: v / 100 }), c, "volume")} reset={100} />
      <div className="rounded-xl border border-line p-3 text-xs text-mute">
        {doc.auto ? t("stAutoCuts") : (
          <>
            <p className="mb-2">{t("stCustomCuts")}</p>
            <button type="button" className="btn w-full px-2.5 py-1.5 text-xs" onClick={() => change((d) => ({ ...d, auto: true }), true)}>↺ {t("stResetCuts")}</button>
          </>
        )}
      </div>
      <div>
        <H>{t("stShortcuts")}</H>
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
          {[["Space", t("stKPlay")], ["S", t("stSplit")], ["⌫", t("delete")], ["⌘D", t("stDuplicate")], ["⌘Z / ⇧⌘Z", `${t("undo")} / ${t("redo")}`],
            ["← →", t("stKFrame")], ["⇧ ← →", t("stKSecond")], ["⌘ + wheel", t("stKZoom")]].map(([k, v]) => (
            <div key={k} className="contents"><dt><kbd className="rounded border border-line bg-bg px-1.5 py-0.5 font-mono text-[10px]">{k}</kbd></dt><dd className="text-mute">{v}</dd></div>
          ))}
        </dl>
      </div>
    </div>
  );
}

/** The caption on screen at the playhead, with each word editable. */
function CaptionWords({ clip, T, doc, patchClip }: { clip: Clip; T: number; doc: Doc; patchClip: (b: Record<string, unknown>) => void }) {
  const t = useT();
  const [draft, setDraft] = useState<Record<number, string>>({});
  // the caption under the playhead (source time of the playhead)
  let src = clip.start;
  let off = 0;
  for (const p of doc.pieces) {
    const len = (p.b - p.a) / p.speed;
    if (T < off + len) { src = p.a + (T - off) * p.speed; break; }
    off += len;
  }
  const chunk = clip.chunks.find((c) => src >= c.start && src < c.end) ?? clip.chunks.find((c) => c.start >= src);
  if (!chunk || clip.edits.translated) return null;
  return (
    <div>
      <span className="mb-1 block text-xs font-semibold text-mute">{t("stCaptionAtPlayhead")}</span>
      <div className="flex flex-wrap gap-1">
        {chunk.words.map((w) => (
          <input key={w.i} className="field w-auto min-w-0 px-1.5 py-1 text-xs" size={Math.max(2, (draft[w.i] ?? w.text).length)}
            value={draft[w.i] ?? clip.edits.text?.[String(w.i)] ?? clip.words.find((x) => x.i === w.i)?.text ?? w.text}
            onChange={(e) => setDraft({ ...draft, [w.i]: e.target.value })}
            onBlur={(e) => {
              const orig = clip.words.find((x) => x.i === w.i)?.text;
              if (draft[w.i] === undefined) return;
              patchClip({ edits: { text: { [w.i]: e.target.value.trim() === orig ? null : e.target.value } } });
              setDraft((d) => { const n = { ...d }; delete n[w.i]; return n; });
            }} />
        ))}
      </div>
    </div>
  );
}
