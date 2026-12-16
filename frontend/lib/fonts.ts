"use client";
import { useCallback, useEffect, useState } from "react";
import { api, API } from "./api";

export type FontInfo = { family: string; file: string };
type FontList = { builtin: string[]; custom: FontInfo[] };

let cache: FontList | null = null;
const listeners = new Set<(f: FontList) => void>();

/** Declare the user's uploaded fonts to the browser, so previews draw with the same font file the export uses. */
function inject(custom: FontInfo[]) {
  if (typeof document === "undefined") return;
  let el = document.getElementById("user-fonts") as HTMLStyleElement | null;
  if (!el) { el = document.createElement("style"); el.id = "user-fonts"; document.head.appendChild(el); }
  el.textContent = custom.map((f) =>
    `@font-face{font-family:"${f.family.replace(/"/g, "")}";src:url("${API}/v1/fonts/${f.file}");font-display:swap;}`).join("\n");
}

export async function reloadFonts(): Promise<FontList> {
  const f = await api<FontList>("/v1/fonts");
  cache = f;
  inject(f.custom);
  listeners.forEach((l) => l(f));
  return f;
}

/** Built-in and uploaded fonts; loads them once per page. */
export function useFonts() {
  const [fonts, setFonts] = useState<FontList>(cache ?? { builtin: [], custom: [] });
  useEffect(() => {
    listeners.add(setFonts);
    if (!cache) reloadFonts().catch(() => {});
    return () => { listeners.delete(setFonts); };
  }, []);
  const all = [...fonts.builtin, ...fonts.custom.map((f) => f.family).filter((f) => !fonts.builtin.includes(f))];
  return { ...fonts, all, reload: useCallback(() => reloadFonts(), []) };
}
