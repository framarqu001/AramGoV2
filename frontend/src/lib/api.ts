// Types and fetchers for the Django JSON API (match_history/views.py).

export type RiotId = { gameName: string; tagLine: string; slug: string | null };

export type SummonerCard = RiotId & {
  puuid: string;
  level: number | null;
  profileIcon: string | null;
  lastRefreshed: string | null;
};

export type Averages = {
  games: number;
  wins: number;
  losses: number;
  winrate: number;
  kills: number;
  deaths: number;
  assists: number;
  kda: number | null; // null = no deaths (perfect)
};

export type Champion = { id: string; name: string; icon: string | null; splash?: string | null; title?: string };

export type AccountStats = Averages & {
  year: number;
  snowballsThrown: number;
  snowballsHit: number;
  snowballHitRate: number | null;
};

export type ChampionStat = Averages & { champion: Champion; year: number };

export type Teammate = SummonerCard & { games: number; wins: number; losses: number; winrate: number };

export type Profile =
  | { status: "importing"; summoner: SummonerCard; taskId: string | null }
  | {
      status: "ready";
      summoner: SummonerCard;
      accountStats: AccountStats | null;
      champions: ChampionStat[];
      recentlyPlayedWith: { sampleSize: number; players: Teammate[] };
      splash: string | null;
    };

export type Player = RiotId & {
  puuid: string;
  team: number;
  win: boolean;
  champion: Champion;
  kills: number;
  deaths: number;
  assists: number;
  kda: number | null;
  cs: number;
  csPerMin: number;
  spells: (string | null)[];
  runes: (string | null)[];
  items: (string | null)[];
};

export type Match = {
  id: string;
  gameStart: string;
  duration: number;
  patch: string;
  win: boolean;
  me: Player;
  killParticipation: number;
  teams: { id: number; win: boolean; players: Player[] }[];
};

export type MatchPage = { matches: Match[]; page: number | null; hasMore: boolean; total: number };

export type TaskProgress = {
  state: string;
  complete: boolean;
  success: boolean | null;
  current: number;
  total: number;
  percent: number;
};

export type ChampionRow = {
  champion: Champion;
  games: number;
  wins: number;
  losses: number;
  winrate: number;
  pickrate: number;
};

export class ApiError extends Error {
  status: number;
  data: Record<string, unknown>;
  constructor(status: number, message: string, data: Record<string, unknown> = {}) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

function cookie(name: string) {
  return document.cookie
    .split("; ")
    .find((c) => c.startsWith(name + "="))
    ?.split("=")[1];
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: { Accept: "application/json", ...(init.headers ?? {}) },
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError(0, "Can't reach AramGo right now. Check your connection and try again.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(response.status, data.error ?? `Request failed (${response.status})`, data);
  }
  return data as T;
}

const enc = encodeURIComponent;

export const api = {
  profile: (riotId: string) => request<Profile>(`/api/summoners/${enc(riotId)}`),
  matches: (riotId: string, page: number) =>
    request<MatchPage>(`/api/summoners/${enc(riotId)}/matches?page=${page}`),
  update: (puuid: string) =>
    request<{ taskId: string }>(`/api/summoners/${enc(puuid)}/update`, {
      method: "POST",
      headers: { "X-CSRFToken": cookie("csrftoken") ?? "" },
    }),
  task: (taskId: string) => request<TaskProgress>(`/api/tasks/${enc(taskId)}`),
  champions: () => request<{ patch: string | null; champions: ChampionRow[] }>(`/api/champions`),
};
