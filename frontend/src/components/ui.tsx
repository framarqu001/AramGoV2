import { useState, type ReactNode } from "react";

/** Data Dragon image that falls back to an empty tile if the URL is missing or broken. */
export function Img({ src, alt = "", className = "", title }: { src: string | null | undefined; alt?: string; className?: string; title?: string }) {
  const [broken, setBroken] = useState(false);
  if (!src || broken) return <div className={`bg-ink-700/60 ${className}`} title={title} aria-hidden />;
  return <img src={src} alt={alt} title={title} loading="lazy" decoding="async" onError={() => setBroken(true)} className={`bg-ink-800 ${className}`} />;
}

export function Card({ title, aside, children, className = "" }: { title?: string; aside?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card p-5 ${className}`}>
      {title && (
        <div className="mb-4 flex items-baseline justify-between gap-3">
          <h2 className="card-title">{title}</h2>
          {aside && <div className="text-xs text-slate-500">{aside}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function Spinner({ className = "h-4 w-4" }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={`animate-spin ${className}`} fill="none" aria-hidden>
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity="0.2" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

/** Donut chart of a win rate. */
export function WinrateRing({ value, size = 96 }: { value: number; size?: number }) {
  const stroke = 9;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--color-loss)" strokeOpacity="0.85" strokeWidth={stroke} />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke="var(--color-win)"
          strokeWidth={stroke}
          strokeDasharray={`${(value / 100) * c} ${c}`}
          className="transition-[stroke-dasharray] duration-700"
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="num text-xl font-bold text-white">{Math.round(value)}%</span>
        <span className="text-[10px] tracking-wider text-slate-500 uppercase">Win rate</span>
      </div>
    </div>
  );
}

export function Bar({ value, tone = "bg-win" }: { value: number; tone?: string }) {
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/[0.06]">
      <div className={`h-full rounded-full ${tone} transition-[width] duration-700`} style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
    </div>
  );
}
