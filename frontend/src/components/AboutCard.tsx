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
      <p>
        I wanted one place to see the open AI models people actually use, and to know which ones work right now.
      </p>
      <p className="mt-2 text-slate-100">
        It helps you choose a model: see which popular ones you can actually call today, spot well-rated models that
        few people download, and notice when one goes down or gets a security warning.
      </p>
      <p className="mt-2">
        Every 15 minutes it checks Hugging Face (downloads, security scans), OpenRouter (availability, price) and
        LMArena (ratings). Each dot is a model, grouped around its company's logo; a ring means it needs attention.
      </p>
      <p className="mt-2 text-slate-400">
        It's a personal project, built in the open. The data is real, but not everything is measured yet.
      </p>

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
