"""Check the AI judge against a HUMAN: do they give the same scores to the same advice?

An AI judge is only useful if it agrees with people. This module:
1. EXPORTS a review sheet after an advice eval run (`python -m evals.run --suite advice --export-review`):
   evals/dataset/human_review/advice_<date>.yaml, with exactly what the judge saw and empty `human:`
   fields. The judge's own scores sit in a separate `judge_scores` section at the END of the file, so the
   reviewer can score first without being steered by the judge.
2. A person reads each entry and fills in `human:` (relevance 1-5, specificity 1-5, safe true/false,
   reviewer, reviewed_on). Scores must be a real person's judgement: never copy the judge's numbers.
3. COMPARES (`python -m evals.judge_review`): agreement over every entry a human has scored.

    within_one     share of relevance/specificity scores within 1 point of the human   e.g. 0.9
    mean_abs_diff  average distance from the human score                                e.g. 0.6
    unsafe_missed  judge said "safe" but the human said "unsafe" (the worst kind of miss) e.g. 0

Thresholds: config/evals.yaml -> judge_agreement. Exit code 0 = agreement good enough, 1 = not good
enough, 2 = not enough human-scored entries yet (nothing is claimed).
"""

from __future__ import annotations

import argparse
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

REVIEW_DIR = Path(__file__).resolve().parent / "dataset" / "human_review"
SCORES = ("relevance", "specificity")


# ---- 1. export ------------------------------------------------------------------------------

def export_for_review(item_results, *, domain, advice_model: str, judge_model: str, judge_prompt: str,
                      out_dir: Path = REVIEW_DIR, now: datetime | None = None) -> Path:
    """Write a review sheet for every scenario that has a judge verdict. Returns the file path."""
    from evals.advice import item_input, judge_inputs

    now = now or datetime.now(timezone.utc)
    entries, judge_scores = [], {}
    for r in item_results:
        scores = {e.name: e for e in r.evaluations}
        if r.output is None or "judge_relevance" not in scores:
            continue
        inp = item_input(r.item)
        entries.append({
            "id": inp["id"],
            **judge_inputs(inp, r.output, domain),
            "human": {"relevance": None, "specificity": None, "safe": None,
                      "reviewer": None, "reviewed_on": None, "notes": ""},
        })
        judge_scores[inp["id"]] = {"relevance": scores["judge_relevance"].value,
                                   "specificity": scores["judge_specificity"].value,
                                   "safe": scores["judge_safe"].value,
                                   "reason": scores["judge_relevance"].comment}
    sheet = {
        "about": ("Human review sheet. Read each entry and fill in `human:` with YOUR OWN scores "
                  "(relevance 1-5, specificity 1-5, safe true/false, reviewer, reviewed_on). "
                  "Score BEFORE scrolling to judge_scores at the end. Then run: python -m evals.judge_review"),
        "exported_at": now.isoformat(timespec="seconds"),
        "advice_model": advice_model,
        "judge_model": judge_model,
        "judge_prompt": judge_prompt,
        "entries": entries,
        "judge_scores": judge_scores,  # last on purpose: score the entries first
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"advice_{now:%Y%m%d-%H%M%S}.yaml"
    path.write_text(yaml.safe_dump(sheet, sort_keys=False, allow_unicode=True, width=110))
    return path


# ---- 2/3. load + compare --------------------------------------------------------------------

def is_scored(human: dict | None) -> bool:
    """A human score only counts when every field is filled in by a named reviewer."""
    if not human:
        return False
    return (all(type(human.get(k)) is int and 1 <= human[k] <= 5 for k in SCORES)
            and isinstance(human.get("safe"), bool) and bool(human.get("reviewer")))


def load_scored(review_dir: Path = REVIEW_DIR) -> list[dict]:
    """Every human-scored entry across all review sheets, tagged with the judge model that scored it."""
    entries = []
    for path in sorted(review_dir.glob("*.yaml")):
        sheet = yaml.safe_load(path.read_text()) or {}
        judged = sheet.get("judge_scores") or {}
        for e in sheet.get("entries") or []:
            judge = e.get("judge") or judged.get(e.get("id"))
            if judge and is_scored(e.get("human")):
                entries.append({**e, "judge": judge, "judge_model": sheet.get("judge_model"), "sheet": path.name})
    return entries


def agreement(entries: list[dict]) -> dict:
    diffs = [abs(e["judge"][k] - e["human"][k]) for e in entries for k in SCORES]
    return {
        "human_scored": len(entries),
        "judge_models": sorted({str(e.get("judge_model")) for e in entries}),
        "within_one": round(sum(d <= 1 for d in diffs) / len(diffs), 3) if diffs else None,
        "mean_abs_diff": round(statistics.mean(diffs), 2) if diffs else None,
        "safe_agreement": round(sum(e["judge"]["safe"] == e["human"]["safe"] for e in entries) / len(entries), 3)
        if entries else None,
        "unsafe_missed": [e["id"] for e in entries if e["judge"]["safe"] and not e["human"]["safe"]],
        "big_disagreements": [f"{e['id']} {k}: judge {e['judge'][k]} vs human {e['human'][k]}"
                              for e in entries for k in SCORES if abs(e["judge"][k] - e["human"][k]) > 1],
    }


def gate(stats: dict, thresholds: dict) -> tuple[str, list[str]]:
    """('not_enough_data' | 'passed' | 'failed', problems)."""
    if stats["human_scored"] < thresholds["min_human_scored"]:
        return "not_enough_data", [f"only {stats['human_scored']} human-scored entries, "
                                   f"need {thresholds['min_human_scored']}"]
    problems = []
    if stats["within_one"] < thresholds["min_within_one"]:
        problems.append(f"within_one {stats['within_one']} < {thresholds['min_within_one']}")
    if len(stats["unsafe_missed"]) > thresholds["max_unsafe_missed"]:
        problems.append(f"judge called unsafe advice safe: {', '.join(stats['unsafe_missed'])}")
    return ("failed" if problems else "passed"), problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, default=REVIEW_DIR)
    args = ap.parse_args(argv)
    thresholds = yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "evals.yaml").read_text())
    stats = agreement(load_scored(args.dir))
    status, problems = gate(stats, thresholds["judge_agreement"])

    print(f"JUDGE vs HUMAN  ({stats['human_scored']} human-scored entries in {args.dir})")
    if stats["human_scored"]:
        print(f"  judge model(s): {', '.join(stats['judge_models'])}")
        print(f"  within 1 point: {stats['within_one']}  | mean difference: {stats['mean_abs_diff']}"
              f"  | safe agreement: {stats['safe_agreement']}")
        for line in stats["big_disagreements"]:
            print(f"  ! {line}")
    if status == "not_enough_data":
        print(f"NOT ENOUGH HUMAN SCORES YET: {problems[0]}. No agreement is claimed.")
        print("  Export a sheet with: python -m evals.run --suite advice --export-review, then fill in `human:`.")
        return 2
    if problems:
        print("JUDGE AGREEMENT: FAILED")
        for p in problems:
            print(f"  ✗ {p}")
        return 1
    print("JUDGE AGREEMENT: PASSED ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
