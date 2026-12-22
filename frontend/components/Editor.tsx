"use client";
import { ReactNode, useCallback, useContext, useEffect, useRef, useState } from "react";
import { Adjust, api, API, Brand, Clip, ExportOptions, fmtTime, Logo, Style, Word } from "@/lib/api";
import { ADJUST_SLIDERS, AdjustKey, GradeFilter, LOOKS } from "@/lib/grade";
import { LangCtx, TKey, useT } from "@/lib/i18n";
import { go } from "./App";
import Icon from "./Icons";
import { ExportButton, ScoreBadge } from "./JobView";
import { Seg, STYLE_OPTIONS } from "./NewProject";
import Player, { Target } from "./Player";
import PostPanel from "./Post";
import { useFonts } from "@/lib/fonts";

const CLIP_TOGGLES = ["silence_trim", "filler_trim", "punch_in", "progress_bar", "profanity"] as const;
const FILLERS = new Set(["um", "uh", "uhm", "umm", "erm", "hmm", "εε", "εεε", "εεεε", "μμ", "μμμ", "μμμμ", "εμ", "εμμ", "αα", "ααα"]);
const SWATCHES = ["#FFFFFF", "#FFE600", "#3DFF7A", "#00E5FF", "#FF3DA5", "#FF8A00", "#FF3B30", "#8B5CF6", "#111111"];
const bare = (s: string) => s.toLowerCase().normalize("NFD").replace(/[́]/g, "").normalize("NFC").replace(/[^\p{L}\p{N}]+/gu, "");
const fmtFine = (s: number) => `${fmtTime(s)}.${Math.floor((s % 1) * 10)}`;

type Overrides = { cap: Partial<Style>; adjust: Adjust; hook?: boolean };   // hook: is the headline shown
const EMPTY: Overrides = { cap: {}, adjust: {} };

/** Start/end sliders across the preview's spare footage (10 s each side). Commits on release. */
function Trim({ clip, onCommit }: { clip: Clip; onCommit: (body: { start?: number; end?: number }) => void }) {
  const t = useT();
  const [start, setStart] = useState(clip.start);
  const [end, setEnd] = useState(clip.end);
  useEffect(() => { setStart(clip.start); setEnd(clip.end); }, [clip.start, clip.end]);
  const lo = clip.preview_start ?? clip.start;
  const hi = clip.preview_end ?? clip.end;
  const row = (label: string, value: number, set: (v: number) => void, min: number, max: number, key: "start" | "end") => (
    <label className="flex items-center gap-3 text-sm">
      <span className="w-12 shrink-0 text-mute">{label}</span>
      <input type="range" className="flex-1 accent-[#ffe600]" min={min} max={max} step={0.1} value={value}
        onChange={(e) => set(Number(e.target.value))}
        onMouseUp={() => onCommit({ [key]: value })} onTouchEnd={() => onCommit({ [key]: value })} onKeyUp={() => onCommit({ [key]: value })} />
      <span className="w-16 shrink-0 text-right font-mono text-xs tabular-nums">{fmtFine(value)}</span>
    </label>
  );
  return (
    <div className="mb-4 space-y-2 rounded-xl border border-line bg-bg p-3">
      <div className="label">{t("trim")} <span className="normal-case opacity-70">· {(end - start).toFixed(1)}s</span></div>
      {row(t("trimStart"), start, setStart, lo, Math.max(lo, end - 1), "start")}
      {row(t("trimEnd"), end, setEnd, Math.min(hi, start + 1), hi, "end")}
    </div>
  );
}

// ---------------------------------------------------------------- small controls

function Section({ title, children, action }: { title: string; children: ReactNode; action?: ReactNode }) {
  return (
    <section className="border-b border-line pb-5 last:border-0 last:pb-0">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="label">{title}</h3>
        {action}
      </div>
      <div className="space-y-3">{children}</div>
    </section>
  );
}

function Slider({ label, value, min, max, step = 1, unit = "", onChange, center = false }: {
  label: string; value: number; min: number; max: number; step?: number; unit?: string; onChange: (v: number) => void; center?: boolean;
}) {
  const def = center ? 0 : min;
  const pct = ((value - min) / (max - min)) * 100;
  const zero = ((def - min) / (max - min)) * 100;
  const fill = center
    ? `linear-gradient(to right, #2a2e38 ${Math.min(pct, zero)}%, #ffe600 ${Math.min(pct, zero)}%, #ffe600 ${Math.max(pct, zero)}%, #2a2e38 ${Math.max(pct, zero)}%)`
    : `linear-gradient(to right, #ffe600 ${pct}%, #2a2e38 ${pct}%)`;
  return (
    <label className="block" onDoubleClick={() => onChange(center ? 0 : def)} title="Double-click to reset">
      <span className="mb-1 flex items-center justify-between text-sm">
        <span className={value !== (center ? 0 : def) ? "text-ink" : "text-mute"}>{label}</span>
        <span className="font-mono text-xs tabular-nums text-mute">{value > 0 && center ? "+" : ""}{value}{unit}</span>
      </span>
      <input type="range" className="range w-full" min={min} max={max} step={step} value={value} style={{ background: fill }}
        onChange={(e) => onChange(Number(e.target.value))} />
    </label>
  );
}

function Switch({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex cursor-pointer items-center justify-between gap-3 text-sm">
      <span>{label}</span>
      <button type="button" role="switch" aria-checked={checked} onClick={() => onChange(!checked)}
        className={`relative h-5 w-9 shrink-0 rounded-full transition ${checked ? "bg-accent" : "bg-line"}`}>
        <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${checked ? "left-[18px] bg-black" : "left-0.5"}`} />
      </button>
    </label>
  );
}

function ColorField({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between text-sm">
        <span>{label}</span>
        <span className="font-mono text-xs text-mute">{value.toUpperCase()}</span>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        {SWATCHES.map((c) => (
          <button key={c} type="button" aria-label={c} aria-pressed={value.toUpperCase() === c} onClick={() => onChange(c)}
            className={`h-6 w-6 rounded-md border transition ${value.toUpperCase() === c ? "border-accent ring-2 ring-accent/60" : "border-white/15 hover:scale-110"}`}
            style={{ background: c }} />
        ))}
        <label className="relative h-6 w-6 cursor-pointer overflow-hidden rounded-md border border-white/15"
          style={{ background: "conic-gradient(red, yellow, lime, cyan, blue, magenta, red)" }} title="Custom colour">
          <input type="color" className="absolute inset-0 cursor-pointer opacity-0" value={value} onChange={(e) => onChange(e.target.value.toUpperCase())} />
        </label>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- editor

export default function Editor({ id }: { id: string }) {
  const lang = useContext(LangCtx);
  const t = useT();
  useFonts();          // the user's uploaded fonts, so captions preview in them
  const [clip, setClip] = useState<Clip | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [sel, setSel] = useState<Word | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [safe, setSafe] = useState(false);
  const [tab, setTab] = useState<"transcript" | "captions" | "color" | "brand" | "clip">("captions");
  const [brandList, setBrandList] = useState<Brand[] | null>(null);
  const [logoLive, setLogoLive] = useState<Partial<Logo> | null>(null);
  const logoTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const logoRef = useRef<Partial<Logo> | null>(null);
  const [version, setVersion] = useState(0);
  const [opts, setOpts] = useState<ExportOptions>({ height: 1080, audio_kbps: 192, container: "mp4" });
  const [target, setTarget] = useState<Target | null>(null);
  const [compare, setCompare] = useState(false);
  // unsaved caption/colour changes, shown live and sent to the server after a short pause
  const [pending, setPending] = useState<Overrides>(EMPTY);
  const pendingRef = useRef<Overrides>(EMPTY);
  const sendTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hookTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [past, setPast] = useState<Overrides[]>([]);
  const [future, setFuture] = useState<Overrides[]>([]);

  const reload = useCallback(() => api<Clip>(`/v1/clips/${id}`).then(setClip).catch((e) => setError(e.message)), [id]);
  const loadBrands = useCallback(() => { api<{ brands: Brand[] }>("/v1/brands").then((d) => setBrandList(d.brands)).catch(() => {}); }, []);
  useEffect(() => {
    reload();
    loadBrands();
    try {
      const saved = JSON.parse(localStorage.getItem("exportOptions") ?? "null");
      if (saved?.height) setOpts(saved);
    } catch {}
  }, [reload]);
  const setOpt = (patchOpts: Partial<ExportOptions>) => setOpts((o) => {
    const next = { ...o, ...patchOpts };
    try { localStorage.setItem("exportOptions", JSON.stringify(next)); } catch {}
    return next;
  });

  // Poll while a preview re-renders, or while the transcript is still being made.
  const waiting = !!clip && (!["ready", "failed"].includes(clip.preview_status) || !clip.has_transcript);
  useEffect(() => {
    if (!clip || !waiting) return;
    const timer = setInterval(async () => {
      try {
        const c = await api<Clip>(`/v1/clips/${id}`);
        if (c.preview_status !== clip.preview_status || c.has_transcript !== clip.has_transcript) {
          if (c.preview_status !== clip.preview_status) setVersion((v) => v + 1);
          setClip(c);
        }
      } catch {}
    }, 1500);
    return () => clearInterval(timer);
  }, [clip, id, waiting]);

  const patch = useCallback(async (body: Record<string, unknown>) => {
    setSaving(true);
    setError("");
    try {
      setClip(await api<Clip>(`/v1/clips/${id}`, { method: "PATCH", json: body }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }, [id]);

  /** Logo moves show at once; the change is saved after a short pause (or at once when a drag ends). */
  const setLogo = (p: Partial<Logo>, commit = true) => {
    logoRef.current = { ...(logoRef.current ?? {}), ...p };
    setLogoLive(logoRef.current);
    if (logoTimer.current) clearTimeout(logoTimer.current);
    if (!commit) return;
    logoTimer.current = setTimeout(async () => {
      const sent = logoRef.current;
      if (!sent) return;
      await patch({ edits: { logo: sent } });
      if (logoRef.current === sent) { logoRef.current = null; setLogoLive(null); }
    }, 300);
  };

  const saved = (): Overrides => ({ cap: { ...(clip?.edits.cap ?? {}) }, adjust: { ...(clip?.edits.adjust ?? {}) }, hook: !!clip?.toggles.hook_text });

  const flush = useCallback(async () => {
    const sent = pendingRef.current;
    if (!Object.keys(sent.cap).length && !Object.keys(sent.adjust).length) return;
    await patch({ edits: { ...(Object.keys(sent.cap).length ? { cap: sent.cap } : {}), ...(Object.keys(sent.adjust).length ? { adjust: sent.adjust } : {}) } });
    // drop what was sent, unless it changed again meanwhile
    const left = (now: Record<string, unknown>, was: Record<string, unknown>) =>
      Object.fromEntries(Object.entries(now).filter(([k, v]) => was[k] !== v));
    pendingRef.current = { cap: left(pendingRef.current.cap, sent.cap), adjust: left(pendingRef.current.adjust, sent.adjust) };
    setPending(pendingRef.current);
  }, [patch]);

  const change = (kind: "cap" | "adjust", values: Record<string, unknown>, history = true) => {
    if (history && !sendTimer.current) { setPast((p) => [...p.slice(-49), saved()]); setFuture([]); }
    pendingRef.current = { ...pendingRef.current, [kind]: { ...pendingRef.current[kind], ...values } };
    setPending(pendingRef.current);
    if (sendTimer.current) clearTimeout(sendTimer.current);
    sendTimer.current = setTimeout(() => { sendTimer.current = null; flush(); }, 350);
  };
  const setCap = (v: Partial<Style>) => change("cap", v);
  const setAdj = (v: Adjust) => change("adjust", v);
  /** Show or remove the hook headline. The preview changes at once; undo brings it back with its text and look. */
  const setHook = (on: boolean, history = true) => {
    if (history) { setPast((p) => [...p.slice(-49), saved()]); setFuture([]); }
    setClip((c) => c && { ...c, toggles: { ...c.toggles, hook_text: on } });
    if (!on) setTarget((x) => (x === "hook" ? null : x));
    patch({ edits: { toggles: { hook_text: on } } });
  };

  /** Replace the saved overrides with a snapshot (used by undo/redo and the reset buttons). */
  const restore = (snap: Overrides) => {
    const cur = saved();
    const diff = (now: Record<string, unknown>, want: Record<string, unknown>) =>
      Object.fromEntries([...Object.keys(now).map((k) => [k, null]), ...Object.entries(want)]);
    change("cap", diff(cur.cap, snap.cap), false);
    change("adjust", diff(cur.adjust, snap.adjust), false);
    if (snap.hook !== undefined && snap.hook !== cur.hook) setHook(snap.hook, false);
  };
  const undo = () => { const s = past[past.length - 1]; if (!s) return; setPast(past.slice(0, -1)); setFuture((f) => [saved(), ...f]); restore(s); };
  const redo = () => { const s = future[0]; if (!s) return; setFuture(future.slice(1)); setPast((p) => [...p, saved()]); restore(s); };

  const onVideo = tab === "captions" || tab === "color" || tab === "brand";      // texts can be edited on the video
  // Keyboard: Cmd/Ctrl+Z undo, Shift+Cmd+Z redo, Delete removes the selected hook, arrows nudge the selected caption or hook.
  const keyRef = useRef<(e: KeyboardEvent) => void>(() => {});
  keyRef.current = (e: KeyboardEvent) => {
    const el = e.target as HTMLElement;
    if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable)) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") { e.preventDefault(); if (e.shiftKey) redo(); else undo(); return; }
    if (target === "hook" && onVideo && el?.tagName !== "SELECT" && (e.key === "Delete" || e.key === "Backspace")) { e.preventDefault(); setHook(false); return; }
    if (!target || !clip || !e.key.startsWith("Arrow")) return;
    e.preventDefault();
    const st = { ...clip.style, ...Object.fromEntries(Object.entries(pending.cap).filter(([, v]) => v != null)) } as Style;
    const d = e.shiftKey ? 0.02 : 0.004;
    const dx = e.key === "ArrowLeft" ? -d : e.key === "ArrowRight" ? d : 0;
    const dy = e.key === "ArrowUp" ? -d : e.key === "ArrowDown" ? d : 0;
    const c = (v: number) => Math.round(Math.min(0.95, Math.max(0.05, v)) * 1000) / 1000;
    if (target === "cap") setCap({ x: c(st.x + dx), y: c(st.y + dy) });
    else setCap({ hook_x: c(st.hook_x + dx), hook_y: c(st.hook_y + dy) });
  };
  useEffect(() => {
    const h = (e: KeyboardEvent) => keyRef.current(e);
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);

  if (error && !clip) return <p role="alert" className="card p-5 text-bad">{error}</p>;
  if (!clip) return <div className="card h-96 animate-pulse" />;

  // null = "back to default": keep showing the current value until the server answers with the default
  const defined = (o: Record<string, unknown>) => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== null && v !== undefined));
  const style: Style = { ...clip.style, ...defined(pending.cap) } as Style;
  const adjust: Adjust = { ...clip.adjust, ...pending.adjust };
  const adjVal = (k: AdjustKey) => (adjust[k] as number | null | undefined) ?? 0;
  const deleted = new Set(clip.edits.deleted ?? []);
  const inClip = (w: Word) => w.start >= clip.start - 0.02 && w.end <= clip.end + 0.02;
  const translated = !!clip.edits.translated;
  const firstIn = clip.words.find(inClip)?.i;
  const capEdited = Object.keys(clip.edits.cap ?? {}).length + Object.keys(pending.cap).length > 0;
  const adjEdited = ADJUST_SLIDERS.some((s) => adjVal(s.key) !== 0);

  const toggleDelete = (w: Word) => {
    const next = new Set(deleted);
    if (next.has(w.i)) next.delete(w.i); else next.add(w.i);
    patch({ edits: { deleted: [...next] } });
    setSel(null);
  };
  const applyLook = (lookId: string) => {
    const look = LOOKS.find((l) => l.id === lookId)!;
    setAdj({ ...Object.fromEntries(ADJUST_SLIDERS.map((s) => [s.key, look.values[s.key] ?? null])), look: lookId === "none" ? null : lookId });
  };
  const select = "field mt-1.5";
  const logo: Logo | null = clip.logo ? { ...clip.logo, ...(logoLive ?? {}) } as Logo : null;
  const brand = brandList?.find((b) => b.id === clip.edits.brand);
  if (logo && brand) logo.v = brand.logo_v;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <button className="text-sm text-mute hover:text-ink" onClick={() => go(`/jobs/${clip.job_id}`)}>← {t("results")}</button>
          <div className="flex items-center gap-3">
            <ScoreBadge clip={clip} />
            <h1 className="truncate text-xl font-bold">{clip.meta.title}</h1>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button className="btn btn-primary text-xs" onClick={() => go(`/studio/${clip.id}`)}><Icon name="film" /> {t("stOpen")}</button>
          <p className="order-last text-xs text-mute tabular-nums sm:order-none" aria-live="polite">
            {saving ? "…" : ""} {fmtTime(clip.start)}–{fmtTime(clip.end)} · {t("sourceLen")} {(clip.end - clip.start).toFixed(1)}s → {t("outLen")} {clip.out_duration_s.toFixed(1)}s
          </p>
          <div className="seg">
            <button type="button" onClick={undo} disabled={!past.length} title={`${t("undo")} (⌘Z)`} aria-label={t("undo")}><Icon name="undo" /></button>
            <button type="button" onClick={redo} disabled={!future.length} title={`${t("redo")} (⇧⌘Z)`} aria-label={t("redo")}><Icon name="redo" /></button>
          </div>
        </div>
      </div>
      {error && <p role="alert" className="rounded-lg border border-bad/40 bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}

      <div className="grid gap-5 lg:grid-cols-[minmax(300px,360px)_1fr]">
        {/* Phone-frame preview + export */}
        <div className="mx-auto w-full max-w-[360px] space-y-3 lg:sticky lg:top-4 lg:self-start">
          <div className="rounded-[2rem] border-4 border-panel2 bg-black p-1.5 shadow-2xl">
            <Player clip={clip} safeZones={safe} version={version} className="rounded-[1.4rem]"
              style={style} adjust={adjust} compare={compare} editable={onVideo}
              selected={target} onSelect={setTarget} onStyle={(p) => setCap(p)} onDeleteHook={() => setHook(false)} logo={logo} onLogo={setLogo} />
          </div>
          {clip.preview_status !== "ready" && <p className="text-center text-xs text-mute">{clip.preview_status === "failed" ? t("failed") : t("previewRendering")}</p>}
          <div className="flex items-center justify-center gap-4 text-xs text-mute">
            <label className="flex items-center gap-2">
              <input type="checkbox" className="accent-[#ffe600]" checked={safe} onChange={(e) => setSafe(e.target.checked)} /> {t("safeZone")}
            </label>
            {(adjEdited || clip.toggles.color) && (
              <button type="button" className={`rounded-md border px-2 py-1 ${compare ? "border-accent text-accent" : "border-line hover:text-ink"}`}
                onPointerDown={() => setCompare(true)} onPointerUp={() => setCompare(false)} onPointerLeave={() => setCompare(false)}>
                {t("compare")}
              </button>
            )}
          </div>
          {clip.out_duration_s < 10 && <p className="text-center text-xs text-warn">▲ {t("shortWarn")}</p>}
          {clip.out_duration_s > 60 && <p className="text-center text-xs text-warn">▲ {t("musicWarn")}</p>}

          <section className="card space-y-3 p-4" aria-label={t("exportTitle")}>
            <h2 className="label">{t("exportTitle")}</h2>
            <label className="flex items-center justify-between gap-3 text-sm">
              <span>{t("cc")}</span>
              <input type="checkbox" className="h-4 w-4 accent-[#ffe600]" checked={!!clip.toggles.captions} disabled={!clip.has_transcript}
                onChange={(e) => patch({ edits: { toggles: { captions: e.target.checked } } })} />
            </label>
            {clip.toggles.captions && clip.has_transcript && (
              <div>
                <div className="label mb-1.5">{t("captionLang")} {saving && <span className="normal-case text-accent">…</span>}</div>
                <Seg label={t("captionLang")} value={clip.caption_lang} onChange={(v) => patch({ caption_lang: v })} options={[["en", t("english")], ["el", t("greek")]]} />
              </div>
            )}
            {!clip.has_transcript && <p className="text-xs text-mute">{t("noTranscript")}</p>}
            <div className="grid grid-cols-2 gap-3">
              <label className="block"><span className="label">{t("resolution")}</span>
                <select className={select} value={opts.height} onChange={(e) => setOpt({ height: Number(e.target.value) })}>
                  <option value={720}>720p · 720×1280</option>
                  <option value={1080}>1080p · 1080×1920</option>
                  <option value={1440}>1440p · 1440×2560</option>
                  <option value={2160}>2160p (4K) · 2160×3840</option>
                </select></label>
              <label className="block"><span className="label">{t("audioQ")}</span>
                <select className={select} value={opts.audio_kbps} onChange={(e) => setOpt({ audio_kbps: Number(e.target.value) })}>
                  {[128, 192, 256, 320].map((k) => <option key={k} value={k}>AAC {k} kbps</option>)}
                </select></label>
            </div>
            <label className="block"><span className="label">{t("format")}</span>
              <select className={select} value={opts.container} onChange={(e) => setOpt({ container: e.target.value })}>
                <option value="mp4">MP4 (H.264) — YouTube, TikTok, Instagram</option>
                <option value="mov">MOV (H.264) — Final Cut, Premiere</option>
              </select></label>
            {opts.height * 16 / 9 > clip.source.height && <p className="text-xs text-mute">{t("upscaleNote")}</p>}
            <ExportButton clip={clip} big options={opts} onChange={reload} />
          </section>
          <PostPanel key={clip.renders.find((r) => r.status === "done")?.id ?? "none"} clip={clip} lang={lang} />
        </div>

        <div className="card min-w-0 p-4 sm:p-5">
          <div className="mb-5">
            <Seg label="Panel" value={tab} onChange={setTab}
              options={[["captions", t("tabCaptions")], ["color", t("tabColor")], ["brand", t("tabBrand")], ["transcript", t("transcript")], ["clip", t("tabClip")]]} />
          </div>

          {tab === "transcript" && (
            <div>
              {clip.studio?.pieces && <p className="mb-3 rounded-lg border border-accent/40 bg-accent/10 px-3 py-2 text-xs">{t("stCutsInStudio")}</p>}
              <Trim clip={clip} onCommit={patch} />
              {!clip.has_transcript ? <p className="text-sm text-mute">{t("noTranscript")}</p> : (
                <>
                  <p className="mb-3 text-xs text-mute">{t("transcriptHint")}</p>
                  <div className="max-h-[60vh] min-h-72 overflow-auto rounded-xl border border-line bg-bg p-3 pb-44 leading-8" onClick={() => { setSel(null); setEditing(null); }}>
                    {clip.words.map((w) => {
                      const inside = inClip(w);
                      const cut = deleted.has(w.i);
                      const filler = inside && clip.toggles.filler_trim && FILLERS.has(bare(w.text));
                      const text = clip.edits.text?.[String(w.i)] ?? w.text;
                      const isSel = sel?.i === w.i;
                      return (
                        <span key={w.i} className="relative inline-block">
                          <button
                            onClick={(e) => { e.stopPropagation(); setEditing(null); setSel(isSel ? null : w); }}
                            aria-pressed={isSel}
                            className={`mx-px rounded px-1 text-[15px] ${isSel ? "bg-accent text-black" : inside ? "hover:bg-panel2" : "text-mute/50 hover:bg-panel2"} ${cut || filler ? "line-through decoration-bad opacity-50" : ""} ${clip.edits.text?.[String(w.i)] ? "underline decoration-accent decoration-dotted" : ""} ${w.i === firstIn ? "border-l-2 border-good" : ""}`}>
                            {text}
                          </button>
                          {isSel && (
                            <span className="absolute left-0 top-full z-30 mt-1 flex w-max flex-col gap-1 rounded-xl border border-line bg-panel2 p-1.5 shadow-xl" onClick={(e) => e.stopPropagation()}>
                              {editing === null ? (
                                <>
                                  <button className="btn btn-ghost justify-start border-0 text-xs" onClick={() => { patch({ start: w.start }); setSel(null); }}>⇤ {t("startHere")}</button>
                                  <button className="btn btn-ghost justify-start border-0 text-xs" onClick={() => { patch({ end: w.end }); setSel(null); }}>⇥ {t("endHere")}</button>
                                  {inside && <button className="btn btn-ghost justify-start border-0 text-xs" onClick={() => toggleDelete(w)}>✂ {cut ? t("restore") : t("cut")}</button>}
                                  {inside && !translated && <button className="btn btn-ghost justify-start border-0 text-xs" onClick={() => setEditing(text)}>✎ {t("editWord")}</button>}
                                </>
                              ) : (
                                <form className="flex gap-1" onSubmit={(e) => { e.preventDefault(); patch({ edits: { text: { [w.i]: editing.trim() === w.text ? null : editing } } }); setSel(null); setEditing(null); }}>
                                  <input autoFocus className="field w-40 py-1" value={editing} onChange={(e) => setEditing(e.target.value)} aria-label={t("editWord")} />
                                  <button className="btn btn-primary text-xs" type="submit">{t("save")}</button>
                                </form>
                              )}
                            </span>
                          )}
                        </span>
                      );
                    })}
                  </div>
                  {translated && <p className="mt-2 text-xs text-mute">Captions are translated ({clip.caption_lang.toUpperCase()}); word text edits apply to the source language.</p>}
                </>
              )}
            </div>
          )}

          {tab === "captions" && (
            <div className="space-y-5">
              <p className="rounded-lg bg-bg px-3 py-2 text-xs text-mute">{t("dragHint")}</p>
              <Section title={t("style")} action={capEdited && (
                <button className="text-xs text-mute hover:text-ink" onClick={() => { setPast((p) => [...p, saved()]); restore(EMPTY_CAP(saved())); }}>{t("resetStyle")}</button>
              )}>
                <Seg label={t("style")} value={clip.caption_style} onChange={(v) => patch({ caption_style: v })} options={STYLE_OPTIONS} />
              </Section>

              <Section title={t("textSection")}>
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="block"><span className="mb-1 block text-sm">{t("font")}</span>
                    <select className="field" value={style.font} onChange={(e) => setCap({ font: e.target.value })} style={{ fontFamily: `"${style.font}"` }}>
                      {clip.fonts.map((f) => <option key={f} value={f} style={{ fontFamily: `"${f}"` }}>{f}</option>)}
                    </select></label>
                  <Slider label={t("size")} value={style.cap_scale} min={40} max={250} unit="%" onChange={(v) => setCap({ cap_scale: v })} />
                </div>
                <div className="grid gap-x-6 gap-y-2.5 sm:grid-cols-3">
                  <Switch label={t("bold")} checked={style.bold} onChange={(v) => setCap({ bold: v })} />
                  <Switch label={t("allCaps")} checked={style.upper} onChange={(v) => setCap({ upper: v })} />
                  <Switch label={t("wordHighlight")} checked={style.animate} onChange={(v) => setCap({ animate: v })} />
                </div>
                <div>
                  <span className="mb-1.5 block text-sm">{t("position")}</span>
                  <div className="flex flex-wrap gap-2">
                    {([["top", 0.3], ["middle", 0.5], ["bottom", 0.69]] as const).map(([k, y]) => (
                      <button key={k} className="btn text-xs" onClick={() => setCap({ y })}>{t(k as TKey)}</button>
                    ))}
                    <button className="btn text-xs" onClick={() => setCap({ x: 0.5 })}>{t("centerX")}</button>
                    <button className="btn btn-ghost text-xs" onClick={() => setCap({ x: null, y: null } as unknown as Partial<Style>)}>{t("resetPos")}</button>
                  </div>
                </div>
              </Section>

              <Section title={t("colors")}>
                <div className="grid gap-4 sm:grid-cols-2">
                  <ColorField label={t("textColor")} value={style.color} onChange={(v) => setCap({ color: v })} />
                  <ColorField label={t("highlight")} value={style.active} onChange={(v) => setCap({ active: v })} />
                  <ColorField label={t("keywords")} value={style.accent} onChange={(v) => setCap({ accent: v })} />
                </div>
              </Section>

              <Section title={t("outlineBox")}>
                <Seg label={t("outlineBox")} value={style.box ? "box" : "outline"} onChange={(v) => setCap({ box: v === "box" })}
                  options={[["outline", t("outline")], ["box", t("box")]]} />
                {style.box ? (
                  <div className="grid gap-4 sm:grid-cols-2">
                    <ColorField label={t("boxColor")} value={style.box_color} onChange={(v) => setCap({ box_color: v })} />
                    <Slider label={t("opacity")} value={Math.round(style.box_opacity * 100)} min={0} max={100} unit="%" onChange={(v) => setCap({ box_opacity: v / 100 })} />
                  </div>
                ) : (
                  <div className="grid gap-4 sm:grid-cols-2">
                    <ColorField label={t("outlineColor")} value={style.outline_color} onChange={(v) => setCap({ outline_color: v })} />
                    <Slider label={t("outlineWidth")} value={style.outline} min={0} max={16} onChange={(v) => setCap({ outline: v })} />
                  </div>
                )}
              </Section>

              <Section title={t("hookSection")}>
                <Switch label={t("t_hook_text")} checked={!!clip.toggles.hook_text} onChange={(v) => setHook(v)} />
                {clip.toggles.hook_text && (
                  <>
                    <input className="field" defaultValue={clip.hook_text ?? ""} aria-label={t("hookText")} onChange={(e) => {
                      const v = e.target.value;
                      if (hookTimer.current) clearTimeout(hookTimer.current);
                      hookTimer.current = setTimeout(() => patch({ edits: { hook_text: v } }), 500);
                    }} />
                    <div className="grid gap-4 sm:grid-cols-2">
                      <ColorField label={t("hookBg")} value={style.hook_bg} onChange={(v) => setCap({ hook_bg: v })} />
                      <ColorField label={t("hookTextColor")} value={style.hook_color} onChange={(v) => setCap({ hook_color: v })} />
                      <Slider label={t("size")} value={style.hook_scale} min={40} max={250} unit="%" onChange={(v) => setCap({ hook_scale: v })} />
                      <div className="flex items-end">
                        <button className="btn btn-ghost text-xs" onClick={() => setCap({ hook_x: null, hook_y: null } as unknown as Partial<Style>)}>{t("resetPos")}</button>
                      </div>
                    </div>
                  </>
                )}
              </Section>
            </div>
          )}

          {tab === "color" && (
            <div className="space-y-5">
              <Section title={t("looks")}>
                <div className="grid grid-cols-4 gap-2">
                  {LOOKS.map((l) => {
                    const on = (adjust.look ?? "none") === l.id && (l.id !== "none" || !adjEdited);
                    return (
                      <button key={l.id} type="button" onClick={() => applyLook(l.id)} aria-pressed={on}
                        className={`group overflow-hidden rounded-lg border text-left transition ${on ? "border-accent ring-2 ring-accent/50" : "border-line hover:border-mute"}`}>
                        <GradeFilter id={`look-${l.id}`} adjust={l.values} polish={!!clip.toggles.color} sharpenScale={0} />
                        <div className="relative aspect-[3/4] overflow-hidden bg-black">
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          <img src={`${API}/v1/clips/${clip.id}/thumb.jpg?v=${clip.preview_start}-${version}`} alt="" className="h-full w-full object-cover"
                            style={{ filter: `url(#look-${l.id})` }} />
                          {(l.values.vignette ?? 0) > 0 && <div className="absolute inset-0" style={{ background: `radial-gradient(ellipse 75% 60% at 50% 50%, transparent 40%, rgba(0,0,0,${0.25 + 0.6 * (l.values.vignette ?? 0) / 100}) 100%)` }} />}
                        </div>
                        <div className="px-1.5 py-1 text-[11px] font-semibold">{t(("look_" + l.id) as TKey)}</div>
                      </button>
                    );
                  })}
                </div>
              </Section>
              <Section title={t("adjustSection")} action={adjEdited && (
                <button className="text-xs text-mute hover:text-ink" onClick={() => applyLook("none")}>{t("resetAll")}</button>
              )}>
                <div className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
                  {ADJUST_SLIDERS.map((s) => (
                    <Slider key={s.key} label={t(("adj_" + s.key) as TKey)} value={adjVal(s.key)} min={s.min} max={s.max} center={s.min < 0}
                      onChange={(v) => setAdj({ [s.key]: v === 0 ? null : v, look: null })} />
                  ))}
                </div>
                <Switch label={t("autoPolish")} checked={!!clip.toggles.color} onChange={(v) => patch({ edits: { toggles: { color: v } } })} />
                <p className="text-xs text-mute">{t("colorHint")}</p>
              </Section>
            </div>
          )}

          {tab === "brand" && (
            <div className="space-y-5">
              <p className="rounded-lg bg-bg px-3 py-2 text-xs text-mute">{t("brandHint")}</p>
              <Section title={t("setBrands")} action={<button className="text-xs text-mute hover:text-ink" onClick={() => go("/settings?tab=brands")}>{t("manageBrands")} →</button>}>
                {brandList?.length === 0 && <p className="text-sm text-mute">{t("noBrands")}</p>}
                <div className="grid gap-2 sm:grid-cols-2">
                  {brandList?.map((b) => {
                    const on = clip.edits.brand === b.id;
                    return (
                      <div key={b.id} className={`flex items-center gap-3 rounded-xl border p-2.5 ${on ? "border-accent bg-accent/5" : "border-line bg-bg"}`}>
                        <div className="flex h-10 w-10 shrink-0 items-center justify-center overflow-hidden rounded-md bg-black/40">
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          {b.has_logo && <img src={`${API}/v1/brands/${b.id}/logo.png?v=${b.logo_v}`} alt="" className="max-h-full max-w-full object-contain" />}
                        </div>
                        <span className="min-w-0 flex-1 truncate text-sm font-semibold">{b.name}</span>
                        <button className={`btn text-xs ${on ? "" : "btn-primary"}`} onClick={() => { setPending(EMPTY); pendingRef.current = EMPTY; patch({ edits: { brand: b.id } }); }}>
                          {on ? `↻ ${t("applyBrand")}` : t("applyBrand")}</button>
                      </div>
                    );
                  })}
                </div>
                <div className="flex flex-wrap gap-2">
                  {clip.edits.brand && <button className="btn btn-ghost text-xs" onClick={() => patch({ edits: { brand: null } })}>{t("noBrand")}</button>}
                  <button className="btn text-xs" onClick={async () => {
                    await flush();
                    const b = await api<Brand>("/v1/brands", { method: "POST", json: { name: clip.meta.title?.slice(0, 40) || t("newBrand"), from_clip: clip.id } });
                    loadBrands();
                    void b; go("/settings?tab=brands");
                  }}>+ {t("saveAsBrand")}</button>
                </div>
              </Section>
              {logo && (
                <Section title={t("logoPos")}>
                  <div className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
                    <Slider label={t("logoSize")} value={Math.round(logo.scale * 100)} min={4} max={60} unit="%" onChange={(v) => setLogo({ scale: v / 100 })} />
                    <Slider label={t("logoOpacity")} value={Math.round(logo.opacity * 100)} min={10} max={100} unit="%" onChange={(v) => setLogo({ opacity: v / 100 })} />
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {([["↖", 0.14, 0.06], ["↑", 0.5, 0.06], ["↗", 0.86, 0.06], ["↙", 0.14, 0.94], ["↘", 0.86, 0.94]] as const).map(([k, x, y]) => (
                      <button key={k} className="btn w-10 text-sm" onClick={() => setLogo({ x, y })}>{k}</button>
                    ))}
                    <button className="btn btn-ghost text-xs text-mute" onClick={() => patch({ edits: { logo: null } })}>{t("removeLogo")}</button>
                  </div>
                </Section>
              )}
            </div>
          )}

          {tab === "clip" && (
            <div className="grid gap-5 sm:grid-cols-2">
              <div className="sm:col-span-2 grid gap-2 sm:grid-cols-2">
                {CLIP_TOGGLES.map((k) => (
                  <label key={k} className="flex items-center justify-between gap-3 rounded-lg border border-line bg-bg px-3 py-2 text-sm">
                    <span>{t(("t_" + k) as TKey)}</span>
                    <input type="checkbox" className="h-4 w-4 accent-[#ffe600]" checked={!!clip.toggles[k]} onChange={(e) => patch({ edits: { toggles: { [k]: e.target.checked } } })} />
                  </label>
                ))}
              </div>
              {clip.studio?.frame && (
                <p className="sm:col-span-2 rounded-lg border border-line bg-bg px-3 py-2 text-xs text-mute">{t("stLayoutInStudio")}{" "}
                  <button type="button" className="font-semibold text-accent underline" onClick={() => go(`/studio/${clip.id}`)}>🎬 Studio</button></p>
              )}
              <div><div className="label mb-1.5">{t("layout")} <span className="normal-case opacity-70">({clip.layout?.mode === "react" ? t("layReact") : clip.layout?.mode ?? "…"})</span></div>
                <Seg label={t("layout")} value={clip.edits.layout ?? "auto"} onChange={(v) => patch({ edits: { layout: v, crop_x: v === "crop" ? clip.edits.crop_x ?? 0.5 : null } })}
                  options={[["auto", t("layAuto")], ["stream", t("layStream")], ["crop", t("layCrop")], ["fit", t("layFit")]]} /></div>
              {(clip.edits.layout === "crop" || clip.layout?.mode === "stream") && (
                <label className="block"><span className="label">{t("cropX")}</span>
                  <input type="range" min={0} max={1} step={0.01} defaultValue={clip.edits.crop_x ?? 0.5} className="mt-3 w-full accent-[#ffe600]"
                    onMouseUp={(e) => patch({ edits: { crop_x: Number((e.target as HTMLInputElement).value) } })}
                    onKeyUp={(e) => patch({ edits: { crop_x: Number((e.target as HTMLInputElement).value) } })}
                    onTouchEnd={(e) => patch({ edits: { crop_x: Number((e.target as HTMLInputElement).value) } })} /></label>
              )}
              <label className="block sm:col-span-2"><span className="label">{t("title")}</span>
                <input className="field mt-1.5" defaultValue={clip.meta.title} onBlur={(e) => e.target.value !== clip.meta.title && patch({ meta: { title: e.target.value } })} /></label>
              <label className="block sm:col-span-2"><span className="label">{t("hashtags")}</span>
                <input className="field mt-1.5" defaultValue={(clip.meta.hashtags ?? []).join(" ")}
                  onBlur={(e) => patch({ meta: { hashtags: e.target.value.split(/\s+/).filter(Boolean).map((h) => (h.startsWith("#") ? h : "#" + h)) } })} /></label>
              {clip.meta.why && <p className="text-sm sm:col-span-2"><span className="label mr-1.5">{t("why")}</span>{clip.meta.why}</p>}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

/** Snapshot with every caption override removed (colour grade kept). */
const EMPTY_CAP = (s: Overrides): Overrides => ({ cap: {}, adjust: s.adjust });
