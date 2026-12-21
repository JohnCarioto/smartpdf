# Review log

smartpdf was designed and written with Gemini (Antigravity CLI, `agy`) and independently reviewed by a different model (Claude, high tier). Raw review outputs are in `docs/reviews/`; acceptance criteria and pre-flight in `docs/design/`.

| Stage | Reviewer | Result |
|---|---|---|
| Step 0 round 1 | Claude | FAIL: 2 BLOCKER, 5 MAJOR (pypdf assumed absent, no order tests, CI Pango, missing exit-code tests, skippable Rust tests) |
| Step 0 round 2 (+ feature ideas) | Claude | FAIL: 3 MAJOR (passthrough test, placement maths, document page defaults) |
| Step 0 round 3 | Claude | PASS (5 NITs folded into the build) |
| Code round 1 | Claude | FAIL: 1 BLOCKER (CI venv), 2 MAJOR (pwsh continuations, corrupt JPEG accepted by Rust passthrough) |
| Code round 2 | Claude | PASS (no BLOCKER/MAJOR; open NITs below) |

Open NITs / backlog after PASS: Python engine keeps all page canvases in memory (documented in README); JPEG with data after EOI (e.g. motion photos) falls back from passthrough to re-encode; Python and Rust may disagree on a JPEG with an empty scan; CI not yet exercised on macOS/Windows runners; a JPEG with a corrupted scan but intact markers is embedded as-is.

Idea research (no code copied) is summarised in `docs/design/RESEARCH_IDEAS.md`.
