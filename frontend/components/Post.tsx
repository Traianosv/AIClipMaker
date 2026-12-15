"use client";
import { useCallback, useEffect, useState } from "react";
import { api, Clip, Post, SocialStatus } from "@/lib/api";
import { TKey, useT } from "@/lib/i18n";
import { go } from "./App";

export const PLATFORMS: { id: keyof SocialStatus; name: string; note: TKey }[] = [
  { id: "youtube", name: "YouTube Shorts", note: "ytNote" },
  { id: "tiktok", name: "TikTok", note: "ttNote" },
  { id: "instagram", name: "Instagram Reels", note: "igNote" },
];

/** Post the clip's latest export to a connected account, and list earlier posts. */
export default function PostPanel({ clip }: { clip: Clip }) {
  const t = useT();
  const [social, setSocial] = useState<SocialStatus | null>(null);
  const [posts, setPosts] = useState<Post[]>([]);
  const [platform, setPlatform] = useState<keyof SocialStatus | null>(null);
  const [title, setTitle] = useState(clip.meta.title ?? "");
  const [caption, setCaption] = useState([clip.meta.hook_line, (clip.meta.hashtags ?? []).join(" ")].filter(Boolean).join("\n\n"));
  const [privacy, setPrivacy] = useState("private");
  const [error, setError] = useState("");
  const render = clip.renders.find((r) => r.status === "done");

  const loadPosts = useCallback(() => { api<Post[]>(`/v1/clips/${clip.id}/posts`).then(setPosts).catch(() => {}); }, [clip.id]);
  useEffect(() => { api<SocialStatus>("/v1/social").then(setSocial).catch(() => {}); loadPosts(); }, [loadPosts]);
  const busy = posts.some((p) => p.status === "uploading");
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(loadPosts, 1500);
    return () => clearInterval(timer);
  }, [busy, loadPosts]);

  const connected = PLATFORMS.filter((p) => social?.[p.id].connected);
  const send = async () => {
    if (!render || !platform) return;
    setError("");
    try {
      await api(`/v1/renders/${render.id}/post`, { method: "POST", json: { platform, title, caption, privacy } });
      setPlatform(null);
      loadPosts();
    } catch (e) { setError((e as Error).message); }
  };

  return (
    <section className="card space-y-3 p-4" aria-label={t("post")}>
      <h2 className="label">{t("postTo")}</h2>
      {!social ? null : connected.length === 0 ? (
        <button className="btn w-full text-sm" onClick={() => go("/settings")}>{t("connectFirst")} →</button>
      ) : (
        <div className="flex flex-wrap gap-2">
          {connected.map((p) => (
            <button key={p.id} className={`btn text-sm ${platform === p.id ? "btn-primary" : ""}`} disabled={!render}
              onClick={() => setPlatform(platform === p.id ? null : p.id)}>{p.name}</button>
          ))}
        </div>
      )}
      {social && connected.length > 0 && !render && <p className="text-xs text-mute">{t("postNeedsExport")}</p>}
      {platform && render && (
        <div className="space-y-2.5 rounded-xl border border-line bg-bg p-3">
          {platform === "youtube" && (
            <label className="block"><span className="label">{t("postTitle")}</span>
              <input className="field mt-1" maxLength={100} value={title} onChange={(e) => setTitle(e.target.value)} /></label>
          )}
          {platform !== "tiktok" && (
            <label className="block"><span className="label">{t("postCaption")}</span>
              <textarea className="field mt-1 min-h-20" value={caption} onChange={(e) => setCaption(e.target.value)} /></label>
          )}
          {platform === "youtube" && (
            <label className="block"><span className="label">{t("privacy")}</span>
              <select className="field mt-1" value={privacy} onChange={(e) => setPrivacy(e.target.value)}>
                <option value="private">{t("private_")}</option>
                <option value="unlisted">{t("unlisted")}</option>
                <option value="public">{t("public")}</option>
              </select></label>
          )}
          <p className="text-xs text-mute">{t(PLATFORMS.find((p) => p.id === platform)!.note)}</p>
          <button className="btn btn-primary w-full" onClick={send}>{t("post")}</button>
        </div>
      )}
      {error && <p role="alert" className="text-xs text-bad">{error}</p>}
      {posts.length > 0 && (
        <ul className="space-y-1.5 text-xs">
          {posts.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span className="font-semibold">{PLATFORMS.find((x) => x.id === p.platform)?.name ?? p.platform}</span>
              {p.status === "uploading" ? <span className="text-accent">{t("posting")} {Math.round(p.progress * 100)}%</span>
                : p.status === "done" ? <span className="text-good">✓ {t("posted")}</span>
                : <span className="text-bad">{t("failed")}</span>}
              {p.url && <a className="text-accent underline" href={p.url} target="_blank" rel="noreferrer">{t("openPost")}</a>}
              {p.error && <span className={`w-full ${p.status === "failed" ? "text-bad" : "text-mute"}`}>{p.error}</span>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
