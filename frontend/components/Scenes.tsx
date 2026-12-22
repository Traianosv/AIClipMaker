"use client";
import { useEffect, useState } from "react";
import { API, api, fmtTime, Scene } from "@/lib/api";
import { useT } from "@/lib/i18n";

/** The scenes of a video made from a script. Any of them can get other footage. */
export default function Scenes({ jobId, onChange }: { jobId: string; onChange: () => void }) {
  const t = useT();
  const [scenes, setScenes] = useState<Scene[]>([]);
  const [words, setWords] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState<number | null>(null);
  const [error, setError] = useState<{ n: number; text: string } | null>(null);
  useEffect(() => { api<Scene[]>(`/v1/jobs/${jobId}/scenes`).then(setScenes).catch(() => {}); }, [jobId]);

  const swap = async (s: Scene) => {
    setBusy(s.n); setError(null);
    const typed = words[s.n]?.trim();
    try {
      setScenes(await api<Scene[]>(`/v1/jobs/${jobId}/scenes/${s.n}`, { method: "POST", json: { query: typed && typed !== s.query ? typed : null } }));
      setWords((w) => { const n = { ...w }; delete n[s.n]; return n; });
      onChange();
    } catch (e) { setError({ n: s.n, text: (e as Error).message }); } finally { setBusy(null); }
  };

  if (!scenes.length) return null;
  return (
    <section className="card min-w-0 p-4 sm:p-5">
      <h2 className="font-bold">{t("scScenes")}</h2>
      <p className="mt-0.5 text-sm text-mute">{t("scScenesHint")}</p>
      <ol className="mt-4 divide-y divide-line">
        {scenes.map((s) => (
          <li key={s.n} className="flex gap-3 py-3 first:pt-0 last:pb-0">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={`${API}/v1/jobs/${jobId}/scenes/${s.n}.jpg?v=${s.v}`} alt="" className={`aspect-[9/16] w-16 shrink-0 self-start rounded-lg bg-bg object-cover ${busy === s.n ? "animate-pulse opacity-50" : ""}`} />
            <div className="min-w-0 flex-1">
              <p className="text-sm"><span className="mr-2 text-xs tabular-nums text-mute">{fmtTime(s.start)}</span>{s.text}</p>
              <form className="mt-2 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); if (busy === null) swap(s); }}>
                <input className="field min-w-32 flex-1 py-1.5" aria-label={`${t("scQuery")} ${s.n + 1}`} maxLength={80} value={words[s.n] ?? s.query} onChange={(e) => setWords((w) => ({ ...w, [s.n]: e.target.value }))} />
                <button className="btn py-1.5 text-xs" disabled={busy !== null}>{t(busy === s.n ? "scSwapping" : words[s.n]?.trim() && words[s.n].trim() !== s.query ? "scSearch" : "scSwap")}</button>
              </form>
              {error?.n === s.n && <p role="alert" className="mt-1.5 text-xs text-bad">{error.text}</p>}
              {s.video?.url ? <a className="mt-1.5 inline-block text-xs text-mute hover:text-ink hover:underline" href={s.video.url} target="_blank" rel="noreferrer">{t("brBy")} {s.video.by} · Pexels</a>
                : <p className="mt-1.5 text-xs text-warn">{t("scNone")}</p>}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}
