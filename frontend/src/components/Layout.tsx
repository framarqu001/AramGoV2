import { useEffect } from "react";
import { Link, NavLink, Outlet, ScrollRestoration, useLocation } from "react-router";
import SearchBar from "./SearchBar";

declare global {
  interface Window {
    gtag?: (...args: unknown[]) => void;
  }
}

function usePageViews() {
  const location = useLocation();
  useEffect(() => {
    window.gtag?.("event", "page_view", { page_path: location.pathname, page_location: window.location.href });
  }, [location.pathname]);
}

const navLink = ({ isActive }: { isActive: boolean }) =>
  `rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${
    isActive ? "bg-white/[0.07] text-white" : "text-slate-400 hover:text-white"
  }`;

export default function Layout() {
  const { pathname } = useLocation();
  const isHome = pathname === "/";
  usePageViews();

  return (
    <div className="flex min-h-screen flex-col">
      <header className="sticky top-0 z-40 border-b border-white/[0.05] bg-ink-950/75 backdrop-blur-xl">
        <div className="mx-auto flex h-16 max-w-7xl items-center gap-4 px-4 sm:px-6">
          <Link to="/" className="group flex shrink-0 items-center gap-2.5">
            <img src="/poro-fed.png" alt="" className="h-8 w-8 transition-transform group-hover:-rotate-6" />
            <span className="font-display text-lg font-bold tracking-tight text-white">
              ARAM<span className="text-frost">GO</span>
            </span>
          </Link>
          <div className="hidden min-w-0 flex-1 sm:block">{!isHome && <SearchBar size="sm" className="max-w-sm" />}</div>
          <div className="flex-1 sm:hidden" />
          <nav className="flex items-center gap-1">
            <NavLink to="/champions" className={navLink}>Champions</NavLink>
            <NavLink to="/about" className={navLink}>About</NavLink>
          </nav>
        </div>
        {/* Phones: search gets its own full-width row under the logo. */}
        {!isHome && (
          <div className="px-4 pb-3 sm:hidden">
            <SearchBar size="sm" />
          </div>
        )}
      </header>

      <main className="flex-1">
        <Outlet />
      </main>

      <footer className="border-t border-white/[0.05]">
        <div className="mx-auto max-w-7xl px-4 py-8 text-xs leading-relaxed text-slate-500 sm:px-6">
          <p>
            AramGo isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone
            officially involved in producing or managing Riot Games properties. Riot Games and all associated
            properties are trademarks or registered trademarks of Riot Games, Inc.
          </p>
        </div>
      </footer>
      <ScrollRestoration />
    </div>
  );
}
