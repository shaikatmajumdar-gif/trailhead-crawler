# trailhead-docs

Turn a **public Trailhead page** into a folder of **GitHub-Flavored-Markdown study guides** — one numbered sub-folder per badge, each with a summary of the learnings and a **fully answered quiz with explanations**, built for quick revision.

[![CI](https://github.com/shaikatmajumdar-gif/trailhead-crawler/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

## Contents

- [Synopsis](#synopsis)
- [How it works](#how-it-works)
- [Directory structure](#directory-structure)
- [Setup, build and test (uv + virtualenv)](#setup-build-and-test-uv--virtualenv)
- [CLI usage](#cli-usage)
- [Output format](#output-format)
- [Summarization backends](#summarization-backends)
- [Continuous integration](#continuous-integration)
- [Final analysis](#final-analysis)
- [Caveats and limitations](#caveats-and-limitations)

## Synopsis

Give the CLI a public Trailhead URL — a **Trailblazer profile**, a **trail**, a **trailmix**, or a single **module/project** — and it will:

1. **Visit each badge** linked from the page (Playwright/Chromium, Shadow-DOM aware, "Show more" expanded).
2. **Crawl recursively** — badge → unit pages (and, with `--follow-trails`, trails → badges) — and **de-duplicate** every URL (query strings, fragments, trailing slashes and locale prefixes are normalised) into one unique, ordered list.
3. **Discover the content tree before writing anything.** Trailmix items and trail milestones are read in page order and nested correctly: a **Task** (or trail milestone) is a parent whose following **Module / Project / Link** items are its children until the next Task; a Link is always terminal; and *any* item may be terminal (a Task with nothing beneath it, a lone Module, ...). Modules, projects and superbadges are split into their **sections (units)**; trails/trailmixes nested inside a listing are expanded too (depth- and cycle-guarded).
4. **Write nested, numbered folders that mirror that tree** (`01-…`, `02-…`). Every page — root, task, module, section, link — has the same institutional frame: table of contents, `Back to Top` links, Kindle-style navigation (parent / previous / next) top and bottom, and (for content pages) a summary plus a fully answered quiz with explanations. Landing pages carry a nested outline of everything beneath them. If the URL resolves to a single badge (e.g. one module), its landing page is the output root.
5. **External Link pages** are read when possible and summarised like any other page. When a site refuses automation (HTTP 403 bot protection), times out, serves a download or has too little text, the page is written as a *stub* (title, description, URL and a note explaining why) — the tool never tries to bypass bot protection.

Requires **Python ≥ 3.15** and uses modern features throughout: PEP 695 generics and `type` aliases, `asyncio.TaskGroup`, `except*`, `StrEnum`, `slots` dataclasses, `Self`, structural `match`, and deferred annotations.

## How it works

```mermaid
flowchart LR
    A[Public URL] --> B[Playwright fetcher]
    B --> C[Discover badges<br/>recursive + de-dupe]
    C --> D[Fetch units per badge]
    D --> E{Summarizer}
    E -->|ANTHROPIC_API_KEY| F[Claude: tool-use JSON, validated by pydantic]
    E -->|no key / failure| G[Offline extractive fallback]
    F --> H[GFM renderer]
    G --> H
    H --> I[NN-badge/README.md + index README.md]
```

## Directory structure

```text
trailhead_docs/
├── .github/workflows/ci.yml     # lint + mypy + tests (100% gate) + uv build
├── .gitignore
├── .python-version              # 3.15
├── pyproject.toml               # uv_build backend, deps, ruff, mypy
├── pytest.ini                   # asyncio auto mode, --cov-fail-under=100
├── README.md
├── src/trailhead_docs/
│   ├── __init__.py  __main__.py
│   ├── cli.py                   # Click: `generate`, `list`
│   ├── crawler.py               # recursive BFS crawl + de-duplication
│   ├── browser.py               # Playwright fetcher (retries, jitter, overlays)
│   ├── extract.py               # Shadow-DOM extraction JS + parsing
│   ├── summarizer.py            # Claude backend + offline fallback
│   ├── render.py                # strict GFM rendering
│   ├── pipeline.py  writer.py   # orchestration, atomic writes, resume
│   ├── urls.py  models.py  errors.py  retry.py
│   └── py.typed
└── tests/                       # 165 tests, 100% line + branch coverage
```

## Setup, build and test (uv + virtualenv)

Prerequisites: [uv](https://docs.astral.sh/uv/) ≥ 0.11 (it will fetch Python 3.15 if missing).

```bash
# 1. Create the virtualenv with Python 3.15 and install everything (incl. dev tools)
uv venv --python 3.15
uv sync                       # creates/updates uv.lock; installs into .venv

# 2. Install the browser Playwright drives (one-time, ~100 MB)
uv run playwright install chromium

# 3. Verify
uv run ruff check src tests && uv run ruff format --check src tests
uv run mypy
uv run pytest                 # fails if coverage < 100%

# 4. Build sdist + wheel into dist/
uv build

# Optional: install the wheel in a throw-away virtualenv
uv venv /tmp/th --python 3.15
uv pip install --python /tmp/th/bin/python dist/*.whl
/tmp/th/bin/trailhead-docs --version
```

Activating the virtualenv (`source .venv/bin/activate`) is optional; `uv run …` uses it automatically. On Linux CI, Chromium may also need system libraries: `uv run playwright install --with-deps chromium`.

## CLI usage

```text
trailhead-docs [--version] COMMAND [OPTIONS]

  generate URL   Crawl URL and write nested, numbered study-guide folders for all of its content.
  list URL       Crawl URL and print the discovered content tree (no files).
```

Instead of `URL` you can pass `--from-file PATH` (see [HTTP 403 on profile pages](#http-403-on-profile-pages)). Common crawl options (both commands): `--follow-trails/--no-follow-trails`, `--max-depth 0-6` (default 2), `--fetch-links/--no-fetch-links` (read external Link pages, default on), `--max-badges N`, `--concurrency 1-8` (default 3), `--timeout SECONDS` (default 30), `--headed`, `-v/--verbose`.

`generate` options: `-o/--output DIR` (default `trailhead_output`), `--backend [auto|claude|offline]`, `--model` (default: gateway model from Claude settings, else `claude-sonnet-5-5`), `--api-key-helper CMD`, `--no-claude-settings`, `--summary-concurrency 1-16` (default 4), `--quiz-size N` (default 8), `--max-chars N`, `--force` (re-summarise instead of reusing saved `.guide.json` summaries), `--fallback/--no-fallback`.

### Examples

```bash
# Preview what would be consumed (no files written)
trailhead-docs list "https://www.salesforce.com/trailblazer/<handle>"

# Generate guides with Claude for every badge on a profile
export ANTHROPIC_API_KEY=sk-ant-...
trailhead-docs generate "https://www.salesforce.com/trailblazer/<handle>" -o study

# No API key: deterministic offline summaries, trial run on 2 badges
trailhead-docs generate "https://trailhead.salesforce.com/content/learn/trails/build-apex-coding-skills" \
  --backend offline --max-badges 2 -o study

# Crawl trails linked from a page too, machine-readable page list
trailhead-docs list "<url>" --follow-trails --json
```

Real output (`list` on a module):

```text
$ trailhead-docs list https://trailhead.salesforce.com/content/learn/modules/apex_database
discovered 1 unique badge page(s)
badge 'Apex Basics & Database': 5 unit(s)
01 Apex Basics & Database [Module] https://trailhead.salesforce.com/content/learn/modules/apex_database
    - Get Started with Apex: https://trailhead.salesforce.com/content/learn/modules/apex_database/apex_database_intro
    - Use sObjects: https://trailhead.salesforce.com/content/learn/modules/apex_database/apex_database_sobjects
    - Manipulate Records with DML: https://trailhead.salesforce.com/content/learn/modules/apex_database/apex_database_dml
    - Write SOQL Queries: https://trailhead.salesforce.com/content/learn/modules/apex_database/apex_database_soql
    - Write SOSL Queries: https://trailhead.salesforce.com/content/learn/modules/apex_database/apex_database_sosl
6 unique page(s)
```

```text
$ trailhead-docs generate <url> -o study --backend offline
Done: 5 file(s) written, 0 summaries reused, 6 unique page(s) consumed -> study

study/
├── README.md                    # index of all badges (several badges)
├── 01-apex-basics-database/
│   ├── README.md                # badge landing: sections, combined checklist
│   ├── 01-intro/
│   │   ├── README.md            # section guide + answered quiz
│   │   └── .guide.json          # structured guide (enables resume)
│   └── 02-queries/ …
└── 02-…/
```

For a single module URL the layout is flatter: `study/README.md` is the module landing page and `study/01-<unit>/`, `study/02-<unit>/`, … are its sections.

A quiz entry in a generated guide:

```markdown
### Question 1

Describe the relationship between sObjects and Salesforce records.

- [ ] A. The name of an sObject field in Apex is the label of the field in Salesforce.
- [ ] B. A custom object's API Name and label are the same.
- [x] **C. Every record in Salesforce is natively represented as an sObject in Apex.** ✅

**Answer:** C

**Why:** …
```

**Exit codes:** `0` success · `1` runtime/summarizer error · `2` invalid URL / bad arguments · `3` private profile or no badges found · `4` blocked by the site's bot protection (HTTP 403) · `130` interrupted.

**Resume:** re-running skips sections whose `README.md` and `.guide.json` already exist (saving API cost) while still rebuilding the landing and index pages; use `--force` to regenerate. Writes are atomic (temp file + rename). Numbering follows discovery order, so use `--force` if the badge list changed.

### HTTP 403 on profile pages

`https://www.salesforce.com/trailblazer/<handle>` is protected by bot-detection (Akamai) that answers automated browsers with *Access Denied / HTTP 403*, even though the same page loads fine in your normal browser. The tool does **not** try to evade that protection; it stops immediately (exit code 4) and tells you what to do. Pages on `trailhead.salesforce.com` (modules, projects, trails, trailmixes) are crawled normally.

Workaround — give the tool the badge URLs yourself:

1. Open your public profile in your normal browser and copy the badge/module links into a text file, one URL per line (module, project, superbadge, trail and trailmix URLs are all accepted; unit URLs are mapped to their parent badge). A saved HTML copy of the page also works if it contains the links.
2. Run with `--from-file`:

```bash
trailhead-docs list     --from-file my_badges.txt
trailhead-docs generate --from-file my_badges.txt -o study
```

URLs are normalised and de-duplicated exactly as in a normal crawl, and the crawl then continues on `trailhead.salesforce.com`.

## Output format

Every page follows the same institutional frame: title → source note → top navigation (`↩️ Back to`, `⬅️ Previous`, `↪️ Next`) → `## 📋 Table of Contents` → sections, each ending with `[🔝 Back to **Top**](#-table-of-contents)` → bottom navigation.

- **Section (unit) page:** `[!IMPORTANT]` learning objective → 🧠 Key Learnings → 📖 Glossary → 💻 Code Examples → ✅ Quick Revision Checklist (task list) → 📝 Quiz (correct option ticked, `Answer`, `[!TIP]` *Why*) → 🔑 Answer Key → 🔗 Source.
- **Badge landing page:** the sections with their summaries and question counts, plus the combined revision checklist.
- **Container landing page** (root, trail, trailmix, task): a nested outline of everything beneath it (type, duration, points, question counts, sections of each module), plus source/date and warnings on the root.
- **Link page:** a full study guide when the page could be read, otherwise a stub with the reason.

```text
admin-prep/                           # trailmix landing (nested outline of everything)
├── 01-platform-administrator-exam-overview/README.md   # Link before any Task: terminal
├── 02-configuration-and-setup/       # Task: parent of the items that follow it
│   ├── README.md
│   ├── 01-agentforce-360-platform-basics/   # Module: landing + one folder per section
│   │   ├── README.md
│   │   └── 01-…/README.md
│   ├── 02-prepare-your-salesforce-org-for-users/   # Project
│   └── 04-view-and-manage-users/README.md          # Link (summary or stub)
└── 03-object-manager-and-lightning-app-builder/    # next Task ...
```

Re-running reuses saved summaries (`.guide.json` next to each page) and always re-renders the pages, so navigation stays consistent; a module or link shown under several Tasks is summarised once.

It is GitHub-Flavored Markdown: ATX headings, lists, task lists, pipe tables, fenced code (fence length adapts to the content), links, and GitHub alerts (`> [!NOTE]`, `[!IMPORTANT]`, `[!TIP]`). No raw HTML; model/scraped text has `<` neutralised, pipes escaped in tables, and stray backticks removed. A test parses a fully populated rendered guide with a CommonMark parser (tables enabled) and asserts it contains no HTML tokens.

## Signed-in trails (unlocked / personalised content)

Trailhead shows a signed-out browser only the milestone titles of some trails (for example a
trail that is locked until you finish the previous one). To read the steps you can see in your
own account, save your session once and reuse it:

```bash
trailhead-docs login                      # sign in in the window, then press a key in the terminal
trailhead-docs generate <trail-url> -o out   # picks up ~/.trailhead-docs/auth.json automatically
trailhead-docs generate <trail-url> -o out --auth-state /path/to/auth.json
```

The session file holds your cookies and is written with owner-only permissions; never commit it.

## Claude credentials

Resolved in this order, so the same setup as Claude Code works with no flags:

1. `--api-key-helper CMD` (or `TRAILHEAD_DOCS_API_KEY_HELPER`)
2. `apiKeyHelper` from `~/.claude/settings.json` (run without a shell; on a 401 mid-run it is re-run once for a fresh key)
3. `ANTHROPIC_API_KEY`

With a helper, `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS` and `ANTHROPIC_DEFAULT_SONNET_MODEL` are read from the environment or the settings `env` block, so gateways work out of the box. `--no-claude-settings` ignores the settings file. Keys are never printed. With `--backend auto`, a failing helper degrades to the offline summariser with a warning; `--backend claude` exits with code 1.

## Summarization backends

| Backend | When | Quiz & answers |
| --- | --- | --- |
| `claude` (default if credentials are found) | Authoritative study guides | Claude answers **every scraped knowledge-check question verbatim**, then adds questions up to `--quiz-size`, each with an explanation. Output is returned via a tool schema and validated by pydantic (automatic repair retries). |
| `offline` (default without a key, and the per-badge fallback if Claude fails) | Free, deterministic, no network | Extractive summary; scraped questions are answered by a **best-effort text-overlap heuristic**, and cloze questions are generated from key sentences. Every such guide carries a note saying so. |

## Continuous integration

`.github/workflows/ci.yml` runs on push to `main`, on pull requests and on merge queues. It uses `astral-sh/setup-uv`, creates the virtualenv exactly as in [Setup](#setup-build-and-test-uv--virtualenv) (`uv venv --python 3.15` + `uv sync --locked`, so CI fails if `uv.lock` is stale — commit it), then runs ruff, strict mypy, pytest (100% coverage gate from `pytest.ini`), `uv build`, and smoke-tests the built wheel in a clean virtualenv.

## Final analysis

- **Verified live** against `trailhead.salesforce.com`: module and trail crawls discovered badges and units, de-duplicated them, extracted unit text (including Lightning Web Component Shadow DOM) and the three knowledge-check questions per unit, and rendered valid guides. The browser layer is unit-tested with in-memory Playwright fakes; the injected extraction JavaScript is exercised only by live runs.
- **100% line and branch coverage** across 165 tests; ruff and `mypy --strict` are clean.
- Design choices: pluggable `Fetcher`/`Summarizer` protocols, bounded concurrency with polite jitter, retry with exponential back-off on transient failures only (5xx/429/timeouts — never 404), partial failures downgraded to warnings in the index, deterministic output ordering.

## Caveats and limitations

- **External Link pages** often cannot be read (bot protection, logins, videos, downloads, forms); they become stub pages rather than failing the run. Video content is not transcribed.
- **Profile pages on `www.salesforce.com` are bot-protected (HTTP 403)** — use `--from-file` (see above). Trail, trailmix, module and project URLs on `trailhead.salesforce.com` work directly.
- **The Trailblazer profile (and its badges) must be public.** Private profiles abort with exit code 3 and instructions. Pages that require login (e.g. superbadge challenges, hands-on org checks) cannot be read.
- **Trailhead does not publish quiz answers.** With Claude, answers come from the model reasoning over the unit text — they are very likely right but **not authoritative**; verify anything surprising against the module. Offline answers are a heuristic and can be wrong.
- Scraped DOM selectors depend on Trailhead's current markup (Lightning Web Components, quiz `fieldset`/radio groups). A redesign can require updating `EXTRACT_JS` in `src/trailhead_docs/extract.py`. Videos, images and interactive widgets are not captured.
- Profile-page crawling is untested against live profiles because of the bot protection above; `--from-file` is the supported path for profiles.
- Claude receives scraped Trailhead text, so API usage incurs cost and sends that content to Anthropic; `--max-chars` bounds it per badge.
- Respect Trailhead's terms of service and rate limits: the crawler is deliberately slow (default concurrency 3 with random delays). Generated guides are for personal study; Trailhead content remains © Salesforce.
- Chromium must be installed (`playwright install chromium`); this tool does not run on Python < 3.15.
