import { useEffect, useRef } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api, type AccountStats, type ChampionStat, type Profile as ProfileData, type SummonerCard, type Teammate } from "../lib/api";
import { kda, kdaTone, profilePath, slugToRiotId, timeAgo, winrateTone } from "../lib/format";
import MatchCard from "../components/MatchCard";
import UpdateButton from "../components/UpdateButton";
import { Bar, Card, Img, Spinner, WinrateRing } from "../components/ui";
import { ErrorState } from "./NotFound";

// ---------------------------------------------------------------------------------------------------------------------
// Header

function Header({ summoner, splash, riotId, canUpdate }: { summoner: SummonerCard; splash?: string | null; riotId: string; canUpdate: boolean }) {
  return (
    <div className="relative isolate overflow-hidden border-b border-white/[0.05]">
      {splash && (
        <div
          aria-hidden
          className="absolute inset-0 -z-10 bg-cover bg-[center_20%] opacity-40 [mask-image:linear-gradient(to_bottom,black,transparent)]"
          style={{ backgroundImage: `url(${splash})` }}
        />
      )}
      <div aria-hidden className="absolute inset-0 -z-10 bg-gradient-to-r from-ink-950 via-ink-950/80 to-ink-950/20" />
      <div className="mx-auto flex max-w-7xl flex-col gap-6 px-4 pt-12 pb-8 sm:flex-row sm:items-end sm:px-6 sm:pt-20">
        <div className="relative w-fit">
          <Img src={summoner.profileIcon} alt="" className="h-24 w-24 rounded-2xl ring-2 ring-white/10 sm:h-28 sm:w-28" />
          {summoner.level != null && (
            <span className="num absolute -bottom-2 left-1/2 -translate-x-1/2 rounded-full border border-white/10 bg-ink-900 px-2.5 py-0.5 text-xs font-semibold text-slate-200">
              {summoner.level}
            </span>
          )}
        </div>
        <div className="min-w-0 flex-1">
          <h1 className="font-display text-3xl font-bold tracking-tight break-words text-white sm:text-4xl">
            {summoner.gameName}
            <span className="ml-2 font-medium text-slate-500">#{summoner.tagLine}</span>
          </h1>
          <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-3">
            {canUpdate && <UpdateButton puuid={summoner.puuid} riotId={riotId} />}
            {summoner.lastRefreshed && <span className="text-sm text-slate-500">Updated {timeAgo(summoner.lastRefreshed)}</span>}
          </div>
        </div>
      </div>
    </div>
  );
}

function HeaderSkeleton() {
  return (
    <div className="border-b border-white/[0.05]">
      <div className="mx-auto flex max-w-7xl items-end gap-6 px-4 pt-20 pb-8 sm:px-6">
        <div className="skeleton h-28 w-28 rounded-2xl" />
        <div className="flex-1 space-y-3">
          <div className="skeleton h-9 w-64" />
          <div className="skeleton h-10 w-32" />
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Sidebar

function Overview({ stats }: { stats: AccountStats }) {
  return (
    <Card title="ARAM overview" aside={`Season ${stats.year}`}>
      <div className="flex items-center gap-5">
        <WinrateRing value={stats.winrate} />
        <div className="min-w-0 flex-1 space-y-2.5">
          <div>
            <div className="num text-lg font-semibold text-white">
              <span className="text-win">{stats.wins}W</span> <span className="text-loss">{stats.losses}L</span>
            </div>
            <div className="text-xs text-slate-500">{stats.games.toLocaleString()} games</div>
          </div>
          <div>
            <div className={`num text-lg font-semibold ${kdaTone(stats.kda)}`}>{kda(stats.kda)} KDA</div>
            <div className="num text-xs text-slate-500">
              {stats.kills} / {stats.deaths} / {stats.assists} avg
            </div>
          </div>
        </div>
      </div>
    </Card>
  );
}

function Snowballs({ stats }: { stats: AccountStats }) {
  return (
    <Card title="Snowballs" aside={`Season ${stats.year}`}>
      <div className="flex items-center gap-4">
        <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-frost/10 text-frost ring-1 ring-frost/20">
          <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden>
            <path d="M12 2v20M4.9 6l14.2 12M19.1 6 4.9 18M9 3.5 12 6l3-2.5M9 20.5 12 18l3 2.5" />
          </svg>
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline justify-between">
            <span className="num text-2xl font-bold text-white">{stats.snowballHitRate ?? 0}%</span>
            <span className="text-xs text-slate-500">hit rate</span>
          </div>
          <div className="mt-2">
            <Bar value={stats.snowballHitRate ?? 0} tone="bg-frost" />
          </div>
          <div className="num mt-2 text-xs text-slate-500">
            {stats.snowballsHit.toLocaleString()} hits · {stats.snowballsThrown.toLocaleString()} thrown
          </div>
        </div>
      </div>
    </Card>
  );
}

function Champions({ champions }: { champions: ChampionStat[] }) {
  if (!champions.length) return null;
  return (
    <Card title="Top champions" aside={`Season ${champions[0].year}`}>
      <ul className="-mx-2 space-y-0.5">
        {champions.map((c) => (
          <li key={c.champion.id} className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-3 rounded-lg px-2 py-2 hover:bg-white/[0.03]">
            <Img src={c.champion.icon} alt="" className="h-10 w-10 rounded-lg" />
            <div className="min-w-0">
              <div className="truncate text-sm font-medium text-white">{c.champion.name}</div>
              <div className="num text-xs text-slate-500">
                <span className={kdaTone(c.kda)}>{kda(c.kda)}</span> · {c.kills}/{c.deaths}/{c.assists}
              </div>
            </div>
            <div className="text-right">
              <div className={`num text-sm font-semibold ${winrateTone(c.winrate)}`}>{Math.round(c.winrate)}%</div>
              <div className="num text-xs text-slate-500">{c.games} games</div>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function PlayedWith({ data }: { data: { sampleSize: number; players: Teammate[] } }) {
  if (!data.players.length) return null;
  return (
    <Card title="Played with" aside={`Last ${data.sampleSize} games`}>
      <ul className="-mx-2 space-y-0.5">
        {data.players.map((p) => {
          const inner = (
            <>
              <Img src={p.profileIcon} alt="" className="h-9 w-9 rounded-full" />
              <div className="min-w-0">
                <div className="truncate text-sm font-medium text-slate-200 group-hover:text-white">
                  {p.gameName}
                  <span className="text-slate-500"> #{p.tagLine}</span>
                </div>
                <div className="num text-xs text-slate-500">
                  {p.wins}W {p.losses}L
                </div>
              </div>
              <div className={`num text-sm font-semibold ${winrateTone(p.winrate)}`}>{p.winrate}%</div>
            </>
          );
          const cls = "group grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-3 rounded-lg px-2 py-2 hover:bg-white/[0.03]";
          return (
            <li key={p.puuid}>
              {p.slug ? (
                <Link to={profilePath(p.slug)} className={cls}>{inner}</Link>
              ) : (
                <div className={cls}>{inner}</div>
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Import progress (first visit)

function Importing({ name, taskId, riotId }: { name: string; taskId: string | null; riotId: string }) {
  const queryClient = useQueryClient();
  const task = useQuery({
    queryKey: ["task", taskId],
    queryFn: () => api.task(taskId!),
    enabled: !!taskId,
    refetchInterval: (q) => (q.state.data?.complete ? false : 2000),
  });

  useEffect(() => {
    if (task.data?.complete) queryClient.invalidateQueries({ queryKey: ["profile", riotId] });
  }, [task.data?.complete, queryClient, riotId]);

  const percent = task.data?.percent ?? 0;
  const counted = task.data && task.data.total > 0;

  return (
    <div className="mx-auto max-w-xl px-4 py-16 text-center">
      <div className="card px-6 py-10">
        <img src="/poro-walk.gif" alt="" className="mx-auto mb-6 h-14" />
        <h2 className="font-display text-xl font-semibold text-white">Importing {name}'s ARAM games</h2>
        <p className="mt-2 text-sm text-slate-400">First visits take a minute or two. This page fills in on its own.</p>
        <div className="mt-8 h-2 overflow-hidden rounded-full bg-white/[0.06]">
          <div
            className={`h-full rounded-full bg-gradient-to-r from-frost to-win transition-[width] duration-500 ${counted ? "" : "w-1/3 animate-pulse"}`}
            style={counted ? { width: `${Math.max(percent, 3)}%` } : undefined}
          />
        </div>
        <p className="num mt-3 text-sm text-slate-400">
          {counted ? `${task.data!.current} of ${task.data!.total} games` : "Finding games…"}
        </p>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------------------
// Match history

function RecentForm({ results }: { results: boolean[] }) {
  if (!results.length) return null;
  const wins = results.filter(Boolean).length;
  return (
    <div className="flex items-center gap-3 text-xs text-slate-500">
      <span className="num">
        Last {results.length}: <span className="text-win">{wins}W</span> <span className="text-loss">{results.length - wins}L</span>
      </span>
      <span className="flex gap-1" aria-hidden>
        {results.map((w, i) => (
          <span key={i} className={`h-2 w-2 rounded-full ${w ? "bg-win" : "bg-loss"}`} />
        ))}
      </span>
    </div>
  );
}

function MatchHistory({ riotId }: { riotId: string }) {
  const matches = useInfiniteQuery({
    queryKey: ["matches", riotId],
    queryFn: ({ pageParam }) => api.matches(riotId, pageParam),
    initialPageParam: 1,
    getNextPageParam: (last) => (last.hasMore && last.page ? last.page + 1 : undefined),
  });
  const sentinel = useRef<HTMLDivElement>(null);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = matches;

  useEffect(() => {
    const el = sentinel.current;
    if (!el || !hasNextPage) return;
    const observer = new IntersectionObserver((entries) => {
      if (entries[0].isIntersecting && !isFetchingNextPage) fetchNextPage();
    }, { rootMargin: "600px" });
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  const all = matches.data?.pages.flatMap((p) => p.matches) ?? [];
  const total = matches.data?.pages[0]?.total ?? 0;

  return (
    <section>
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <h2 className="font-display text-lg font-semibold text-white">
          Match history {total > 0 && <span className="num ml-1 text-sm font-normal text-slate-500">{total.toLocaleString()} games</span>}
        </h2>
        <RecentForm results={all.slice(0, 10).map((m) => m.win)} />
      </div>

      {matches.isPending && (
        <div className="space-y-2">
          {Array.from({ length: 5 }, (_, i) => <div key={i} className="skeleton h-[92px] rounded-2xl" />)}
        </div>
      )}
      {matches.isError && <p className="card p-6 text-sm text-slate-400">{(matches.error as Error).message}</p>}
      {matches.isSuccess && all.length === 0 && (
        <div className="card flex flex-col items-center px-6 py-12 text-center">
          <img src="/sleeping-poro.gif" alt="" className="mb-4 h-16" />
          <p className="font-medium text-white">No ARAM games yet</p>
          <p className="mt-1 text-sm text-slate-500">Play a game on the Howling Abyss, then hit Update.</p>
        </div>
      )}

      <div className="space-y-2">
        {all.map((m, i) => (
          <div key={m.id} className="animate-fade-up" style={{ animationDelay: `${(i % 10) * 30}ms` }}>
            <MatchCard match={m} />
          </div>
        ))}
      </div>

      <div ref={sentinel} />
      {isFetchingNextPage && (
        <div className="flex justify-center py-6 text-slate-500">
          <Spinner className="h-5 w-5" />
        </div>
      )}
      {hasNextPage && !isFetchingNextPage && (
        <div className="flex justify-center py-6">
          <button type="button" onClick={() => fetchNextPage()} className="rounded-lg bg-white/[0.05] px-4 py-2 text-sm text-slate-300 hover:bg-white/[0.08]">
            Load more
          </button>
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------------------------------------------------

function errorCopy(error: unknown): { title: string; message: string } {
  const message = error instanceof Error ? error.message : "Something went wrong.";
  const status = error instanceof ApiError ? error.status : 0;
  if (status === 404) return { title: "Player not found", message };
  if (status === 400) return { title: "That doesn't look like a Riot ID", message };
  if (status === 429) return { title: "Slow down a little", message };
  if (status === 503) return { title: "Riot isn't answering", message };
  return { title: "Something went wrong", message };
}

export default function Profile() {
  const { riotId = "" } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const profile = useQuery({
    queryKey: ["profile", riotId],
    queryFn: () => api.profile(riotId),
    // While the first import runs, check back now and then in case progress polling misses the end.
    refetchInterval: (q) => (q.state.data?.status === "importing" ? 10_000 : false),
  });

  // Send renamed players and differently-typed names to the canonical URL, reusing what we just loaded.
  const canonical = profile.data?.summoner.slug;
  useEffect(() => {
    if (canonical && canonical !== riotId) {
      queryClient.setQueryData<ProfileData>(["profile", canonical], profile.data);
      navigate(profilePath(canonical), { replace: true });
    }
  }, [canonical, riotId, navigate, queryClient, profile.data]);

  useEffect(() => {
    const name = profile.data ? `${profile.data.summoner.gameName}#${profile.data.summoner.tagLine}` : slugToRiotId(riotId).name;
    document.title = `${name} · AramGo`;
    return () => {
      document.title = "AramGo · ARAM stats and match history";
    };
  }, [profile.data, riotId]);

  if (profile.isPending) {
    return (
      <>
        <HeaderSkeleton />
        <div className="mx-auto grid max-w-7xl gap-6 px-4 py-8 sm:px-6 lg:grid-cols-[300px_minmax(0,1fr)]">
          <div className="space-y-4">
            <div className="skeleton h-40 rounded-2xl" />
            <div className="skeleton h-28 rounded-2xl" />
            <div className="skeleton h-72 rounded-2xl" />
          </div>
          <div className="space-y-2">
            {Array.from({ length: 5 }, (_, i) => <div key={i} className="skeleton h-[92px] rounded-2xl" />)}
          </div>
        </div>
      </>
    );
  }
  if (profile.isError) return <ErrorState {...errorCopy(profile.error)} />;

  const data = profile.data;
  if (canonical && canonical !== riotId) return null; // redirecting

  if (data.status === "importing") {
    return (
      <>
        <Header summoner={data.summoner} riotId={riotId} canUpdate={false} />
        <Importing name={data.summoner.gameName} taskId={data.taskId} riotId={riotId} />
      </>
    );
  }

  return (
    <>
      <Header summoner={data.summoner} splash={data.splash} riotId={riotId} canUpdate />
      <div className="mx-auto grid max-w-7xl gap-6 px-4 py-8 sm:px-6 lg:grid-cols-[300px_minmax(0,1fr)]">
        <aside className="space-y-4">
          {data.accountStats ? (
            <>
              <Overview stats={data.accountStats} />
              <Snowballs stats={data.accountStats} />
            </>
          ) : (
            <Card title="ARAM overview">
              <p className="text-sm text-slate-500">No stats yet for this season.</p>
            </Card>
          )}
          <Champions champions={data.champions} />
          <PlayedWith data={data.recentlyPlayedWith} />
        </aside>
        <MatchHistory riotId={riotId} />
      </div>
    </>
  );
}
