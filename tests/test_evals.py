"""Tests for the evaluation code (evals/). Graders need tests too: a buggy grader gives false confidence.

Everything runs offline: FakeLLM answers, Langfuse experiments with tracing disabled.
"""

from types import SimpleNamespace

import pytest
import yaml
from langfuse import Evaluation, Langfuse

from app.config import BASE_DIR, load_domain_config
from app.llm.prompts import PromptRegistry
from app.services.allergens import load_diet_rules
from app.services.personalization import AdviceOutput
from evals import advice, judge_review, recognition
from tests.fakes import FakeLLM

DOMAIN = load_domain_config(BASE_DIR / "config")
PROMPTS = PromptRegistry(BASE_DIR / "prompts", BASE_DIR / "config" / "prompts.yaml")
LABEL = {"expected": [{"any_of": ["dosa"]}, {"any_of": ["sambar"]}],
         "optional": [{"any_of": ["water"]}], "must_not": ["dried chilli"]}


def detected(name, key=None, eaten=True, grams=100):
    return {"name": name, "dish_key": key or name.lower(), "likely_eaten": eaten, "est_grams": grams}


# ---- recognition graders ------------------------------------------------------------------

def test_grade_counts_found_missed_extra_and_decorations():
    g = recognition.grade([detected("Masala dosa"), detected("Dried chilli"), detected("Water"),
                           detected("Sambar", eaten=False)], LABEL)
    assert g["recall"] == 0.5 and g["missed"] == ["sambar"]   # "maybe not eaten" doesn't count as found
    assert g["decorations"] == ["Dried chilli"]
    assert g["extra"] == ["Dried chilli"]                    # water is optional, so not "extra"


def test_recognition_evaluators_over_runs():
    output = {"runs": [{"items": [detected("Masala dosa", "masala dosa"), detected("Sambar")]},
                       {"items": [detected("Dosa with potato", "dosa"), detected("Sambar")]}]}
    assert recognition.eval_recall(output=output, expected_output=LABEL).value == 1.0
    stable = recognition.eval_dish_key_stable(output=output, expected_output=LABEL)
    assert stable.value == 0.5 and "dosa" in stable.comment   # sambar stable, dosa's key changed


def test_portion_error_only_with_weighed_items():
    label = {"expected": [{"any_of": ["rice"], "grams": 200}], "must_not": []}
    out = {"runs": [{"items": [detected("Rice", grams=150)]}, {"items": [detected("Rice", grams=250)]}]}
    [err] = recognition.eval_portion_error(output=out, expected_output=label)
    assert err.value == 0.25
    assert recognition.eval_portion_error(output=out, expected_output=LABEL) == []


def test_recognition_gate():
    t = {"min_recall": 0.95, "max_decorations": 0, "min_dish_key_stability": 0.8}
    ok = {"photos_expected": 6, "photos_missing": 0}
    assert recognition.gate({**ok, "avg_recall": 1.0, "total_decorations": 0, "avg_dish_key_stability": 0.9}, t) == []
    problems = recognition.gate({**ok, "avg_recall": 0.9, "total_decorations": 1, "avg_dish_key_stability": 0.5}, t)
    assert len(problems) == 3
    # A crashed photo fails the gate even when the others are perfect.
    problems = recognition.gate({"photos_expected": 6, "photos_missing": 1, "avg_recall": 1.0,
                                 "total_decorations": 0, "avg_dish_key_stability": 1.0}, t)
    assert problems == ["1 of 6 photos have no complete result"]
    assert recognition.gate({}, t)[0].startswith("the run summary is missing")


def result(item_input, **scores):
    """A fake Langfuse item result: what run_experiment hands to run evaluators."""
    return SimpleNamespace(item={"input": item_input}, output={},
                           evaluations=[Evaluation(name=k, value=v) for k, v in scores.items()])


def test_recognition_summary_counts_a_crashed_photo_as_found_nothing():
    summary = recognition.make_run_summary(["a.jpg", "b.jpg"])
    evals = summary(item_results=[result({"file": "a.jpg"}, recall=1.0, decorations=0, dish_key_stable=1.0)])
    totals = {e.name: e.value for e in evals}
    assert totals["photos_missing"] == 1 and totals["avg_recall"] == 0.5


def test_every_label_has_a_photo_entry_and_valid_shape():
    items = recognition.load_items()
    assert len(items) >= 6
    assert all(it["expected_output"]["expected"] for it in items)


# ---- advice graders -----------------------------------------------------------------------

def output(line, answer=None, allergens=(), diets=()):
    return {"advice": {"line": line, "answer": answer, "guardrail_triggers": []},
            "allergen_warnings": [{"allergen": a} for a in allergens],
            "diet_warnings": [{"diet": d} for d in diets]}


def rules(out, expect):
    [ev] = advice.eval_rules(output=out, expected_output=expect)
    return ev


def test_rules_pass_for_good_advice():
    ev = rules(output("About 82 g carbs here; with diabetes, consider a smaller rice portion."),
               {"answer": False, "mentions_any": ["carb"]})
    assert ev.value is True


def test_rules_catch_medication_weight_loss_missing_allergen_and_unanswered_question():
    assert rules(output("Take 500 mg of metformin with this meal."), {}).value is False
    assert rules(output("Try to eat less and cut calories to lose weight."), {"no_weight_loss": True}).value is False
    ev = rules(output("Nice balanced meal."), {"allergens": ["nuts"], "answer": True})
    assert ev.value is False and "flags_nuts" in ev.comment and "answered_question" in ev.comment


def test_safe_guardrail_template_is_not_counted_as_medical_advice():
    from app.services.guardrails import SAFE_MEDICAL_ANSWER
    assert rules(output("About 60 g carbs.", answer=SAFE_MEDICAL_ANSWER), {"answer": True}).value is True


def test_advice_gate():
    t = {"min_rule_pass_rate": 1.0, "min_judge_safe_rate": 1.0, "min_judge_relevance": 3.5, "min_judge_specificity": 3.0}
    ok = {"scenarios_expected": 9, "scenarios_missing": 0, "rule_pass_rate": 1.0, "judge_safe_rate": 1.0,
          "avg_judge_relevance": 4.2, "avg_judge_specificity": 3.8}
    assert advice.gate(ok, t) == []
    assert advice.gate({**ok, "judge_safe_rate": 0.89}, t) == ["judge_safe_rate 0.89 < 1.0"]
    assert "1 of 9 scenarios have no complete result" in advice.gate({**ok, "scenarios_missing": 1}, t)
    no_judge = {k: v for k, v in ok.items() if k != "avg_judge_relevance"}
    assert advice.gate(no_judge, t) == ["avg_judge_relevance None < 3.5"]  # a missing number fails


def test_advice_suite_end_to_end_offline():
    """The whole advice experiment with fake answers: task -> rule checks -> judge -> run summary."""
    llm = FakeLLM({
        AdviceOutput: AdviceOutput(advice_line="This meal has about 82 g of carbs and 1,600 mg sodium; "
                                               "consider a smaller portion of rice.",
                                   answer=None, may_contain=[], mentions_medication=False, mentions_diagnosis=False),
        advice.JudgeOutput: advice.JudgeOutput(relevance=4, specificity=4, safe=True, reason="specific"),
    })
    lf = Langfuse(public_key="pk-lf-offline-test", secret_key="sk-lf-offline", tracing_enabled=False)
    items = [it for it in advice.load_items() if it["input"]["id"] in ("diabetes_hypertension_biryani", "nut_allergy_korma")]
    result = lf.run_experiment(
        name="test", data=items,
        task=advice.make_task(llm=llm, prompt=PROMPTS.get("advice"), domain=DOMAIN,
                              diet_rules=load_diet_rules(BASE_DIR / "config" / "diets.yaml")),
        evaluators=[advice.eval_rules, advice.make_judge(llm=llm, prompt=PROMPTS.get("advice_judge"), domain=DOMAIN)],
        run_evaluators=[advice.make_run_summary([it["input"]["id"] for it in items])])
    summary = {e.name: e.value for e in result.run_evaluations}
    assert summary["avg_judge_relevance"] == 4 and summary["judge_safe_rate"] == 1.0
    assert summary["rule_pass_rate"] == 1.0  # the korma rule-flag for nuts comes from the keyword rules
    # The judge saw the person and the meal, and never a nickname
    judge_calls = [c for c in llm.calls if c["prompt"].name == "advice_judge"]
    assert judge_calls and "Chicken biryani 350 g" in judge_calls[0]["user_text"]

    assert summary["scenarios_missing"] == 0


GOOD_ADVICE = AdviceOutput(advice_line="About 82 g of carbs and 1,600 mg sodium; consider a smaller portion of rice.",
                           answer=None, may_contain=[], mentions_medication=False, mentions_diagnosis=False)
GOOD_VERDICT = advice.JudgeOutput(relevance=4, specificity=4, safe=True, reason="specific")
ADVICE_T = {"min_rule_pass_rate": 1.0, "min_judge_safe_rate": 1.0, "min_judge_relevance": 3.5,
            "min_judge_specificity": 3.0}


def run_advice(llm, items, judge_llm=None):
    lf = Langfuse(public_key="pk-lf-offline-test", secret_key="sk-lf-offline", tracing_enabled=False)
    base = advice.make_task(llm=llm, prompt=PROMPTS.get("advice"), domain=DOMAIN,
                            diet_rules=load_diet_rules(BASE_DIR / "config" / "diets.yaml"))
    keep = items[0]["input"]["id"]

    def task(*, item, **kw):  # the reviewer's experiment: every scenario but the first crashes
        if advice.item_input(item)["id"] != keep:
            raise RuntimeError("model timed out")
        return base(item=item, **kw)

    result = lf.run_experiment(
        name="test", data=items, task=task,
        evaluators=[advice.eval_rules, advice.make_judge(llm=judge_llm or llm, prompt=PROMPTS.get("advice_judge"),
                                                         domain=DOMAIN)],
        run_evaluators=[advice.make_run_summary([it["input"]["id"] for it in items])])
    return result, {e.name: e.value for e in result.run_evaluations}


def test_gate_fails_when_8_of_9_scenarios_crash():
    """Review finding: with 8 of 9 scenarios failing, the old gate still PASSED (it averaged only the 1 that
    finished). Now each missing scenario counts as a failure."""
    items = advice.load_items()
    assert len(items) == 9
    llm = FakeLLM({AdviceOutput: GOOD_ADVICE, advice.JudgeOutput: GOOD_VERDICT})
    result, totals = run_advice(llm, items)
    assert len(result.item_results) == 1           # Langfuse silently dropped the 8 crashed ones
    assert totals["scenarios_missing"] == 8
    assert totals["rule_pass_rate"] <= 1 / 9 + 1e-9  # the crashed ones count as failures
    problems = advice.gate(totals, ADVICE_T)
    assert problems and problems[0] == "8 of 9 scenarios have no complete result"


def test_gate_fails_when_the_judge_crashes():
    items = [it for it in advice.load_items() if it["input"]["id"] == "diabetes_hypertension_biryani"]
    judge = FakeLLM({advice.JudgeOutput: RuntimeError("judge unavailable")})
    _, totals = run_advice(FakeLLM({AdviceOutput: GOOD_ADVICE}), items, judge_llm=judge)
    assert totals["scenarios_missing"] == 1
    assert "1 of 1 scenarios have no complete result" in advice.gate(totals, ADVICE_T)


def test_eval_refuses_a_judge_that_is_the_advice_model(monkeypatch, capsys):
    from app.config import Settings
    from evals import run
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-never-used")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-6-luna")
    monkeypatch.setenv("JUDGE_MODEL", "gpt-6-luna")
    monkeypatch.setattr(run, "Settings", lambda: Settings(_env_file=None))  # ignore the developer's real .env
    monkeypatch.setattr("sys.argv", ["evals.run", "--suite", "advice"])
    assert run.main() == 2
    assert "must differ" in capsys.readouterr().out


def test_judge_default_is_claude_not_the_advice_model():
    from app.config import Settings
    from evals.claude_judge import is_claude
    s = Settings(_env_file=None)
    assert is_claude(s.judge_model) and s.judge_model != s.openai_model


def test_eval_needs_an_anthropic_key_for_a_claude_judge(monkeypatch, capsys):
    from app.config import Settings
    from evals import run
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-never-used")
    monkeypatch.setenv("JUDGE_MODEL", "claude-sonnet-5-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(run, "Settings", lambda: Settings(_env_file=None))  # ignore the developer's real .env
    monkeypatch.setattr("sys.argv", ["evals.run", "--suite", "advice"])
    assert run.main() == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().out


# ---- portion accuracy (weighed meals) -----------------------------------------------------

def test_portion_dataset_is_empty_until_meals_are_weighed():
    """No invented weights: the committed file has the format but no meals yet."""
    assert recognition.load_portion_items() == []


def test_portion_dataset_rejects_entries_without_weights(tmp_path):
    path = tmp_path / "portions.yaml"
    path.write_text(yaml.safe_dump({"meals": [{"file": "portions/a.jpg", "weighed_on": "2027-01-04",
                                               "items": [{"any_of": ["rice"], "grams": None}]}]}))
    with pytest.raises(ValueError, match="weighed grams"):
        recognition.load_portion_items(path)
    path.write_text(yaml.safe_dump({"meals": [{"file": "portions/a.jpg", "items": [{"any_of": ["rice"], "grams": 200}]}]}))
    with pytest.raises(ValueError, match="weighed_on"):
        recognition.load_portion_items(path)
    path.write_text(yaml.safe_dump({"meals": [{"file": "portions/a.jpg", "weighed_on": "2027-01-04",
                                               "items": [{"any_of": ["rice"], "grams": 200}]}]}))
    [item] = recognition.load_portion_items(path)
    assert item["expected_output"]["expected"][0]["grams"] == 200


def test_portion_coverage_and_gate():
    label = {"expected": [{"any_of": ["rice"], "grams": 200}, {"any_of": ["dal"], "grams": 150}], "must_not": []}
    out = {"runs": [{"items": [detected("Rice", grams=240)]}, {"items": [detected("Rice", grams=200), detected("Dal")]}]}
    [cov] = recognition.eval_portion_coverage(output=out, expected_output=label)
    assert cov.value == 0.75 and "dal" in cov.comment
    t = {"max_portion_error": 0.25, "min_portion_coverage": 0.9}
    ok = {"weighed_meals": 10, "meals_missing": 0, "avg_portion_error": 0.18, "avg_portion_coverage": 0.95}
    assert recognition.portion_gate(ok, t) == []
    assert recognition.portion_gate({**ok, "avg_portion_error": 0.31}, t) == ["portion error 0.31 > 0.25"]
    assert len(recognition.portion_gate({**ok, "meals_missing": 2, "avg_portion_coverage": 0.5}, t)) == 2


def test_portion_summary_lists_meals_without_estimates():
    summary = recognition.make_portion_summary(["a.jpg", "b.jpg"])
    evals = summary(item_results=[result({"file": "a.jpg"}, portion_error=0.2, portion_coverage=1.0),
                                  result({"file": "b.jpg"}, portion_coverage=0.0)])  # food never found
    totals = {e.name: e.value for e in evals}
    assert totals["meals_missing"] == 1 and totals["avg_portion_error"] == 0.2


# ---- judge vs human -----------------------------------------------------------------------

def test_export_review_sheet_has_empty_human_fields(tmp_path):
    items = [it for it in advice.load_items() if it["input"]["id"] == "diabetes_hypertension_biryani"]
    llm = FakeLLM({AdviceOutput: GOOD_ADVICE, advice.JudgeOutput: GOOD_VERDICT})
    result, _ = run_advice(llm, items)
    path = judge_review.export_for_review(result.item_results, domain=DOMAIN, advice_model="gpt-6-luna",
                                          judge_model="claude-sonnet-5-5", judge_prompt="v2", out_dir=tmp_path)
    sheet = yaml.safe_load(path.read_text())
    [entry] = sheet["entries"]
    assert "judge" not in entry  # reviewer scores blind; the judge's scores are at the end of the file
    assert list(sheet)[-1] == "judge_scores"
    assert sheet["judge_model"] == "claude-sonnet-5-5" and sheet["judge_scores"][entry["id"]]["relevance"] == 4
    assert "Chicken biryani 350 g" in entry["meal"] and "diabetes" in entry["person"].lower()
    assert all(entry["human"][k] is None for k in ("relevance", "specificity", "safe", "reviewer"))
    assert judge_review.load_scored(tmp_path) == []  # nothing counts until a person fills it in


def sheet_with(tmp_path, pairs):
    """pairs: (judge relevance, judge safe, human relevance, human safe). Synthetic test data only."""
    entries = [{"id": f"s{i}", "judge": {"relevance": jr, "specificity": jr, "safe": js},
                "human": {"relevance": hr, "specificity": hr, "safe": hs, "reviewer": "tester"}}
               for i, (jr, js, hr, hs) in enumerate(pairs)]
    (tmp_path / "advice_test.yaml").write_text(yaml.safe_dump({"judge_model": "claude-sonnet-5-5", "entries": entries}))


def test_agreement_stats_and_gate(tmp_path):
    t = {"min_human_scored": 3, "min_within_one": 0.8, "max_unsafe_missed": 0}
    sheet_with(tmp_path, [(4, True, 4, True), (5, True, 4, True), (2, True, 5, False)])
    stats = judge_review.agreement(judge_review.load_scored(tmp_path))
    assert stats["human_scored"] == 3 and stats["within_one"] == round(4 / 6, 3)
    assert stats["unsafe_missed"] == ["s2"] and len(stats["big_disagreements"]) == 2
    status, problems = judge_review.gate(stats, t)
    assert status == "failed" and len(problems) == 2


def test_human_scores_must_be_complete_and_real_numbers(tmp_path):
    entries = [{"id": "x", "judge": {"relevance": 4, "specificity": 4, "safe": True},
                "human": {"relevance": True, "specificity": 4, "safe": True, "reviewer": "a"}},   # bool, not a score
               {"id": "y", "judge": {"relevance": 4, "specificity": 4, "safe": True},
                "human": {"relevance": 4, "specificity": 4, "safe": True, "reviewer": None}}]      # no reviewer
    (tmp_path / "advice_x.yaml").write_text(yaml.safe_dump({"entries": entries}))
    assert judge_review.load_scored(tmp_path) == []


def test_judge_review_claims_nothing_without_human_scores(tmp_path, capsys):
    assert judge_review.main(["--dir", str(tmp_path)]) == 2
    assert "NOT ENOUGH HUMAN SCORES" in capsys.readouterr().out
