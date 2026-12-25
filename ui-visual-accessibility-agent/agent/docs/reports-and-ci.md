# Reports and CI

Every run writes to `--report-dir` (default `reports/`):

| File | Contents |
|---|---|
| `index.html` | Self-contained dashboard: totals, pass rate, filters, per-step resolution (rule / cache / AI / healed), locators, errors, screenshots, visual diffs, API responses, accessibility violations |
| `junit.xml` | JUnit XML for CI test views (GitHub Actions, Jenkins, GitLab, Azure DevOps) |
| `results.json` | Full machine-readable results and the summary, including every axe-core violation and API response summary |
| `screenshots/` | Failure screenshots, plus every step with `--screenshots all`, any `Take a screenshot` step, and the actual / expected / diff images of visual steps |
| `traces/` | A Playwright trace for each failed test |

Open a trace with:

```bash
npx playwright show-trace reports/traces/<test>.zip
```

The trace has a timeline, DOM snapshots before and after each action, network
calls and console output, which is usually enough to diagnose a failure without
re-running it.

## Visual and accessibility steps in reports

A visual step shows its status (*baseline created*, *compared* or *mismatch*),
the share of differing pixels and the limit. On a mismatch the expected,
actual and diff images are shown side by side; the diff highlights changed
pixels in red. An accessibility step lists every violation with its impact and a
link to the rule's help page, and an API step shows method, URL, status and the
response body.

## GitHub Actions

`.github/workflows/ci.yml` in this repository runs inside the official
Playwright container (`mcr.microsoft.com/playwright:v1.66.0-noble`), which is
also where the committed Linux visual baselines were generated, so screenshots
match exactly. It:

1. runs the unit and integration tests (`npm test`),
2. runs the UI example suites offline (`--no-ai --exclude-tag ai`),
3. runs the visual and accessibility examples (excluding `known-issues`),
4. runs the API examples (allowed to fail: they depend on a free third-party
   service),
5. runs the AI example suite only when an `ANTHROPIC_API_KEY` secret is set,
6. uploads the reports as a build artifact.

Keep the container tag in step with the `playwright` version in
`package-lock.json`; otherwise the library looks for browsers the image does not
have.

## GitHub Pages

`.github/workflows/pages.yml` publishes a live report on every push to `main`.

It runs the offline example suites (UI, API, visual, accessibility) in one
invocation with `--screenshots all`, uploads `reports/` with
`actions/upload-pages-artifact` and deploys it with `actions/deploy-pages`. A
failing test still publishes, since the report is the point. To enable it in a
fork, set **Settings → Pages → Source** to **GitHub Actions**.

## Human evaluation and baseline approval

The report combines everything the visual and accessibility engines found:
pixel diffs, layout shifts (element movement over
`--layout-shift-threshold` px), missing elements, axe violations by impact,
and keyboard/focus problems (tab order, focus assertions, visible focus).

Each test shows a verdict — `pass`, `review`, or `block` (critical
accessibility violations or missing elements always block) — plus the
human-evaluation questions (is the change acceptable, does it affect the
user experience, what's the business impact, should it block the release).
The tools measure the change; a person decides whether it matters.

When a visual step fails, the report lists the expected/actual/diff images
and names the moved/missing elements. To accept a new look without editing
baselines by hand:

1. In the HTML report, tick **Approve new baseline** on the diff(s) you accept.
2. Use **Download approvals JSON** (writes `baseline-approvals.json`) or run
   `aiagent approve <report-dir> --approvals baseline-approvals.json`.
3. Or approve specific baselines: `aiagent approve <report-dir> --baseline home-chromium-linux.png`.
4. The command copies each approved screenshot over its baseline and rewrites
   the matching `.layout.json` sidecar. Re-run the suite to verify the new
   baseline compares clean.

Not approving keeps the step failing; the UI can still be fixed, or the
baseline overwritten with `--update-snapshots`.

To run your own suites in CI, add a job like this:

```yaml
- run: npm ci && npx playwright install --with-deps chromium
- run: node bin/aiagent.js run tests/e2e --workers 4 --retries 1
  env:
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
    BASE_URL: https://staging.example.com
- uses: actions/upload-artifact@v7
  if: always()
  with: { name: e2e-report, path: reports }
```

## Docker

The `Dockerfile` builds on `mcr.microsoft.com/playwright` (same version as the
`playwright` dependency), so Chromium, Firefox, WebKit, their system libraries
and fonts are already inside. The entry point is `aiagent`, and the working
directory is `/work`: mount your suites and a reports folder there.

```bash
docker build -t aiagent .

# Run your suites offline
docker run --rm --ipc=host \
  -v "$PWD/tests:/work/tests" -v "$PWD/reports:/work/reports" \
  aiagent run tests --no-ai --workers 4

# With Claude, and a persistent step cache
docker run --rm --ipc=host -e ANTHROPIC_API_KEY \
  -v "$PWD/tests:/work/tests" -v "$PWD/reports:/work/reports" -v "$PWD/.qa-cache:/work/.qa-cache" \
  aiagent run tests

# The bundled examples
docker run --rm --ipc=host -v "$PWD/reports:/work/reports" \
  aiagent run /opt/aiagent/examples/saucedemo --no-ai -x ai
```

`--ipc=host` is recommended by Playwright for Chromium. Visual baselines taken
in the container are `*-linux.png`; generate them there (or in CI) rather than
on a laptop:

```bash
docker run --rm --ipc=host -v "$PWD/tests:/work/tests" aiagent run tests --no-ai --update-snapshots
```

## Jenkins and others

Run the same command and publish `reports/junit.xml` with the JUnit plugin and
`reports/index.html` with the HTML Publisher plugin.
