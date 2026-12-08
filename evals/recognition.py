"""Food-recognition evaluation: grade the vision step against the answer key (evals/dataset/labels.yaml).

For each photo the task runs recognition `runs` times (AI answers vary between runs), then evaluators
score it:

    recall            share of expected foods found          e.g. 1.0 = found dal, rice, cucumber, aloo
    decorations       decorations wrongly listed as food     e.g. 0   (dried chillies must NOT be listed)
    extra_items       foods listed that the key doesn't know e.g. 0.5 per run (not always wrong: worth a look)
    dish_key_stable   share of expected foods whose dish_key was identical in every run (cache hits!)
    portion_error     mean |estimate - true grams| / true grams, only for photos with weighed portions

Example: masala_dosa.jpg, 2 runs -> recall 1.0, decorations 0, dish_key_stable 1.0.
"""

from __future__ import annotations

import statistics
import uuid
from pathlib import Path

import yaml
from langfuse import Evaluation

from app.services.image_processing import prepare_image
from app.services.recognition import NotFoodError, recognize_food

DATASET_DIR = Path(__file__).resolve().parent / "dataset"
DATASET_NAME = "food-recognition"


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


ITEM_EVALUATORS = [eval_recall, eval_decorations, eval_extra_items, eval_dish_key_stable, eval_portion_error]


# ---- whole-run evaluators (one number for the whole experiment) -------------------------------

def _values(item_results, name):
    return [e.value for r in item_results for e in r.evaluations if e.name == name]


def run_summary(*, item_results, **_):
    """Averages across photos; these are what the quality gate checks."""
    out = []
    for name, agg, label in (("recall", statistics.mean, "avg_recall"),
                             ("decorations", sum, "total_decorations"),
                             ("dish_key_stable", statistics.mean, "avg_dish_key_stability"),
                             ("portion_error", statistics.mean, "avg_portion_error")):
        vals = _values(item_results, name)
        if vals:
            out.append(Evaluation(name=label, value=round(agg(vals), 4)))
    return out


def gate(summary: dict, thresholds: dict) -> list[str]:
    """Problems compared with config/evals.yaml (empty list = pass)."""
    problems = []
    if summary.get("avg_recall", 0) < thresholds["min_recall"]:
        problems.append(f"recall {summary.get('avg_recall')} < {thresholds['min_recall']}")
    if summary.get("total_decorations", 0) > thresholds["max_decorations"]:
        problems.append(f"decorations listed {summary['total_decorations']} > {thresholds['max_decorations']}")
    if summary.get("avg_dish_key_stability", 0) < thresholds["min_dish_key_stability"]:
        problems.append(f"dish_key stability {summary.get('avg_dish_key_stability')} < {thresholds['min_dish_key_stability']}")
    return problems
