import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type ChampionRow } from "../lib/api";
import { winrateTone } from "../lib/format";
import { Img } from "../components/ui";
import { ErrorState } from "./NotFound";

type SortKey = "winrate" | "pickrate" | "games" | "name";

// Win rates from a handful of games are mostly noise: list those after the rest, greyed out.
const MIN_GAMES = 10;

const columns: { key: SortKey; label: string; className: string }[] = [
  { key: "winrate", label: "Win rate", className: "w-32" },
  { key: "pickrate", label: "Pick rate", className: "w-28 hidden sm:table-cell" },
  { key: "games", label: "Games", className: "w-24 hidden sm:table-cell" },
];

function sortRows(rows: ChampionRow[], key: SortKey, desc: boolean) {
  const sorted = [...rows].sort((a, b) =>
    key === "name" ? a.champion.name.localeCompare(b.champion.name) : (a[key] as number) - (b[key] as number),
  );
  if (desc) sorted.reverse();
  if (key !== "winrate") return sorted;
  return [...sorted.filter((r) => r.games >= MIN_GAMES), ...sorted.filter((r) => r.games < MIN_GAMES)];
}

export default function Champions() {
  const query = useQuery({ queryKey: ["champions"], queryFn: api.champions, staleTime: 5 * 60_000 });
  const [sort, setSort] = useState<SortKey>("winrate");
  const [desc, setDesc] = useState(true);
  const [filter, setFilter] = useState("");

  const rows = useMemo(() => {
    const all = query.data?.champions ?? [];
    const needle = filter.trim().toLowerCase();
    return sortRows(needle ? all.filter((r) => r.champion.name.toLowerCase().includes(needle)) : all, sort, desc);
  }, [query.data, sort, desc, filter]);

  const rank = useMemo(() => {
    const byWinrate = sortRows(query.data?.champions ?? [], "winrate", true).filter((r) => r.games >= MIN_GAMES);
    return new Map(byWinrate.map((r, i) => [r.champion.id, i + 1]));
  }, [query.data]);

  function toggle(key: SortKey) {
    if (key === sort) setDesc((d) => !d);
    else {
      setSort(key);
      setDesc(key !== "name");
    }
  }

  if (query.isError) return <ErrorState title="Couldn't load champions" message={(query.error as Error).message} />;

  return (
    <div className="mx-auto max-w-4xl px-4 py-8 sm:px-6 sm:py-12">
      <div className="mb-8 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="font-display text-3xl font-bold tracking-tight text-white">Champion win rates</h1>
          <p className="mt-1.5 text-slate-400">
            ARAM results from every game AramGo has seen
            {query.data?.patch && <> on patch <span className="num text-slate-200">{query.data.patch}</span></>}.
            {" "}Champions with fewer than {MIN_GAMES} games are listed last.
          </p>
        </div>
        <input
          type="search"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter champions"
          aria-label="Filter champions"
          className="h-10 w-full rounded-xl border border-white/[0.08] bg-ink-850 px-3.5 text-sm text-white placeholder:text-slate-500 focus:border-frost/50 focus:outline-none sm:w-56"
        />
      </div>

      <div className="card overflow-hidden">
        {query.isPending ? (
          <div className="space-y-2 p-4">
            {Array.from({ length: 10 }, (_, i) => <div key={i} className="skeleton h-12" />)}
          </div>
        ) : rows.length === 0 ? (
          <p className="p-10 text-center text-sm text-slate-500">
            {filter ? "No champion matches that filter." : "No games recorded for this patch yet."}
          </p>
        ) : (
          <table className="w-full text-sm">
            <thead className="border-b border-white/[0.05] text-xs text-slate-500">
              <tr>
                <th className="w-10 py-3 pl-4 text-left font-medium sm:w-12">#</th>
                <th className="py-3 text-left font-medium">
                  <SortButton active={sort === "name"} desc={desc} onClick={() => toggle("name")}>Champion</SortButton>
                </th>
                {columns.map((c) => (
                  <th key={c.key} className={`py-3 pr-4 text-right font-medium ${c.className}`}>
                    <SortButton active={sort === c.key} desc={desc} onClick={() => toggle(c.key)}>{c.label}</SortButton>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.03]">
              {rows.map((r) => (
                <tr
                  key={r.champion.id}
                  className={`transition-colors hover:bg-white/[0.02] ${r.games < MIN_GAMES ? "opacity-45" : ""}`}
                  title={r.games < MIN_GAMES ? `Only ${r.games} game${r.games === 1 ? "" : "s"}: too few for a reliable win rate` : undefined}
                >
                  <td className="num py-2.5 pl-4 text-slate-500">{r.games >= MIN_GAMES ? rank.get(r.champion.id) : "–"}</td>
                  <td className="py-2.5">
                    <div className="flex items-center gap-3">
                      <Img src={r.champion.icon} alt="" className="h-9 w-9 rounded-lg" />
                      <div className="min-w-0">
                        <div className="font-medium text-white">{r.champion.name}</div>
                        {r.champion.title && <div className="truncate text-xs text-slate-500 capitalize">{r.champion.title}</div>}
                      </div>
                    </div>
                  </td>
                  <td className="py-2.5 pr-4 text-right">
                    <div className={`num font-semibold ${winrateTone(r.winrate)}`}>{r.winrate.toFixed(1)}%</div>
                    <div className="ml-auto mt-1 h-1 w-20 overflow-hidden rounded-full bg-white/[0.06]">
                      <div className="h-full rounded-full bg-win" style={{ width: `${r.winrate}%` }} />
                    </div>
                    <div className="num mt-1 text-[11px] text-slate-500 sm:hidden">{r.games.toLocaleString()} games</div>
                  </td>
                  <td className="num hidden py-2.5 pr-4 text-right text-slate-300 sm:table-cell">{r.pickrate.toFixed(1)}%</td>
                  <td className="num hidden py-2.5 pr-4 text-right text-slate-400 sm:table-cell">{r.games.toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function SortButton({ active, desc, onClick, children }: { active: boolean; desc: boolean; onClick: () => void; children: string }) {
  return (
    <button type="button" onClick={onClick} className={`inline-flex items-center gap-1 hover:text-white ${active ? "text-slate-200" : ""}`}>
      {children}
      <span className={`text-[10px] ${active ? "opacity-100" : "opacity-0"}`}>{desc ? "▼" : "▲"}</span>
    </button>
  );
}
