/** What the map is, and the numbers that matter right now. */
export default function AboutCard({
  models,
  providers,
  issues,
  updated,
}: {
  models: number;
  providers: number;
  issues: number;
  updated: string | null;
}) {
  const stats: [string, number][] = [
    ["models", models],
    ["providers", providers],
    [issues === 1 ? "issue" : "issues", issues],
  ];
  return (
    <section className="border-b border-white/10 p-4 text-[13px] leading-relaxed text-slate-300">
      <h2 className="eyebrow mb-3">About this project</h2>
      <div className="space-y-4">
        <p>
          I built this map to follow the open AI model ecosystem in one place: which models exist, who makes them,
          what they are based on, and which ones work right now.
        </p>
        <p>
          It helps answer the questions that come up when choosing a model: is it popular, is it up, what does it
          cost, how well does it reason? The daily math evaluation also shows which models write several times more
          tokens without being more accurate, which matters when you pay per token or run the model yourself.
        </p>
        <p>
          Every 15 minutes the map checks which models are up, their prices and which new models are trending;
          downloads, security scans and Elo ratings are refreshed every few hours. The data comes from Hugging Face,
          OpenRouter and LMArena.
        </p>
        <p>
          Each dot is a model, grouped around its provider's logo. A ring marks a model that needs attention.
        </p>
        <p>
          It is an independent, open-source project. The numbers come from public sources, so they can lag behind or
          have gaps.
        </p>
      </div>

      <dl className="mt-4 grid grid-cols-3 gap-2">
        {stats.map(([label, value]) => (
          <div key={label} className="flex flex-col-reverse rounded-xl border border-white/10 px-2.5 py-2">
            <dt className="text-[11px] text-slate-400">{label}</dt>
            <dd className="text-[17px] font-semibold tabular-nums text-slate-100">{value}</dd>
          </div>
        ))}
      </dl>
      {updated && <p className="mt-2 text-xs text-slate-400">Updated {updated}</p>}
    </section>
  );
}
