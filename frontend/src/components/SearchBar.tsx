import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { profilePath, riotIdToSlug } from "../lib/format";

type Props = { size?: "sm" | "lg"; className?: string; autoFocus?: boolean };

export default function SearchBar({ size = "lg", className = "", autoFocus = false }: Props) {
  const navigate = useNavigate();
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const large = size === "lg";

  function submit(event: FormEvent) {
    event.preventDefault();
    const slug = riotIdToSlug(value);
    if (!slug) {
      setError("Enter a Riot ID with its tag, like Name#NA1");
      return;
    }
    setError(null);
    setValue("");
    (document.activeElement as HTMLElement | null)?.blur();
    navigate(profilePath(slug));
  }

  return (
    <form onSubmit={submit} role="search" className={`relative w-full ${className}`}>
      <div
        className={`group flex items-center rounded-xl border bg-ink-850/90 transition-all focus-within:border-frost/50 focus-within:bg-ink-800 focus-within:shadow-[0_0_0_4px_rgb(139_233_255/0.08)] ${
          error ? "border-loss/60" : "border-white/[0.08] hover:border-white/[0.14]"
        } ${large ? "h-16 pr-2 pl-4 sm:pl-5" : "h-10 pr-1 pl-3.5"}`}
      >
        <svg
          viewBox="0 0 24 24"
          className={`shrink-0 text-slate-500 group-focus-within:text-frost ${large ? "h-5 w-5" : "h-4 w-4"}`}
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          aria-hidden
        >
          <circle cx="11" cy="11" r="7" />
          <path d="m20 20-3.5-3.5" strokeLinecap="round" />
        </svg>
        <input
          type="search"
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
            if (error) setError(null);
          }}
          autoFocus={autoFocus}
          maxLength={45}
          autoComplete="off"
          spellCheck={false}
          placeholder={large ? "Riot ID, like Name#NA1" : "Search Name#Tag"}
          aria-label="Search a Riot ID, like Name#NA1"
          aria-invalid={!!error}
          className={`min-w-0 flex-1 bg-transparent text-white placeholder:text-slate-500 focus:outline-none ${
            large ? "px-3 text-base sm:px-4 sm:text-lg" : "px-2.5 text-sm"
          }`}
        />
        {large ? (
          <button
            type="submit"
            className="h-12 rounded-lg bg-frost px-4 font-display sm:px-6 text-sm font-semibold text-ink-950 transition hover:bg-white active:scale-[0.98]"
          >
            Search
          </button>
        ) : (
          <kbd className="mr-1.5 hidden rounded-md border border-white/10 px-1.5 py-0.5 text-[10px] text-slate-500 sm:block">
            Enter
          </kbd>
        )}
      </div>
      {error && (
        <p className={`absolute left-1 mt-2 text-loss ${large ? "text-sm" : "text-xs"}`} role="alert">
          {error}
        </p>
      )}
    </form>
  );
}
