# Profile cards

One Python script generates all 26 self-contained SVG cards and the root README.
The images contain no JavaScript, external fonts, remote images or `foreignObject`.
GitHub displays SVG images but does not make their internal links clickable:
project, platform and social links therefore wrap the images in README HTML.

## Render

```sh
python -m pip install fonttools pillow
GITHUB_TOKEN="$(gh auth token)" python profile/render.py
```

Use Python 3.12. For an isolated installation, create a virtual environment first.
The daily Action supplies its own repository-scoped token. It stages and commits
**only `profile/cards/`**; after changing configuration locally, include the
regenerated root README in your own push if its links or content changed.
The Action has daily, manual and `profile/**` push triggers; bot commits do not
retrigger workflows when using `GITHUB_TOKEN`.

```sh
GITHUB_TOKEN="$(gh auth token)" STATIC=1 python profile/render.py
SAMPLE=1 OUTPUT_DIR=/tmp/profile-demo python profile/render.py
GITHUB_TOKEN="$(gh auth token)" OUTPUT_DIR=/tmp/profile-static STATIC=1 python profile/render.py
```

The first command replaces the card set with final-frame SVGs. The other two
write an explicit demo or a static preview to a separate directory.

`PROFILE_DATE=2026-12-07` fixes the calendar date for reproducible checks. A sample
run never calls the network. The script does not read tokens from `gh` itself.
Missing or failed GraphQL access produces a visible warning and omits unavailable
metrics, rather than inventing data. Avatar and achievements fail independently;
unavailable photos and achievement cards are omitted. Sample data is available
only by explicitly choosing `SAMPLE=1`. No token or raw API response is written to
the repository.
When a source becomes unavailable during a refresh of an existing card set, the
script fails **before writing anything**, preserving the last verified snapshot.
Snapshots carry their data date; an outage cannot silently replace them with
fake values. On a fresh output directory, unavailable sections are simply omitted.

## Personalize

Edit `config.json`, then rerun the script:

- Identity and conversation copy came from the previous README and public profile,
  with the role updated to Senior Solutions Engineer II / AI-focused engineer and
  college to University of Dayton as requested. Current learning: Copilot and
  Claude. College years are omitted.
- The four projects are the first four pinned public repositories at implementation
  time. Descriptions are shortened for layout; projects are intentionally configured,
  not silently replaced during refresh.
- Core tools reflect the previous README. The wider ecosystem is presented as an
  exploratory workbench, not as verified expertise or proficiency scores.
- Coding-platform counts and email are intentionally omitted. Platform cards are
  resource links to their homepages, not a claim of a verified account or activity.
  Add real profile URLs in place of those homepages if desired.
- Seven link buttons use authentic brand logos. GitHub, LinkedIn, DEV, Hashnode and
  X use existing public destinations; LeetCode and HackerRank are resource links.
- Agentic AI, Copilot and Claude have been added to the original 36 tools, for
  39 total. Agentic AI uses an original network glyph because it is a concept,
  not a brand with an official logo.
- Keep four roles, four question/answer pairs, three non-empty tech rings, four
  projects, four platforms and seven links. Font-metric wrapping is automatic;
  project descriptions must fit two lines.

## Data definitions

GitHub GraphQL supplies the last 365 dates of the contribution calendar, annual
commit contributions, all-time PRs/issues, followers, public repository count,
contributed-to repository count and account creation date. Owned public non-fork
repositories are paginated; stars and language **byte totals** include every page.
Language share is not proficiency. Private contributions appear only as permitted
by GitHub and the account's contribution visibility settings. Contributed-to totals
follow GitHub's API visibility rules.

The Tetris view aligns 53 Sunday-first weeks. Leading dates outside the loaded
calendar are empty and identified as unloaded in tooltips; future dates are blank.
Current streak allows today to remain unfinished; longest streak is explicitly
**within the loaded year**, not a fabricated all-time record.

The rank coin uses commits + 3×PRs + 4×stars + 2×followers, with boundaries
100 / 500 / 1,500 / 4,000 / 10,000 for B / B+ / A- / A / A+ / S.
Trophies use per-metric bronze/silver/gold thresholds in `render.py`; these are local
visual milestones, not GitHub awards. Achievement names/tiers are parsed from the
public achievements page; unavailable pages are omitted. Badge glyphs
are original line art, not copied GitHub achievement artwork.

## Accessibility and portability

Each SVG has an accessible title/description. README image alt text describes its
purpose. CSS animation stops under `prefers-reduced-motion: reduce`; SMIL scenes
switch to explicit still geometry. `STATIC=1` emits final-frame geometry and omits
all CSS keyframes and SMIL. Per-card fonts are subset to the exact characters used
for each weight; layout uses their `hmtx` advance widths with kerning/ligatures
disabled. Text stays as selectable text, rather than outline paths.
`text-rendering: geometricPrecision` prevents SVG's default per-glyph pixel
rounding from changing the measured advances in the browser.

Fonts are vendored WOFFs from the `@fontsource/bricolage-grotesque` (500/700/800)
and `@fontsource/fragment-mono` (400) npm packages, with their OFL licenses in
`fonts/`. Logo paths and original brand colors in `icons.json` come from
`simple-icons@11.15.0`, with the AI logo source version recorded on those entries
(CC0; see `icons-LICENSE`). Light brand colors are darkened
on cream balls. Logos are trademarks of their respective owners; use does not
imply endorsement. Photo pixels come from `avatars.githubusercontent.com`.

## Renderer checks

```sh
python -m unittest discover -s profile -v
```

These focused checks cover calendar alignment, streak boundaries, API pagination,
achievement tiers, exact font subsets, escaped text, coordinated Tetris resets,
failure-safe refreshes and all 26 final-frame SVGs.
