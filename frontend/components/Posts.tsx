"use client";
import { useCallback, useEffect, useState } from "react";
import { API, api, Clip, Post, Posting, PostSettings } from "@/lib/api";
import { Lang, TKey, useT } from "@/lib/i18n";
import { go } from "./App";
import { Check } from "./Channels";
import { ScoreBadge } from "./JobView";
import { Seg } from "./NewProject";
import PlanForm, { fromLocal, toLocal, when } from "./PlanForm";
import Player from "./Player";
import { platformName, PLATFORMS, PostState } from "./Post";
import Results from "./Results";

type Tab = "waiting" | "planned" | "results";
type Note = { text: string; undo: () => Promise<unknown> } | null;
const Empty = ({ title, hint }: { title: string; hint: string }) => (
  <div className="rounded-2xl border border-dashed border-line px-4 py-12 text-center"><p className="font-semibold">{title}</p><p className="mt-1 text-sm text-mute">{hint}</p></div>
);

function WaitingCard({ item, data, lang, onNote }: { item: Posting["waiting"]["clips"][number]; data: Posting; lang: Lang; onNote: (n: Note) => void }) {
  const t = useT();
  const { id, project } = item;
  const [clip, setClip] = useState<Clip | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { api<Clip>(`/v1/clips/${id}`).then(setClip).catch((e) => setError(e.message)); }, [id]);
  if (!clip) return <li className="card h-80 animate-pulse p-5 text-sm text-bad">{error}</li>;
  const review = (skip: boolean) => api(`/v1/clips/${id}/review`, { method: "POST", json: { skip } });
  const done = (posts: Post[]) => onNote({
    text: (posts[0].due_at ?? 0) <= Date.now() / 1000 + 5 ? t("psSending") : t("psApproved").replace("{t}", when(posts[0].due_at!, lang)),
    undo: () => Promise.all(posts.map((p) => api(`/v1/posts/${p.id}`, { method: "DELETE" }))),
  });
  return (
    <li className="card flex flex-col gap-5 p-4 sm:flex-row sm:p-5">
      <Player clip={clip} className="mx-auto w-full max-w-60 shrink-0 self-start sm:mx-0 sm:w-52" />
      <div className="min-w-0 flex-1 space-y-4">
        <div>
          <div className="flex items-start gap-3"><ScoreBadge clip={clip} /><h2 className="min-w-0 font-bold leading-snug">{clip.meta.title}</h2></div>
          <p className="mt-1.5 text-xs text-mute"><button className="hover:text-ink hover:underline" onClick={() => go(`/jobs/${clip.job_id}`)}>{project}</button> · {clip.out_duration_s.toFixed(0)}s
            {item.lift !== null && <span className={item.lift >= 1.15 ? "text-good" : ""}> · {t(("rn_" + item.length) as TKey)}: {t("psLift").replace("{x}", item.lift.toFixed(1))}</span>}</p>
        </div>
        <PlanForm clip={clip} lang={lang} accounts={data.accounts} settings={data.settings} next={data.next[0]} onDone={done} extra={<>
          <button type="button" className="btn" onClick={() => go(`/studio/${id}`)}>{t("psOpenEditor")}</button>
          <button type="button" className="btn btn-ghost" onClick={async () => { try { await review(true); onNote({ text: t("psSkipped"), undo: () => review(false) }); } catch (e) { setError((e as Error).message); } }}>{t("psSkip")}</button>
        </>} />
        {error && <p role="alert" className="text-sm text-bad">{error}</p>}
      </div>
    </li>
  );
}

function PlannedRow({ p, lang, onChange }: { p: Post; lang: Lang; onChange: () => void }) {
  const t = useT();
  const [edit, setEdit] = useState<{ at: string; title: string; caption: string } | null>(null);
  const [error, setError] = useState("");
  const act = async (init: Parameters<typeof api>[1]) => {
    setError("");
    try { await api(`/v1/posts/${p.id}`, init); setEdit(null); } catch (e) { setError((e as Error).message); }
    onChange();
  };
  const open = ["scheduled", "missed", "failed"].includes(p.status);
  return (
    <li className="border-t border-line py-4 first:border-t-0">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={`${API}/v1/clips/${p.clip_id}/thumb.jpg`} alt="" className="h-20 w-[45px] shrink-0 rounded-md bg-panel2 object-cover" />
        <div className="min-w-0 flex-1 basis-48">
          <p className="text-sm font-bold tabular-nums">{when(p.due_at!, lang)}</p>
          <button className="block max-w-full truncate text-left text-sm hover:underline" onClick={() => go(`/clips/${p.clip_id}`)}>{p.title || "—"}</button>
          <p className="text-xs text-mute">{platformName(p.platform)} · <PostState p={p} /></p>
        </div>
        {open && (
          <div className="flex flex-wrap gap-2">
            {p.status !== "scheduled" && <button className="btn" onClick={() => act({ method: "PATCH", json: {} })}>{t("psNewTime")}</button>}
            <button className="btn" onClick={() => window.confirm(t("psNowQ").replace("{name}", p.title || platformName(p.platform))) && act({ method: "PATCH", json: { now: true } })}>{t("psNow")}</button>
            <button className="btn" aria-expanded={!!edit} onClick={() => setEdit(edit ? null : { at: toLocal(Math.max(p.due_at!, Date.now() / 1000 + 900)), title: p.title ?? "", caption: p.caption ?? "" })}>{t("psChange")}</button>
          </div>
        )}
        {p.status === "handed" && p.url && <a className="btn" href={p.url} target="_blank" rel="noreferrer">{t("openPost")}</a>}
      </div>
      {(error || p.error) && <p role="status" className={`mt-2 text-sm ${error || p.status === "failed" ? "text-bad" : "text-mute"}`}>{error || p.error}</p>}
      {edit && (
        <div className="mt-3 space-y-3 rounded-xl border border-line bg-bg p-4">
          <label className="block"><span className="label">{t("psWhen")}</span>
            <input type="datetime-local" className="field mt-1 max-w-60 [color-scheme:dark]" value={edit.at} min={toLocal(Date.now() / 1000)} onChange={(e) => setEdit({ ...edit, at: e.target.value })} /></label>
          {p.platform === "youtube" && <label className="block"><span className="label">{t("postTitle")}</span>
            <input className="field mt-1" maxLength={100} value={edit.title} onChange={(e) => setEdit({ ...edit, title: e.target.value })} /></label>}
          {p.platform !== "tiktok" && <label className="block"><span className="label">{t("postCaption")}</span>
            <textarea className="field mt-1 min-h-20" maxLength={2200} value={edit.caption} onChange={(e) => setEdit({ ...edit, caption: e.target.value })} /></label>}
          <div className="flex flex-wrap items-center gap-2">
            <button className="btn btn-primary" disabled={!edit.at || (p.platform === "youtube" && !edit.title.trim())}
              onClick={() => act({ method: "PATCH", json: { at: fromLocal(edit.at), title: edit.title, caption: edit.caption } })}>{t("psSave")}</button>
            <button className="btn btn-ghost" onClick={() => setEdit(null)}>{t("psClose")}</button>
            <button className="link ml-auto hover:!text-bad" onClick={() => window.confirm(t("psCancelQ")) && act({ method: "DELETE" })}>{t("psCancel")}</button>
          </div>
        </div>
      )}
    </li>
  );
}

function Times({ data, lang, onSaved }: { data: Posting; lang: Lang; onSaved: () => void }) {
  const t = useT();
  const s = data.settings;
  const [time, setTime] = useState("");
  const [error, setError] = useState("");
  const save = async (kv: Partial<PostSettings>) => {
    setError("");
    try { await api("/v1/posting/settings", { method: "PUT", json: kv }); } catch (e) { setError((e as Error).message); }
    onSaved();
  };
  const flip = <T,>(list: T[], v: T) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  const day = (d: number) => new Date(2024, 0, 1 + d).toLocaleDateString(lang === "el" ? "el-GR" : "en-GB", { weekday: "short" });      // 1 Jan 2024 was a Monday
  const on = PLATFORMS.filter((p) => data.accounts[p.id].connected);
  return (
    <section className="card space-y-5 p-5">
      <div><h2 className="font-bold">{t("psTimes")}</h2><p className="mt-1 text-xs text-mute">{t("psTimesHint")}</p></div>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label={t("psTimes")}>
        {[0, 1, 2, 3, 4, 5, 6].map((d) => (
          <button key={d} type="button" aria-pressed={s.days.includes(d)} onClick={() => save({ days: flip(s.days, d) })} className={`btn min-w-13 px-2.5 text-sm ${s.days.includes(d) ? "border-accent text-accent" : "text-mute"}`}>{day(d)}</button>
        ))}
      </div>
      <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (time) { save({ times: [...s.times, time] }); setTime(""); } }}>
        {s.times.map((x) => (
          <span key={x} className="inline-flex items-center gap-1 rounded-lg border border-line bg-bg py-1.5 pl-3 pr-1.5 text-sm font-semibold tabular-nums">{x}
            <button type="button" aria-label={t("psRemoveTime").replace("{t}", x)} className="rounded px-1.5 text-mute hover:text-bad" onClick={() => save({ times: flip(s.times, x) })}>×</button></span>
        ))}
        <input type="time" aria-label={t("psAddTime")} className="field w-auto [color-scheme:dark]" value={time} onChange={(e) => setTime(e.target.value)} />
        <button className="btn" disabled={!time}>{t("psAddTime")}</button>
      </form>
      {on.length > 0 && (
        <div>
          <div className="label mb-1.5">{t("psDefaults")}</div>
          <div className="flex flex-wrap items-center gap-2">
            {on.map((p) => <button key={p.id} type="button" aria-pressed={s.platforms.includes(p.id)} onClick={() => save({ platforms: flip(s.platforms, p.id) })}
              className={`btn text-sm ${s.platforms.includes(p.id) ? "border-accent text-accent" : "text-mute"}`}>{p.name}</button>)}
            {data.accounts.youtube.connected && <select className="field w-auto" aria-label={t("privacy")} value={s.privacy} onChange={(e) => save({ privacy: e.target.value })}>
              <option value="public">{t("public")}</option><option value="unlisted">{t("unlisted")}</option><option value="private">{t("private_")}</option></select>}
          </div>
        </div>
      )}
      <Check checked={s.yt_early} onChange={(v) => save({ yt_early: v })} title={t("psEarly")} hint={t("psEarlyHint")} />
      {data.can_awake && <Check checked={data.awake} title={t("chAwake")} hint={t("psAwakeHint")}
        onChange={async (v) => { try { await api("/v1/keep-awake", { method: "POST", json: { on: v } }); } catch (e) { setError((e as Error).message); } onSaved(); }} />}
      <p className="text-xs text-mute">{t("psOn")}</p>
      {error && <p role="alert" className="text-sm text-bad">{error}</p>}
    </section>
  );
}

export default function Posts({ lang, tab: first }: { lang: Lang; tab?: string }) {
  const t = useT();
  const [tab, setTab] = useState<Tab>(first === "planned" || first === "results" ? first : "waiting");
  const [data, setData] = useState<Posting | null>(null);
  const [from, setFrom] = useState<"channels" | "all" | null>(null);
  const [show, setShow] = useState(5);
  const [note, setNote] = useState<Note>(null);
  const [error, setError] = useState("");
  const load = useCallback(() => api<Posting>(`/v1/posting?channels_only=${from === "channels"}`).then((d) => {
    setData(d); setError("");
    if (from === null) setFrom(d.waiting.channels > 0 ? "channels" : "all");
  }).catch((e) => setError(e.message)), [from]);
  useEffect(() => {
    load();
    const id = setInterval(() => { if (!document.hidden) load(); }, 4000);
    return () => clearInterval(id);
  }, [load]);
  useEffect(() => {
    if (!note) return;
    const id = setTimeout(() => setNote(null), 10000);
    return () => clearTimeout(id);
  }, [note]);
  const connected = data && PLATFORMS.some((p) => data.accounts[p.id].connected);
  const count = from === "channels" ? data?.waiting.channels : data?.waiting.all;

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div><h1 className="text-2xl font-extrabold">{t("posts")}</h1><p className="mt-1 max-w-2xl text-sm text-mute">{t("psIntro")}</p></div>
      <Seg label={t("posts")} value={tab} onChange={setTab} options={[["waiting", `${t("psWaiting")}${count ? ` (${count})` : ""}`], ["planned", `${t("psPlanned")}${data?.planned.length ? ` (${data.planned.length})` : ""}`], ["results", t("psResults")]]} />
      {error && <p role="alert" className="rounded-lg border border-bad/40 bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}
      {data && !connected && tab !== "results" && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-panel px-4 py-3 text-sm"><span className="flex-1">{t("psNoAccounts")}</span>
          <button className="btn btn-primary" onClick={() => go("/settings?tab=accounts")}>{t("connect")}</button></div>
      )}
      {!data && !error && <div className="card h-60 animate-pulse" />}
      {data && tab === "waiting" && (
        <>
          {data.waiting.channels > 0 && from && <Seg label={t("psWaiting")} value={from} onChange={(v) => { setFrom(v); setShow(5); }} options={[["channels", t("psFromChannels")], ["all", t("psAllClips")]]} />}
          {data.waiting.clips.length === 0 ? <Empty title={t("psNoWaiting")} hint={t("psNoWaitingHint")} />
            : <ul className="space-y-4">{data.waiting.clips.slice(0, show).map((c) => <WaitingCard key={c.id} item={c} data={data} lang={lang} onNote={(n) => { setNote(n); load(); }} />)}</ul>}
          {data.waiting.clips.length > show && <button className="btn w-full" onClick={() => setShow(show + 5)}>{t("psMore")}</button>}
        </>
      )}
      {data && tab === "planned" && (
        <>
          {data.planned.length === 0 ? <Empty title={t("psNonePlanned")} hint={t("psNonePlannedHint")} />
            : <ul className="card px-5">{data.planned.map((p) => <PlannedRow key={p.id} p={p} lang={lang} onChange={load} />)}</ul>}
          <Times data={data} lang={lang} onSaved={load} />
        </>
      )}
      {tab === "results" && <Results lang={lang} />}
      {note && (
        <div role="status" className="fixed inset-x-4 bottom-5 z-40 mx-auto flex max-w-md items-center gap-3 rounded-xl border border-line bg-panel2 px-4 py-3 text-sm shadow-xl">
          <span className="flex-1">{note.text}</span>
          <button className="font-bold text-accent" onClick={async () => { try { await note.undo(); } catch (e) { setError((e as Error).message); } setNote(null); load(); }}>{t("undo")}</button>
        </div>
      )}
    </div>
  );
}
