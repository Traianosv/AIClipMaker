"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, Asset, Clip, ExportOptions, Peaks, Style, TextLayer, VideoLayer } from "@/lib/api";
import { useFonts } from "@/lib/fonts";
import { useT } from "@/lib/i18n";
import { go } from "../App";
import Icon from "../Icons";
import { ExportButton } from "../JobView";
import { LayoutPanel, SourceView } from "./LayoutEditor";
import { Inspector, LibTab, Library } from "./Panels";
import Stage, { Sel } from "./Stage";
import Timeline, { LABEL } from "./Timeline";
import { clamp, Doc, FPS, fmt, freeTrack, fromClip, Look, LOOK_KEYS, lookEdits, newImage, newText, newVideo, splitPieces, toServer, totalLen, uid } from "./model";

const HISTORY = 100;

/**
 * Studio: a timeline editor for one clip. Main video track (split, trim, reorder, speed), text and picture
 * overlays, music and sound tracks, uploaded fonts. Everything is saved on the clip as edits.studio and the
 * export draws exactly the same thing with FFmpeg.
 */
export default function Studio({ id }: { id: string }) {
  const t = useT();
  useFonts();
  const [clip, setClipState] = useState<Clip | null>(null);
  const preset = useRef<Look["cap"]>({});          // the caption style's own places and sizes, for when Undo removes a move
  const savedLook = useRef<Look | null>(null);
  const setClip = useCallback((c: Clip) => {
    for (const k of LOOK_KEYS) if (c.edits.cap?.[k] == null) preset.current[k] = c.style[k];
    setClipState(c);
  }, []);
  const [doc, setDocState] = useState<Doc | null>(null);
  const docRef = useRef<Doc | null>(null);
  const [T, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [sel, setSel] = useState<Sel>(null);
  const [pps, setPps] = useState(60);
  const [snap, setSnap] = useState(true);
  const [lib, setLib] = useState<LibTab>("text");
  const [video, setVideo] = useState<HTMLVideoElement | null>(null);
  const [assets, setAssets] = useState<Asset[]>([]);
  const [peaks, setPeaks] = useState<{ main: Peaks | null; sounds: Record<string, Peaks> }>({ main: null, sounds: {} });
  const [past, setPast] = useState<Doc[]>([]);
  const [future, setFuture] = useState<Doc[]>([]);
  const [save, setSave] = useState<"saved" | "pending" | "saving" | "error">("saved");
  const [error, setError] = useState("");
  const base = useRef<Doc | null>(null);          // the document before the current drag / slider move
  const lastKey = useRef<{ key: string; at: number } | null>(null);
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [opts] = useState<ExportOptions>(() => {
    try { const s = JSON.parse(localStorage.getItem("exportOptions") ?? "null"); if (s?.height) return s; } catch {}
    return { height: 1080, audio_kbps: 192, container: "mp4" };
  });

  // ---------------------------------------------------------------- loading
  const loadAssets = useCallback(() => api<{ assets: Asset[] }>("/v1/assets").then((d) => setAssets(d.assets)).catch(() => {}), []);
  useEffect(() => {
    api<Clip>(`/v1/clips/${id}`).then((c) => {
      setClip(c);
      const d = fromClip(c);
      docRef.current = d;
      savedLook.current = d.look;
      setDocState(d);
      setT(0);
    }).catch((e) => setError(e.message));
    loadAssets();
  }, [id, loadAssets, setClip]);
  // wait for the preview if it is still rendering
  useEffect(() => {
    if (!clip || clip.preview_status === "ready" || clip.preview_status === "failed") return;
    const timer = setInterval(() => api<Clip>(`/v1/clips/${id}`).then((c) => { if (c.preview_status !== clip.preview_status) setClip(c); }).catch(() => {}), 1500);
    return () => clearInterval(timer);
  }, [clip, id, setClip]);
  useEffect(() => {
    if (clip?.preview_status !== "ready") return;
    api<Peaks>(`/v1/clips/${id}/peaks`).then((p) => setPeaks((x) => ({ ...x, main: p }))).catch(() => {});
  }, [clip?.preview_status, clip?.preview_start, id]);
  useEffect(() => {
    for (const s of doc?.audio ?? []) {
      if (peaks.sounds[s.asset]) continue;
      api<Peaks>(`/v1/assets/${s.asset}/peaks`).then((p) => setPeaks((x) => ({ ...x, sounds: { ...x.sounds, [s.asset]: p } }))).catch(() => {});
    }
  }, [doc?.audio, peaks.sounds]);

  // ---------------------------------------------------------------- saving
  const flush = useCallback(async () => {
    if (saveTimer.current) { clearTimeout(saveTimer.current); saveTimer.current = null; }
    const d = docRef.current;
    if (!d) return;
    setSave("saving");
    try {
      const c = await api<Clip>(`/v1/clips/${id}`, { method: "PATCH", json: { edits: { studio: toServer(d), ...(d.look !== savedLook.current ? lookEdits(d.look) : {}) } } });
      savedLook.current = d.look;
      setClip(c);
      setSave(docRef.current === d ? "saved" : "pending");
      setError("");
    } catch (e) {
      setSave("error");
      setError((e as Error).message);
    }
  }, [id, setClip]);
  const scheduleSave = useCallback(() => {
    setSave("pending");
    if (saveTimer.current) clearTimeout(saveTimer.current);
    saveTimer.current = setTimeout(flush, 600);
  }, [flush]);
  useEffect(() => () => { if (saveTimer.current) { clearTimeout(saveTimer.current); flush(); } }, [flush]);

  /** Change the document. Live changes (drags) show at once; a commit adds one undo step and saves.
   *  Commits with the same key in quick succession (typing, nudging) share one undo step. */
  const change = useCallback((fn: (d: Doc) => Doc, commit: boolean, key?: string) => {
    const cur = docRef.current;
    if (!cur) return;
    const next = fn(cur);
    if (!commit) {
      if (!base.current) base.current = cur;
      docRef.current = next;
      setDocState(next);
      return;
    }
    const before = base.current ?? cur;
    base.current = null;
    const now = Date.now();
    const merge = key && lastKey.current?.key === key && now - lastKey.current.at < 1200;
    lastKey.current = key ? { key, at: now } : null;
    if (!merge) { setPast((p) => [...p.slice(-HISTORY + 1), before]); setFuture([]); }
    docRef.current = next;
    setDocState(next);
    scheduleSave();
  }, [scheduleSave]);

  const restore = (d: Doc) => { docRef.current = d; setDocState(d); lastKey.current = null; scheduleSave(); };
  const undo = () => {
    const prev = past[past.length - 1], cur = docRef.current;      // read now: restore() changes docRef before React runs the updaters
    if (!prev || !cur) return;
    setPast(past.slice(0, -1));
    setFuture((f) => [cur, ...f]);
    restore(prev);
  };
  const redo = () => {
    const next = future[0], cur = docRef.current;
    if (!next || !cur) return;
    setFuture(future.slice(1));
    setPast((p) => [...p, cur]);
    restore(next);
  };

  // ---------------------------------------------------------------- actions
  const total = doc ? totalLen(doc.pieces) : 0;
  const clampT = (v: number) => clamp(v, 0, total);
  const addText = (p: Partial<TextLayer>) => change((d) => {
    const start = clampT(T) >= total - 0.5 ? 0 : clampT(T);
    const end = Math.min(Math.max(start + 3, start + 0.5), Math.max(total, start + 0.5));
    const ly = newText(start, end, freeTrack(d.layers, start, end), p);
    setSel({ kind: "layer", id: ly.id });
    return { ...d, layers: [...d.layers, ly] };
  }, true);
  const addImage = (a: Asset) => change((d) => {
    const start = clampT(T) >= total - 0.5 ? 0 : clampT(T);
    const end = Math.min(start + 3, Math.max(total, start + 0.5));
    const ly = (a.kind === "video" ? newVideo : newImage)(start, end, freeTrack(d.layers, start, end), a.id, (a.width ?? 1) / (a.height ?? 1));
    setSel({ kind: "layer", id: ly.id });
    return { ...d, layers: [...d.layers, ly] };
  }, true);
  /** Let the AI pick stock footage. It replaces the footage it chose before; everything else stays. One Undo takes it back. */
  const addBroll = async (): Promise<number> => {
    await flush();                     // the moments follow the cuts and words as they are now
    const { layers } = await api<{ layers: VideoLayer[] }>(`/v1/clips/${id}/broll`, { method: "POST" });
    if (!layers.length) return 0;
    await loadAssets();
    change((d) => {
      const keep = d.layers.filter((l) => !(l.kind === "video" && l.auto));
      return { ...d, layers: [...keep, ...layers.map((l) => ({ ...l, track: freeTrack(keep, l.start, l.end) }))] };
    }, true);
    return layers.length;
  };
  const addSound = (a: Asset) => change((d) => {
    const start = clampT(T) >= total - 0.5 ? 0 : clampT(T);
    const dur = Math.max(0.1, Math.min(a.duration_s ?? 1, Math.max(1, total - start)));
    const s = { id: uid(), asset: a.id, start, in: 0, dur, volume: 0.6, fade_in: 0, fade_out: Math.min(1.5, dur / 3),
      track: freeTrack(d.audio.map((x) => ({ ...x, end: x.start + x.dur })), start, start + dur) };
    setSel({ kind: "sound", id: s.id });
    return { ...d, audio: [...d.audio, s] };
  }, true);

  const split = () => {
    if (!doc) return;
    if (sel?.kind === "layer") {
      const l = doc.layers.find((x) => x.id === sel.id);
      if (l && T > l.start + 0.05 && T < l.end - 0.05) {
        const b = { ...l, id: uid(), start: T, ...(l.kind === "video" ? { in: l.in + T - l.start } : {}) };
        change((d) => ({ ...d, layers: d.layers.flatMap((x) => (x.id === l.id ? [{ ...x, end: T }, b] : [x])) }), true);
        setSel({ kind: "layer", id: b.id });
      }
      return;
    }
    if (sel?.kind === "sound") {
      const s = doc.audio.find((x) => x.id === sel.id);
      if (s && T > s.start + 0.05 && T < s.start + s.dur - 0.05) {
        const cut = T - s.start;
        const b = { ...s, id: uid(), start: T, in: s.in + cut, dur: s.dur - cut, fade_in: 0 };
        change((d) => ({ ...d, audio: d.audio.flatMap((x) => (x.id === s.id ? [{ ...x, dur: cut, fade_out: 0 }, b] : [x])) }), true);
        setSel({ kind: "sound", id: b.id });
      }
      return;
    }
    const pieces = splitPieces(doc.pieces, T);
    if (pieces) change((d) => ({ ...d, auto: false, pieces }), true);
  };
  const remove = () => {
    if (!doc || !sel || sel.kind === "caption") return;
    if (sel.kind === "hook") change((d) => ({ ...d, look: { ...d.look, hook: false } }), true);
    else if (sel.kind === "layer") change((d) => ({ ...d, layers: d.layers.filter((l) => l.id !== sel.id) }), true);
    else if (sel.kind === "sound") change((d) => ({ ...d, audio: d.audio.filter((s) => s.id !== sel.id) }), true);
    else if (sel.kind === "piece") {
      if (doc.pieces.length <= 1) { setError(t("stLastPiece")); return; }
      change((d) => ({ ...d, auto: false, pieces: d.pieces.filter((p) => p.id !== sel.id) }), true);
    }
    setSel(null);
  };
  const duplicate = () => {
    if (!doc || !sel) return;
    if (sel.kind === "layer") {
      const l = doc.layers.find((x) => x.id === sel.id);
      if (!l) return;
      const len = l.end - l.start;
      const c = { ...l, id: uid(), start: l.end, end: l.end + len };
      change((d) => ({ ...d, layers: [...d.layers, { ...c, track: freeTrack(d.layers, c.start, c.end) }] }), true);
      setSel({ kind: "layer", id: c.id });
    } else if (sel.kind === "sound") {
      const s = doc.audio.find((x) => x.id === sel.id);
      if (!s) return;
      const c = { ...s, id: uid(), start: s.start + s.dur };
      change((d) => ({ ...d, audio: [...d.audio, c] }), true);
      setSel({ kind: "sound", id: c.id });
    } else if (sel.kind === "piece") {
      const i = doc.pieces.findIndex((p) => p.id === sel.id);
      if (i < 0) return;
      const c = { ...doc.pieces[i], id: uid() };
      change((d) => ({ ...d, auto: false, pieces: [...d.pieces.slice(0, i + 1), c, ...d.pieces.slice(i + 1)] }), true);
      setSel({ kind: "piece", id: c.id });
    }
  };
  const patchClip = async (body: Record<string, unknown>) => {
    try { setClip(await api<Clip>(`/v1/clips/${id}`, { method: "PATCH", json: body })); setError(""); }
    catch (e) { setError((e as Error).message); }
  };
  const fit = () => {
    const w = (document.getElementById("studio-timeline")?.clientWidth ?? 900) - LABEL - 60;
    setPps(clamp(w / Math.max(1, total), 6, 400));
  };

  // ---------------------------------------------------------------- keyboard
  const keys = useRef<(e: KeyboardEvent) => void>(() => {});
  keys.current = (e: KeyboardEvent) => {
    const el = e.target as HTMLElement;
    if (el && (["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) || el.isContentEditable)) return;
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); if (e.shiftKey) redo(); else undo(); return; }
    if (mod && e.key.toLowerCase() === "d") { e.preventDefault(); duplicate(); return; }
    if (mod) return;
    if (e.key === " ") { e.preventDefault(); setPlaying((p) => !p); }
    else if (e.key === "s" || e.key === "S") { e.preventDefault(); split(); }
    else if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); remove(); }
    else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      setPlaying(false);
      const d = (e.shiftKey ? 1 : 1 / FPS) * (e.key === "ArrowLeft" ? -1 : 1);
      setT((v) => clampT(Math.round((v + d) * FPS) / FPS));
    }
    else if (e.key === "Home") setT(0);
    else if (e.key === "End") setT(total);
    else if (e.key === "Escape") setSel(null);
    else if (e.key === "=" || e.key === "+") setPps((v) => clamp(v * 1.25, 6, 400));
    else if (e.key === "-") setPps((v) => clamp(v / 1.25, 6, 400));
  };
  useEffect(() => {
    const h = (e: KeyboardEvent) => keys.current(e);
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);

  if (error && !clip) return <p role="alert" className="card m-6 p-5 text-bad">{error}</p>;
  if (!clip || !doc) return <div className="fixed inset-0 flex items-center justify-center bg-bg text-mute"><span className="animate-pulse">…</span></div>;

  const busySaving = save !== "saved";
  // the clip as it looks with the unsaved moves of the captions and the headline
  const view: Clip = { ...clip, style: { ...clip.style, ...preset.current, ...doc.look.cap }, toggles: { ...clip.toggles, hook_text: doc.look.hook } };
  const setLook = (p: Partial<Style>, commit: boolean, key?: string) => change((d) => ({ ...d, look: { ...d.look, cap: { ...d.look.cap, ...p } } }), commit, key);

  return (
    <div className="fixed inset-0 z-50 flex flex-col bg-bg text-ink">
      {/* top bar */}
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-line bg-panel px-3">
        <button type="button" aria-label={t("results")} className="shrink-0 text-sm text-mute hover:text-ink" onClick={async () => { await flush(); go(`/jobs/${clip.job_id}`); }}>← <span className="hidden sm:inline">{t("results")}</span></button>
        <span className="hidden h-5 w-px bg-line sm:block" />
        <h1 className="min-w-0 flex-1 truncate text-sm font-bold">{clip.meta.title}</h1>
        <span className="hidden shrink-0 text-xs text-mute sm:inline" aria-live="polite">
          {save === "saving" || save === "pending" ? t("stSaving") : save === "error" ? <span className="text-bad">{t("stSaveFailed")}</span> : `✓ ${t("stSaved")}`}
        </span>
        <div className="seg">
          <button type="button" onClick={undo} disabled={!past.length} title={`${t("undo")} (⌘Z)`} aria-label={t("undo")}><Icon name="undo" /></button>
          <button type="button" onClick={redo} disabled={!future.length} title={`${t("redo")} (⇧⌘Z)`} aria-label={t("redo")}><Icon name="redo" /></button>
        </div>
        <button type="button" className="btn hidden px-3 py-1.5 text-xs md:inline-flex" onClick={async () => { await flush(); go(`/clips/${clip.id}`); }}>
          {t("stQuickEdit")}
        </button>
        <div className="flex items-center gap-2">
          {busySaving ? <button type="button" className="btn btn-primary px-3 py-1.5 text-xs" onClick={flush}>{t("stSaveNow")}</button>
            : <ExportButton clip={clip} options={opts} onChange={() => api<Clip>(`/v1/clips/${id}`).then(setClip).catch(() => {})} />}
        </div>
      </header>
      {error && <p role="alert" className="border-b border-bad/40 bg-bad/10 px-3 py-1.5 text-xs text-bad">{error}</p>}

      {/* library · preview · inspector */}
      <div className="flex min-h-0 flex-1">
        <aside className="hidden w-64 shrink-0 border-r border-line bg-panel lg:block" aria-label={t("stLibrary")}>
          <Library tab={lib} setTab={setLib} assets={assets} reloadAssets={loadAssets} onText={addText} onImage={addImage} onBroll={addBroll} onSound={addSound}
            layout={<LayoutPanel clip={clip} frame={doc.frame} onChange={(f, commit, key) => change((d) => ({ ...d, frame: f }), commit, key)} />} />
        </aside>
        <main className={`flex min-w-0 flex-1 items-center justify-center gap-4 p-3 ${lib === "layout" && doc.frame ? "flex-row" : "flex-col"}`}>
          {lib === "layout" && doc.frame && (
            <div className="h-full min-w-0 flex-[2]">
              <SourceView video={video} frame={doc.frame} sw={clip.source.width} sh={clip.source.height}
                onChange={(f, commit) => change((d) => ({ ...d, frame: f }), commit)} />
            </div>
          )}
          <div className={`min-h-0 ${lib === "layout" && doc.frame ? "h-full flex-1" : "w-full flex-1"}`}>
            <Stage clip={view} onStyle={setLook} onDeleteHook={remove} doc={doc} T={T} setT={setT} playing={playing} setPlaying={setPlaying} sel={sel} onSelect={setSel} assets={assets}
              onVideo={setVideo} onPip={(pip, commit) => change((d) => (d.frame ? { ...d, frame: { ...d.frame, pip } } : d), commit)}
              onLayer={(lid, p, commit) => change((d) => ({ ...d, layers: d.layers.map((l) => (l.id === lid ? ({ ...l, ...p } as typeof l) : l)) }), commit)}
              onEditText={(lid) => { setSel({ kind: "layer", id: lid }); setTimeout(() => (document.getElementById("studio-text") as HTMLTextAreaElement | null)?.select(), 30); }} />
          </div>
        </main>
        <aside className="hidden w-80 shrink-0 overflow-y-auto border-l border-line bg-panel p-4 lg:block" aria-label={t("stInspector")}>
          <Inspector clip={view} setLook={setLook} doc={doc} sel={sel} T={T} change={change} onSplit={split} onDelete={remove} onDuplicate={duplicate}
            patchClip={patchClip} assets={assets} />
        </aside>
      </div>

      {/* timeline */}
      <section className="flex h-[36vh] min-h-[220px] shrink-0 flex-col border-t border-line bg-panel" aria-label={t("stTimeline")}>
        <div className="flex h-11 shrink-0 items-center gap-2 border-b border-line px-3">
          <button type="button" className="btn h-8 w-8 shrink-0 p-0" onClick={() => setPlaying(!playing)} aria-label={playing ? t("stPause") : t("stPlay")} title="Space">
            {playing ? "❚❚" : "▶"}
          </button>
          <span className="shrink-0 whitespace-nowrap font-mono text-xs tabular-nums text-mute">{fmt(T)} / {fmt(total)}</span>
          <span className="hidden h-5 w-px bg-line sm:block" />
          <button type="button" className="btn h-8 px-2.5 py-0 text-xs" onClick={split} title="S" aria-label={t("stSplit")}><Icon name="split" /><span className="hidden sm:inline">{t("stSplit")}</span></button>
          <button type="button" className="btn h-8 px-2.5 py-0 text-xs" onClick={duplicate} disabled={!sel || sel.kind === "caption" || sel.kind === "hook"} title="⌘D" aria-label={t("stDuplicate")}><Icon name="copy" /></button>
          <button type="button" className="btn h-8 px-2.5 py-0 text-xs" onClick={remove} disabled={!sel || sel.kind === "caption"} title="Delete" aria-label={t("delete")}><Icon name="trash" /></button>
          <span className="hidden text-xs text-mute sm:inline lg:hidden">{t("stWideScreen")}</span>
          <div className="ml-auto flex items-center gap-2">
            <button type="button" aria-pressed={snap} onClick={() => setSnap(!snap)} title={t("stSnap")} aria-label={t("stSnap")}
              className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2 text-xs font-semibold ${snap ? "border-accent text-accent" : "border-line text-mute"}`}><Icon name="magnet" /><span className="hidden sm:inline">{t("stSnap")}</span></button>
            <button type="button" className="btn hidden h-8 px-2.5 py-0 text-xs sm:inline-flex" onClick={fit}>{t("stFit")}</button>
            <input type="range" aria-label={t("stZoom")} min={Math.log(6)} max={Math.log(400)} step={0.01} value={Math.log(pps)}
              onChange={(e) => setPps(Math.exp(Number(e.target.value)))} className="range hidden w-28 sm:block" />
          </div>
        </div>
        <div id="studio-timeline" className="min-h-0 flex-1">
          <Timeline clip={clip} doc={doc} T={T} setT={(v) => { setT(v); }} pps={pps} setPps={setPps} sel={sel} onSelect={setSel}
            change={change} assets={assets} snap={snap} peaks={peaks} />
        </div>
      </section>
    </div>
  );
}
