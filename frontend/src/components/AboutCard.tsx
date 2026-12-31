/** What the map is, in a few honest sentences, and the numbers that matter right now. */
export default function AboutCard({
  models,
  companies,
  issues,
  updated,
}: {
  models: number;
  companies: number;
  issues: number;
  updated: string | null;
}) {
  const stats: [string, number][] = [
    ["models", models],
    ["companies", companies],
    [issues === 1 ? "issue" : "issues", issues],
  ];
  return (
    <section className="border-b border-white/10 p-4 text-[13px] leading-relaxed text-slate-300">
      <h2 className="eyebrow mb-3">Project Overview</h2>
      <div className="space-y-4">
        <p>
          I designed and developed this project to provide a centralized, real-time overview of the open AI model
          ecosystem, making it easier to discover, compare, and monitor available models.
        </p>
        <p>
          The platform helps users make more informed decisions by identifying popular and operational models,
          uncovering high-performing yet underutilized alternatives, showing which models reach the same accuracy with
          far fewer tokens, and highlighting service disruptions or potential security risks.
        </p>
        <p>
          Data is automatically collected every 15 minutes from three major sources: Hugging Face for download
          statistics and security scans, OpenRouter for availability and pricing, and LMArena for performance ratings.
        </p>
        <p>
          The interactive visualization represents each model as a dot, organized around its provider’s logo. A visual
          ring highlights models that require particular attention.
        </p>
        <p>
          Developed independently and in the open, this project explores the intersection of artificial intelligence,
          data visualization, and real-time monitoring. While it relies on real-world data, its analytical coverage
          continues to evolve.
        </p>
      </div>

      <dl className="mt-4 grid grid-cols-3 gap-2">
        {stats.map(([label, value]) => (
          <div key={label} className="rounded-xl border border-white/10 px-2.5 py-2">
            <dd className="text-[17px] font-semibold tabular-nums text-slate-100">{value}</dd>
            <dt className="text-[11px] text-slate-400">{label}</dt>
          </div>
        ))}
      </dl>
      {updated && <p className="mt-2 text-xs text-slate-400">Updated {updated}</p>}
    </section>
  );
}
