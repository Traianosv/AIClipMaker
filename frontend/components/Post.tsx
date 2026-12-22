"use client";
import { useCallback, useEffect, useState } from "react";
import { api, Clip, Post, Posting, SocialStatus } from "@/lib/api";
import { Lang, TKey, useT } from "@/lib/i18n";
import { go } from "./App";
import PlanForm, { when } from "./PlanForm";

export const PLATFORMS: { id: keyof SocialStatus; name: string; note: TKey }[] = [
  { id: "youtube", name: "YouTube Shorts", note: "ytNote" },
  { id: "tiktok", name: "TikTok", note: "ttNote" },
  { id: "instagram", name: "Instagram Reels", note: "igNote" },
];
export const platformName = (id: string) => PLATFORMS.find((p) => p.id === id)?.name ?? id;

export function PostState({ p }: { p: Post }) {
  const t = useT();
  const exporting = p.status === "scheduled" && (p.render_status === "queued" || p.render_status === "rendering");
  const tone = p.status === "done" || p.status === "handed" ? "text-good" : p.status === "failed" || p.status === "missed" ? "text-bad" : exporting || p.status === "uploading" ? "text-accent" : "text-mute";
  return <span className={`font-semibold tabular-nums ${tone}`}>{p.status === "done" ? "✓ " : ""}{t(exporting ? "ps_preparing" : ("ps_" + p.status) as TKey)}
    {p.status === "uploading" ? ` ${Math.round(p.progress * 100)}%` : exporting ? ` ${Math.round((p.render_progress ?? 0) * 100)}%` : ""}</span>;
}

/** Post or schedule this clip, and list where it already went. */
export default function PostPanel({ clip, lang }: { clip: Clip; lang: Lang }) {
  const t = useT();
  const [info, setInfo] = useState<Posting | null>(null);
  const [posts, setPosts] = useState<Post[]>([]);
  const [open, setOpen] = useState(false);
  const load = useCallback(() => {
    api<Post[]>(`/v1/clips/${clip.id}/posts`).then(setPosts).catch(() => {});
    api<Posting>("/v1/posting").then(setInfo).catch(() => {});
  }, [clip.id]);
  useEffect(load, [load]);
  const busy = posts.some((p) => p.status === "uploading" || (p.status === "scheduled" && (p.due_at ?? 0) < Date.now() / 1000));
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(load, 2000);
    return () => clearInterval(timer);
  }, [busy, load]);

  return (
    <section className="card space-y-3 p-4" aria-label={t("post")}>
      <h2 className="label">{t("post")}</h2>
      {info && (open || !PLATFORMS.some((p) => info.accounts[p.id].connected)
        ? <PlanForm clip={clip} lang={lang} accounts={info.accounts} settings={info.settings} next={info.next[0]} onDone={() => { setOpen(false); load(); }}
            extra={open && <button type="button" className="btn btn-ghost" onClick={() => setOpen(false)}>{t("cancel")}</button>} />
        : <button type="button" className="btn w-full" onClick={() => setOpen(true)}>{t("psSchedule")}</button>)}
      {posts.length > 0 && (
        <ul className="space-y-1.5 text-xs">
          {posts.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span className="font-semibold">{platformName(p.platform)}</span><PostState p={p} />
              {p.due_at && p.status !== "done" && <span className="text-mute">{when(p.due_at, lang)}</span>}
              {p.url && <a className="text-accent underline" href={p.url} target="_blank" rel="noreferrer">{t("openPost")}</a>}
              {p.status === "done" && p.views != null && <span className="tabular-nums text-mute">{p.views.toLocaleString()} {t("rsViews").toLowerCase()}</span>}
              {p.error && <span className={`w-full ${p.status === "failed" ? "text-bad" : "text-mute"}`}>{p.error}</span>}
            </li>
          ))}
        </ul>
      )}
      {posts.some((p) => p.due_at && p.status !== "done") && <button type="button" className="link" onClick={() => go("/posts?tab=planned")}>{t("psPlanned")} →</button>}
    </section>
  );
}
