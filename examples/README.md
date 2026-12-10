# Minimal invocation example

**Example only:** `case.json` and `source.txt` contain fictional entities and synthetic numbers. They are not formal test cases, prepared answers, or scientific findings.

From the Skill directory:

```sh
python3 run.py --case examples/case.json --out /tmp/example-output --work /tmp/example-work --prepare-only
```

Read `examples/source.txt` and `/tmp/example-work/source_catalog.json`. Edit the draft panels/evidence as needed, then record review in `/tmp/example-work/review.json` with all four roles in `panels_confirmed` and `source.txt` in `source_files_read`. Finish with:

```sh
python3 run.py --case examples/case.json --out /tmp/example-output --work /tmp/example-work --render-only
```

Expected illustrative outputs are an editable SVG, PDF, 300 dpi PNG, gray preview, source mappings, and a structured result. The generated status depends on actual checks and installed renderers; no pre-generated output is included in this package.
