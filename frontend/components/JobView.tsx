"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { API, api, Clip, ExportOptions, fmtTime, Job, Render, Scores } from "@/lib/api";
import { TKey, useT } from "@/lib/i18n";
import { go } from "./App";
import Icon from "./Icons";
import LivePanel from "./LivePanel";
import Player from "./Player";
import Scenes from "./Scenes";

const CRITERIA: [keyof Scores, TKey, number][] = [
  ["hook", "hook_", 25], ["clarity", "clarity", 15], ["payoff", "payoff", 15], ["emotion", "emotion", 10],
  ["pacing", "pacing", 10], ["value", "value", 10], ["loop", "loop", 5], ["visual", "visual", 10],
];

export function ScoreBadge({ clip }: { clip: Clip }) {
  const t = useT();
  if (!clip.meta.scores || clip.meta.total == null) return null;
  const scores = clip.meta.scores;
  const total = Math.round(clip.meta.total);
  const tone = total >= 75 ? "bg-good text-black" : total >= 60 ? "bg-accent text-black" : "bg-warn text-black";
  return (
    <div className="group relative">
      <button className={`rounded-lg px-2.5 py-1 text-sm font-extrabold tabular-nums ${tone}`} aria-label={`${t("score")} ${total}`}>{total}</button>
      <div className="invisible absolute left-0 top-full z-20 mt-2 w-56 rounded-xl border border-line bg-panel2 p-3 opacity-0 shadow-xl transition group-focus-within:visible group-focus-within:opacity-100 group-hover:visible group-hover:opacity-100">
        {CRITERIA.map(([k, label, w]) => (
          <div key={k} className="mb-1.5 last:mb-0">
            <div className="flex justify-between text-xs"><span className="text-mute">{t(label)} <span className="opacity-60">×{w}</span></span><span className="font-semibold tabular-nums">{Math.round(scores[k])}</span></div>
            <div className="mt-0.5 h-1 rounded-full bg-bg"><div className="h-full rounded-full bg-accent" style={{ width: `${scores[k]}%` }} /></div>
          </div>
        ))}
        <div className="mt-2 border-t border-line pt-2 text-xs text-mute">{t("confidence")}: {Math.round((clip.meta.confidence ?? 0) * 100)}%</div>
      </div>
    </div>
  );
}

/** Starts a render, polls it, and offers the downloads. */
export function ExportButton({ clip, onChange, big = false, options }: { clip: Clip; onChange?: () => void; big?: boolean; options?: ExportOptions }) {
  const t = useT();
  const [render, setRender] = useState<Render | null>(clip.renders[0] ?? null);
  // an export made before the latest edits is out of date (the server compares the edits it was made from)
  const [stale, setStale] = useState(clip.renders[0]?.current === false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const post = [clip.meta.title, (clip.meta.hashtags ?? []).join(" ")].filter(Boolean).join("\n\n");
  const copyPost = async () => {
    try { await navigator.clipboard.writeText(post); setCopied(true); setTimeout(() => setCopied(false), 1500); }
    catch { setError(t("copyFailed")); }
  };
  const editsKey = JSON.stringify([clip.start, clip.end, clip.edits, clip.caption_style, clip.caption_lang, clip.meta.title, clip.meta.hashtags, options]);
  const first = useRef(editsKey);
  useEffect(() => { if (editsKey !== first.current) setStale(true); }, [editsKey]);
  useEffect(() => { if (clip.renders[0]?.current === false) setStale(true); }, [clip.renders]);

  useEffect(() => {
    if (!render || !["queued", "rendering"].includes(render.status)) return;
    const timer = setInterval(async () => {
      try {
        const r = await api<Render>(`/v1/renders/${render.id}`);
        setRender(r);
        if (r.status === "done" || r.status === "failed") onChange?.();
      } catch {}
    }, 1000);
    return () => clearInterval(timer);
  }, [render, onChange]);

  const start = async () => {
    setError("");
    try {
      setRender(await api<Render>(`/v1/clips/${clip.id}/render`, { method: "POST", json: options ?? {} }));
      setStale(false);
      first.current = editsKey;
    } catch (e) { setError((e as Error).message); }
  };
  const active = render && ["queued", "rendering"].includes(render.status);
  const done = render?.status === "done" && !stale;
  const cls = big ? "btn w-full py-2.5" : "btn flex-1";

  return (
    <div className={big ? "space-y-2" : "contents"}>
      {active ? (
        <button className={cls} disabled>{t("rendering")} {Math.round((render!.progress ?? 0) * 100)}%</button>
      ) : done ? (
        <>
          <a className={`${cls} btn-primary`} href={`${API}/v1/renders/${render!.id}/download?kind=kit`}>↓ {t("downloadKit")}</a>
          <a className={cls} href={`${API}/v1/renders/${render!.id}/download?kind=mp4`}>↓ {t("downloadMp4")}</a>
          {post && <button type="button" className={big ? cls : "btn w-full"} onClick={copyPost} title={post}><Icon name="copy" size={15} /> {copied ? t("copied") : t("copyPost")}</button>}
          {big && <div className="flex gap-2">{(["srt", "ass", "json"] as const).map((k) => (
            <a key={k} className="btn flex-1 text-xs uppercase" href={`${API}/v1/renders/${render!.id}/download?kind=${k}`}>{k}</a>))}</div>}
        </>
      ) : (
        <button className={`${cls} ${big ? "btn-primary" : ""}`} onClick={start} disabled={clip.preview_status !== "ready"}>{t("export")}</button>
      )}
      {done && render?.saved_to && <p className="w-full break-all text-xs text-good">✓ {t("savedTo")} {render.saved_to}</p>}
      {(error || render?.status === "failed") && <p role="alert" className="w-full text-xs text-bad">{error || render?.error}</p>}
    </div>
  );
}

function ClipCard({ id, onGone, refreshKey, checked, onCheck }: {
  id: string; onGone: (clip: Clip) => void; refreshKey: string; checked?: boolean; onCheck?: (v: boolean) => void;
}) {
  const t = useT();
  const [clip, setClip] = useState<Clip | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => { api<Clip>(`/v1/clips/${id}`).then(setClip).catch(() => {}); }, [id]);
  useEffect(load, [load, refreshKey]);
  const rendering = clip?.preview_status === "rendering" || clip?.preview_status === "pending";
  useEffect(() => {          // keep checking while a preview renders (the job's live feed may have ended)
    if (!rendering) return;
    const timer = setInterval(load, 2000);
    return () => clearInterval(timer);
  }, [rendering, load]);
  if (!clip) return <div className="card aspect-[9/20] animate-pulse" />;
  const m = clip.meta;
  return (
    <article className={`card flex flex-col overflow-hidden ${checked ? "ring-2 ring-accent" : ""}`}>
      <div className="relative">
        <Player clip={clip} className="rounded-b-none" />
        {onCheck && (
          <label className="absolute inset-0 z-10 flex cursor-pointer items-start justify-end bg-black/10 p-2.5">
            <input type="checkbox" className="h-6 w-6 accent-[#ffe600]" checked={!!checked} onChange={(e) => onCheck(e.target.checked)}
              aria-label={`${t("selectClips")} #${clip.rank}`} />
          </label>
        )}
        <div className="absolute left-2.5 top-2.5 flex items-center gap-2">
          <ScoreBadge clip={clip} />
          <span className="rounded-lg bg-black/65 px-2 py-1 text-xs font-semibold tabular-nums backdrop-blur">
            #{clip.rank} · {clip.out_duration_s.toFixed(0)}s{m.raw && !m.script ? ` · ${fmtTime(clip.start)}–${fmtTime(clip.end)}` : ""}
          </span>
        </div>
        {clip.preview_status !== "ready" && (
          <div className="absolute inset-x-0 bottom-3 flex flex-col items-center gap-2 text-center text-xs text-mute">
            {clip.preview_status === "failed" ? (
              <>
                <span>{t("previewFailed")}</span>
                <button className="btn text-xs" onClick={async () => { await api(`/v1/clips/${clip.id}/preview`, { method: "POST" }); load(); }}>↻ {t("retry")}</button>
              </>
            ) : t("previewRendering")}
          </div>
        )}
      </div>
      <div className="flex flex-1 flex-col gap-2.5 p-4">
        <h3 className="text-[15px] font-bold leading-snug">{m.title}</h3>
        {m.hook_line && <p className="line-clamp-3 text-sm text-mute" title={m.hook_line}><span className="label mr-1.5">{t("hook")}</span>“{m.hook_line}”</p>}
        {!m.raw && <p className="text-sm"><span className="label mr-1.5">{t("why")}</span>{m.why}</p>}
        {m.risks?.length > 0 && (
          <ul className="space-y-1 text-xs text-warn">{m.risks.map((r, i) => <li key={i} className="flex gap-1.5"><span aria-hidden>▲</span><span>{r}</span></li>)}</ul>
        )}
        {clip.out_duration_s > 60 && <p className="text-xs text-warn">▲ {t("musicWarn")}</p>}
        <p className="text-xs text-mute">{(m.hashtags ?? []).join(" ")}</p>
        <div className="mt-auto flex flex-wrap gap-2 pt-2">
          <button className="btn btn-primary flex-1" onClick={() => go(`/studio/${clip.id}`)}>{t("edit")}</button>
          <ExportButton clip={clip} onChange={load} />
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-1.5 border-t border-line pt-3">
          <button className="link" onClick={() => go(`/clips/${clip.id}`)}>{t("stQuickEdit")}</button>
          {!m.raw && <button className="link" disabled={busy} onClick={async () => {
            setBusy(true);
            try { const j = await api<Job>(`/v1/clips/${clip.id}/more-like-this`, { method: "POST" }); go(`/jobs/${j.id}`); } finally { setBusy(false); }
          }}>{t("more")}</button>}
          <button className="link ml-auto" onClick={async () => { await api(`/v1/clips/${clip.id}`, { method: "PATCH", json: { status: "discarded" } }); onGone(clip); }}>{t("discard")}</button>
        </div>
      </div>
    </article>
  );
}

/** Projects made by the old "analysis only" YouTube mode: offer to download and analyse them properly. */
function MakeClips({ id, onStart }: { id: string; onStart: () => void }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <div className="card p-5">
      <h2 className="text-lg font-bold">{t("oldYoutubeTitle")}</h2>
      <p className="mt-1 text-sm text-mute">{t("oldYoutubeHint")}</p>
      {error && <p role="alert" className="mt-2 text-sm text-bad">{error}</p>}
      <button className="btn btn-primary mt-4" disabled={busy} onClick={async () => {
        setBusy(true); setError("");
        try { await api(`/v1/jobs/${id}/retry`, { method: "POST" }); onStart(); } catch (e) { setError((e as Error).message); setBusy(false); }
      }}>{t("makeClips")}</button>
    </div>
  );
}

type BatchRow = { id: string; clip_id: string; status: string; progress: number; error?: string | null };

/** Export the chosen clips in one go and download them as a single ZIP. */
function BatchBar({ jobId, chosen, total, onAll, onNone, onClose }: {
  jobId: string; chosen: string[]; total: number; onAll: () => void; onNone: () => void; onClose: () => void;
}) {
  const t = useT();
  const [rows, setRows] = useState<BatchRow[] | null>(null);
  const [error, setError] = useState("");
  const running = !!rows && rows.some((r) => r.status === "queued" || r.status === "rendering");
  useEffect(() => {
    if (!running || !rows) return;
    const timer = setInterval(async () => {
      try { setRows(await api<BatchRow[]>(`/v1/renders?ids=${rows.map((r) => r.id).join(",")}`)); } catch {}
    }, 1200);
    return () => clearInterval(timer);
  }, [running, rows]);
  const start = async () => {
    setError("");
    let opts: Partial<ExportOptions> = {};
    try { opts = JSON.parse(localStorage.getItem("exportOptions") ?? "{}") ?? {}; } catch {}
    try { setRows(await api<BatchRow[]>(`/v1/jobs/${jobId}/export`, { method: "POST", json: { ...opts, clip_ids: chosen } })); }
    catch (e) { setError((e as Error).message); }
  };
  const done = rows?.filter((r) => r.status === "done") ?? [];
  const failed = rows?.filter((r) => r.status === "failed") ?? [];
  const prog = rows?.length ? rows.reduce((a, r) => a + (r.status === "done" ? 1 : r.progress ?? 0), 0) / rows.length : 0;
  const zip = done.length ? `${API}/v1/exports.zip?renders=${done.map((r) => r.id).join(",")}` : null;

  return (
    <div className="sticky top-2 z-30 flex flex-wrap items-center gap-3 rounded-2xl border border-accent/40 bg-panel/95 px-4 py-3 shadow-xl backdrop-blur">
      {!rows ? (
        <>
          <span className="text-sm font-semibold tabular-nums">{chosen.length} / {total} {t("selected")}</span>
          <div className="seg">
            <button type="button" onClick={onAll}>{t("selectAll")}</button>
            <button type="button" onClick={onNone}>{t("selectNone")}</button>
          </div>
          <span className="flex-1" />
          <button className="btn btn-ghost" onClick={onClose}>{t("cancel")}</button>
          <button className="btn btn-primary" disabled={!chosen.length} onClick={start}>↓ {t("exportSelected")} ({chosen.length})</button>
        </>
      ) : (
        <>
          <span className="text-sm font-semibold tabular-nums">{running ? `${t("exportingN")} ${done.length}/${rows.length}` : `✓ ${t("zipReady")} · ${done.length}/${rows.length}`}</span>
          <span className="h-2 min-w-24 flex-1 overflow-hidden rounded-full bg-panel2">
            <span className="block h-full rounded-full bg-accent transition-[width] duration-700" style={{ width: `${Math.max(2, prog * 100)}%` }} />
          </span>
          {failed.length > 0 && <span className="text-xs text-bad">{failed.length} {t("failed")}</span>}
          {!running && zip && <a className="btn btn-primary" href={zip}>↓ {t("downloadZip")}</a>}
          {!running && <button className="btn btn-ghost" onClick={onClose}>✕</button>}
        </>
      )}
      {error && <p role="alert" className="w-full text-xs text-bad">{error}</p>}
    </div>
  );
}

const pct = (p: number) => Math.min(100, Math.floor(p * 100));
const clock = (s: number) => {
  s = Math.max(0, Math.round(s));
  return s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`
    : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};

export default function JobView({ id }: { id: string }) {
  const t = useT();
  const [job, setJob] = useState<Job | null>(null);
  const [clips, setClips] = useState<{ id: string; preview_status: string }[]>([]);
  const [error, setError] = useState("");
  const [tick, setTick] = useState(0);
  const [swaps, setSwaps] = useState(0);        // scenes of a script video that got other footage
  const [now, setNow] = useState(() => Date.now() / 1000);
  const [chosen, setChosen] = useState<Set<string> | null>(null);     // null = not selecting
  const [discarded, setDiscarded] = useState<Clip | null>(null);
  const isRunning = !!job && (job.status === "queued" || job.status === "running");

  // a 1 s clock for the elapsed / time-left labels, and the % in the browser tab title
  useEffect(() => {
    if (!isRunning) return;
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(timer);
  }, [isRunning]);
  useEffect(() => {
    const base = "AI Clip Maker";
    document.title = isRunning && job ? job.options.live ? `● LIVE · ${base}` : `${pct(job.overall ?? 0)}% · ${base}` : base;
    return () => { document.title = base; };
  }, [isRunning, job]);

  const loadClips = useCallback(() => {
    api<{ id: string; preview_status: string }[]>(`/v1/jobs/${id}/clips`).then(setClips).catch(() => {});
  }, [id]);

  useEffect(() => {          // the Undo offer goes away on its own
    if (!discarded) return;
    const timer = setTimeout(() => setDiscarded(null), 10000);
    return () => clearTimeout(timer);
  }, [discarded]);

  useEffect(() => { setJob(null); setClips([]); }, [id]);   // never show the previous project's progress
  useEffect(() => {
    api<Job>(`/v1/jobs/${id}`).then(setJob).catch((e) => { setError(e.message); stop(); });
    loadClips();
    let es: EventSource;
    let again: ReturnType<typeof setTimeout> | undefined;
    let seen = "";
    const listen = () => {
      es = new EventSource(`${API}/v1/jobs/${id}/events`);
      es.onmessage = (ev) => {
        const data = JSON.parse(ev.data);
        setJob(data.job);
        const now = JSON.stringify(data.clips);      // the feed ticks every second; the clips change rarely
        if (now !== seen) { seen = now; loadClips(); }
        if (["done", "failed", "needs_file"].includes(data.job.status)) es.close();
      };
      // backend restarted or the Mac slept: reconnect, so the progress never freezes
      es.onerror = () => { es.close(); again = setTimeout(listen, 2000); };
    };
    listen();
    const stop = () => { es.close(); clearTimeout(again); };
    return stop;
  }, [id, loadClips, tick]);

  if (error) return <p role="alert" className="card p-5 text-bad">{error}</p>;
  if (!job) return <div className="card h-40 animate-pulse" />;
  const running = job.status === "queued" || job.status === "running";
  const isScript = job.options.mode === "script";
  const overall = job.overall ?? 0;
  const started = job.started_at ?? null;
  const left = running && started && overall > 0.06 ? ((now - started) * (1 - overall)) / overall : null;
  const failMsg = job.message === "no_speech" ? t("noSpeech") : job.message === "unsupported_language" ? t("unsupported") : t("failed");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <button className="text-sm text-mute hover:text-ink" onClick={() => go("/")}>← {t("newProject")}</button>
          <h1 className="truncate text-xl font-bold">{job.source.name}</h1>
          <p className="text-xs text-mute">
            {job.source.duration_s ? fmtTime(job.source.duration_s) : ""} {job.source.language ? `· ${job.source.language.toUpperCase()}` : ""}
            {job.options.topic ? ` · “${job.options.topic}”` : ""}
          </p>
        </div>
        {(job.status === "done" || !!job.options.live) && clips.some((c) => c.preview_status === "ready") && !chosen && (
          <button className="btn" onClick={() => setChosen(new Set(clips.filter((c) => c.preview_status === "ready").map((c) => c.id)))}><Icon name="check" /> {t("selectClips")} · ZIP</button>
        )}
      </div>

      {running && !!job.options.live && <LivePanel job={job} clips={clips.length} onChange={setJob} />}
      {((running && !job.options.live) || job.status === "failed") && (
        <section className="card p-5" aria-live="polite">
          <div className="mb-4 flex flex-wrap items-end justify-between gap-x-6 gap-y-1">
            <div>
              <h2 className="label">{job.status === "failed" ? failMsg : job.status === "queued" ? t("queued") : t("processing")}</h2>
              {running && <p className="mt-1 text-4xl font-extrabold tabular-nums">{pct(overall)}<span className="text-xl text-mute">%</span></p>}
            </div>
            {running && started && (
              <p className="text-right text-sm text-mute tabular-nums">
                {t("elapsed")} <span className="text-ink">{clock(now - started)}</span>
                {left !== null && <> · {t("aboutLeft").replace("{t}", clock(left))}</>}
              </p>
            )}
          </div>
          {running && (
            <div className="mb-5 h-2.5 overflow-hidden rounded-full bg-panel2" role="progressbar" aria-valuenow={pct(overall)} aria-valuemin={0} aria-valuemax={100}>
              <div className="relative h-full rounded-full bg-accent transition-[width] duration-1000 ease-linear" style={{ width: `${Math.max(1.5, overall * 100)}%` }}>
                <div className="absolute inset-0 animate-pulse bg-white/25" />
              </div>
            </div>
          )}
          <ol className="space-y-3">
            {job.stage_list.map((s) => {
              const live = s.status === "running";
              const since = live && s.started_at ? now - s.started_at : null;
              const sLeft = live && since !== null && !s.estimate && s.progress > 0.04 ? (since * (1 - s.progress)) / s.progress : null;
              return (
                <li key={s.name} className="text-sm">
                  <div className="flex items-center gap-3">
                    <span className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] font-bold ${s.status === "done" ? "bg-good text-black" : live ? "bg-accent text-black" : s.status === "failed" ? "bg-bad text-black" : "bg-panel2 text-mute"}`}>
                      {s.status === "done" ? "✓" : s.status === "failed" ? "!" : live ? <span className="h-2 w-2 animate-ping rounded-full bg-black" /> : ""}
                    </span>
                    <span className={`w-44 shrink-0 ${s.status === "pending" ? "text-mute" : ""}`}>{t(("st_" + s.name) as TKey)}</span>
                    <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-panel2">
                      <span className={`block h-full transition-[width] duration-1000 ease-linear ${s.status === "done" ? "bg-good/70" : "bg-accent"}`}
                        style={{ width: `${(s.status === "done" ? 1 : s.progress) * 100}%` }} />
                    </span>
                    <span className="w-12 shrink-0 text-right font-mono text-xs tabular-nums">
                      {live ? `${s.estimate ? "~" : ""}${pct(s.progress)}%` : s.status === "done" ? "100%" : ""}
                    </span>
                    <span className="hidden w-44 shrink-0 truncate text-right text-xs text-mute sm:block">
                      {live ? <>{since !== null ? clock(since) : ""}{sLeft !== null ? ` · ${t("aboutLeft").replace("{t}", clock(sLeft))}` : ""}</>
                        : <>{s.count ? `${s.count} · ` : ""}{s.model ?? s.engine ?? ""} {s.seconds !== undefined ? `${s.seconds}s` : ""}</>}
                    </span>
                  </div>
                  {live && s.note && <p className="ml-8 mt-1 truncate text-xs text-accent/80">↳ {s.note}</p>}
                </li>
              );
            })}
          </ol>
          {running && job.stage === "transcribe" && <p className="mt-3 text-xs text-mute">{t("firstRun")}</p>}
          {running && job.stage_list.some((s) => s.status === "running" && s.estimate) && <p className="mt-3 text-xs text-mute">{t("estimateNote")}</p>}
          {job.status === "failed" && (
            <div className="mt-4 rounded-lg border border-bad/40 bg-bad/10 p-3 text-sm">
              <p className="text-bad">{job.error}</p>
              <button className="btn mt-3" onClick={async () => { await api(`/v1/jobs/${id}/retry`, { method: "POST" }); setTick((n) => n + 1); }}>{t("retry")}</button>
            </div>
          )}
        </section>
      )}

      {job.status === "needs_file" && <MakeClips id={id} onStart={() => setTick((n) => n + 1)} />}
      {job.status === "done" && job.message && <p className="rounded-xl border border-warn/40 bg-warn/10 px-4 py-3 text-sm text-warn">{job.message.startsWith("live_") ? t(job.message as TKey) : job.message}</p>}
      {job.status === "done" && clips.length === 0 && <p className="card p-5 text-mute">{t("noClips")}</p>}

      {chosen && (
        <BatchBar jobId={id} chosen={clips.map((c) => c.id).filter((c) => chosen.has(c))} total={clips.length}
          onAll={() => setChosen(new Set(clips.map((c) => c.id)))} onNone={() => setChosen(new Set())} onClose={() => setChosen(null)} />
      )}
      {clips.length > 0 && (
        <div className={isScript ? "grid items-start gap-5 md:grid-cols-[300px_minmax(0,1fr)]" : ""}>
        <section className={isScript ? "" : "grid gap-5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4"}>
          {clips.map((c) => <ClipCard key={c.id} id={c.id} refreshKey={`${c.preview_status}-${swaps}`} onGone={(gone) => { setDiscarded(gone); loadClips(); }}
            checked={chosen?.has(c.id)} onCheck={chosen ? (v) => setChosen((s) => { const n = new Set(s); if (v) n.add(c.id); else n.delete(c.id); return n; }) : undefined} />)}
        </section>
        {isScript && job.status === "done" && <Scenes jobId={id} onChange={() => { setSwaps((n) => n + 1); api<Job>(`/v1/jobs/${id}`).then(setJob).catch(() => {}); }} />}
        </div>
      )}

      {discarded && (
        <div role="status" className="fixed inset-x-4 bottom-5 z-40 mx-auto flex max-w-md items-center gap-3 rounded-xl border border-line bg-panel2 py-2.5 pl-4 pr-2.5 text-sm shadow-2xl">
          <span className="min-w-0 flex-1 truncate">{t("discarded")}: {discarded.meta.title}</span>
          <button className="btn py-1.5" onClick={async () => {
            await api(`/v1/clips/${discarded.id}`, { method: "PATCH", json: { status: "active" } }).catch((e) => setError(e.message));
            setDiscarded(null); loadClips();
          }}><Icon name="undo" /> {t("undo")}</button>
        </div>
      )}
    </div>
  );
}
