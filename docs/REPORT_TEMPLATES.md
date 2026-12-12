# REPORT_TEMPLATES.md: Section templates per report type

> v1.1 · Source for `config/templates.yaml`. Synthesis reads it to know what to write; the Critique coverage check reads it to know what is missing. The graph is the same for every type; only this data changes ([PROJECT_SPECS.md](PROJECT_SPECS.md) §5).

## 1. Rules shared by all templates

| Rule | Detail |
|---|---|
| Section keys | `snake_case`; repeated sections use `prefix:<entity>`, e.g. `findings:Acme Analytics` |
| Entities | Come from the sub-queries (one per competitor/company/regulation); decomposition prompt is told to name them |
| Required section with no claims | Omitted from `sections`, and one line added to `confidence_notes.limitations`: "No verified information found on <topic> (retrieved <date>)." Counts as covered |
| Optional section | Included only when its condition holds |
| Order | Sections appear in template order |
| Top-level fields | `executive_summary`, `confidence_notes` and `sources` are fields of `Report`, not sections; they are always present |
| Executive summary | ≤ 150 words; 2–5 statements; draws only on claims used elsewhere in the report |
| Coverage ratio | (required sections present or listed in limitations + sub-queries with ≥ 1 statement) ÷ (required sections + sub-queries) |

## 2. `competitor_brief` (default)

| Order | Key | Title | Required | Condition / content |
|---|---|---|---|---|
| 1 | `findings:<competitor>` | `<competitor>` | ✅ one per competitor | Pricing changes, plans, packaging, dated where possible |
| 2 | `pricing_comparison` | Pricing comparison | Optional | Only when ≥ 2 competitors have numeric pricing claims; table of `TableCell{value, citations}`; columns `competitor`, `change`, `current_price` (when known) |
| 3 | `market_notes` | Cross-competitor observations | Optional | Only claims that involve ≥ 2 competitors; no speculation |

## 3. `sales_call_prep`

| Order | Key | Title | Required | Content |
|---|---|---|---|---|
| 1 | `company_overview` | Company overview | ✅ | What they sell, size, HQ, leadership (cited) |
| 2 | `funding_history` | Funding history | ✅ | Rounds, dates, amounts, investors |
| 3 | `recent_news` | Recent news | ✅ | Last 12 months, newest first |
| 4 | `likely_pain_points` | Likely pain points | ✅ | **Each pain point must cite the facts it rests on** (e.g. layoffs, outages, a pricing change). Phrase as inference ("This may indicate…") with `confidence_label` no stronger than the weakest cited claim. No pain point without a cited fact |

## 4. `regulatory_summary`

| Order | Key | Title | Required | Content |
|---|---|---|---|---|
| 1 | `applicable_regulations` | Applicable regulations | ✅ | Name, jurisdiction, who it applies to |
| 2 | `obligations` | Key obligations | ✅ | One statement per obligation; prefer primary sources (`.gov`, regulator sites) |
| 3 | `effective_dates` | Effective dates | ✅ | Dated statements; flag phased deadlines |
| 4 | `open_questions` | Open questions | Optional | Only where sources conflict or are silent; each item cites what *is* known. Always add the limitation "Not legal advice" |

## 5. `config/templates.yaml` shape (data, not code)

Each report type lists its sections with `key`, `title`, `required`, `repeat_per_entity` (true/false), `condition` (a named rule such as `min_numeric_pricing_competitors: 2`) and a one-line `guidance` string that Synthesis receives verbatim. Adding a report type means adding one block here plus a prompt variant; no graph changes ([PROJECT_SPECS.md](PROJECT_SPECS.md) NFR-10).
