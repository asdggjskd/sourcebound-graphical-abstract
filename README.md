# Source-bound graphical abstract Skill

## Purpose and boundary

This Skill turns supplied scientific material into a four-role, single-page graphical abstract while preserving editable text, source evidence, explicit data encodings, and actual export checks. It supports source-faithful creation, iterative JSON-driven editing, and targeted source-preserving edits to an existing SVG. It does not infer missing experiments, perform statistical analysis, generate decorative substitutes for data, or use domain labels as evidence.

## Call sequence

The installed entry point is `/skills/weekly-skill/run.py`. One invocation handles one case.

```sh
python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --work /app/work --prepare-only
# The agent reads original sources and edits /app/work/*.json, then marks review.json reviewed.
python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output --work /app/work --render-only
```

For an existing-SVG edit, prepare as above, copy `work/edit_plan.template.json` to `work/edit_plan.json`, fill its targeted operations and evidence, then use the dedicated finalizer instead of `run.py --render-only`:

```sh
python3 /skills/weekly-skill/edit_svg.py --case /input/case.json --out /app/output --work /app/work
```

Without `--prepare-only` or `--render-only`, the entry point performs both phases. Such an unreviewed run remains `incomplete`; this is intentional. A default invocation with an existing reviewed work directory resumes it instead of overwriting the review. `result.json` is written before rendering so failures leave an honest partial deliverable.

## Inputs and scientific review

- `case.json`: `case_id` (or `id`), `output_contract`, and referenced local material. Common field aliases are tolerated, but runtime contract keys are mirrored verbatim.
- `task.md`: drawing or editing instructions, canvas constraints, and target context.
- Materials: text, Markdown, JSON, CSV/TSV, PDF, existing SVG, and image references. PDF extraction uses `pdftotext` or PyMuPDF; SVG text nodes receive element locators. For image-only PDFs or raster images, the agent can create `work/transcriptions.json` as `{"records":[{"source_id":"source-001","text":"reviewed transcription","page":1,"method":"ocr_or_native_visual_review","reviewer":"harness_agent"}]}`. The derived source inherits the original hash and requires exact quotes; unreviewed or unmatched transcriptions are rejected.
- `work/panels.json`: four roles, one core sentence each, and up to three items. Relation items distinguish activation/causation, inhibition, binding/association, and transport. Measurement items retain source value text and units; bar length is recomputed from source values using only within-panel, same-unit normalized magnitude.
- `work/evidence.json`: `id`, `claim`, `source_id`, page/row/line/field locator, and exact quote. Only whitespace normalization is allowed during back-checking.
- `work/edit_plan.json`: existing-SVG edit mode only. Operations are `set_text`, `set_attribute`, `set_style`, `remove_element`, `translate`, `set_geometry`, or `wrap_text`; every operation names an existing element ID, reason, and evidence IDs. The plan source hash must match the actual input, and untargeted identified elements must remain unchanged. For common SVG presentation properties, `set_style` also updates the same-named presentation attribute so fallback exporters render the requested style; both values are audited. `translate(dx,dy)` appends a layout-only transform without discarding an existing transform. `set_geometry(changes)` accepts tag-appropriate coordinates for text, tspan, rect, circle, ellipse, and line, rejects non-finite values and nonpositive extents, and does not alter scientific data. `wrap_text(max_width)` measures the actual selected font and creates editable tspans; optional `line_height` and `max_lines` constrain reflow, but excess lines fail instead of truncating. Wrapping refuses to remove identified descendants.
- `work/review.json`: records the native agent's source review and residual uncertainty. Existing-SVG edits additionally require `operations_confirmed=true`. This attestation does not override failed mechanical checks.

Illustrative item syntax (field names only; values must come from the actual case):

```json
{"id":"method-relation-1","kind":"relation","from":"Source entity","to":"Target entity","relation":"activate","evidence_ids":["ev-source-id"]}
{"id":"result-measurement-1","kind":"measurement","label":"Source group","value":42.0,"value_text":"42.0 arbitrary units","unit":"arbitrary units","evidence_ids":["ev-source-id"]}
```

Existing-SVG layout operations use explicit element IDs and SVG user units:

```json
{"op":"translate","id":"layer-results","dx":20,"dy":10,"reason":"Reviewed layout spacing","evidence_ids":["ev-task"]}
{"op":"set_geometry","id":"result-bar","changes":{"x":120,"width":480},"reason":"Reviewed layout dimensions","evidence_ids":["ev-task"]}
{"op":"wrap_text","id":"result-label","max_width":300,"line_height":1.22,"max_lines":4,"reason":"Fit all source-backed wording","evidence_ids":["ev-task"]}
```

Supported relation semantics are directional arrow for `activate`/`causes`, T-bar for `inhibit`, double-dot for `bind`/`associate`, and dashed heavy arrow for `transport`. Normalized lengths are derived at render time and need not be hand-computed.

## Outputs

`/app/output` contains `graphical_abstract.svg`, `graphical_abstract.pdf`, `graphical_abstract.png`, `preview_gray.png`, `panels.json`, `encodings.json`, `graph.json`, `evidence.json`, `sources.json`, `data_map.json`, `layout_audit.json`, `export_report.json`, `change_log.json`, `probe.json`, and `result.json` when the corresponding stages succeed. Existing input SVG is preserved as `source_original.svg` when supplied. Targeted edit mode also writes `edit_audit.json` with exact per-element before/after values, affected IDs, and untargeted-element checks; its PDF/PNG retain the source canvas dimensions. `edit_layout_audit.json` records before/after text measurements, canvas bounds, and text-text collisions. Pre-existing conditions are distinguished from new or worsened edit defects; the latter prevent `complete`. Text over its containing shape is not incorrectly classified as a text collision.

`data_map.json` connects panel/core/item IDs to evidence records in creation mode, or edited SVG element IDs to exact operations and evidence in existing-SVG mode. Source hashes and case version are recorded in `result.json`; before/after hashes are retained when the agent edits drafts. Repeated rendering from identical intermediate JSON produces identical SVG structure.

## Layout and encodings

The default canvas is 180 × 120 mm. Reading order is problem (left top), method (right top), result (left bottom), conclusion (right bottom). Four categorical accents have adjacent WCAG relative-luminance differences of at least 12 percentage points; neutral text/background colors are not data categories. Minimum text is 7 pt. The audit checks every text block's font size, clipping, text collisions, canvas bounds, and container bounds. Final whitespace verification uses the actual near-white raster fraction when available, with geometric panel spacing as a recorded fallback. Area encoding remains unused unless a source-backed sample size is explicitly added.

## Dependencies and fallbacks

Core case parsing, intermediate JSON, SVG generation, and validation use the Python standard library. Source-preserving SVG edits use `lxml` with external entities and network access disabled. Real text measurement uses Pillow when available; CJK support is checked with fontTools when available. Font discovery uses fontconfig and system fonts. Export tries CairoSVG, `rsvg-convert`, LibreOffice, and PyMuPDF; PDF rasterization uses Poppler or PyMuPDF. Pillow or PyMuPDF creates the gray preview. `probe.json` records actual modules, commands, versions, paths, and fonts for the running sandbox. Missing exporters or inspectors produce failed/not-checked verification, not false success.

## Result states and limitations

- `parse.status`: whether case/source input could be parsed.
- `case_status=complete`: all required scientific, evidence, layout, editability, and export checks pass and review is recorded.
- `incomplete`: artifacts exist but a required check or inspector remains unresolved.
- `blocked`: required input, output-contract mapping, readable scientific material, or a required panel is unavailable.
- `failed`: an unhandled runtime error occurred; the exact reason is preserved.

A source limitation belongs in `uncertainty`; a required missing field belongs in `missing_information`. Neither may be replaced with fabricated content. The Skill renders the scientific judgement supplied by the reviewing agent; heuristic draft selection alone is not considered adequate.

## Minimal synthetic example

See `examples/README.md`. Its entities and numbers are explicitly fictional and are not formal test answers or benchmark results.
