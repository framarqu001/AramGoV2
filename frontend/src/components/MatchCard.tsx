import { useState } from "react";
import { Link } from "react-router";
import type { Match, Player } from "../lib/api";
import { duration, kda, kdaTone, profilePath, timeAgo } from "../lib/format";
import { Img } from "./ui";

function PlayerLink({ player, className = "" }: { player: Player; className?: string }) {
  if (!player.slug) return <span className={className}>{player.gameName}</span>;
  return (
    <Link to={profilePath(player.slug)} className={`hover:text-white hover:underline underline-offset-2 ${className}`} title={`${player.gameName}#${player.tagLine}`}>
      {player.gameName}
    </Link>
  );
}

function Items({ items, size = "h-8 w-8" }: { items: (string | null)[]; size?: string }) {
  return (
    <div className="flex gap-1">
      {items.map((src, i) => (
        <Img key={i} src={src} className={`${size} rounded-md`} />
      ))}
    </div>
  );
}

function TeamList({ players, me }: { players: Player[]; me: string }) {
  return (
    <ul className="space-y-0.5">
      {players.map((p) => (
        <li key={p.puuid} className="flex items-center gap-1.5">
          <Img src={p.champion.icon} alt={p.champion.name} title={p.champion.name} className="h-4 w-4 rounded-[4px]" />
          <PlayerLink
            player={p}
            className={`block w-[84px] truncate text-[11px] ${p.puuid === me ? "font-semibold text-white" : "text-slate-400"}`}
          />
        </li>
      ))}
    </ul>
  );
}

function Scoreboard({ match }: { match: Match }) {
  const maxDamageProxy = Math.max(...match.teams.flatMap((t) => t.players.map((p) => p.kills + p.assists)), 1);
  return (
    <div className="grid gap-4 border-t border-white/[0.05] p-4 lg:grid-cols-2">
      {match.teams.map((team) => (
        <div key={team.id}>
          <div className="mb-2 flex items-center justify-between px-1 text-xs">
            <span className={`font-display font-semibold ${team.win ? "text-win" : "text-loss"}`}>
              {team.win ? "Victory" : "Defeat"} · {team.id === 100 ? "Blue side" : "Red side"}
            </span>
            <span className="num text-slate-500">
              {team.players.reduce((s, p) => s + p.kills, 0)} / {team.players.reduce((s, p) => s + p.deaths, 0)} /{" "}
              {team.players.reduce((s, p) => s + p.assists, 0)}
            </span>
          </div>
          <ul className="space-y-1">
            {team.players.map((p) => (
              <li
                key={p.puuid}
                className={`grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-3 rounded-lg px-2 py-1.5 sm:grid-cols-[auto_minmax(0,1fr)_88px_auto] ${
                  p.puuid === match.me.puuid ? "bg-white/[0.05]" : ""
                }`}
              >
                <div className="relative">
                  <Img src={p.champion.icon} alt={p.champion.name} title={p.champion.name} className="h-8 w-8 rounded-lg" />
                </div>
                <div className="min-w-0">
                  <PlayerLink player={p} className={`block truncate text-sm ${p.puuid === match.me.puuid ? "font-semibold text-white" : "text-slate-300"}`} />
                  <div className="num text-xs text-slate-500">
                    {p.kills}/{p.deaths}/{p.assists} · <span className={kdaTone(p.kda)}>{kda(p.kda)}</span> · {p.cs} CS
                  </div>
                </div>
                <div className="hidden sm:block">
                  <div className="h-1 overflow-hidden rounded-full bg-white/[0.06]" title="Kills + assists">
                    <div
                      className={`h-full rounded-full ${team.win ? "bg-win/70" : "bg-loss/70"}`}
                      style={{ width: `${((p.kills + p.assists) / maxDamageProxy) * 100}%` }}
                    />
                  </div>
                </div>
                <Items items={p.items} size="h-6 w-6" />
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

export default function MatchCard({ match }: { match: Match }) {
  const [open, setOpen] = useState(false);
  const { me } = match;
  const tone = match.win ? "win" : "loss";

  return (
    <article
      className={`card overflow-hidden transition-colors ${open ? "border-white/[0.1]" : "hover:border-white/[0.1]"}`}
    >
      <div className="relative flex items-stretch">
        <div className={`w-1 shrink-0 ${match.win ? "bg-win" : "bg-loss"}`} />
        <div
          className={`pointer-events-none absolute inset-y-0 left-0 w-1/2 bg-gradient-to-r ${
            match.win ? "from-win/[0.07]" : "from-loss/[0.07]"
          } to-transparent`}
        />
        <div className="relative grid min-w-0 flex-1 grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-3 px-3 py-3 sm:px-4 sm:py-3.5 md:grid-cols-[96px_auto_118px_auto_minmax(0,1fr)] md:gap-x-4">
          {/* Result (phones: next to the champion) */}
          <div className="order-2 min-w-0 leading-tight md:order-none">
            <div className={`font-display text-sm font-bold ${tone === "win" ? "text-win" : "text-loss"}`}>
              {match.win ? "Victory" : "Defeat"}
            </div>
            <div className="mt-1 truncate text-xs text-slate-400">{timeAgo(match.gameStart)}</div>
            <div className="num truncate text-xs text-slate-500">
              {duration(match.duration)} · {match.patch}
            </div>
          </div>

          {/* Champion, spells, runes */}
          <div className="order-1 flex items-center gap-1 sm:gap-1.5 md:order-none">
            <Img src={me.champion.icon} alt={me.champion.name} title={me.champion.name} className="h-12 w-12 rounded-xl sm:h-14 sm:w-14" />
            <div className="grid gap-1">
              {me.spells.map((s, i) => (
                <Img key={i} src={s} className="h-[22px] w-[22px] rounded-md sm:h-[26px] sm:w-[26px]" />
              ))}
            </div>
            <div className="grid gap-1">
              <Img src={me.runes[0]} className="h-[22px] w-[22px] rounded-full bg-ink-950 sm:h-[26px] sm:w-[26px]" />
              <Img src={me.runes[1]} className="h-[22px] w-[22px] rounded-full bg-ink-950 p-1 sm:h-[26px] sm:w-[26px]" />
            </div>
          </div>

          {/* KDA */}
          <div className="order-3 text-right leading-tight md:order-none md:text-left">
            <div className="num text-base font-semibold whitespace-nowrap text-white sm:text-lg">
              {me.kills} <span className="text-slate-600">/</span> <span className="text-loss">{me.deaths}</span>{" "}
              <span className="text-slate-600">/</span> {me.assists}
            </div>
            <div className={`num mt-0.5 text-xs font-medium whitespace-nowrap ${kdaTone(me.kda)}`}>{kda(me.kda)} KDA</div>
            <div className="num text-xs whitespace-nowrap text-slate-500">
              {me.cs} CS<span className="hidden sm:inline"> ({me.csPerMin})</span> · {match.killParticipation}% KP
            </div>
          </div>

          {/* Items (phones: own row) */}
          <div className="order-4 col-span-3 md:order-none md:col-span-1">
            <Items items={me.items} />
          </div>

          {/* Teams */}
          <div className="hidden grid-cols-2 gap-3 justify-self-end xl:grid">
            {match.teams.map((t) => (
              <TeamList key={t.id} players={t.players} me={me.puuid} />
            ))}
          </div>
        </div>
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          aria-label={open ? "Hide match details" : "Show match details"}
          className="relative flex w-8 shrink-0 items-center justify-center border-l sm:w-10 border-white/[0.04] text-slate-500 transition hover:bg-white/[0.03] hover:text-white"
        >
          <svg viewBox="0 0 24 24" className={`h-5 w-5 transition-transform ${open ? "rotate-180" : ""}`} fill="currentColor" aria-hidden>
            <path d="M7.4 8.6 12 13.2l4.6-4.6L18 10l-6 6-6-6z" />
          </svg>
        </button>
      </div>
      {open && <Scoreboard match={match} />}
    </article>
  );
}
