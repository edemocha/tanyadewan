# Golden set

`questions.jsonl`: one question per line, **written by hand** (CLAUDE.md). Claude may suggest candidates in a
separate file, but never adds them here and never writes reference answers without flagging them for review.

```json
{"id": "q001", "lang": "ms|en|mixed", "type": "factual|speaker|timeline|multi_turn|unanswerable|bait|cross_lingual",
 "question": "...", "filters": {"date_from": null, "date_to": null, "speaker_id": null, "party": null},
 "relevant_turn_ids": ["DR-2025-11-03:0100"], "expected_speakers": ["speaker-id"],
 "reference_answer": "...", "answerable": true}
```

- Turn IDs come from `data/processed/turns/*.jsonl` (the sessions view at `/sidang/<id>#<turn_id>` shows them in the URL).
- Aim for at least 100: about a third each BM, English, mixed; ~10% unanswerable, ~10% bait.
- Only sittings that are indexed can be answered (see `/api/status`).
- If a re-parse shifts turn IDs, remap by (sitting date, speaker, text offset), never regenerate.

## Labelling

`uv run python eval/label.py` walks `candidates.md` one question at a time: keep, edit or reject it, then judge a
pooled set of turns (y/n). The pool is every retrieval config's top 10 plus a sample of keyword matches, shuffled,
with rank and source hidden, so the labels don't favour the system being measured. Your answers are saved after
every turn (`.labelling/`), so you can quit any time and pick up later. `--list` shows progress, `--only C05` does one.

The labeller searches whatever index `config.yaml` points at. Label against the same index you evaluate.

## Running and publishing

    uv run python eval/run_eval.py     # tables + per-question JSONL in eval/results/
    uv run python eval/publish.py      # README-ready tables from the newest run

Recall is pooled: it is measured against the relevant turns the pool surfaced, not every relevant turn in
Hansard. Say so next to the numbers.
