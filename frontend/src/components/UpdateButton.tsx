import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api } from "../lib/api";
import { Spinner } from "./ui";

/** Queues a refresh of the player's games, follows its progress, then reloads the profile. */
export default function UpdateButton({ puuid, riotId }: { puuid: string; riotId: string }) {
  const queryClient = useQueryClient();
  const [taskId, setTaskId] = useState<string | null>(null);
  const [cooldown, setCooldown] = useState(0);
  const [failed, setFailed] = useState(false);

  const start = useMutation({
    mutationFn: () => api.update(puuid),
    onSuccess: (data) => {
      setFailed(false);
      setTaskId(data.taskId);
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 429) {
        setCooldown(Number(error.data.remainingCooldown) || 60);
      } else {
        setFailed(true);
      }
    },
  });

  const task = useQuery({
    queryKey: ["task", taskId],
    queryFn: () => api.task(taskId!),
    enabled: !!taskId,
    refetchInterval: (q) => (q.state.data?.complete ? false : 1500),
  });

  useEffect(() => {
    if (!task.data?.complete) return;
    setTaskId(null);
    if (task.data.success === false) {
      setFailed(true);
      return;
    }
    setCooldown(60);
    queryClient.invalidateQueries({ queryKey: ["profile", riotId] });
    queryClient.invalidateQueries({ queryKey: ["matches", riotId] });
  }, [task.data, queryClient, riotId]);

  useEffect(() => {
    if (cooldown <= 0) return;
    const timer = setTimeout(() => setCooldown((c) => c - 1), 1000);
    return () => clearTimeout(timer);
  }, [cooldown]);

  const working = start.isPending || !!taskId;
  const minutes = Math.floor(cooldown / 60);
  const label = working
    ? task.data && task.data.total > 0
      ? `Updating ${task.data.current}/${task.data.total}`
      : "Updating…"
    : cooldown > 0
      ? `Updated · ${minutes > 0 ? `${minutes}m ` : ""}${cooldown % 60}s`
      : failed
        ? "Retry update"
        : "Update";

  return (
    <button
      type="button"
      onClick={() => start.mutate()}
      disabled={working || cooldown > 0}
      className="inline-flex h-10 items-center gap-2 rounded-lg bg-frost px-5 font-display text-sm font-semibold text-ink-950 transition hover:bg-white active:scale-[0.98] disabled:cursor-not-allowed disabled:bg-white/[0.08] disabled:text-slate-400"
    >
      {working ? (
        <Spinner />
      ) : (
        <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" aria-hidden>
          <path d="M20 11a8 8 0 0 0-14.9-3.5M4 4v4h4M4 13a8 8 0 0 0 14.9 3.5M20 20v-4h-4" />
        </svg>
      )}
      <span className="num">{label}</span>
    </button>
  );
}
