"use client";
import { useEffect, useRef, useState } from "react";
import { api, fmtBytes, fmtTime, Job, KeyInfo, pickPath, uploadFile } from "@/lib/api";
import { Lang, TKey, useT } from "@/lib/i18n";
import { go } from "./App";
import ScriptForm from "./ScriptForm";

export function Seg<T extends string | number>({ value, onChange, options, label }: {
  value: T; onChange: (v: T) => void; options: [T, string][]; label: string;
}) {
  return (
    <div className="seg flex-wrap" role="group" aria-label={label}>
      {options.map(([v, text]) => (
        <button key={String(v)} type="button" aria-pressed={value === v} onClick={() => onChange(v)}>{text}</button>
      ))}
    </div>
  );
}

/** Switch for automatic B-roll. It needs the user's free Pexels key and never runs on private projects. */
export function BrollCheck({ checked, onChange, blocked = false }: { checked: boolean; onChange: (v: boolean) => void; blocked?: boolean }) {
  const t = useT();
  const [has, setHas] = useState<boolean | null>(null);
  useEffect(() => { api<KeyInfo[]>("/v1/keys").then((d) => setHas(!!d.find((k) => k.name === "PEXELS_API_KEY")?.set)).catch(() => {}); }, []);
  const off = blocked || has === false;
  return (
    <div className="flex items-start gap-2.5 text-sm">
      <input id="broll" type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[#ffe600]" checked={checked && !off} disabled={off} onChange={(e) => onChange(e.target.checked)} />
      <div><label htmlFor="broll" className={`font-medium ${off ? "text-mute" : ""}`}>{t("brAuto")}</label>
        <p className="mt-0.5 text-xs text-mute">{blocked ? t("brPrivate") : t("brAutoHint")}
          {has === false && !blocked && <> <button type="button" className="underline hover:text-ink" onClick={() => go("/settings")}>{t("brNeedKey")}</button></>}</p></div>
    </div>
  );
}

export const STYLE_OPTIONS: [string, string][] = [["bold_pop", "Bold Pop"], ["clean_pro", "Clean Pro"], ["podcast", "Podcast"], ["minimal", "Minimal"]];

export default function NewProject({ lang }: { lang: Lang }) {
  const t = useT();
  const [make, setMake] = useState<"clips" | "script">("clips");
  const [mode, setMode] = useState<"file" | "path" | "url" | "live">("file");
  const [content, setContent] = useState<"talk" | "gaming">("talk");
  const [file, setFile] = useState<File | null>(null);
  const [path, setPath] = useState("");
  const [url, setUrl] = useState("");
  const [liveFrom, setLiveFrom] = useState<"start" | "now">("start");
  const [rights, setRights] = useState(false);
  const [language, setLanguage] = useState("auto");
  const [captionLang, setCaptionLang] = useState("source");
  const [preset, setPreset] = useState("standard");
  const [count, setCount] = useState(5);
  const [topic, setTopic] = useState("");
  const [style, setStyle] = useState("bold_pop");
  const [priv, setPriv] = useState(false);
  const [broll, setBroll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [drag, setDrag] = useState(false);
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const input = useRef<HTMLInputElement>(null);

  const [deleting, setDeleting] = useState<string | null>(null);
  const loadJobs = () => api<Job[]>("/v1/jobs").then(setJobs).catch((e) => setError(e.message));
  useEffect(() => { loadJobs(); }, []);

  async function remove(j: Job) {
    const size = j.disk_bytes ? ` (${fmtBytes(j.disk_bytes)})` : "";
    if (!window.confirm(t("deleteConfirm").replace("{name}", j.source.name).replace("{size}", size))) return;
    setDeleting(j.id);
    setError("");
    try {
      await api(`/v1/jobs/${j.id}`, { method: "DELETE" });
      setJobs((list) => (list ?? []).filter((x) => x.id !== j.id));
      loadJobs();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDeleting(null);
    }
  }

  const pickMake = (v: "clips" | "script") => { setMake(v); try { localStorage.setItem("make", v); } catch {} };

  // the last choices are the best defaults for the next video
  useEffect(() => {
    try {
      if (localStorage.getItem("make") === "script") setMake("script");
      const s = JSON.parse(localStorage.getItem("newProject") ?? "{}");
      if (s.content === "talk" || s.content === "gaming") setContent(s.content);
      if (["auto", "en", "el"].includes(s.language)) setLanguage(s.language);
      if (["source", "en", "el"].includes(s.captionLang)) setCaptionLang(s.captionLang);
      if (["punchy", "standard", "story", "auto"].includes(s.preset)) setPreset(s.preset);
      if ([3, 5, 10].includes(s.count)) setCount(s.count);
      if (STYLE_OPTIONS.some(([v]) => v === s.style)) setStyle(s.style);
      if (typeof s.priv === "boolean") setPriv(s.priv);
      if (typeof s.broll === "boolean") setBroll(s.broll);
    } catch {}
  }, []);

  const hasInput = mode === "file" ? !!file : mode === "path" ? path.trim().length > 2 : url.trim().length > 10;

  async function submit() {
    setBusy(true);
    setError("");
    try { localStorage.setItem("newProject", JSON.stringify({ content, language, captionLang, preset, count, style, priv, broll })); } catch {}
    try {
      const body: Record<string, unknown> = { rights_attested: rights };
      if (mode === "file" && file) {
        setProgress(0);
        body.upload_id = await uploadFile(file, setProgress);
      } else if (mode === "path") body.local_path = path;
      else body.youtube_url = url;
      if (mode === "live") body.live = true;
      const src = await api<{ id: string }>("/v1/sources", { method: "POST", json: body });
      const job = await api<Job>(`/v1/sources/${src.id}/analyze`, {
        method: "POST",
        json: { language, caption_lang: captionLang, length_preset: preset, max_clips: count, topic, caption_style: style, private: priv, broll: broll && !priv && content === "talk", content, live_from: liveFrom },
      });
      go(`/jobs/${job.id}`);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
      setProgress(null);
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_340px]">
      <section className="card p-5 sm:p-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <h1 className="text-xl font-bold">{t("newProject")}</h1>
          <Seg label={t("newProject")} value={make} onChange={pickMake} options={[["clips", t("scClips")], ["script", t("scTab")]]} />
        </div>

        {make === "script" ? <ScriptForm lang={lang} /> : <>
        <Seg label="Source" value={mode} onChange={setMode} options={[["file", t("tabFile")], ["path", t("tabPath")], ["url", t("tabUrl")], ["live", t("tabLive")]]} />

        <div className="mt-3">
          {mode === "file" && (
            <button type="button" onClick={() => input.current?.click()}
              onDragOver={(e) => { e.preventDefault(); setDrag(true); }} onDragLeave={() => setDrag(false)}
              onDrop={(e) => { e.preventDefault(); setDrag(false); if (e.dataTransfer.files[0]) setFile(e.dataTransfer.files[0]); }}
              className={`flex w-full flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed px-4 py-10 text-center transition ${drag ? "border-accent bg-accent/5" : "border-line hover:border-mute"}`}>
              <svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" className="text-mute"><path d="M12 16V4m0 0l-4 4m4-4l4 4M4 16v3a1 1 0 001 1h14a1 1 0 001-1v-3" strokeLinecap="round" strokeLinejoin="round" /></svg>
              <span className="font-semibold">{file ? file.name : t("dropHere")}</span>
              <span className="text-xs text-mute">{file ? `${(file.size / 1e6).toFixed(0)} MB` : t("dropHint")}</span>
              <input ref={input} type="file" accept=".mp4,.mov,.mkv,.webm,.m4v,video/*" hidden onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            </button>
          )}
          {mode === "path" && (
            <label className="block">
              <span className="label">{t("orPath")}</span>
              <span className="mt-1.5 flex gap-2">
                <input className="field font-mono" placeholder="/Users/me/Movies/episode-12.mp4" value={path} onChange={(e) => setPath(e.target.value)} />
                <button type="button" className="btn shrink-0" onClick={async () => { try { const p = await pickPath("file"); if (p) setPath(p); } catch (e) { setError((e as Error).message); } }}>{t("browse")}</button>
              </span>
            </label>
          )}
          {mode === "url" && (
            <label className="block">
              <span className="label">{t("orYoutube")}</span>
              <input className="field mt-1.5" placeholder="https://www.youtube.com/watch?v=…" value={url} onChange={(e) => setUrl(e.target.value)} />
            </label>
          )}
          {mode === "live" && (
            <div className="space-y-4">
              <label className="block">
                <span className="label">{t("liveLink")}</span>
                <input className="field mt-1.5" placeholder="https://www.youtube.com/live/…  ·  https://www.twitch.tv/…" value={url} onChange={(e) => setUrl(e.target.value)} />
              </label>
              <div>
                <div className="label mb-1.5">{t("liveFrom")}</div>
                <Seg label={t("liveFrom")} value={liveFrom} onChange={setLiveFrom} options={[["start", t("liveFromStart")], ["now", t("liveFromNow")]]} />
              </div>
              <p className="text-xs text-mute">{t("liveHint")}</p>
            </div>
          )}
        </div>

        <label className="mt-4 flex items-start gap-2.5 rounded-xl border border-line bg-bg p-3 text-sm">
          <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[#ffe600]" checked={rights} onChange={(e) => setRights(e.target.checked)} />
          <span>{t("rights")}</span>
        </label>

        <div className="mt-5">
          <div className="label mb-1.5">{t("contentType")}</div>
          <Seg label={t("contentType")} value={content} options={[["talk", t("contentTalk")], ["gaming", t("contentGaming")]]}
            onChange={(v) => {
              setContent(v);
              // gaming clips go to a global audience: English captions, big word-by-word style
              if (v === "gaming") { setCaptionLang("en"); setStyle("bold_pop"); } else { setCaptionLang("source"); }
            }} />
          {content === "gaming" && <p className="mt-1.5 text-xs text-mute">{t("gamingHint")}</p>}
        </div>

        <div className="mt-5 grid gap-x-4 gap-y-5 sm:grid-cols-2">
          <div><div className="label mb-1.5">{t("spoken")}</div>
            <Seg label={t("spoken")} value={language} onChange={setLanguage} options={[["auto", t("auto")], ["en", t("english")], ["el", t("greek")]]} /></div>
          <div><div className="label mb-1.5">{t("captionLang")}</div>
            <Seg label={t("captionLang")} value={captionLang} onChange={setCaptionLang} options={[["source", t("sameAsSpoken")], ["en", t("english")], ["el", t("greek")]]} /></div>
          <div className="sm:col-span-2"><div className="label mb-1.5">{t("length")}</div>
            <Seg label={t("length")} value={preset} onChange={setPreset} options={[["punchy", t("punchy")], ["standard", t("standard")], ["story", t("story")], ["auto", t("autoLen")]]} /></div>
          <div><div className="label mb-1.5">{t("style")}</div>
            <Seg label={t("style")} value={style} onChange={setStyle} options={STYLE_OPTIONS} /></div>
          {mode !== "live" && <div><div className="label mb-1.5">{t("count")}</div>
            <Seg label={t("count")} value={count} onChange={setCount} options={[[3, "3"], [5, "5"], [10, "10"]]} /></div>}
          <label className="block sm:col-span-2"><span className="label">{t("topic")}</span>
            <input className="field mt-1.5" placeholder={t("topicPh")} value={topic} onChange={(e) => setTopic(e.target.value)} /></label>
        </div>

        {content === "talk" && <div className="mt-5"><BrollCheck checked={broll} onChange={setBroll} blocked={priv} /></div>}
        <label className="mt-4 flex items-center gap-2.5 text-sm text-mute">
          <input type="checkbox" className="h-4 w-4 accent-[#ffe600]" checked={priv} onChange={(e) => setPriv(e.target.checked)} />
          <span>{t("private")}</span>
        </label>

        {error && <p role="alert" className="mt-4 rounded-lg border border-bad/40 bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}

        <button className="btn btn-primary mt-5 w-full py-3 text-base" disabled={busy || !rights || !hasInput} onClick={submit}>
          {busy && progress !== null && progress < 1 ? `${t("uploading")} ${Math.round(progress * 100)}%` : t(mode === "live" ? "liveStart" : "generate")}
        </button>
        {!busy && (!hasInput || !rights) && (
          <p className="mt-2 text-center text-xs text-mute">{!hasInput ? t(mode === "file" ? "needFile" : mode === "path" ? "needPath" : mode === "live" ? "needLive" : "needUrl") : t("needRights")}</p>
        )}
        {busy && progress !== null && (
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-panel2"><div className="h-full bg-accent transition-all" style={{ width: `${progress * 100}%` }} /></div>
        )}
        </>}
      </section>

      <aside className="card h-fit p-5">
        <h2 className="label mb-3">{t("recent")}</h2>
        {jobs === null ? <p className="text-sm text-mute">…</p> : jobs.length === 0 ? <p className="text-sm text-mute">{t("none")}</p> : (
          <ul className="space-y-1.5">
            {jobs.map((j) => (
              <li key={j.id} className="group relative">
                <button onClick={() => go(`/jobs/${j.id}`)} className={`flex w-full items-center gap-3 rounded-lg py-2 pl-2.5 pr-10 text-left hover:bg-panel2 ${deleting === j.id ? "opacity-40" : ""}`}>
                  <span className={`h-2 w-2 shrink-0 rounded-full ${j.status === "done" ? "bg-good" : j.status === "failed" ? "bg-bad" : "animate-pulse bg-accent"}`} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{j.source.name}</span>
                    <span className="block text-xs text-mute">
                      {new Date(j.created_at * 1000).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })} {j.source.duration_s ? `· ${fmtTime(j.source.duration_s)}` : ""}
                      {j.status !== "done" ? ` · ${j.status === "failed" ? t("failed") : t(("st_" + j.stage) as TKey) || j.stage}` : ""}
                      {j.disk_bytes ? ` · ${fmtBytes(j.disk_bytes)}` : ""}
                    </span>
                  </span>
                </button>
                {!["queued", "running"].includes(j.status) && (
                  <button type="button" onClick={() => remove(j)} disabled={deleting === j.id}
                    aria-label={`${t("delete")}: ${j.source.name}`} title={t("delete")}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-1.5 text-mute opacity-60 transition hover:bg-bad/15 hover:text-bad hover:opacity-100 focus:opacity-100 group-hover:opacity-100">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                      <path d="M4 7h16M10 11v6M14 11v6M5 7l1 12a2 2 0 002 2h8a2 2 0 002-2l1-12M9 7V4a1 1 0 011-1h4a1 1 0 011 1v3" />
                    </svg>
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </aside>
    </div>
  );
}
