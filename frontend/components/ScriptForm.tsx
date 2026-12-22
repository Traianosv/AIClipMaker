"use client";
import { useEffect, useRef, useState } from "react";
import { API, api, Asset, Job, KeyInfo, upload, Voice } from "@/lib/api";
import { useT } from "@/lib/i18n";
import { go } from "./App";
import { Seg, STYLE_OPTIONS } from "./NewProject";

const MAX = 2600;
const isGreek = (s: string) => { const l = s.match(/\p{L}/gu) ?? []; return l.length > 0 && (s.match(/[\u0370-\u03ff\u1f00-\u1fff]/g) ?? []).length / l.length > 0.3; };

/** A video from a script: a voice reads it, stock footage and captions follow the words. */
export default function ScriptForm({ lang }: { lang: "en" | "el" }) {
  const t = useT();
  const [script, setScript] = useState("");
  const [topic, setTopic] = useState("");
  const [length, setLength] = useState(30);
  const [writing, setWriting] = useState(false);
  const [voices, setVoices] = useState<Voice[] | null>(null);
  const [picked, setPicked] = useState("");
  const [speed, setSpeed] = useState(1);
  const [style, setStyle] = useState("bold_pop");
  const [music, setMusic] = useState("");
  const [songs, setSongs] = useState<Asset[]>([]);
  const [pexels, setPexels] = useState(true);
  const [playing, setPlaying] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const player = useRef<HTMLAudioElement | null>(null);
  const file = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api<Voice[]>("/v1/voices").then(setVoices).catch((e) => setError(e.message));
    api<KeyInfo[]>("/v1/keys").then((d) => setPexels(!!d.find((k) => k.name === "PEXELS_API_KEY")?.set)).catch(() => {});
    api<{ assets: Asset[] }>("/v1/assets").then((d) => setSongs(d.assets.filter((a) => a.kind === "audio"))).catch(() => {});
    try {
      const s = JSON.parse(localStorage.getItem("scriptForm") ?? "{}");
      if (typeof s.script === "string") setScript(s.script);
      if (typeof s.voice === "string") setPicked(s.voice);
      if ([1, 1.15].includes(s.speed)) setSpeed(s.speed);
      if (STYLE_OPTIONS.some(([v]) => v === s.style)) setStyle(s.style);
    } catch {}
    return () => player.current?.pause();
  }, []);
  const keep = (text: string) => { try { localStorage.setItem("scriptForm", JSON.stringify({ script: text, voice: picked, speed, style })); } catch {} };

  const language = script.trim() ? (isGreek(script) ? "el" : "en") : lang;
  const fits = (voices ?? []).filter((v) => v.langs.includes(language));
  const voice = fits.find((v) => v.id === picked)?.id ?? fits[0]?.id ?? "";
  const words = script.trim() ? script.trim().split(/\s+/).length : 0;
  const secs = Math.round(words / 2.7 / speed);
  const song = songs.some((s) => s.id === music) ? music : "";

  const write = async () => {
    if (script.trim() && !window.confirm(t("scReplace"))) return;
    setWriting(true); setError("");
    try {
      const d = await api<{ script: string }>("/v1/scripts/draft", { method: "POST", json: { topic, seconds: length, language: isGreek(topic) ? "el" : lang } });
      setScript(d.script); keep(d.script);
    } catch (e) { setError((e as Error).message); } finally { setWriting(false); }
  };
  const listen = async (id: string) => {
    player.current?.pause();
    if (playing === id) { setPlaying(null); return; }
    setPlaying(id); setError("");
    try {
      // fetched first, so a problem (key, quota) can be shown in words
      const res = await fetch(`${API}/v1/voices/sample.wav?voice_id=${encodeURIComponent(id)}&lang=${language}`);
      if (!res.ok) throw new Error((await res.json()).detail);
      const url = URL.createObjectURL(await res.blob());
      const a = new Audio(url);
      player.current = a;
      a.onended = () => { setPlaying(null); URL.revokeObjectURL(url); };
      await a.play();
    } catch (e) { setPlaying(null); setError((e as Error).message); }
  };
  const addSong = async (f?: File) => {
    if (!f) return;
    setError("");
    try {
      const a = await upload<Asset>("/v1/assets", f);
      if (a.kind !== "audio") throw new Error(t("scMusicOnly"));
      setSongs((s) => [a, ...s]); setMusic(a.id);
    } catch (e) { setError((e as Error).message); }
  };
  const submit = async () => {
    setBusy(true); setError(""); keep(script);
    try {
      const job = await api<Job>("/v1/scripts", { method: "POST", json: { script, voice, speed, caption_style: style, music: song || null } });
      keep("");
      go(`/jobs/${job.id}`);
    } catch (e) { setError((e as Error).message); setBusy(false); }
  };

  const missing = !pexels ? "scNeedPexels" : voices && !fits.length ? "scNeedVoice" : null;
  return (
    <div>
      <p className="text-sm text-mute">{t("scIntro")}</p>

      <div className="mt-4 rounded-xl border border-line bg-bg p-3">
        <label className="label" htmlFor="sc-topic">{t("scTopic")}</label>
        <div className="mt-1.5 flex flex-wrap items-center gap-2">
          <input id="sc-topic" className="field min-w-48 flex-1" maxLength={300} placeholder={t("scTopicPh")} value={topic} onChange={(e) => setTopic(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && topic.trim().length > 2 && !writing) write(); }} />
          <Seg label={t("length")} value={length} onChange={setLength} options={[[30, "30 s"], [60, "60 s"], [90, "90 s"]]} />
          <button type="button" className="btn" disabled={writing || topic.trim().length < 3} onClick={write}>{t(writing ? "scWriting" : "scWrite")}</button>
        </div>
      </div>

      <label className="mt-4 block"><span className="label">{t("scScript")}</span>
        <textarea className="field mt-1.5 min-h-52 leading-relaxed" placeholder={t("scScriptPh")} value={script} disabled={writing}
          onChange={(e) => setScript(e.target.value)} onBlur={() => keep(script)} /></label>
      <p className={`mt-1 flex justify-between gap-3 text-xs tabular-nums ${script.length > MAX ? "text-bad" : "text-mute"}`}>
        <span>{words > 0 ? t("scLength").replace("{t}", `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`) : ""}</span><span>{script.length} / {MAX}</span>
      </p>

      <div className="mt-4">
        <div className="label mb-1.5">{t("scVoice")}</div>
        {voices === null ? <p className="text-sm text-mute">…</p> : (
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="group" aria-label={t("scVoice")}>
            {fits.map((v) => (
              <div key={v.id} className={`flex items-center rounded-xl border bg-bg ${voice === v.id ? "border-accent" : "border-line hover:border-mute"}`}>
                <button type="button" aria-pressed={voice === v.id} onClick={() => setPicked(v.id)} className="min-w-0 flex-1 py-2 pl-3 text-left">
                  <span className={`block truncate text-sm font-semibold ${voice === v.id ? "text-accent" : ""}`}>{v.name}</span>
                  <span className="block truncate text-xs text-mute">{v.engine === "mac" ? t("scMac") : t(v.gender === "f" ? "scFemale" : "scMale")}</span>
                </button>
                <button type="button" aria-label={`${t("scListen")}: ${v.name}`} title={t("scListen")} onClick={() => listen(v.id)} className="p-2.5 text-mute hover:text-ink">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden className={playing === v.id ? "animate-pulse text-accent" : ""}><path d={playing === v.id ? "M6 5h12v14H6z" : "M7 4l13 8-13 8z"} /></svg>
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="mt-5 grid gap-x-4 gap-y-5 sm:grid-cols-2">
        <div><div className="label mb-1.5">{t("style")}</div><Seg label={t("style")} value={style} onChange={setStyle} options={STYLE_OPTIONS} /></div>
        <div><div className="label mb-1.5">{t("scSpeed")}</div><Seg label={t("scSpeed")} value={speed} onChange={setSpeed} options={[[1, t("scNormal")], [1.15, t("scFaster")]]} /></div>
        <div className="sm:col-span-2"><label className="label mb-1.5 block" htmlFor="sc-music">{t("scMusic")}</label>
          <div className="flex gap-2">
            <select id="sc-music" className="field" value={song} onChange={(e) => setMusic(e.target.value)}>
              <option value="">{t("scNoMusic")}</option>{songs.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
            <button type="button" className="btn shrink-0" onClick={() => file.current?.click()}>{t("scUpload")}</button>
            <input ref={file} type="file" hidden accept="audio/*,.mp3,.wav,.m4a,.aac,.ogg,.flac" onChange={(e) => { addSong(e.target.files?.[0]); e.target.value = ""; }} />
          </div></div>
      </div>

      {missing && <p className="mt-4 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-sm text-warn">{t(missing)} <button type="button" className="underline" onClick={() => go("/settings")}>{t("settings")}</button></p>}
      {error && <p role="alert" className="mt-4 rounded-lg border border-bad/40 bg-bad/10 px-3 py-2 text-sm text-bad">{error}</p>}
      <button className="btn btn-primary mt-5 w-full py-3 text-base" disabled={busy || writing || !!missing || !voice || words < 5 || script.length > MAX} onClick={submit}>{t("scMake")}</button>
      <p className="mt-2 text-center text-xs text-mute">{t(voice.startsWith("mac:") ? "scSentMac" : "scSent")}</p>
    </div>
  );
}
