"use client";
import { useState } from "react";
import { api, fmtBytes, Job } from "@/lib/api";
import { TKey, useT } from "@/lib/i18n";

const clock = (s: number) => `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(Math.floor(s) % 60).padStart(2, "0")}`;
const BLOCK_S = 600;      // the backend looks at the stream every 10 minutes (runner.LIVE_BLOCK_S)

/** Shown instead of the progress list while a live stream is being watched. */
export default function LivePanel({ job, clips, onChange }: { job: Job; clips: number; onChange: (j: Job) => void }) {
  const t = useT();
  const [asked, setAsked] = useState(false);
  const [error, setError] = useState("");
  const s = job.stage_list[0];
  const recorded = s?.recorded ?? 0, analysed = s?.analysed ?? 0, behind = s?.behind ?? 0;
  const total = Math.max(1, recorded + behind);
  const stopping = asked || !!s?.stopping;
  const state = s?.state ?? "opening";
  const wait = Math.max(1, Math.ceil((BLOCK_S - (recorded - analysed)) / 60));
  const text = state === "recording" && !stopping
    ? behind > 60 ? t("live_catching") : t("live_next").replace("{n}", String(wait))
    : stopping && state === "recording" ? t("live_finishing") : t(("live_" + state) as TKey);
  const big = "text-2xl font-extrabold tabular-nums sm:text-3xl";

  return (
    <section className="card p-5" aria-live="off">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <span className={`inline-flex shrink-0 items-center gap-2 rounded-md px-2.5 py-1 text-xs font-extrabold tracking-wider ${stopping ? "bg-panel2 text-mute" : "bg-bad text-black"}`}>
            <span className={`h-2 w-2 rounded-full ${stopping ? "bg-mute" : "animate-pulse bg-black"}`} />LIVE
          </span>
          <p className="min-w-0 text-sm" role="status">{text}</p>
        </div>
        <button className="btn" disabled={stopping} onClick={async () => {
          setAsked(true); setError("");
          try { onChange(await api<Job>(`/v1/jobs/${job.id}/stop`, { method: "POST" })); } catch (e) { setAsked(false); setError((e as Error).message); }
        }}><span className="h-2.5 w-2.5 rounded-[2px] bg-bad" aria-hidden />{stopping ? t("live_stopping") : t("live_stop")}</button>
      </div>

      <dl className="mt-5 grid grid-cols-3 gap-3">
        <div><dt className="label">{t("live_recorded")}</dt><dd className={big}>{clock(recorded)}</dd></div>
        <div><dt className="label">{t("live_analysed")}</dt><dd className={big}>{clock(analysed)}</dd></div>
        <div><dt className="label">{t("live_clips")}</dt><dd className={`${big} text-accent`}>{clips}</dd></div>
      </dl>

      <div className="relative mt-4 h-2 overflow-hidden rounded-full bg-panel2" aria-hidden>
        <div className="absolute inset-y-0 left-0 bg-white/20 transition-[width] duration-1000" style={{ width: `${(100 * recorded) / total}%` }} />
        <div className="absolute inset-y-0 left-0 bg-accent transition-[width] duration-1000" style={{ width: `${(100 * analysed) / total}%` }} />
      </div>

      <div className="mt-3 space-y-1 text-xs text-mute">
        <p>{stopping ? t("live_stopHint") : t("live_hint")}</p>
        {s?.no_past && <p className="text-warn">▲ {t("live_noPast")}</p>}
        {!!s?.bytes && <p className="tabular-nums">{t("live_space").replace("{a}", fmtBytes(s.bytes)).replace("{b}", fmtBytes(s.disk_free ?? 0))}</p>}
        {s?.note && <p className="truncate text-accent/80">↳ {s.note}</p>}
      </div>
      {error && <p role="alert" className="mt-3 text-sm text-bad">{error}</p>}
    </section>
  );
}
