# Live Model Map

An interactive 3D map of the open AI model ecosystem. Explore model families, trace their lineage, compare pricing and benchmark scores, and see which models are experiencing availability or security issues.

**[Explore the live map](https://azo5340.github.io/live-model-map/)**

[![Data update](https://github.com/Azo5340/live-model-map/actions/workflows/checkup.yml/badge.svg)](https://github.com/Azo5340/live-model-map/actions/workflows/checkup.yml)

Statuses, prices and newly trending models are checked every 15 minutes; downloads, security scans and Elo ratings are refreshed every few hours. The site is hosted on GitHub Pages and does not require a dedicated backend server.

## What you can explore

- **Model families and lineage:** see how models are grouped by organization and connected to their reported base models.
- **Popularity and pricing:** compare download counts, context windows and estimated API costs.
- **Availability and security:** identify degraded services, outages and model repositories flagged by security scans.
- **Model performance:** compare LMArena ratings and results from the project's own reasoning evaluation.
- **Recent changes:** discover newly added models and browse the history of data updates.

Rotate, zoom or pan around the map. Hover over an organization to highlight its models, or select a node to open its details. Press `Esc` or use **Reset view** to return to the overview.

Node size reflects relative popularity based on Hugging Face downloads, not live traffic. The interface also provides lists and detail panels when WebGL is unavailable.

## Data sources

| Source | Data collected |
| --- | --- |
| [Hugging Face](https://huggingface.co/) | Models, organizations, lineage, downloads, context windows and repository security scans |
| [OpenRouter](https://openrouter.ai/) | API pricing, context windows and model availability |
| [LMArena](https://lmarena.ai/) | Overall text leaderboard Elo ratings |
| [Reasoning evaluation](docs/reasoning-eval-design.md) | Results from GSM8K and GSM-Symbolic math problems |

Download estimates are calculated from the previous 30 days of activity. Pricing is expressed per 1,000 tokens using a 3:1 input-to-output ratio. Availability reflects the best OpenRouter provider over a 30-minute window.

Metrics are displayed only when available. Elo ratings are matched by normalized model name, without assigning scores from distinct variants to the base model.

### Model status

| Status | Color | Meaning |
| --- | --- | --- |
| Operational | Green | Availability of at least 95% |
| Degraded | Amber | Availability above 0% but below 95% |
| Down | Red | No availability or no active provider remaining |
| Security incident | Pink | A flagged repository file or a manually reported incident |
| Unknown | Gray | Model not served through OpenRouter |

Security alerts are based on Hugging Face repository scans and manual reports. These scans do not establish that a model is safe against jailbreaks, data leaks or other vulnerabilities.

## Reasoning evaluation

Are the most downloaded models also the best at reasoning?

A daily evaluation targets the 30 most downloaded models on the map that are available through OpenRouter. It uses GSM8K and GSM-Symbolic to compare performance on original math problems, modified versions and harder variants requiring additional reasoning steps.

The clearest result so far is about cost rather than ranking: among the most accurate models, some write several times more tokens per answer without being more accurate. On 31 December 2026, Qwen3.5-35B-A3B wrote 8.8× as many tokens as DeepSeek-V4.1-Flash-1017 (95% CI 7.5–9.8×) and got 95% of the questions right, against 98%. For anyone running a model, those tokens are waiting time and compute. Downloads, on the other hand, show no clear link with accuracy.

Scores include 95% uncertainty estimates. The evaluation also identifies less popular models that significantly outperform models with at least ten times as many downloads, using an exact sign test over problems, corrected for the number of comparisons.

A drop in performance on modified questions indicates sensitivity to changes in the problems; it does not, by itself, prove memorization.

See the [evaluation methodology](docs/reasoning-eval-design.md) for the full design, scoring and statistical tests.

## How it works

```mermaid
flowchart LR
    HF[Hugging Face] --> P[Python pipeline]
    OR[OpenRouter] --> P
    LA[LMArena] --> P
    P --> J[JSON data]
    J --> F[React / Three.js]
    F --> G[GitHub Pages]
```

GitHub Actions runs the data collection pipeline every 15 minutes (started by an external cron service, since GitHub's own schedule often runs late), compares the results with the previous state and rebuilds the site. The browser checks for updated data every minute and animates detected changes.

The frontend uses React, Three.js and `react-force-graph-3d`. It supports adaptive rendering quality and respects the system's reduced-motion preference.

## Run locally

Requirements: Python 3.10+ and Node.js 22+.

```bash
git clone https://github.com/Azo5340/live-model-map.git
cd live-model-map

python3 pipeline/checkup.py

cd frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173).

To run the tests from the repository root:

```bash
python3 -m unittest discover -s tests -v
```

## Project structure

```text
live-model-map/
├── .github/workflows/  # Data updates, deployment and evaluation
├── pipeline/           # Data collection and reasoning evaluation
│   └── sources/        # Hugging Face, OpenRouter and LMArena clients
├── frontend/           # React application and 3D visualization
├── eval/               # Evaluation results
├── tests/              # Python tests
└── docs/               # Technical documentation
```

For deployment, scheduled updates, API keys and manual incident reporting, see the [maintenance guide](docs/maintenance.md).

## Limitations

- Updates are periodic, not real-time. Workflow delays and API rate limits can leave data temporarily out of date.
- Hugging Face downloads are a proxy for popularity, not a measurement of active users or API traffic.
- The map keeps models that are trending on Hugging Face or served on OpenRouter; a model that has been neither for 30 days leaves it.
- Availability reflects OpenRouter coverage rather than the status of every possible hosting provider.
- Latency, request volume, error rates and live user counts are not tracked.
- Security scans and reasoning benchmarks cover specific risks and tasks, not overall model safety or intelligence.

## Feedback and contributions

Found incorrect data, a bug or a missing model? [Open an issue](https://github.com/Azo5340/live-model-map/issues). Pull requests are welcome.

Organization logos come from Hugging Face and belong to their respective owners.

## License

The original code and documentation are licensed under the [MIT License](LICENSE). Third-party data, datasets and logos remain subject to their respective licenses and terms.
