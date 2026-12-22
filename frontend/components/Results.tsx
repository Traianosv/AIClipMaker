"use client";
import { useEffect, useRef, useState } from "react";
import { api, Stats } from "@/lib/api";
import { Lang, TKey, useT } from "@/lib/i18n";
import { go } from "./App";
import { STYLE_OPTIONS } from "./NewProject";
import { when } from "./PlanForm";
import { platformName } from "./Post";

const num = (n: number, lang: Lang) => new Intl.NumberFormat(lang, { notation: n >= 10000 ? "compact" : "standard", maximumFractionDigits: 1 }).format(n);

/** Total views per day: one line, exact numbers on hover. */
function Trend({ data, lang }: { data: Stats["trend"]; lang: Lang }) {
  const t = useT();
  const box = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(600);
  const [i, setI] = useState<number | null>(null);
  useEffect(() => {
    if (!box.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(200, e.contentRect.width)));
    ro.observe(box.current);
    return () => ro.disconnect();
  }, []);
  const H = 150, L = 44, B = 20, T = 10, R = 12;
  const raw = Math.max(1, ...data.map((d) => d.views));
  const mag = 10 ** Math.floor(Math.log10(raw));
  const max = Math.max(2, ([1, 2, 5, 10].find((m) => m * mag >= raw) ?? 10) * mag);
  const x = (k: number) => L + (k / Math.max(1, data.length - 1)) * (w - L - R);
  const y = (v: number) => T + (1 - v / max) * (H - T - B);
  const day = (s: string) => new Date(s + "T12:00").toLocaleDateString(lang === "el" ? "el-GR" : "en-GB", { day: "numeric", month: "short" });
  const hit = i === null ? null : data[i];
  return (
    <div ref={box} className="relative" onPointerMove={(e) => { const r = e.currentTarget.getBoundingClientRect(); setI(Math.min(data.length - 1, Math.max(0, Math.round(((e.clientX - r.left - L) / (w - L - R)) * (data.length - 1))))); }}
      onPointerLeave={() => setI(null)}>
      <svg width={w} height={H} role="img" aria-label={`${t("rsTrend")}: ${num(data[data.length - 1].views, lang)}`} className="block text-mute">
        {[0, max / 2, max].map((v) => (
          <g key={v}><line x1={L} x2={w - R} y1={y(v)} y2={y(v)} stroke="var(--color-line)" /><text x={L - 8} y={y(v) + 4} textAnchor="end" fontSize="11" fill="currentColor">{num(v, lang)}</text></g>
        ))}
        <text x={L} y={H - 4} fontSize="11" fill="currentColor">{day(data[0].day)}</text>
        <text x={w - R} y={H - 4} fontSize="11" textAnchor="end" fill="currentColor">{day(data[data.length - 1].day)}</text>
        {hit && <line x1={x(i!)} x2={x(i!)} y1={T} y2={H - B} stroke="var(--color-mute)" />}
        <polyline points={data.map((d, k) => `${x(k)},${y(d.views)}`).join(" ")} fill="none" stroke="var(--color-accent)" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
        <circle cx={x(i ?? data.length - 1)} cy={y((hit ?? data[data.length - 1]).views)} r="4" fill="var(--color-accent)" stroke="var(--color-panel)" strokeWidth="2" />
      </svg>
      {hit && <div className="pointer-events-none absolute top-0 rounded-lg border border-line bg-panel2 px-2.5 py-1.5 text-xs shadow-xl" style={x(i!) > w / 2 ? { right: w - x(i!) + 10 } : { left: x(i!) + 10 }}>
        <span className="block font-bold tabular-nums">{num(hit.views, lang)}</span><span className="text-mute">{day(hit.day)}</span></div>}
    </div>
  );
}

function Compare({ c }: { c: Stats["compare"] }) {
  const t = useT();
  const kinds = Object.keys(c.groups);
  const name = (kind: string, n: string) => (kind === "style" ? STYLE_OPTIONS.find(([v]) => v === n)?.[1] ?? n : t(("rn_" + n) as TKey));
  return (
    <section className="card p-5">
      <h2 className="font-bold">{t("rsCompare")}</h2>
      {c.measured < c.needed ? <p className="mt-1 text-sm text-mute">{t("rsNeed").replace("{n}", String(c.needed)).replace("{m}", String(c.measured))}</p> : (
        <>
          {c.score_match !== null && <p className="mt-1 text-sm">{t(c.score_match >= 0.3 ? "rsMatchGood" : c.score_match <= -0.3 ? "rsMatchBad" : "rsMatchNone")}</p>}
          <p className="mt-1 text-xs text-mute">{t(kinds.length ? "rsCompareHint" : "rsNoDiff")}</p>
          <div className="mt-4 grid gap-x-10 gap-y-6 sm:grid-cols-2">
            {kinds.map((kind) => {
              const top = Math.max(1, ...c.groups[kind].map((g) => g.lift));
              return (
                <div key={kind}>
                  <h3 className="label mb-2">{t(("rg_" + kind) as TKey)}</h3>
                  <ul className="space-y-2">
                    {c.groups[kind].map((g) => (
                      <li key={g.name} title={`${name(kind, g.name)}: ×${g.lift}`}>
                        <div className="flex justify-between gap-2 text-xs"><span>{name(kind, g.name)} <span className="text-mute">({g.n})</span></span><span className="font-semibold tabular-nums">×{g.lift.toFixed(1)}</span></div>
                        <div className="mt-1 h-1.5"><div className="h-full rounded-r bg-accent" style={{ width: `${Math.max(1, (100 * g.lift) / top)}%` }} /></div>
                      </li>
                    ))}
                  </ul>
                </div>
              );
            })}
          </div>
        </>
      )}
    </section>
  );
}

export default function Results({ lang }: { lang: Lang }) {
  const t = useT();
  const [s, setS] = useState<Stats | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => { api<Stats>("/v1/stats").then(setS).catch((e) => setError(e.message)); }, []);
  const refresh = async () => {
    setBusy(true); setError("");
    try { const d = await api<Stats>("/v1/stats/refresh", { method: "POST" }); setS(d); setError((d.problems ?? []).join(" ")); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  if (!s) return error ? <p role="alert" className="text-sm text-bad">{error}</p> : <div className="card h-40 animate-pulse" />;
  if (!s.posts.length) return <div className="rounded-2xl border border-dashed border-line px-4 py-12 text-center"><p className="font-semibold">{t("rsNone")}</p><p className="mt-1 text-sm text-mute">{t("rsNoneHint")}</p></div>;
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <p className="flex-1 text-xs text-mute">{s.checked_at ? t("rsChecked").replace("{t}", when(s.checked_at, lang)) : ""}</p>
        <button className="btn" onClick={refresh} disabled={busy}>{t(busy ? "rsRefreshing" : "rsRefresh")}</button>
      </div>
      {error && <p role="alert" className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-sm text-warn">{error}</p>}
      <section className="card p-5">
        <dl className="flex flex-wrap gap-x-10 gap-y-4">
          {([["views", "rsViews"], ["likes", "rsLikes"], ["comments", "rsComments"], ["posts", "rsPosts"]] as const).map(([k, label]) => (
            <div key={k}><dt className="text-xs text-mute">{t(label)}</dt><dd className="text-2xl font-extrabold">{num(s.totals[k], lang)}</dd></div>
          ))}
        </dl>
        {s.trend.length > 1 && <div className="mt-6"><h2 className="mb-2 text-xs font-semibold text-mute">{t("rsTrend")}</h2><Trend data={s.trend} lang={lang} /></div>}
      </section>
      <Compare c={s.compare} />
      <section className="card overflow-x-auto">
        <table className="w-full min-w-[640px] text-sm">
          <thead><tr className="text-left text-xs text-mute">
            <th className="py-3 pl-5 font-semibold">{t("rsClip")}</th><th className="px-3 font-semibold">{t("rsDate")}</th><th className="px-3 text-right font-semibold">{t("rsScore")}</th>
            <th className="px-3 text-right font-semibold">{t("rsViews")}</th><th className="px-3 text-right font-semibold">{t("rsLikes")}</th><th className="px-3 pr-5 text-right font-semibold">{t("rsComments")}</th></tr></thead>
          <tbody>
            {s.posts.map((p) => {
              const none = p.platform === "tiktok" ? t("rsDraft") : p.stats_at == null ? t("rsWait") : null;
              return (
                <tr key={p.id} className="border-t border-line">
                  <td className="max-w-72 py-2.5 pl-5">
                    {p.url ? <a href={p.url} target="_blank" rel="noreferrer" className="block truncate font-medium hover:underline" title={p.title ?? ""}>{p.title || "—"}</a>
                      : p.has_clip ? <button className="block max-w-full truncate font-medium hover:underline" onClick={() => go(`/clips/${p.clip_id}`)}>{p.title || "—"}</button> : <span className="block truncate font-medium">{p.title || "—"}</span>}
                    <span className="block truncate text-xs text-mute">{platformName(p.platform)}{p.gone ? ` · ${t("rsGone")}` : ""}</span>
                  </td>
                  <td className="whitespace-nowrap px-3 text-xs text-mute">{when(p.published_at ?? p.due_at ?? 0, lang)}</td>
                  <td className="px-3 text-right tabular-nums">{p.meta?.score != null ? Math.round(p.meta.score) : "—"}</td>
                  {none ? <td colSpan={3} className="px-3 pr-5 text-right text-xs text-mute">{none}</td> : (
                    <><td className="px-3 text-right font-semibold tabular-nums">{p.views?.toLocaleString(lang) ?? "—"}</td><td className="px-3 text-right tabular-nums">{p.likes?.toLocaleString(lang) ?? "—"}</td>
                      <td className="px-3 pr-5 text-right tabular-nums">{p.comments?.toLocaleString(lang) ?? "—"}</td></>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>
    </div>
  );
}
