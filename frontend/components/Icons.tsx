/** Line icons (24 px grid) in the text colour, so buttons look the same on every system. */
const PATHS = {
  undo: "M9 7L4 12l5 5M4 12h10a5 5 0 010 10h-3",
  redo: "M15 7l5 5-5 5M20 12H10a5 5 0 000 10h3",
  split: "M12 3v18M8 7H4v10h4M16 7h4v10h-4",
  copy: "M9 9h11v11H9zM15 9V4H4v11h5",
  trash: "M4 7h16M10 11v6M14 11v6M5 7l1 12a2 2 0 002 2h8a2 2 0 002-2l1-12M9 7V4a1 1 0 011-1h4a1 1 0 011 1v3",
  magnet: "M5 4v8a7 7 0 0014 0V4h-4v8a3 3 0 01-6 0V4zM5 8h4M15 8h4",
  film: "M4 5h16v14H4zM8 5v14M16 5v14M4 12h16",
  check: "M4 4h16v16H4zM8 12l3 3 5-6",
};

export type IconName = keyof typeof PATHS;

export default function Icon({ name, size = 16 }: { name: IconName; size?: number }) {
  const dy = name === "undo" || name === "redo" ? -3 : 0;      // these two are drawn low on the grid
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="shrink-0" aria-hidden>
      <path d={PATHS[name]} transform={dy ? `translate(0 ${dy})` : undefined} />
    </svg>
  );
}
