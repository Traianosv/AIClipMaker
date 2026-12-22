"use client";
import { useCallback, useEffect, useState } from "react";
import { api, Channel, ChannelList, ChannelVideo, ClipOptions, fmtBytes, fmtTime } from "@/lib/api";
import { Lang, TKey, useT } from "@/lib/i18n";
import { go } from "./App";
import { BrollCheck, Seg, STYLE_OPTIONS } from "./NewProject";

const LOW_DISK = 6e9;       // the backend lets new videos wait below this (channels.FREE_VIDEO)
const DEFAULTS: ClipOptions = { content: "talk", language: "auto", caption_lang: "source", length_preset: "standard", max_clips: 5,
  caption_style: "bold_pop", topic: null, private: false, broll: false };
const PLATFORM: Record<string, string> = { youtube: "YouTube", twitch: "Twitch", kick: "Kick" };

function ago(ts: number, lang: Lang) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  const f = new Intl.RelativeTimeFormat(lang, { numeric: "auto" });
  return s < 60 ? f.format(0, "second") : s < 3600 ? f.format(-Math.floor(s / 60), "minute") : s < 86400 ? f.format(-Math.floor(s / 3600), "hour") : f.format(-Math.floor(s / 86400), "day");
}

export function Check({ checked, onChange, title, hint }: { checked: boolean; onChange: (v: boolean) => void; title: string; hint?: string }) {
  return (
    <label className="flex items-start gap-2.5 text-sm">
      <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[#ffe600]" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span><span className="font-medium">{title}</span>{hint && <span className="mt-0.5 block text-xs text-mute">{hint}</span>}</span>
    </label>
  );
}

/** The same choices as a new project, saved on the channel. */
function OptionsForm({ value, onChange }: { value: ClipOptions; onChange: (o: ClipOptions) => void }) {
  const t = useT();
  const set = (kv: Partial<ClipOptions>) => onChange({ ...value, ...kv });
  return (
    <div className="grid gap-x-4 gap-y-5 sm:grid-cols-2">
      <div><div className="label mb-1.5">{t("count")}</div>
        <Seg label={t("count")} value={value.max_clips} onChange={(v) => set({ max_clips: v })} options={[[3, "3"], [5, "5"], [10, "10"]]} /></div>
      <div><div className="label mb-1.5">{t("contentType")}</div>
        <Seg label={t("contentType")} value={value.content} options={[["talk", t("contentTalk")], ["gaming", t("contentGaming")]]}
          onChange={(v) => set(v === "gaming" ? { content: v, caption_lang: "en", caption_style: "bold_pop" } : { content: v, caption_lang: "source" })} /></div>
      <div className="sm:col-span-2"><div className="label mb-1.5">{t("length")}</div>
        <Seg label={t("length")} value={value.length_preset} onChange={(v) => set({ length_preset: v })}
          options={[["punchy", t("punchy")], ["standard", t("standard")], ["story", t("story")], ["auto", t("autoLen")]]} /></div>
      <div><div className="label mb-1.5">{t("spoken")}</div>
        <Seg label={t("spoken")} value={value.language} onChange={(v) => set({ language: v })} options={[["auto", t("auto")], ["en", t("english")], ["el", t("greek")]]} /></div>
      <div><div className="label mb-1.5">{t("captionLang")}</div>
        <Seg label={t("captionLang")} value={value.caption_lang} onChange={(v) => set({ caption_lang: v })} options={[["source", t("sameAsSpoken")], ["en", t("english")], ["el", t("greek")]]} /></div>
      <div className="sm:col-span-2"><div className="label mb-1.5">{t("style")}</div>
        <Seg label={t("style")} value={value.caption_style} onChange={(v) => set({ caption_style: v })} options={STYLE_OPTIONS} /></div>
      {value.content === "talk" && <div className="sm:col-span-2"><BrollCheck checked={!!value.broll} onChange={(v) => set({ broll: v })} /></div>}
    </div>
  );
}

function AddChannel({ onAdded }: { onAdded: (c: Channel) => void }) {
  const t = useT();
  const [url, setUrl] = useState("");
  const [options, setOptions] = useState(DEFAULTS);
  const [live, setLive] = useState(false);
  const [latest, setLatest] = useState(false);
  const [rights, setRights] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {       // the last choices are the best defaults
    try {
      const s = JSON.parse(localStorage.getItem("newChannel") ?? "{}");
      setOptions((o) => ({ ...o, ...Object.fromEntries(Object.keys(DEFAULTS).filter((k) => k in s && typeof s[k] === typeof o[k as keyof ClipOptions]).map((k) => [k, s[k]])) }));
    } catch {}
  }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError("");
    try {
      const c = await api<Channel>("/v1/channels", { method: "POST", json: { url, options, live, latest, rights_attested: rights } });
      try { localStorage.setItem("newChannel", JSON.stringify(options)); } catch {}
      setUrl(""); setLatest(false); setRights(false);
      onAdded(c);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const open = url.trim().length > 2;
  return (
    <form className="card p-5 sm:p-6" onSubmit={submit}>
      <label className="block">
        <span className="label">{t("chLink")}</span>
        <input className="field mt-1.5 py-3 text-base" value={url} onChange={(e) => setUrl(e.target.value)} autoComplete="off" spellCheck={false}
          placeholder="https://www.youtube.com/@…  ·  https://www.twitch.tv/…  ·  https://kick.com/…" />
      </label>
      {!open && <p className="mt-2 text-xs text-mute">{t("chLinkHint")}</p>}
      {open && (
        <div className="mt-6">
          <h2 className="mb-4 font-bold">{t("chOptions")}</h2>
          <OptionsForm value={options} onChange={setOptions} />
          <div className="mt-6 grid gap-4 sm:grid-cols-2">
            <Check checked={live} onChange={setLive} title={t("chLive")} hint={t("chLiveHint")} />
            <Check checked={latest} onChange={setLatest} title={t("chLatest")} hint={t("chLatestHint")} />
          </div>
          <div className="mt-5 rounded-xl border border-line bg-bg p-3"><Check checked={rights} onChange={setRights} title={t("chRights")} /></div>
          <button className="btn btn-primary mt-5 w-full py-3 text-base" disabled={busy || !rights}>{t(busy ? "chAdding" : "chAdd")}</button>
          {!rights && <p className="mt-2 text-center text-xs text-mute">{t("needRights")}</p>}
        </div>
      )}
      {error && <p role="alert" className="mt-4 rounded-lg border border-bad/40 bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}
    </form>
  );
}

function VideoRow({ v, lang, onMake }: { v: ChannelVideo; lang: Lang; onMake: () => void }) {
  const t = useT();
  const working = v.state === "project" && (v.job_status === "queued" || v.job_status === "running");
  const failed = v.state === "failed" || v.job_status === "failed";
  const ready = v.job_status === "done" && v.clips > 0;
  const note = v.note ? (/^[a-z]+$/.test(v.note) ? t(("cn_" + v.note) as TKey) : v.note) : v.job_error;      // a code, or a message from the site
  const text = v.is_live ? t("cv_live").replace("{n}", String(v.clips))
    : failed ? t("cv_failed")
    : ready ? (v.clips === 1 ? t("cv_done1") : t("cv_done").replace("{n}", String(v.clips)))
    : working ? (v.job_status === "queued" ? t("cv_queued") : t(("st_" + v.job_stage) as TKey) || t("processing"))
    : v.state === "project" ? t("results") : t(("cv_" + v.state) as TKey);
  const tone = v.is_live ? "text-bad" : failed ? "text-bad" : ready ? "text-good" : working || v.state === "waiting" ? "text-accent" : "text-mute";
  return (
    <li className="flex items-center gap-3 border-t border-line py-2.5">
      <div className="min-w-0 flex-1">
        {v.job_id
          ? <button onClick={() => go(`/jobs/${v.job_id}`)} className="block max-w-full truncate text-left text-sm font-medium hover:underline" title={v.title}>{v.title}</button>
          : <a href={v.url} target="_blank" rel="noreferrer" className="block truncate text-sm font-medium hover:underline" title={v.title}>{v.title}</a>}
        <p className="truncate text-xs text-mute">
          <span className={`font-semibold ${tone}`}>{text}</span>
          {note && (v.state !== "project" || failed) ? ` · ${note}` : ""}{` · ${ago(v.found_at, lang)}`}{v.duration_s ? ` · ${fmtTime(v.duration_s)}` : ""}
        </p>
      </div>
      {v.job_id ? <button className={`btn shrink-0 ${ready ? "btn-primary" : ""}`} onClick={() => go(`/jobs/${v.job_id}`)}>{t("chOpen")}</button>
        : v.state !== "waiting" && <button className="btn shrink-0" onClick={onMake}>{t("chMake")}</button>}
    </li>
  );
}

function ChannelCard({ c, lang, onChange, onRemoved }: { c: Channel; lang: Lang; onChange: (c: Channel) => void; onRemoved: () => void }) {
  const t = useT();
  const [edit, setEdit] = useState<{ options: ClipOptions; live: boolean } | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [broken, setBroken] = useState(false);

  async function run(name: string, path: string, init: Parameters<typeof api>[1]) {
    setBusy(name); setError("");
    try { onChange(await api<Channel>(`/v1/channels/${c.id}${path}`, init)); return true; } catch (e) { setError((e as Error).message); return false; } finally { setBusy(""); }
  }
  async function remove() {
    if (!window.confirm(t("chRemoveConfirm").replace("{name}", c.name))) return;
    try { await api(`/v1/channels/${c.id}`, { method: "DELETE" }); onRemoved(); } catch (e) { setError((e as Error).message); }
  }
  const make = (id: string) => run("make", "/clips", { method: "POST", json: { video: id } });
  const [dot, status] = !c.enabled ? ["bg-mute", t("chPaused")] : c.is_live ? ["animate-pulse bg-bad", t("chLiveNow")] : c.error ? ["bg-warn", t("chWatching")] : ["bg-good", t("chWatching")];

  return (
    <li className="card p-5">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        {c.avatar && !broken
          // eslint-disable-next-line @next/next/no-img-element
          ? <img src={c.avatar} alt="" width={48} height={48} referrerPolicy="no-referrer" onError={() => setBroken(true)} className="h-12 w-12 shrink-0 rounded-full bg-panel2" />
          : <span aria-hidden className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-panel2 text-lg font-bold">{c.name.replace("@", "").slice(0, 1).toUpperCase()}</span>}
        <div className="min-w-0 flex-1">
          <h2 className="truncate font-bold"><a href={c.url} target="_blank" rel="noreferrer" className="hover:underline">{c.name}</a>
            <span className="ml-2 text-xs font-medium text-mute">{PLATFORM[c.platform] ?? new URL(c.url).hostname}</span></h2>
          <p className="flex flex-wrap items-center gap-x-2 text-xs text-mute">
            <span className="inline-flex items-center gap-1.5 font-semibold text-ink"><span className={`h-2 w-2 rounded-full ${dot}`} />{status}</span>
            <span>{c.checked_at ? t("chChecked").replace("{t}", ago(c.checked_at, lang)) : t("chNotYet")}</span>
            {c.projects > 0 && <span className="tabular-nums">{t("chCounts").replace("{p}", String(c.projects)).replace("{c}", String(c.clips))}</span>}
          </p>
        </div>
        <div className="flex w-full flex-wrap gap-2 sm:w-auto">
          <button className="btn" disabled={!!busy} onClick={() => run("check", "/check", { method: "POST" })}>{t(busy === "check" ? "chChecking" : "chCheck")}</button>
          <button className="btn" disabled={!!busy} onClick={() => run("pause", "", { method: "PATCH", json: { enabled: !c.enabled } })}>{t(c.enabled ? "chPause" : "chResume")}</button>
          <button className="btn" aria-expanded={!!edit} onClick={() => setEdit(edit ? null : { options: c.options, live: c.live })}>{t("chEdit")}</button>
        </div>
      </div>
      {(error || c.error) && <p role="status" className={`mt-3 rounded-lg border px-3 py-2 text-sm ${error ? "border-bad/40 bg-bad/10 text-bad" : "border-warn/40 bg-warn/10 text-warn"}`}>{error || c.error}</p>}

      {edit && (
        <div className="mt-4 rounded-xl border border-line bg-bg p-4">
          <OptionsForm value={edit.options} onChange={(options) => setEdit({ ...edit, options })} />
          <div className="mt-5"><Check checked={edit.live} onChange={(live) => setEdit({ ...edit, live })} title={t("chLive")} hint={t("chLiveHint")} /></div>
          <div className="mt-5 flex flex-wrap items-center gap-2">
            <button className="btn btn-primary" disabled={!!busy} onClick={async () => { if (await run("save", "", { method: "PATCH", json: edit })) setEdit(null); }}>{t("chSave")}</button>
            <button className="btn btn-ghost" onClick={() => setEdit(null)}>{t("chCancel")}</button>
            <button className="link ml-auto hover:!text-bad" onClick={remove}>{t("chRemove")}</button>
          </div>
        </div>
      )}

      {c.videos.length > 0
        ? <ul className="mt-4">{c.videos.map((v) => <VideoRow key={v.id} v={v} lang={lang} onMake={() => make(v.id)} />)}</ul>
        : c.latest && (
          <div className="mt-4 flex items-center gap-3 border-t border-line pt-3">
            <p className="min-w-0 flex-1 text-xs text-mute">{t("chNothing")}<span className="block truncate text-sm font-medium text-ink">{c.latest.title}</span></p>
            <button className="btn shrink-0" disabled={!!busy} onClick={() => make(c.latest!.id)}>{t("chMake")}</button>
          </div>
        )}
    </li>
  );
}

export default function Channels({ lang }: { lang: Lang }) {
  const t = useT();
  const [data, setData] = useState<ChannelList | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(() => api<ChannelList>("/v1/channels").then((d) => { setData(d); setError(""); }).catch((e) => setError(e.message)), []);
  useEffect(() => {
    load();
    const id = setInterval(() => { if (!document.hidden) load(); }, 5000);
    return () => clearInterval(id);
  }, [load]);
  const put = (c: Channel) => setData((d) => d && { ...d, channels: d.channels.some((x) => x.id === c.id) ? d.channels.map((x) => (x.id === c.id ? c : x)) : [c, ...d.channels] });

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-extrabold">{t("channels")}</h1>
        <p className="mt-1 max-w-2xl text-sm text-mute">{t("chIntro")}</p>
      </div>
      <AddChannel onAdded={(c) => { put(c); load(); }} />
      {error && <p role="alert" className="rounded-lg border border-bad/40 bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}
      {data && data.disk_free < LOW_DISK && <p role="status" className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-sm text-warn">{t("chLow").replace("{b}", fmtBytes(LOW_DISK))}</p>}
      {data && (data.channels.length === 0
        ? <div className="rounded-2xl border border-dashed border-line px-4 py-12 text-center"><p className="font-semibold">{t("chNone")}</p><p className="mt-1 text-sm text-mute">{t("chNoneHint")}</p></div>
        : <ul className="space-y-4">{data.channels.map((c) => <ChannelCard key={c.id} c={c} lang={lang} onChange={put} onRemoved={load} />)}</ul>)}
      {data && (
        <footer className="space-y-3 border-t border-line pt-5">
          {data.can_awake && <Check checked={data.awake} title={t("chAwake")} hint={t("chAwakeHint")}
            onChange={async (on) => { setData({ ...data, awake: on }); try { await api("/v1/keep-awake", { method: "POST", json: { on } }); } catch (e) { setError((e as Error).message); } load(); }} />}
          <p className="text-xs text-mute">{t("chEvery").replace("{n}", String(Math.round(data.every_s / 60)))} {t("chFree").replace("{b}", fmtBytes(data.disk_free))}.</p>
        </footer>
      )}
    </div>
  );
}
