# Maintenance

How the site is deployed and kept up to date, and what to do when something needs a hand.

## Deployment

The site is a static build published to GitHub Pages by `.github/workflows/checkup.yml`. In the repository settings, Pages → Build and deployment → Source must be set to **GitHub Actions**.

Each run of the workflow:

1. reads the previously published data back from the site (`--previous-url`), so the history and the two-pass status rule carry over;
2. runs one check-up pass (`pipeline/checkup.py`), which writes `models.json`, `checkups.json`, `todo.json` and `arena.json` to `frontend/public/data/`;
3. copies the latest evaluation results (`eval/eval.json`) next to them;
4. builds the frontend and deploys it.

The workflow also runs on every push to `main`, so a code change or a manual status goes live within a few minutes.

## Secrets and variables

Set under Settings → Secrets and variables → Actions.

| Name | Kind | Needed by | Purpose |
| --- | --- | --- | --- |
| `HF_TOKEN` | secret, optional | check-up | A free Hugging Face read token raises the API rate limit. |
| `OPENROUTER_API_KEY` | secret | evaluation | Pays for the evaluation's model calls. |
| `EVAL_BUDGET_USD` | variable, optional | evaluation | Total spending cap across all runs (default $10). |

Also set a credit limit on the OpenRouter key itself: it caps spending even if the code had a bug.

## Check-up schedule

GitHub's own `schedule` trigger is best effort and often runs hours late, so a free [cron-job.org](https://cron-job.org) job starts the check-up every 15 minutes through the GitHub API (`workflow_dispatch`). The workflow's own hourly `schedule` stays as a fallback, and the `concurrency` group keeps two passes from overlapping.

To set up the external trigger:

1. Create a fine-grained GitHub token: Settings → Developer settings → Personal access tokens → Fine-grained tokens.
   - Repository access: only `live-model-map`.
   - Permissions: **Actions: Read and write**, nothing else.
2. On cron-job.org, create a job:
   - URL: `https://api.github.com/repos/Azo5340/live-model-map/actions/workflows/checkup.yml/dispatches`
   - Schedule: every 15 minutes
   - Method: `POST`, body `{"ref":"main"}`
   - Headers: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `Content-Type: application/json`
3. A test run should return **204** and start a `workflow_dispatch` run in the Actions tab. A 403 means the token lacks the repository or the Actions permission.

The token has no access beyond this repository's Actions. If it leaks, revoke it and create a new one.

On a public repository, GitHub disables scheduled workflows after 60 days without activity; the evaluation's daily commit normally counts as activity, and they can be re-enabled from the Actions tab. The site shows a banner when the last check-up is more than 40 minutes old.

## Reporting an incident by hand

Hugging Face scans every model repository's files; a file flagged `unsafe` or `suspicious` turns the model into a security incident automatically, and the alert clears once the scan is clean. Problems the scan can't see (a jailbreak, a data leak, a compromised provider) are reported by hand.

Edit `pipeline/status_overrides.json` and add the model under `models`:

```json
{
  "models": {
    "org/model": { "status": "security_incident", "detail": "What was found" }
  }
}
```

Allowed statuses: `operational`, `degraded`, `down`, `security_incident`, `unknown`. The push starts a check-up, so the map updates within a few minutes. A manual status applies at once, overrides the automatic checks, and stays until the entry is deleted.

## Reasoning evaluation

`.github/workflows/evaluate.yml` runs once a day. It asks only the questions a model hasn't answered yet, or whose reply was cut off by an earlier, lower token limit, and stops before the budget could be exceeded. The design and the statistics are in [reasoning-eval-design.md](reasoning-eval-design.md).

- `eval/answers.jsonl`: one line per answer (problem ID, extracted answer, right or wrong, tokens, cost). Committed by the workflow, so a run that stops loses nothing that was paid for.
- `eval/eval.json`: the summary the site shows.
- `eval/replies.jsonl`: the reply texts. They often restate the licensed problems, so the file is git-ignored and never published.

To try the evaluation without spending anything:

```bash
python3 pipeline/evaluate.py --models-url https://azo5340.github.io/live-model-map/data/models.json --dry-run --top 5
```

The workflow's **Run workflow** button has the same option (`dry_run`).

## Tests

```bash
python3 -m unittest discover -s tests -v
cd frontend && npm run build
```

Both run on every push to `main` and on pull requests (`.github/workflows/tests.yml`).
