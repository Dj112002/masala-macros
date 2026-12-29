"""Food-recognition evaluation: grade the vision step against the answer key (evals/dataset/labels.yaml).

For each photo the task runs recognition `runs` times (AI answers vary between runs), then evaluators
score it:

    recall            share of expected foods found          e.g. 1.0 = found dal, rice, cucumber, aloo
    decorations       decorations wrongly listed as food     e.g. 0   (dried chillies must NOT be listed)
    extra_items       foods listed that the key doesn't know e.g. 0.5 per run (not always wrong: worth a look)
    dish_key_stable   share of expected foods whose dish_key was identical in every run (cache hits!)
    portion_error     mean |estimate - true grams| / true grams, only for photos with weighed portions

Example: masala_dosa.jpg, 2 runs -> recall 1.0, decorations 0, dish_key_stable 1.0.

PORTION ACCURACY uses its own dataset of WEIGHED meals (evals/dataset/portions.yaml): every food was put on
a kitchen scale before the photo, so the AI's gram estimate can be compared with the truth. Portion size
drives every calorie number, so this is checked separately:

    portion_error     mean |estimate - weighed grams| / weighed grams   e.g. 0.18 = 18 % off on average
    portion_coverage  share of weighed foods the AI found (a missed food has no estimate to check)

Both gates fail if any expected photo/meal has no complete result (see evals/common.py).
"""

from __future__ import annotations

import statistics
import uuid
from pathlib import Path

import yaml
from langfuse import Evaluation

from app.services.image_processing import prepare_image
from app.services.recognition import NotFoodError, recognize_food
from evals.common import missing_items

DATASET_DIR = Path(__file__).resolve().parent / "dataset"
DATASET_NAME = "food-recognition"
PORTION_DATASET_NAME = "portion-accuracy"
REQUIRED_SCORES = ("recall", "decorations", "dish_key_stable")
PORTION_REQUIRED_SCORES = ("portion_error", "portion_coverage")


def matches(name: str, words: list[str]) -> bool:
    """Does a detected name match an answer-key entry? 'Dal tadka (lentils)' matches ['dal', 'lentil']."""
    n = name.lower()
    return any(w.lower() in n for w in words)


def grade(items: list[dict], label: dict) -> dict:
    """Grade ONE run's detected items (dicts) against the answer key for that photo."""
    eaten = [i for i in items if i.get("likely_eaten", True)]
    found = [any(matches(i["name"], e["any_of"]) for i in eaten) for e in label["expected"]]
    allowed = label["expected"] + label.get("optional", [])
    return {
        "recall": sum(found) / len(found) if found else 1.0,
        "missed": [e["any_of"][0] for e, ok in zip(label["expected"], found) if not ok],
        "extra": [i["name"] for i in eaten if not any(matches(i["name"], a["any_of"]) for a in allowed)],
        "decorations": [i["name"] for i in eaten if matches(i["name"], label.get("must_not", []))],
    }


def load_items() -> list[dict]:
    """Answer-key entries as experiment items: input = which photo, expected_output = the key."""
    labels = yaml.safe_load((DATASET_DIR / "labels.yaml").read_text())["images"]
    return [{"input": {"file": lab["file"], "cuisine": lab.get("cuisine")},
             "expected_output": {k: lab.get(k, []) for k in ("expected", "optional", "must_not")},
             "metadata": {"notes": lab.get("notes", "")}} for lab in labels]


def load_portion_items(path: Path | None = None) -> list[dict]:
    """Weighed meals as experiment items. Rejects incomplete entries instead of guessing (no weight = no item)."""
    data = yaml.safe_load((path or DATASET_DIR / "portions.yaml").read_text()) or {}
    items = []
    for n, meal in enumerate(data.get("meals") or [], start=1):
        where = f"portions.yaml meal {n} ({meal.get('file', 'no file')})"
        for key in ("file", "weighed_on", "items"):
            if not meal.get(key):
                raise ValueError(f"{where}: '{key}' is required")
        for food in meal["items"]:
            grams = food.get("grams")
            if not food.get("any_of") or not isinstance(grams, (int, float)) or grams <= 0:
                raise ValueError(f"{where}: every item needs any_of and a weighed grams value > 0, got {food}")
        items.append({"input": {"file": meal["file"], "cuisine": meal.get("cuisine")},
                      "expected_output": {"expected": meal["items"], "optional": meal.get("optional", []),
                                          "must_not": []},
                      "metadata": {"weighed_on": str(meal["weighed_on"]), "notes": meal.get("notes", "")}})
    return items


def item_input(item):
    """Experiment items are dicts locally and objects when they come from a Langfuse dataset."""
    return item["input"] if isinstance(item, dict) else item.input


def make_task(*, llm, prompt, max_side: int, runs: int):
    def task(*, item, **_):
        inp = item_input(item)
        image = prepare_image((DATASET_DIR / "images" / inp["file"]).read_bytes(), max_side=max_side)
        results = []
        for _ in range(runs):
            try:
                out = recognize_food(image, "", llm=llm, prompt=prompt, trace_id=uuid.uuid4().hex)
                results.append({"items": [i.model_dump() for i in out.result.items], "cost_usd": out.call.cost_usd})
            except NotFoodError:
                results.append({"items": [], "not_food": True, "cost_usd": None})
        return {"runs": results}
    return task


# ---- per-photo evaluators -------------------------------------------------------------------

def _grades(output, expected_output):
    return [grade(r["items"], expected_output) for r in output["runs"]]


def eval_recall(*, output, expected_output, **_):
    grades = _grades(output, expected_output)
    missed = sorted({m for g in grades for m in g["missed"]})
    return Evaluation(name="recall", value=statistics.mean(g["recall"] for g in grades),
                      comment=f"missed: {missed}" if missed else None)


def eval_decorations(*, output, expected_output, **_):
    listed = [d for g in _grades(output, expected_output) for d in g["decorations"]]
    return Evaluation(name="decorations", value=len(listed), comment=", ".join(listed) or None)


def eval_extra_items(*, output, expected_output, **_):
    grades = _grades(output, expected_output)
    extra = sorted({e for g in grades for e in g["extra"]})
    return Evaluation(name="extra_items", value=statistics.mean(len(g["extra"]) for g in grades),
                      comment=", ".join(extra) or None)


def eval_dish_key_stable(*, output, expected_output, **_):
    """For each expected food: was the dish_key the same in every run? (Stable keys = saved-table hits.)"""
    per_food = []
    for exp in expected_output["expected"]:
        keys = [next((i.get("dish_key") for i in r["items"] if matches(i["name"], exp["any_of"])), None)
                for r in output["runs"]]
        found = [k for k in keys if k]
        if found:
            per_food.append((exp["any_of"][0], found))
    if not per_food:
        return Evaluation(name="dish_key_stable", value=0.0, comment="no expected food found")
    stable = [len(set(keys)) == 1 for _, keys in per_food]
    unstable = [f"{food}: {sorted(set(keys))}" for (food, keys), ok in zip(per_food, stable) if not ok]
    return Evaluation(name="dish_key_stable", value=sum(stable) / len(stable), comment="; ".join(unstable) or None)


def eval_portion_error(*, output, expected_output, **_):
    """Only for answer-key foods with a weighed `grams` value."""
    errors = []
    for exp in expected_output["expected"]:
        if not exp.get("grams"):
            continue
        for r in output["runs"]:
            hit = next((i for i in r["items"] if matches(i["name"], exp["any_of"])), None)
            if hit:
                errors.append(abs(hit["est_grams"] - exp["grams"]) / exp["grams"])
    return [Evaluation(name="portion_error", value=statistics.mean(errors))] if errors else []


def eval_portion_coverage(*, output, expected_output, **_):
    """Share of weighed foods found, over all runs. Missed foods can't be portion-checked, so this keeps
    portion_error honest: 10 % error on half the foods is not a good result."""
    weighed = [e for e in expected_output["expected"] if e.get("grams")]
    if not weighed:
        return []
    found = [any(matches(i["name"], e["any_of"]) for i in r["items"]) for r in output["runs"] for e in weighed]
    missed = sorted({e["any_of"][0] for r in output["runs"] for e in weighed
                     if not any(matches(i["name"], e["any_of"]) for i in r["items"])})
    return [Evaluation(name="portion_coverage", value=sum(found) / len(found) if found else 0.0,
                       comment=f"missed: {', '.join(missed)}" if missed else None)]


ITEM_EVALUATORS = [eval_recall, eval_decorations, eval_extra_items, eval_dish_key_stable, eval_portion_error]
PORTION_EVALUATORS = [eval_portion_error, eval_portion_coverage]


# ---- whole-run evaluators (one number for the whole experiment) -------------------------------

def _values(item_results, name):
    return [e.value for r in item_results for e in r.evaluations if e.name == name]


def item_id(item) -> str:
    return item_input(item)["file"]


def make_run_summary(expected_files: list[str]):
    """Averages across photos; these are what the quality gate checks. A photo that crashed counts as
    recall 0 (it found nothing), and is listed in photos_missing."""
    expected_files = list(expected_files)

    def run_summary(*, item_results, **_):
        missing = missing_items(item_results, expected_files, item_id, REQUIRED_SCORES)
        recalls = _values(item_results, "recall")
        out = [Evaluation(name="photos_expected", value=len(expected_files)),
               Evaluation(name="photos_missing", value=len(missing), comment="; ".join(missing) or None),
               Evaluation(name="avg_recall", value=round(sum(recalls) / (len(expected_files) or 1), 4))]
        for name, agg, label in (("decorations", sum, "total_decorations"),
                                 ("dish_key_stable", statistics.mean, "avg_dish_key_stability"),
                                 ("portion_error", statistics.mean, "avg_portion_error")):
            vals = _values(item_results, name)
            if vals:
                out.append(Evaluation(name=label, value=round(agg(vals), 4)))
        return out
    return run_summary


def make_portion_summary(expected_files: list[str]):
    """Portion accuracy over ALL weighed meals; a meal without both scores is listed in meals_missing."""
    expected_files = list(expected_files)

    def run_summary(*, item_results, **_):
        missing = missing_items(item_results, expected_files, item_id, PORTION_REQUIRED_SCORES)
        out = [Evaluation(name="weighed_meals", value=len(expected_files)),
               Evaluation(name="meals_missing", value=len(missing), comment="; ".join(missing) or None)]
        for name, label in (("portion_error", "avg_portion_error"), ("portion_coverage", "avg_portion_coverage")):
            vals = _values(item_results, name)
            if vals:
                out.append(Evaluation(name=label, value=round(statistics.mean(vals), 4)))
        return out
    return run_summary


def portion_gate(summary: dict, thresholds: dict) -> list[str]:
    """Problems for the portion suite. Call only when there are at least min_weighed_meals meals."""
    problems = []
    if summary.get("meals_missing") is None:
        problems.append("the run summary is missing, so no meal can be trusted")
    elif summary["meals_missing"]:
        problems.append(f"{summary['meals_missing']} of {summary['weighed_meals']} weighed meals have no complete result")
    if summary.get("avg_portion_error") is None or summary["avg_portion_error"] > thresholds["max_portion_error"]:
        problems.append(f"portion error {summary.get('avg_portion_error')} > {thresholds['max_portion_error']}")
    if summary.get("avg_portion_coverage") is None or summary["avg_portion_coverage"] < thresholds["min_portion_coverage"]:
        problems.append(f"portion coverage {summary.get('avg_portion_coverage')} < {thresholds['min_portion_coverage']}")
    return problems


def gate(summary: dict, thresholds: dict) -> list[str]:
    """Problems compared with config/evals.yaml (empty list = pass). A missing number is a failure."""
    problems = []
    if summary.get("photos_missing") is None:
        problems.append("the run summary is missing, so no photo can be trusted")
    elif summary["photos_missing"]:
        problems.append(f"{summary['photos_missing']} of {summary['photos_expected']} photos have no complete result")
    if summary.get("avg_recall", 0) < thresholds["min_recall"]:
        problems.append(f"recall {summary.get('avg_recall')} < {thresholds['min_recall']}")
    if summary.get("total_decorations", 0) > thresholds["max_decorations"]:
        problems.append(f"decorations listed {summary['total_decorations']} > {thresholds['max_decorations']}")
    if summary.get("avg_dish_key_stability", 0) < thresholds["min_dish_key_stability"]:
        problems.append(f"dish_key stability {summary.get('avg_dish_key_stability')} < {thresholds['min_dish_key_stability']}")
    return problems
