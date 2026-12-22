"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, API, Brand, KeyInfo, SocialStatus } from "@/lib/api";
import { TKey, useT } from "@/lib/i18n";
import { Seg, STYLE_OPTIONS } from "./NewProject";
import { PLATFORMS } from "./Post";

type Tab = "keys" | "brands" | "accounts" | "assistants";

function Badge({ ok, yes, no }: { ok: boolean; yes: string; no: string }) {
  return <span className={`rounded-md px-1.5 py-0.5 text-[11px] font-semibold ${ok ? "bg-good/15 text-good" : "bg-panel2 text-mute"}`}>{ok ? `✓ ${yes}` : no}</span>;
}

/** One key: shows whether it is set (never the value), lets you paste a new one, test or remove it. */
function KeyRow({ k, onSaved }: { k: KeyInfo; onSaved: (list: KeyInfo[]) => void }) {
  const t = useT();
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const save = async (v: string | null) => {
    setBusy(true); setMsg(null);
    try {
      onSaved(await api<KeyInfo[]>("/v1/keys", { method: "PUT", json: { values: { [k.name]: v } } }));
      setValue("");
      if (v) {
        const r = await api<{ ok: boolean; message: string }>(`/v1/keys/${k.name}/test`, { method: "POST" });
        setMsg({ ok: r.ok, text: r.message });
      }
    } catch (e) { setMsg({ ok: false, text: (e as Error).message }); } finally { setBusy(false); }
  };
  const test = async () => {
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ ok: boolean; message: string }>(`/v1/keys/${k.name}/test`, { method: "POST" });
      setMsg({ ok: r.ok, text: r.message });
    } catch (e) { setMsg({ ok: false, text: (e as Error).message }); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-2 rounded-xl border border-line bg-bg p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">{k.label}</span>
        <code className="text-[11px] text-mute">{k.name}</code>
        {k.need === "recommended" && <span className="rounded-md bg-accent/15 px-1.5 py-0.5 text-[11px] font-semibold text-accent">{t("recommended")}</span>}
        <span className="ml-auto"><Badge ok={k.set} yes={`${t("keySet")} ${k.hint}`} no={t("keyMissing")} /></span>
      </div>
      {k.help && <p className="text-xs text-mute">{k.help} <a className="text-accent underline" href={k.url} target="_blank" rel="noreferrer">{t("getKey")} ↗</a></p>}
      <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); if (value.trim()) save(value.trim()); }}>
        <input className="field min-w-0 basis-full font-mono text-sm sm:flex-1 sm:basis-0" type="password" autoComplete="off" spellCheck={false}
          placeholder={t("pasteKey")} value={value} onChange={(e) => setValue(e.target.value)} aria-label={k.label} />
        <button className="btn btn-primary" type="submit" disabled={busy || !value.trim()}>{t("save")}</button>
        {k.set && <button className="btn" type="button" disabled={busy} onClick={test}>{t("test")}</button>}
        {k.set && <button className="btn btn-ghost text-mute" type="button" disabled={busy} onClick={() => { if (window.confirm(t("removeKeyConfirm").replace("{name}", k.label))) save(null); }}>{t("remove")}</button>}
      </form>
      {busy && <p className="text-xs text-mute">…</p>}
      {msg && <p className={`text-xs ${msg.ok ? "text-good" : "text-bad"}`}>{msg.text}</p>}
    </div>
  );
}

/** A plain setting with a few choices (not a secret), e.g. the transcription engine. */
function ChoiceRow({ k, onSaved }: { k: KeyInfo; onSaved: (list: KeyInfo[]) => void }) {
  const t = useT();
  const [err, setErr] = useState("");
  const labels: Record<string, TKey> = { auto: "asrAuto", "cohere-nano": "asrNano", cohere: "asrCohere", whisper: "asrWhisper", groq: "asrGroq" };
  const pick = async (v: string) => {
    setErr("");
    try { onSaved(await api<KeyInfo[]>("/v1/keys", { method: "PUT", json: { values: { [k.name]: v === "auto" ? null : v } } })); }
    catch (e) { setErr((e as Error).message); }
  };
  return (
    <div className="space-y-2 rounded-xl border border-line bg-bg p-3">
      <Seg label={k.label} value={k.value || "auto"} onChange={pick}
        options={(k.choices || []).map((c) => [c, labels[c] ? t(labels[c]) : c] as [string, string])} />
      <p className="text-xs text-mute">{t("asrHelp")} <a className="text-accent underline" href={k.url} target="_blank" rel="noreferrer">Hugging Face ↗</a></p>
      {err && <p className="text-xs text-bad">{err}</p>}
    </div>
  );
}

function Keys({ keys, setKeys, groups }: { keys: KeyInfo[]; setKeys: (k: KeyInfo[]) => void; groups: string[] }) {
  return <div className="space-y-3">{keys.filter((k) => groups.includes(k.group)).map((k) => k.choices
    ? <ChoiceRow key={k.name} k={k} onSaved={setKeys} /> : <KeyRow key={k.name} k={k} onSaved={setKeys} />)}</div>;
}

function BrandCard({ b, isDefault, onChange }: { b: Brand; isDefault: boolean; onChange: () => void }) {
  const t = useT();
  const [name, setName] = useState(b.name);
  const [error, setError] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const patch = async (body: Record<string, unknown>) => {
    setError("");
    try { await api(`/v1/brands/${b.id}`, { method: "PATCH", json: body }); onChange(); } catch (e) { setError((e as Error).message); }
  };
  const upload = async (f: File) => {
    setError("");
    try {
      await api(`/v1/brands/${b.id}/logo`, { method: "PUT", body: f, headers: { "content-type": f.type || "application/octet-stream" } });
      onChange();
    } catch (e) { setError((e as Error).message); }
  };
  const cap = b.cap ?? {};
  return (
    <div className="space-y-3 rounded-xl border border-line bg-bg p-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex h-14 w-14 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-line"
          style={{ background: "repeating-conic-gradient(#2a2e38 0% 25%, #1a1d24 0% 50%) 50% / 12px 12px" }}>
          {b.has_logo
            // eslint-disable-next-line @next/next/no-img-element
            ? <img src={`${API}/v1/brands/${b.id}/logo.png?v=${b.logo_v}`} alt="" className="max-h-full max-w-full object-contain" />
            : <span className="text-[10px] text-mute">{t("logo")}</span>}
        </div>
        <input className="field min-w-0 flex-1 font-semibold" value={name} aria-label={t("brandName")}
          onChange={(e) => setName(e.target.value)} onBlur={() => name.trim() && name !== b.name && patch({ name })} />
        {isDefault ? <span className="rounded-md bg-accent px-2 py-1 text-xs font-bold text-black">★ {t("isDefault")}</span>
          : <button className="btn text-xs" onClick={() => patch({ is_default: true })}>{t("makeDefault")}</button>}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <input ref={file} type="file" accept="image/png,image/jpeg,image/webp" className="hidden"
          onChange={(e) => { const f = e.target.files?.[0]; if (f) upload(f); e.target.value = ""; }} />
        <button className="btn text-xs" onClick={() => file.current?.click()}>↑ {t("uploadLogo")}</button>
        {b.has_logo && <button className="btn btn-ghost text-xs text-mute" onClick={async () => { await api(`/v1/brands/${b.id}/logo`, { method: "DELETE" }); onChange(); }}>{t("removeLogo")}</button>}
      </div>
      <div>
        <div className="label mb-1.5">{t("style")}</div>
        <Seg label={t("style")} value={b.caption_style} onChange={(v) => patch({ caption_style: v })} options={STYLE_OPTIONS} />
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs text-mute">
        {cap.font && <span className="rounded-md border border-line px-1.5 py-0.5" style={{ fontFamily: `"${cap.font}"` }}>{cap.font}</span>}
        {(["color", "active", "accent", "box_color", "hook_bg"] as const).map((k) => cap[k] ? (
          <span key={k} className="h-4 w-4 rounded border border-white/20" style={{ background: cap[k] as string }} title={k} />) : null)}
        {b.adjust?.look && <span className="rounded-md border border-line px-1.5 py-0.5">{t(("look_" + b.adjust.look) as TKey)}</span>}
      </div>
      <div className="flex justify-end">
        <button className="btn btn-ghost text-xs text-bad" onClick={async () => {
          if (!confirm(`${t("deleteBrand")}: ${b.name}?`)) return;
          await api(`/v1/brands/${b.id}`, { method: "DELETE" }); onChange();
        }}>{t("deleteBrand")}</button>
      </div>
      {error && <p role="alert" className="text-xs text-bad">{error}</p>}
    </div>
  );
}

function Brands() {
  const t = useT();
  const [data, setData] = useState<{ brands: Brand[]; default: string | null } | null>(null);
  const load = useCallback(() => { api<{ brands: Brand[]; default: string | null }>("/v1/brands").then(setData).catch(() => {}); }, []);
  useEffect(load, [load]);
  return (
    <div className="space-y-4">
      <p className="text-sm text-mute">{t("brandsIntro")}</p>
      {data?.brands.length === 0 && <p className="text-sm text-mute">{t("noBrands")}</p>}
      {data?.brands.map((b) => <BrandCard key={b.id + b.logo_v} b={b} isDefault={data.default === b.id} onChange={load} />)}
      <button className="btn btn-primary" onClick={async () => { await api("/v1/brands", { method: "POST", json: { name: t("newBrand") } }); load(); }}>+ {t("newBrand")}</button>
    </div>
  );
}

function Accounts({ keys, setKeys }: { keys: KeyInfo[]; setKeys: (k: KeyInfo[]) => void }) {
  const t = useT();
  const [social, setSocial] = useState<SocialStatus | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(() => { api<SocialStatus>("/v1/social").then(setSocial).catch(() => {}); }, []);
  useEffect(load, [load, keys]);
  const connect = async (p: string) => {
    setError("");
    try { window.location.href = (await api<{ url: string }>(`/v1/social/${p}/connect`)).url; } catch (e) { setError((e as Error).message); }
  };
  return (
    <div className="space-y-5">
      <p className="text-sm text-mute">{t("accountsIntro")}</p>
      {error && <p role="alert" className="text-sm text-bad">{error}</p>}
      {PLATFORMS.map((p) => {
        const s = social?.[p.id];
        return (
          <section key={p.id} className="space-y-3 rounded-2xl border border-line p-4">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base font-bold">{p.name}</h3>
              {s && <Badge ok={s.connected} yes={`${t("connected")}${s.account ? ` · ${s.account}` : ""}`} no={t("notConnected")} />}
              <span className="ml-auto flex gap-2">
                {p.id !== "instagram" && s?.configured && !s.connected && <button className="btn btn-primary text-sm" onClick={() => connect(p.id)}>{t("connect")}</button>}
                {p.id !== "instagram" && s?.connected && (
                  <>
                    <button className="btn text-sm" onClick={() => connect(p.id)}>↻ {t("connect")}</button>
                    <button className="btn btn-ghost text-sm text-mute" onClick={async () => { setSocial(await api<SocialStatus>(`/v1/social/${p.id}`, { method: "DELETE" })); }}>{t("disconnect")}</button>
                  </>
                )}
              </span>
            </div>
            <p className="text-xs text-mute">{t(p.note)}</p>
            {s?.redirect_uri && (
              <div className="text-xs"><span className="label mr-2">{t("redirectUri")}</span>
                <code className="select-all rounded bg-bg px-1.5 py-0.5">{s.redirect_uri}</code></div>
            )}
            <Keys keys={keys} setKeys={setKeys} groups={[p.id]} />
          </section>
        );
      })}
    </div>
  );
}

type McpInfo = { python: string; script: string; tools: string[]; claude_code: string; json_config: string };

/** A block of text to paste somewhere else, with a Copy button. */
function CopyBlock({ text, label, wrap = true }: { text: string; label: string; wrap?: boolean }) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* select-all still works */ }
  };
  return (
    <div className="relative">
      <pre aria-label={label} className={`select-all overflow-x-auto ${wrap ? "whitespace-pre-wrap break-all" : "whitespace-pre"} rounded-xl border border-line bg-bg p-3 pr-20 font-mono text-xs`}>{text}</pre>
      <button type="button" className="btn absolute right-2 top-2 px-2 py-1 text-xs" onClick={copy}>{copied ? `✓ ${t("copied")}` : t("copy")}</button>
    </div>
  );
}

/** Use the app from Claude Code, Claude Desktop, Cursor… through its MCP server. */
function Assistants() {
  const t = useT();
  const [info, setInfo] = useState<McpInfo | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);
  useEffect(() => { api<McpInfo>("/v1/mcp").then(setInfo).catch((e) => setErr(e.message)); }, []);
  const test = async () => {
    setBusy(true); setResult(null);
    try { setResult(await api<{ ok: boolean; message: string }>("/v1/mcp/test", { method: "POST" })); }
    catch (e) { setResult({ ok: false, message: (e as Error).message }); } finally { setBusy(false); }
  };
  const tools: [string, TKey][] = [["make_clips", "mcpToolMake"], ["project_status", "mcpToolStatus"], ["list_projects", "mcpToolProjects"],
    ["list_clips", "mcpToolClips"], ["clip_transcript", "mcpToolTranscript"], ["export_clips", "mcpToolExport"]];
  if (err) return <p className="text-bad">{err}</p>;
  if (!info) return <p className="text-mute">…</p>;
  return (
    <div className="space-y-5">
      <p className="text-sm text-mute">{t("mcpIntro")}</p>
      <section className="space-y-2">
        <h2 className="label">Claude Code</h2>
        <p className="text-xs text-mute">{t("mcpClaudeCode")}</p>
        <CopyBlock text={info.claude_code} label="Claude Code" />
      </section>
      <section className="space-y-2">
        <h2 className="label">{t("mcpOtherApps")}</h2>
        <p className="text-xs text-mute">{t("mcpJson")}</p>
        <CopyBlock text={info.json_config} label="JSON" wrap={false} />
      </section>
      <section className="space-y-2">
        <h2 className="label">{t("mcpTry")}</h2>
        <p className="rounded-xl border border-line bg-bg px-3 py-2 text-sm italic">{t("mcpExample")}</p>
      </section>
      <section className="space-y-2">
        <h2 className="label">{t("mcpTools")}</h2>
        <ul className="space-y-1 text-sm">
          {tools.filter(([n]) => info.tools.includes(n)).map(([n, k]) => (
            <li key={n}><code className="mr-2 text-xs text-accent">{n}</code><span className="text-mute">{t(k)}</span></li>
          ))}
        </ul>
        <p className="text-xs text-mute">{t("mcpNoPosting")}</p>
      </section>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="btn btn-primary" onClick={test} disabled={busy}>{busy ? t("mcpTesting") : t("mcpTest")}</button>
        {result && <span className={`text-sm ${result.ok ? "text-good" : "text-bad"}`}>{result.ok ? "✓ " : ""}{result.message}</span>}
      </div>
    </div>
  );
}

export default function Settings() {
  const t = useT();
  const [tab, setTab] = useState<Tab>("keys");
  const [keys, setKeys] = useState<KeyInfo[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    api<KeyInfo[]>("/v1/keys").then(setKeys).catch((e) => setError(e.message));
    // back from a sign-in: #/settings?connected=youtube or ?error=…
    const q = new URLSearchParams(window.location.hash.split("?")[1] ?? "");
    if (q.get("connected")) { setTab("accounts"); setNotice({ ok: true, text: `✓ ${t("connected")}: ${q.get("connected")}` }); }
    if (q.get("error")) { setTab("accounts"); setNotice({ ok: false, text: q.get("error")! }); }
    if (q.get("tab") === "accounts") setTab("accounts");
    if (q.get("tab") === "brands") setTab("brands");
    if (q.get("tab") === "assistants") setTab("assistants");
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const noAi = keys.length > 0 && !keys.some((k) => k.group === "ai" && k.set && k.name !== "GROQ_API_KEY");

  return (
    <div className="mx-auto max-w-3xl space-y-5">
      <h1 className="text-xl font-bold">{t("settings")}</h1>
      <Seg label={t("settings")} value={tab} onChange={setTab}
        options={[["keys", t("setKeys")], ["brands", t("setBrands")], ["accounts", t("setAccounts")], ["assistants", t("setAssistants")]]} />
      {error && <p role="alert" className="card p-4 text-bad">{error}</p>}
      {notice && <p className={`rounded-xl border px-4 py-3 text-sm ${notice.ok ? "border-good/40 bg-good/10 text-good" : "border-bad/40 bg-bad/10 text-bad"}`}>{notice.text}</p>}
      <div className="card p-4 sm:p-5">
        {tab === "keys" && (
          <div className="space-y-4">
            <p className="text-sm text-mute">{t("keysIntro")}</p>
            {noAi && <p className="rounded-xl border border-warn/40 bg-warn/10 px-4 py-3 text-sm text-warn">{t("noAiKeys")}</p>}
            <h2 className="label">{t("keysAi")}</h2>
            <Keys keys={keys} setKeys={setKeys} groups={["ai"]} />
            <h2 className="label">{t("keysAsr")}</h2>
            <Keys keys={keys} setKeys={setKeys} groups={["asr"]} />
            <h2 className="label">{t("keysStock")}</h2>
            <Keys keys={keys} setKeys={setKeys} groups={["stock"]} />
          </div>
        )}
        {tab === "brands" && <Brands />}
        {tab === "accounts" && <Accounts keys={keys} setKeys={setKeys} />}
        {tab === "assistants" && <Assistants />}
      </div>
    </div>
  );
}
