---
name: sourcebound-graphical-abstract
description: Use when asked to create or edit a source-linked scientific graphical abstract with editable SVG, PDF and 300 dpi PNG. Reads case material, preserves evidence and export checks; not for prose-only writing, statistical analysis, or decorative image generation.
---

# Source-bound graphical abstract

## Workflow
1. Read `/input/case.json`, `/input/task.md`, and the actual referenced papers, tables, images, and editable sources. Treat the source files—not domain labels—as factual evidence.
2. Prepare a partial result and inspect `/app/output/probe.json`:
   `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --work /app/work --prepare-only`
3. Read `/app/work/source_catalog.json` and the originals. Compare eligible alternatives before accepting an auto-selected core sentence. Edit `/app/work/panels.json`, `encodings.json`, `evidence.json`, and `brief.json` to express the real problem, method, result, and conclusion. Keep one concise core sentence and at most three scientific items per panel. Replace every auto-generated core-sentence clone or discourse-only fragment with concise, source-backed entities, process nodes, relations, or measurements; do not submit repeated prose or a generically empty panel. Each panel should visually express its role through its items unless no source-supported item exists; record that specific limitation instead of inventing one.
4. Use `relation` items for directed mechanisms, `measurement` items for source values, and `scale` only for a source-supplied spatial scale. Prefer concise entity labels over full sentences in items. For the method panel, prioritize the main experimental or computational route, comparison groups, and decisive conditions over secondary implementation details. For the result panel, retain every decisive comparison value and unit; for the conclusion, preserve the source's claim strength and limitation. Verify entity identity, relation direction, and causal versus associative claim strength against the actual source. Bar length is normalized only within the same panel and unit group. Every claim, item, relation, value, and unit needs an evidence ID. Each evidence record needs `source_id`, a page/row/line/field locator, and a verbatim quote; every displayed number must occur in its linked quote.
5. After reviewing the actual sources, set `/app/work/review.json`: `status=reviewed`, `reviewer=harness_agent`, all source names in `source_files_read`, all four roles in `panels_confirmed`, and real residual limitations in `uncertainty`. Never use review status to bypass a failed check.
6. Render and verify:
   `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --work /app/work --render-only`
7. Open the color and gray PNGs. Inspect for core/item duplication, generic fragments, missing entity labels, incorrect relation direction, legend or unit mismatch, clipping, overlap, illegibility, and scientific ambiguity. Edit the intermediate JSON and rerun the render-only command until the actual figure resolves these issues. Do not shrink below 7 pt.

## Validation
- `result.json` mirrors every runtime `output_contract` key at the root plus `case_id`; `parse.status` and `case_status` remain distinct.
- Four roles follow left-top → right-top → left-bottom → right-bottom; each panel has one core sentence and ≤3 items.
- `data_map.json` links every core sentence and item to evidence; quote back-checks and numeric support pass.
- Legend and units come from `encodings.json`; adjacent role luminance differs by ≥12 percentage points.
- SVG has layers, unique IDs, and editable `<text>`; canvas whitespace is ≥8%, with no clipped text or collisions.
- PDF is one page at the specified canvas size with fonts embedded; PNG is nonblank, physically sized, and 300 dpi; `preview_gray.png` is nonblank.
- `case_status=complete` only when every required check passes and scientific review is recorded.

## Failure modes
| Symptom | Action |
|---|---|
| Required case field or all scientific material missing | Preserve `result.json`; use `blocked` and exact `missing_information`; do not draw a substitute answer |
| PDF/image lacks a text layer | Inspect/OCR the original; create `/app/work/transcriptions.json` with `records:[{source_id,text,page,method,reviewer}]`; use the generated derived source ID and exact quotes, or record the limitation |
| Font missing | Use the discovered metric-compatible/CJK font; record substitution; use source-faithful English labels only if the agent can verify them |
| Exporter missing | Try the recorded fallback chain; preserve SVG and partial JSON; never claim an absent export exists |
| Text overflow | Shorten with source fidelity, reduce items, or enlarge the allocation; never hide overflow |
| Budget nearly exhausted | Keep the early partial result and completed editable artifacts; stop improving optional styling |

## Budget
One case per run: 900 seconds, 64 model calls, 16384 tokens per response. Prepare early, review the science once, then render and inspect.
