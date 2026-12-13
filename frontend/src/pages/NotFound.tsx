import { Link } from "react-router";

export function ErrorState({ title, message, action = true }: { title: string; message: string; action?: boolean }) {
  return (
    <div className="mx-auto flex max-w-md flex-col items-center px-4 py-24 text-center">
      <img src="/sleeping-poro.gif" alt="" className="mb-6 h-24" />
      <h1 className="font-display text-2xl font-bold text-white">{title}</h1>
      <p className="mt-2 text-slate-400">{message}</p>
      {action && (
        <Link to="/" className="mt-8 rounded-lg bg-white/[0.06] px-4 py-2 text-sm font-medium text-white transition hover:bg-white/[0.1]">
          Back to search
        </Link>
      )}
    </div>
  );
}

export default function NotFound() {
  return <ErrorState title="Page not found" message="This page doesn't exist. Try searching for a player instead." />;
}
