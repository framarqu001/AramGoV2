const sections = [
  {
    title: "What AramGo is",
    body: (
      <p>
        AramGo is a stats site for League of Legends built around ARAM. Look up any player to see their full Howling
        Abyss history, their best champions, how accurate their snowballs are, and who they win with most. It started
        as a capstone project and has been rebuilt since the{" "}
        <a className="text-frost hover:underline" href="https://github.com/framarqu001/aramgoproto">first version</a>.
      </p>
    ),
  },
  {
    title: "How it works",
    body: (
      <p>
        The first time a profile is opened, AramGo imports every ARAM game that player has on record. After that it
        keeps the profile current on its own, and the Update button pulls the newest games right away. Everything is
        stored in AramGo's own database, so pages load fast and stats can be added up across thousands of games.
      </p>
    ),
  },
  {
    title: "Don't see your games?",
    body: (
      <ul className="list-disc space-y-1.5 pl-5">
        <li>A first import can take a couple of minutes when many profiles are queued.</li>
        <li>Only ARAM games are tracked. Other modes won't show up.</li>
        <li>Riot's servers are sometimes slow or down. Try again in a few minutes.</li>
      </ul>
    ),
  },
  {
    title: "Contact",
    body: (
      <p>
        Feedback, bugs and feature ideas are all welcome. Message me on Discord at{" "}
        <code className="rounded bg-white/[0.06] px-1.5 py-0.5 text-sm text-slate-200">@stevenv3</code>.
      </p>
    ),
  },
];

export default function About() {
  return (
    <div className="mx-auto max-w-2xl px-4 py-12 sm:px-6">
      <h1 className="font-display text-3xl font-bold tracking-tight text-white">About</h1>
      <div className="mt-8 space-y-4">
        {sections.map((s) => (
          <section key={s.title} className="card p-6">
            <h2 className="font-display text-lg font-semibold text-white">{s.title}</h2>
            <div className="mt-2 leading-relaxed text-slate-400">{s.body}</div>
          </section>
        ))}
      </div>
    </div>
  );
}
