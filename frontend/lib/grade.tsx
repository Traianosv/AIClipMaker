import { Adjust } from "./api";

export const ADJUST_SLIDERS = [
  { key: "brightness", min: -100, max: 100 },
  { key: "contrast", min: -100, max: 100 },
  { key: "saturation", min: -100, max: 100 },
  { key: "warmth", min: -100, max: 100 },
  { key: "tint", min: -100, max: 100 },
  { key: "sharpen", min: 0, max: 100 },
  { key: "vignette", min: 0, max: 100 },
] as const;
export type AdjustKey = (typeof ADJUST_SLIDERS)[number]["key"];

/** One-click looks: each is just a set of slider values, so it stays fully editable afterwards. */
export const LOOKS: { id: string; values: Partial<Record<AdjustKey, number>> }[] = [
  { id: "none", values: {} },
  { id: "vivid", values: { contrast: 15, saturation: 28, sharpen: 15 } },
  { id: "punchy", values: { contrast: 32, saturation: 18, sharpen: 30, vignette: 15 } },
  { id: "warm", values: { warmth: 38, saturation: 8, contrast: 6 } },
  { id: "cool", values: { warmth: -32, tint: -6, contrast: 8 } },
  { id: "cinematic", values: { contrast: 22, saturation: -14, warmth: 12, vignette: 40, brightness: -4 } },
  { id: "film", values: { contrast: -18, saturation: -12, warmth: 16, brightness: 6, vignette: 20 } },
  { id: "mono", values: { saturation: -100, contrast: 22, sharpen: 15 } },
];

/**
 * Slider values -> per-channel line + 3x3 colour matrix on 0-1 sRGB values.
 * Same maths as grade_params() in backend/app/pipeline/render.py, so preview and export match.
 */
export function gradeParams(a: Adjust | undefined, polish: boolean) {
  const v = (k: AdjustKey) => (a?.[k] ?? 0) / 100;
  const B = 1 + 0.5 * v("brightness");
  let C = 1 + 0.6 * v("contrast");
  let S = Math.max(0, 1 + v("saturation"));
  if (polish) { C *= 1.05; S *= 1.06; }
  const sat = [
    [0.213 + 0.787 * S, 0.715 - 0.715 * S, 0.072 - 0.072 * S],
    [0.213 - 0.213 * S, 0.715 + 0.285 * S, 0.072 - 0.072 * S],
    [0.213 - 0.213 * S, 0.715 - 0.715 * S, 0.072 + 0.928 * S],
  ];
  const gains = [1 + 0.12 * v("warmth"), 1 - 0.1 * v("tint"), 1 - 0.12 * v("warmth")];
  const matrix = sat.map((row, r) => row.map((x) => x * gains[r]));
  return { slope: B * C, intercept: 0.5 * (1 - C), matrix, sharpen: v("sharpen"), vignette: v("vignette") };
}

export function isNeutral(a: Adjust | undefined, polish: boolean) {
  const p = gradeParams(a, polish);
  return Math.abs(p.slope - 1) < 1e-3 && Math.abs(p.intercept) < 1e-3 && p.sharpen === 0 &&
    p.matrix.every((row, r) => row.every((x, c) => Math.abs(x - (r === c ? 1 : 0)) < 1e-3));
}

/** Invisible SVG filter; apply with `filter: url(#id)`. */
export function GradeFilter({ id, adjust, polish, sharpenScale = 1 }: { id: string; adjust?: Adjust; polish: boolean; sharpenScale?: number }) {
  const p = gradeParams(adjust, polish);
  const m = p.matrix;
  const values = `${m[0].join(" ")} 0 0 ${m[1].join(" ")} 0 0 ${m[2].join(" ")} 0 0 0 0 0 1 0`;
  const s = 0.35 * p.sharpen * sharpenScale;
  return (
    <svg width="0" height="0" style={{ position: "absolute" }} aria-hidden>
      <filter id={id} colorInterpolationFilters="sRGB" x="0" y="0" width="100%" height="100%">
        <feComponentTransfer>
          <feFuncR type="linear" slope={p.slope} intercept={p.intercept} />
          <feFuncG type="linear" slope={p.slope} intercept={p.intercept} />
          <feFuncB type="linear" slope={p.slope} intercept={p.intercept} />
        </feComponentTransfer>
        <feColorMatrix type="matrix" values={values} />
        {s > 0 && <feConvolveMatrix order="3" preserveAlpha="true" edgeMode="duplicate"
          kernelMatrix={`0 ${-s} 0 ${-s} ${1 + 4 * s} ${-s} 0 ${-s} 0`} />}
      </filter>
    </svg>
  );
}

/** Darkened corners, approximating ffmpeg's vignette filter. */
export const vignetteStyle = (v: number) =>
  v > 0 ? { background: `radial-gradient(ellipse 75% 60% at 50% 50%, rgba(0,0,0,0) ${62 - 30 * v}%, rgba(0,0,0,${(0.25 + 0.6 * v).toFixed(2)}) 100%)` } : undefined;
