import { Link } from "react-router";
import SearchBar from "../components/SearchBar";

const features = [
  {
    title: "Your entire ARAM history",
    body: "Every game imported on your first visit and kept current automatically.",
    icon: "M4 6h16M4 12h16M4 18h10",
  },
  {
    title: "Stats that matter in ARAM",
    body: "KDA, win rate per champion, and the snowball hit rate nobody else tracks.",
    icon: "M5 19V9m7 10V5m7 14v-7",
  },
  {
    title: "Who you win with",
    body: "See the friends you queue with most and how you do together.",
    icon: "M16 19v-1a4 4 0 0 0-8 0v1M12 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6Zm7 8v-1a3 3 0 0 0-2-2.8M17 5.2a3 3 0 0 1 0 5.6",
  },
];

export default function Home() {
  return (
    <div className="relative overflow-hidden">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-x-0 top-0 h-[520px] bg-[radial-gradient(600px_300px_at_50%_0%,rgb(139_233_255/0.14),transparent_70%)]"
      />
      <section className="relative mx-auto flex max-w-3xl flex-col items-center px-4 pt-20 pb-16 text-center sm:pt-28">
        <span className="animate-fade-up mb-6 inline-flex items-center gap-2 rounded-full border border-white/[0.08] bg-white/[0.03] px-3.5 py-1.5 text-xs font-medium text-slate-300">
          <span className="h-1.5 w-1.5 rounded-full bg-frost shadow-[0_0_8px_var(--color-frost)]" />
          ARAM stats for North America
        </span>
        <h1 className="animate-fade-up font-display text-5xl font-bold tracking-tight text-white [animation-delay:60ms] sm:text-6xl">
          Every ARAM,
          <span className="block bg-gradient-to-r from-frost via-sky-300 to-win bg-clip-text pb-1 text-transparent">
            accounted for.
          </span>
        </h1>
        <p className="animate-fade-up mt-5 max-w-xl text-lg text-slate-400 [animation-delay:120ms]">
          Match history, champion stats and teammates for any player on the Howling Abyss.
        </p>
        <div className="animate-fade-up mt-10 w-full [animation-delay:180ms]">
          <SearchBar size="lg" autoFocus />
        </div>
        <p className="animate-fade-up mt-8 text-sm text-slate-500 [animation-delay:240ms]">
          Try{" "}
          <Link to="/summoner/LowKeySavage-NA1" className="font-medium text-slate-300 underline-offset-4 hover:text-frost hover:underline">
            LowKeySavage#NA1
          </Link>
        </p>
      </section>

      <section className="relative mx-auto grid max-w-5xl gap-4 px-4 pb-12 sm:grid-cols-3 sm:px-6">
        {features.map((f, i) => (
          <div key={f.title} className="card animate-fade-up p-6" style={{ animationDelay: `${300 + i * 60}ms` }}>
            <div className="mb-4 flex h-10 w-10 items-center justify-center rounded-xl bg-frost/10 text-frost ring-1 ring-frost/20">
              <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                <path d={f.icon} />
              </svg>
            </div>
            <h2 className="font-display font-semibold text-white">{f.title}</h2>
            <p className="mt-1.5 text-sm leading-relaxed text-slate-400">{f.body}</p>
          </div>
        ))}
      </section>

      <div className="relative mx-auto flex max-w-5xl justify-center pb-6" aria-hidden>
        <img src="/poro-walk.gif" alt="" className="h-16 opacity-80" />
      </div>
    </div>
  );
}
