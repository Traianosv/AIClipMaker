"use client";
import { useEffect, useState } from "react";
import { Lang, LangCtx, useT } from "@/lib/i18n";
import NewProject from "./NewProject";
import JobView from "./JobView";
import Editor from "./Editor";
import Settings from "./Settings";
import Channels from "./Channels";
import Posts from "./Posts";
import Studio from "./studio/Studio";

function useHash() {
  const [hash, setHash] = useState("");
  useEffect(() => {
    const on = () => setHash(window.location.hash.replace(/^#/, ""));
    on();
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export const go = (path: string) => { window.location.hash = path; window.scrollTo(0, 0); };

function Shell({ lang, setLang }: { lang: Lang; setLang: (l: Lang) => void }) {
  const t = useT();
  const hash = useHash();
  const [, kindQ = "", id] = hash.split("/");
  const kind = kindQ.split("?")[0];
  if (kind === "studio" && id) return <Studio key={id} id={id} />;
  return (
    <div className="mx-auto flex min-h-screen max-w-7xl flex-col px-4 sm:px-6">
      <header className="flex items-center justify-between gap-4 py-5">
        <button onClick={() => go("/")} aria-label="AI Clip Maker" className="flex items-center gap-2.5 text-left">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-accent text-black">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><path d="M4 4h10l6 6v10H4z" opacity=".25" /><path d="M9 8.5v7l6-3.5z" /></svg>
          </span>
          <span className="hidden min-[430px]:block">
            <span className="block text-base font-bold leading-tight">AI Clip Maker</span>
            <span className="hidden text-xs text-mute sm:block">{t("tagline")}</span>
          </span>
        </button>
        <div className="flex items-center gap-2">
          <button onClick={() => go("/channels")} aria-pressed={kind === "channels"} aria-label={t("channels")}
            className={`btn gap-1.5 text-sm ${kind === "channels" ? "border-accent text-accent" : ""}`}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16" /><circle cx="5" cy="19" r="1.5" fill="currentColor" />
            </svg>
            <span className="hidden sm:inline">{t("channels")}</span>
          </button>
          <button onClick={() => go("/posts")} aria-pressed={kind === "posts"} aria-label={t("posts")}
            className={`btn gap-1.5 text-sm ${kind === "posts" ? "border-accent text-accent" : ""}`}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="M4 6h16v14H4zM4 10h16M8 3v4M16 3v4M9 15l2 2 4-4" />
            </svg>
            <span className="hidden sm:inline">{t("posts")}</span>
          </button>
          <button onClick={() => go("/settings")} aria-label={t("settings")} aria-pressed={kind === "settings"}
            className={`btn gap-1.5 text-sm ${kind === "settings" ? "border-accent text-accent" : ""}`}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
              <circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" />
            </svg>
            <span className="hidden sm:inline">{t("settings")}</span>
          </button>
          <div className="seg" role="group" aria-label="Language">
            <button aria-pressed={lang === "en"} onClick={() => setLang("en")}>EN</button>
            <button aria-pressed={lang === "el"} onClick={() => setLang("el")}>ΕΛ</button>
          </div>
        </div>
      </header>
      <main className="flex-1 pb-16">
        {kind === "jobs" && id ? <JobView key={id} id={id} /> : kind === "clips" && id ? <Editor key={id} id={id} />
          : kind === "settings" ? <Settings key={hash} /> : kind === "channels" ? <Channels lang={lang} /> : kind === "posts" ? <Posts key={hash} lang={lang} tab={hash.split("tab=")[1]} /> : <NewProject lang={lang} />}
      </main>
    </div>
  );
}

export default function App() {
  const [lang, setLangState] = useState<Lang>("en");
  useEffect(() => {
    try {
      const saved = localStorage.getItem("lang");
      if (saved === "el" || saved === "en") setLangState(saved);
    } catch {}
  }, []);
  const setLang = (l: Lang) => {
    setLangState(l);
    try { localStorage.setItem("lang", l); } catch {}
    document.documentElement.lang = l;
  };
  return (
    <LangCtx.Provider value={lang}>
      <Shell lang={lang} setLang={setLang} />
    </LangCtx.Provider>
  );
}
