const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "";
  const seconds = (new Date(iso).getTime() - Date.now()) / 1000;
  const abs = Math.abs(seconds);
  if (abs < 60) return "just now";
  if (abs < 3600) return rtf.format(Math.round(seconds / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(seconds / 3600), "hour");
  if (abs < 86400 * 30) return rtf.format(Math.round(seconds / 86400), "day");
  return new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

export function duration(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${s.toString().padStart(2, "0")}`;
}

export function kda(value: number | null): string {
  return value === null ? "Perfect" : value.toFixed(2);
}

/** Tailwind text color for a KDA ratio. */
export function kdaTone(value: number | null): string {
  if (value === null || value >= 5) return "text-amber-300";
  if (value >= 4) return "text-sky-300";
  if (value >= 3) return "text-teal-300";
  return "text-slate-300";
}

/** Tailwind text color for a win rate percentage. */
export function winrateTone(value: number): string {
  if (value >= 70) return "text-amber-300";
  if (value >= 60) return "text-sky-300";
  if (value >= 50) return "text-teal-300";
  return "text-slate-400";
}

/** "Name#TAG" -> URL slug "Name-TAG", or null if it isn't a Riot ID. */
export function riotIdToSlug(input: string): string | null {
  const parts = input.trim().split("#");
  if (parts.length !== 2) return null;
  const [name, tag] = parts.map((p) => p.trim());
  if (!name || !tag || name.length > 32 || tag.length > 8 || !/^[a-z0-9]+$/i.test(tag)) return null;
  return `${name}-${tag}`;
}

/** URL slug "Name-TAG" -> display "Name#TAG". */
export function slugToRiotId(slug: string): { name: string; tag: string } {
  const i = slug.lastIndexOf("-");
  return i < 0 ? { name: slug, tag: "" } : { name: slug.slice(0, i), tag: slug.slice(i + 1) };
}

export function profilePath(slug: string): string {
  return `/summoner/${encodeURIComponent(slug)}`;
}
