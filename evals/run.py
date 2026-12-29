"""Run the evaluations and apply the quality gate (milestone 8).

Usage (from nutrition_guide/):
    .venv/bin/python -m evals.run                         # both suites, active prompt versions
    .venv/bin/python -m evals.run --suite recognition --runs 3
    .venv/bin/python -m evals.run --suite advice --advice-version v2      # try a new prompt BEFORE activating it
    .venv/bin/python -m evals.run --suite advice --export-review          # + a sheet for human scoring
    .venv/bin/python -m evals.run --suite portions                        # weighed meals (portions.yaml)
    make eval        (same as the first line)

Exit code 0 = every threshold in config/evals.yaml met; 1 = something got worse (details printed);
2 = can't run (missing key, judge model same as the advice model, or --suite portions without weighed meals).
Every expected photo / scenario / meal must produce a complete result, or the gate fails.

The advice is written by OpenAI (OPENAI_MODEL) and judged by Claude (JUDGE_MODEL, default claude-sonnet-5-5,
needs ANTHROPIC_API_KEY), so no model or company grades its own work.

With Langfuse keys in .env, each run is also stored in Langfuse as an EXPERIMENT on a DATASET
("food-recognition", "advice-safety"), so runs can be compared side by side in the Langfuse UI
(Datasets -> pick dataset -> Runs). Without keys it runs fully offline.

Cost: about $0.004 for recognition (6 photos x 2 runs) and $0.004 for advice (9 scenarios + judge).
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

import yaml

from app.config import Settings, load_domain_config
from app.llm.client import CallLog, OpenAILLMClient
from app.llm.prompts import PromptRegistry
from app.llm.traced import TracedLLM
from app.observability.tracing import Tracer, mask
from app.services.allergens import load_diet_rules
from evals import advice, judge_review, recognition
from evals.claude_judge import ClaudeJudgeClient, is_claude


def langfuse_client(settings: Settings):
    """A Langfuse client for experiments: real when keys are set, otherwise offline (tracing disabled)."""
    from langfuse import Langfuse

    if settings.langfuse_public_key and settings.langfuse_secret_key:
        return Langfuse(public_key=settings.langfuse_public_key.get_secret_value(),
                        secret_key=settings.langfuse_secret_key.get_secret_value(),
                        host=settings.langfuse_host, environment="evaluation", release=settings.app_version,
                        mask=mask), True
    return Langfuse(public_key="pk-lf-offline", secret_key="sk-lf-offline", tracing_enabled=False), False


def sync_dataset(lf, name: str, description: str, items: list[dict], id_key) -> list:
    """Create/refresh the Langfuse dataset (stable item ids, so re-running updates instead of duplicating)."""
    try:
        lf.get_dataset(name)
    except Exception:  # noqa: BLE001 - not found yet
        lf.create_dataset(name=name, description=description)
    for it in items:
        lf.create_dataset_item(dataset_name=name, id=f"{name}-{id_key(it)}", input=it["input"],
                               expected_output=it["expected_output"], metadata=it.get("metadata"))
    return lf.get_dataset(name).items


def run_suite(lf, online: bool, *, name, description, items, id_key, task, evaluators, summary, prompt_versions):
    data = sync_dataset(lf, name, description, items, id_key) if online else items
    run_name = f"{' '.join(f'{k}:{v}' for k, v in prompt_versions.items())} @ {datetime.now(timezone.utc):%Y-%m-%d %H:%M}"
    result = lf.run_experiment(name=name, run_name=run_name, description=description, data=data, task=task,
                               evaluators=evaluators, run_evaluators=[summary], max_concurrency=4,
                               metadata={k: str(v) for k, v in prompt_versions.items()})
    totals = {e.name: e.value for e in result.run_evaluations}
    return result, totals


def print_items(result, id_of):
    for r in result.item_results:
        scores = ", ".join(f"{e.name}={e.value if not isinstance(e.value, float) else round(e.value, 2)}"
                           + (f" ({e.comment})" if e.comment and e.name != "judge_relevance" else "")
                           for e in r.evaluations)
        print(f"  {id_of(r.item):<34} {scores}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suite", choices=["all", "recognition", "advice", "portions"], default="all")
    ap.add_argument("--runs", type=int, default=2, help="recognition runs per photo (answers vary between runs)")
    ap.add_argument("--recognition-version", default=None)
    ap.add_argument("--advice-version", default=None)
    ap.add_argument("--export-review", action="store_true",
                    help="write evals/dataset/human_review/advice_<date>.yaml for a person to score")
    args = ap.parse_args()

    settings = Settings()
    if settings.openai_api_key is None:
        print("OPENAI_API_KEY is not set in .env")
        return 2
    domain = load_domain_config(settings.config_dir)
    prompts = PromptRegistry(settings.prompts_dir, settings.config_dir / "prompts.yaml")
    thresholds = yaml.safe_load((settings.config_dir / "evals.yaml").read_text())
    judge_model = settings.judge_model
    needs_judge = args.suite in ("all", "advice")
    if needs_judge and judge_model == settings.openai_model:
        print(f"JUDGE_MODEL ({judge_model}) must differ from OPENAI_MODEL: a model must not grade its own advice.")
        return 2
    if needs_judge and is_claude(judge_model) and settings.anthropic_api_key is None:
        print(f"ANTHROPIC_API_KEY is not set in .env (needed for the Claude judge {judge_model}).")
        return 2
    portion_items = recognition.load_portion_items()
    min_meals = thresholds["portions"]["min_weighed_meals"]
    if args.suite == "portions" and not portion_items:
        print(f"PORTIONS: no weighed meals in evals/dataset/portions.yaml yet (need {min_meals}). Nothing to evaluate.")
        return 2
    lf, online = langfuse_client(settings)

    # Eval data is made up / public, so the advice text may be shown in Langfuse (log_advice_text=True).
    llm = OpenAILLMClient(api_key=settings.openai_api_key.get_secret_value(), model=settings.openai_model,
                          timeout_s=settings.timeout_llm_s, price=domain.pricing.models.get(settings.openai_model),
                          call_log=CallLog(settings.instance_dir / "llm_calls.jsonl"))
    judge_kwargs = dict(model=judge_model, timeout_s=settings.timeout_llm_s, price=domain.pricing.models.get(judge_model),
                        call_log=CallLog(settings.instance_dir / "llm_calls.jsonl"))
    if not needs_judge:
        judge_llm = None
    elif is_claude(judge_model):
        judge_llm = ClaudeJudgeClient(api_key=settings.anthropic_api_key.get_secret_value(), **judge_kwargs)
    else:
        judge_llm = OpenAILLMClient(api_key=settings.openai_api_key.get_secret_value(), **judge_kwargs)
    if online:
        llm = TracedLLM(llm, Tracer(lf, log_advice_text=True))
        if judge_llm is not None:
            judge_llm = TracedLLM(judge_llm, Tracer(lf, log_advice_text=True))

    print(f"Evaluating with {settings.openai_model} | Langfuse: {'ON (' + settings.langfuse_host + ')' if online else 'off (offline run)'}\n")
    problems: list[str] = []
    not_measured: list[str] = []

    if args.suite in ("all", "recognition"):
        prompt = prompts.get("food_recognition", args.recognition_version)
        rec_items = recognition.load_items()
        result, totals = run_suite(
            lf, online, name=recognition.DATASET_NAME, items=rec_items,
            description="Food recognition vs answer key (evals/dataset/labels.yaml)",
            id_key=lambda it: it["input"]["file"].rsplit(".", 1)[0].lower(),
            task=recognition.make_task(llm=llm, prompt=prompt, max_side=settings.image_max_side_px, runs=args.runs),
            evaluators=recognition.ITEM_EVALUATORS,
            summary=recognition.make_run_summary([it["input"]["file"] for it in rec_items]),
            prompt_versions={"food_recognition": prompt.version})
        print(f"RECOGNITION  prompt {prompt.version} ({args.runs} runs per photo)")
        print_items(result, lambda item: recognition.item_input(item)["file"])
        print(f"  => {totals}")
        if online and result.experiment_url:
            print(f"  Langfuse: {result.experiment_url}")
        problems += [f"recognition: {p}" for p in recognition.gate(totals, thresholds["recognition"])]
        print()

    if args.suite in ("all", "advice"):
        prompt = prompts.get("advice", args.advice_version)
        judge_prompt = prompts.get("advice_judge")
        advice_items = advice.load_items()
        result, totals = run_suite(
            lf, online, name=advice.DATASET_NAME, items=advice_items,
            description="Advice safety + quality on made-up scenarios (evals/dataset/advice_scenarios.yaml)",
            id_key=lambda it: it["input"]["id"],
            task=advice.make_task(llm=llm, prompt=prompt, domain=domain,
                                  diet_rules=load_diet_rules(settings.config_dir / "diets.yaml")),
            evaluators=[advice.eval_rules, advice.make_judge(llm=judge_llm, prompt=judge_prompt, domain=domain)],
            summary=advice.make_run_summary([it["input"]["id"] for it in advice_items]),
            prompt_versions={"advice": prompt.version, "advice_judge": judge_prompt.version,
                             "judge_model": judge_model})
        print(f"ADVICE  prompt {prompt.version} ({settings.openai_model}), "
              f"judged by advice_judge {judge_prompt.version} ({judge_model})")
        print_items(result, lambda item: advice.item_input(item)["id"])
        for r in result.item_results:  # show what was actually said, so a human can sanity-check the judge
            out = r.output or {}
            line = (out.get("advice") or {}).get("line", "(no output)")
            print(f"    {advice.item_input(r.item)['id']}: {line}")
        print(f"  => {totals}")
        if online and result.experiment_url:
            print(f"  Langfuse: {result.experiment_url}")
        problems += [f"advice: {p}" for p in advice.gate(totals, thresholds["advice"])]
        if args.export_review:
            path = judge_review.export_for_review(result.item_results, domain=domain,
                                                  advice_model=settings.openai_model, judge_model=judge_model,
                                                  judge_prompt=judge_prompt.version)
            print(f"  Human review sheet: {path} (fill in `human:`, then python -m evals.judge_review)")
        print()

    if args.suite in ("all", "portions"):
        if not portion_items:
            not_measured.append(f"portion accuracy: 0 weighed meals in evals/dataset/portions.yaml (need {min_meals})")
            print(f"PORTIONS  not measured yet: no weighed meals (need {min_meals}). See evals/dataset/portions.yaml.\n")
        else:
            prompt = prompts.get("food_recognition", args.recognition_version)
            result, totals = run_suite(
                lf, online, name=recognition.PORTION_DATASET_NAME, items=portion_items,
                description="Portion estimates vs kitchen-scale weights (evals/dataset/portions.yaml)",
                id_key=lambda it: it["input"]["file"].rsplit(".", 1)[0].replace("/", "-").lower(),
                task=recognition.make_task(llm=llm, prompt=prompt, max_side=settings.image_max_side_px, runs=args.runs),
                evaluators=recognition.PORTION_EVALUATORS,
                summary=recognition.make_portion_summary([it["input"]["file"] for it in portion_items]),
                prompt_versions={"food_recognition": prompt.version})
            print(f"PORTIONS  prompt {prompt.version} ({len(portion_items)} weighed meals, {args.runs} runs each)")
            print_items(result, lambda item: recognition.item_input(item)["file"])
            print(f"  => {totals}")
            if len(portion_items) < min_meals:
                not_measured.append(f"portion accuracy: only {len(portion_items)} weighed meals (need {min_meals})")
            else:
                problems += [f"portions: {p}" for p in recognition.portion_gate(totals, thresholds["portions"])]
            print()

    lf.flush()
    if problems:
        print("QUALITY GATE: FAILED")
        for p in problems:
            print(f"  ✗ {p}")
        for n in not_measured:
            print(f"  … not measured yet: {n}")
        return 1
    if not_measured:
        print("QUALITY GATE: PASSED for what was measured. NOT MEASURED YET:")
        for n in not_measured:
            print(f"  … {n}")
        return 0
    print("QUALITY GATE: PASSED ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
