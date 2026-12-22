"use client";
import { useState } from "react";
import { api, Clip, Post, PostSettings, SocialStatus } from "@/lib/api";
import { Lang, useT } from "@/lib/i18n";
import { go } from "./App";
import { Seg } from "./NewProject";
import { PLATFORMS } from "./Post";

export const when = (ts: number, lang: Lang) =>
  new Date(ts * 1000).toLocaleString(lang === "el" ? "el-GR" : "en-GB", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

/** Value of a datetime-local input, in local time. */
export const toLocal = (ts: number) => { const d = new Date(ts * 1000); return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16); };
export const fromLocal = (v: string) => new Date(v).getTime() / 1000;

/** Approve a clip: where, with which words, and when. */
export default function PlanForm({ clip, lang, accounts, settings, next, onDone, extra }: {
  clip: Clip; lang: Lang; accounts: SocialStatus; settings: PostSettings; next?: number; onDone: (posts: Post[]) => void; extra?: React.ReactNode;
}) {
  const t = useT();
  const on = PLATFORMS.filter((p) => accounts[p.id].connected);
  const [platforms, setPlatforms] = useState<string[]>(() => {
    const usual = settings.platforms.filter((p) => on.some((x) => x.id === p));
    return usual.length ? usual : on.length === 1 ? [on[0].id] : [];
  });
  const [title, setTitle] = useState((clip.meta.title ?? "").slice(0, 100));
  const [caption, setCaption] = useState([clip.meta.hook_line, (clip.meta.hashtags ?? []).join(" ")].filter(Boolean).join("\n\n"));
  const [privacy, setPrivacy] = useState(settings.privacy);
  const [mode, setMode] = useState<"next" | "pick" | "now">("next");
  const [at, setAt] = useState(() => toLocal(next ?? Date.now() / 1000 + 3600));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (!on.length) return (
    <div className="space-y-3">
      <button type="button" className="btn w-full text-sm" onClick={() => go("/settings?tab=accounts")}>{t("connectFirst")} →</button>
      {extra && <div className="flex flex-wrap gap-2">{extra}</div>}
    </div>
  );

  const send = async () => {
    if (mode === "now" && !window.confirm(t("psNowQ").replace("{name}", title))) return;
    setBusy(true); setError("");
    try {
      onDone(await api<Post[]>("/v1/posting/plan", { method: "POST", json: { clip_id: clip.id, platforms, title, caption, privacy,
        at: mode === "pick" ? fromLocal(at) : null, now: mode === "now" } }));
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const words = platforms.some((p) => p !== "tiktok");

  return (
    <div className="space-y-4">
      <div>
        <div className="label mb-1.5">{t("psWhere")}</div>
        <div className="flex flex-wrap gap-2" role="group" aria-label={t("psWhere")}>
          {on.map((p) => (
            <button key={p.id} type="button" aria-pressed={platforms.includes(p.id)} className={`btn text-sm ${platforms.includes(p.id) ? "border-accent text-accent" : "text-mute"}`}
              onClick={() => setPlatforms((x) => (x.includes(p.id) ? x.filter((y) => y !== p.id) : [...x, p.id]))}>{p.name}</button>
          ))}
        </div>
        {platforms.includes("tiktok") && <p className="mt-1.5 text-xs text-mute">{t("ttNote")}</p>}
      </div>
      {platforms.includes("youtube") && (
        <div className="grid gap-3 sm:grid-cols-[1fr_auto]">
          <label className="block"><span className="label">{t("postTitle")}</span>
            <input className="field mt-1" maxLength={100} value={title} onChange={(e) => setTitle(e.target.value)} /></label>
          <label className="block"><span className="label">{t("privacy")}</span>
            <select className="field mt-1" value={privacy} onChange={(e) => setPrivacy(e.target.value)}>
              <option value="public">{t("public")}</option><option value="unlisted">{t("unlisted")}</option><option value="private">{t("private_")}</option>
            </select></label>
        </div>
      )}
      {words && (
        <label className="block"><span className="label">{t("postCaption")}</span>
          <textarea className="field mt-1 min-h-20" maxLength={2200} value={caption} onChange={(e) => setCaption(e.target.value)} /></label>
      )}
      <div>
        <div className="label mb-1.5">{t("psWhen")}</div>
        <Seg label={t("psWhen")} value={mode} onChange={setMode} options={[["next", t("psNext")], ["pick", t("psPick")], ["now", t("psAtOnce")]]} />
        {mode === "next" && next && <p className="mt-1.5 text-sm">{when(next, lang)}</p>}
        {mode === "pick" && <input type="datetime-local" aria-label={t("psPick")} className="field mt-2 max-w-60 [color-scheme:dark]" value={at} min={toLocal(Date.now() / 1000)} onChange={(e) => setAt(e.target.value)} />}
      </div>
      {error && <p role="alert" className="text-sm text-bad">{error}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="btn btn-primary" disabled={busy || !platforms.length || (mode === "pick" && !at)} onClick={send}>{t(mode === "now" ? "psNow" : "psApprove")}</button>
        {extra}
      </div>
    </div>
  );
}
