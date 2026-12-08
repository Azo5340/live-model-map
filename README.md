# Live Model Map

**Live site: https://azo5340.github.io/live-model-map/**

An interactive 3D map of open AI models: their lineage, price, usage volume, ELO and live status
(operational, degraded, down, security incident). A GitHub Actions check-up runs every ~10
minutes and republishes the site — free, no server.

## How it works

```
GitHub Actions (every ~10 min)
  └─ pipeline/checkup.py
       ├─ reads the previous state back from the published site (data/*.json)
       ├─ Hugging Face : trending models, lineage (base_model), context window, downloads,
       │                 security scan of each repo, provider logos
       ├─ OpenRouter   : price + live availability of every model it serves
       ├─ LMArena      : ELO ratings (public leaderboard dataset)
       ├─ pipeline/status_overrides.json : incidents reported by hand
       └─ writes models.json, events.json, checkups.json, todo.json
  └─ builds the site (frontend/) and publishes it to GitHub Pages

The site re-reads data/*.json every minute and animates what changed.
```

```
live-model-map/
├── .github/workflows/checkup.yml   the workflow (schedule, check-up, publish)
├── pipeline/
│   ├── checkup.py                  one check-up pass
│   └── status_overrides.json       incidents / statuses reported by hand
├── sources/
│   ├── hf_collector.py             Hugging Face source
│   ├── openrouter_source.py        OpenRouter source (price, availability)
│   └── lmarena_source.py           LMArena source (ELO)
└── frontend/                       React site + 3D network (static)
```

## The site

### 3D network

`frontend/src/network3d/` — react-force-graph-3d + Three.js, lazy-loaded:

- **Central "Live Core"**: the check-up that collects and analyses the data — a diffuse
  electric-blue glow (no pure white), bright enough to be the focal point without washing out the
  center; it gains energy and sends out ripples as trains of light arrive.
- **Layout**: a "galactic disc" facing the camera. Providers are softly anchored on a sunflower
  spiral around the core (biggest nearest the center, a little depth for relief), and each family
  of models gathers on the outer side of its provider, so clusters stay separate and their links
  don't cross the center. Organic, not a grid: repulsion, links and collisions still shape it.
- **Hierarchy**: three sizes per kind — main (top 15 % by downloads), secondary (next 35 %), minor
  (the rest) — with glow strength following the same tiers. Providers show their Hugging Face logo
  filling a disc (centered, undistorted, initials when there is none) inside a status ring; minor
  providers only show their name when in focus. Models are soft orbs colored by status.
- **Connections**: every provider and model has a stream to the core on which short trains of
  light roll in; provider streams are the main connections, model streams stay faint (5–15 %),
  provider → model and lineage lines are hairlines (7 % and 8 %). No relation is ever removed, only
  dimmed; nothing between models is made up.
- **Focus**: hovering a company shows a card with its five most downloaded models (and how many
  more); staying on it for half a second lights its family and dims everything else, without
  piling model names on the map. Hovering a model names only its company and lineage.
  Clicking keeps that focus and opens its panel (model or provider). Esc, a click in empty space or
  "Reset view" returns to the global view.
- **Look**: white on black, like a star chart. Each provider with a colourful logo gives its
  family that colour (NVIDIA green, Meta blue…), read from the logo in the browser; the others,
  the links' defaults and the core stay white. Rings mark models that need attention (degraded,
  down, security incident) and models that drop on new numbers. Name tags are crisp HTML over
  the 3D view: providers show their name and model count, the 12 most downloaded models a pill,
  and overlapping tags give way to the more important one. One typeface, Manrope.
- **Motion**: nodes breathe and wobble slightly when a train leaves and lean toward the core while
  it travels. Rotate / zoom / pan; clicks tolerate a few pixels of mouse movement and nodes can't
  be dragged by accident.
- Performance: shared textures and materials disposed on unmount, one animation loop, capped
  pixel ratio, rendering paused while the tab is hidden. Hover is handled outside React and every
  callback given to the graph is stable, so moving the camera never makes the library re-process
  all nodes and links; decorative objects (glows, rings, labels, streams) are skipped by mouse
  picking. An adaptive quality step lowers the pixel ratio, then bloom, then the star field when
  the frame rate stays under 40 fps. With the OS "reduce motion" setting the float, wobble,
  trains and ripples stand still.
- Without WebGL a notice explains it; the lists and the details panel still work.

### Statuses (node color)

| Status | Color | Source |
|---|---|---|
| Operational | blue | best OpenRouter provider ≥ 95% available over 30 min |
| Degraded | amber | between 0 and 95% |
| Down | rose red | 0%, or no provider left |
| Security incident | magenta, pulsing | automatic (Hugging Face scan) or reported by hand |
| Unknown | soft violet | model not served on OpenRouter |

### Sidebar and details panel

- **About**: a few plain sentences on what the map is and how to read it, then the key numbers
  (models, companies, current issues) and when the data was last updated.
- **Issues**: security incidents, down and degraded models. Clicking one flies to the model; it
  leaves the list on its own once the model is back to normal.
- **New**: models added in the last 3 days.
- **History**: one line per check-up pass, with what changed.
- Clicking a provider logo opens the provider panel (status, totals, its models, its streams lit
  up). Clicking a model shows its key numbers (only what our sources provide) and its reasoning scores.

### Metrics

| Metric | Source | Coverage |
|---|---|---|
| Cost / 1k tokens | OpenRouter (blended price: 3 input tokens for 1 output token) | models served on OpenRouter |
| Availability 30 min | OpenRouter, best provider | models served on OpenRouter |
| Context window | model `config.json`, else OpenRouter | most models |
| ELO | LMArena text leaderboard, overall | models whose name matches exactly (~70) |
| Downloads / day | Hugging Face (last 30 days ÷ 30) | all models |

ELO ratings are matched by name only when names are identical once case and punctuation are
ignored; variants such as "(Thinking)" aren't attached to the base model, so some models stay
without a rating rather than get a wrong one.

## Automatic security detection

Hugging Face scans the files of every model repo (malware, pickle files that can run code). The
check-up reads that result for every new model and for all models every ~6 h. A file flagged
`unsafe` or `suspicious` turns the model into a **Security incident**, listing the files; the
alert clears by itself once Hugging Face no longer reports anything. The `caution` level (often
a plain Python script) is ignored.

What this doesn't catch: flaws in the model itself (jailbreaks, training-data leaks) or in the
providers serving it. Those are reported by hand.

## Reporting an incident by hand

On GitHub, open `pipeline/status_overrides.json`, click the pencil and add the model:

```json
{
  "models": {
    "org/model": { "status": "security_incident", "detail": "What was found" }
  }
}
```

Commit the change: the workflow runs right away and the map updates within a few minutes. Delete
the entry to clear the alert. An incident reported this way is never cleared by the check-up and
takes precedence over the automatic detection.

## Reasoning evaluation

Do popular models actually reason better? Once a day, `.github/workflows/evaluate.yml` asks the 30
most downloaded map models that OpenRouter serves 60 maths word problems, twice: as published in
GSM8K, and with the names and numbers changed (Apple's GSM-Symbolic). A model that drops on the
second version was probably remembering answers. The first run showed those problems are too easy
to rank recent models (13 of 14 scored 93–100 %), so each model then gets 100 harder versions with
one or two extra steps (GSM-Symbolic P1 and P2), which drive the ranking. Results are combined with
LMArena ratings on one scale, and every score has a 95 % margin of error. "Underrated" only means a
model clearly beats one downloaded at least 10× more (exact McNemar test, corrected for the number
of pairs compared). Full design: `docs/reasoning-eval-design.md`.

- Scores per answer: `eval/answers.jsonl` (problem IDs, extracted answer, right or wrong, cost; no
  text, since the dataset's licence doesn't allow sharing it and replies often restate the problem).
  Reply texts are only kept locally (`eval/replies.jsonl`, git-ignored). Summary for the site: `eval/eval.json`.
- Needs the repository secret `OPENROUTER_API_KEY`. Spending stops before `EVAL_BUDGET_USD`
  (repository variable, default 10 $). A model is never asked the same question twice. Also set a
  credit limit on the OpenRouter key itself: that is the only cap the code can't get wrong.
- Eight models are asked at once (`--workers`); the worst-case cost of every call in flight is set
  aside first, so the budget holds. A failed call is retried; a model is only left for the next
  day's run after 3 failures in a row.
- Try it without spending: `python pipeline/evaluate.py --models-url https://azo5340.github.io/live-model-map/data/models.json --dry-run --top 5`
- Tests: `python3 -m unittest discover -s tests -v`

## External trigger (reliable 10-minute rhythm)

GitHub's scheduled workflows (`schedule`) are best-effort: they can be delayed by hours, and on
this repo they ran roughly every 4–7 h. A free cron service therefore starts the check-up every
10 minutes through the GitHub API (`workflow_dispatch`). The `schedule` stays as a fallback; two
passes never overlap (`concurrency`).

1. **Scoped GitHub token**: github.com → Settings → Developer settings → Personal access tokens →
   *Fine-grained tokens* → Generate new token.
   - Repository access: *Only select repositories* → `live-model-map`
   - Permissions → Repositories → **Actions: Read and write** (nothing else; Metadata read-only
     is added automatically)
   - Expiration: your choice (renew it before it expires)
2. **cron-job.org** (free account) → Create cronjob:
   - URL: `https://api.github.com/repos/Azo5340/live-model-map/actions/workflows/checkup.yml/dispatches`
   - Schedule: every 10 minutes
   - Advanced → Request method: `POST`
   - Headers: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`,
     `X-GitHub-Api-Version: 2022-11-28`, `Content-Type: application/json`
   - Request body: `{"ref":"main"}`
3. *Test run*: expect **204**. The repo's Actions tab then shows a `workflow_dispatch` run.
   A 403 "Resource not accessible by personal access token" means the token is missing the
   repository or the Actions permission.

The token can only start or cancel this repo's workflows. If it leaks, revoke it on GitHub and
create a new one.

## Known limitations

- **Freshness**: data is about 10 minutes old at most, not real-time to the second.
- **60-day pause**: on a public repo GitHub disables scheduled workflows after 60 days without
  repository activity and sends an email; click "Enable workflow" in the Actions tab. The
  external trigger isn't affected. The site shows a banner when the last check-up is over 40
  minutes old.
- **Hugging Face rate limit**: anonymous requests are rate-limited. The check-up stops asking for
  the rest of the pass and resumes next time. For a larger quota, create a free read token on
  huggingface.co and add it as a repository secret named `HF_TOKEN`
  (Settings → Secrets and variables → Actions).
- **Missing metrics**: none of our sources publish speed, latency, request counts, tokens
  processed, error rates or live user counts. The details panel only shows metrics that exist,
  and node volume is based on downloads (30-day average), not live traffic.
- **Logos** are the avatars each organization chose on Hugging Face and belong to their owners.

## Running locally

Requires Python 3.10+ and Node 22+.

```bash
python3 pipeline/checkup.py                 # writes frontend/public/data/
cd frontend && npm install && npm run dev   # http://localhost:5173
```
