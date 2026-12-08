"""Compare two prompt versions on the evaluation photos (A/B test).

Usage (from nutrition_guide/):
    .venv/bin/python scripts/compare_prompts.py v1 v2            # 2 runs each (default)
    .venv/bin/python scripts/compare_prompts.py v1 v2 --runs 3

Each version is run several times per photo because AI answers vary between runs.
Paid: about photos x versions x runs x $0.0003.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import uuid
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings, load_domain_config  # noqa: E402
from app.llm.client import CallLog, OpenAILLMClient  # noqa: E402
from app.llm.prompts import PromptRegistry  # noqa: E402
from app.services.image_processing import prepare_image  # noqa: E402
from app.services.recognition import NotFoodError, recognize_food  # noqa: E402
from evals.recognition import DATASET_DIR as DATASET, grade, matches  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("version_a")
    ap.add_argument("version_b")
    ap.add_argument("--runs", type=int, default=2)
    args = ap.parse_args()

    settings = Settings()
    domain = load_domain_config(settings.config_dir)
    registry = PromptRegistry(settings.prompts_dir, settings.config_dir / "prompts.yaml")
    llm = OpenAILLMClient(api_key=settings.openai_api_key.get_secret_value(), model=settings.openai_model,
                          timeout_s=settings.timeout_llm_s, price=domain.pricing.models.get(settings.openai_model),
                          call_log=CallLog(settings.instance_dir / "llm_calls.jsonl"))
    versions = [args.version_a, args.version_b]
    prompts = {v: registry.get("food_recognition", v) for v in versions}
    labels = yaml.safe_load((DATASET / "labels.yaml").read_text())["images"]

    stats = {v: {"recall": [], "cost": 0.0, "latency": [], "decorations": 0, "abs_err": [],
                 "key_runs": 0, "key_stable": 0} for v in versions}
    print(f"Comparing food_recognition {versions[0]} vs {versions[1]}, {args.runs} runs each\n")

    for label in labels:
        image = prepare_image((DATASET / "images" / label["file"]).read_bytes(), max_side=settings.image_max_side_px)
        grams: dict[str, dict[str, list[float]]] = {v: {} for v in versions}
        keys: dict[str, dict[str, list[str]]] = {v: {} for v in versions}  # dish_key per expected item per run
        notes: dict[str, set[str]] = {v: set() for v in versions}
        for v in versions:
            for _ in range(args.runs):
                try:
                    out = recognize_food(image, "", llm=llm, prompt=prompts[v], trace_id=uuid.uuid4().hex)
                except NotFoodError:
                    stats[v]["recall"].append(0.0)
                    continue
                g = grade([i.model_dump() for i in out.result.items], label)
                stats[v]["recall"].append(g["recall"])
                stats[v]["decorations"] += len(g["decorations"])
                stats[v]["cost"] += out.call.cost_usd or 0
                stats[v]["latency"].append(out.call.latency_ms)
                for exp in label["expected"]:
                    hit = next((i for i in out.result.items if i.likely_eaten and matches(i.name, exp["any_of"])), None)
                    if hit:
                        grams[v].setdefault(exp["any_of"][0], []).append(hit.est_grams)
                        keys[v].setdefault(exp["any_of"][0], []).append(hit.dish_key)
                        if exp.get("grams"):  # true weight known -> portion error
                            stats[v]["abs_err"].append(abs(hit.est_grams - exp["grams"]) / exp["grams"])
                notes[v].update(a for a in out.result.assumptions if "serving" in a.lower())

        print(f"━━ {label['file']}")
        print(f"   {'item':<14}" + "".join(f"{v + ' grams (each run)':>30}" for v in versions)
              + ("   true" if any(e.get("grams") for e in label["expected"]) else ""))
        for exp in label["expected"]:
            key = exp["any_of"][0]
            cells = "".join(f"{', '.join(f'{x:.0f}' for x in grams[v].get(key, [])) or 'missed':>30}" for v in versions)
            print(f"   {key:<14}{cells}" + (f"   {exp['grams']}" if exp.get("grams") else ""))
        for exp in label["expected"]:
            key = exp["any_of"][0]
            cells = "".join(f"{' | '.join(keys[v].get(key, [])) or '-':>30}" for v in versions)
            print(f"   {'key:' + key:<14}{cells}")
            for v in versions:
                found = keys[v].get(key, [])
                stats[v]["key_runs"] += 1 if found else 0
                stats[v]["key_stable"] += 1 if found and len(set(found)) == 1 else 0
        for v in versions:
            for n in sorted(notes[v]):
                print(f"   [{v}] {n}")
        print()

    print("SUMMARY")
    for v in versions:
        s = stats[v]
        n = len(s["recall"]) or 1
        line = (f"  {v}: recall {sum(s['recall']) / n:.0%} | decorations listed {s['decorations']} | "
                f"avg time {statistics.mean(s['latency']) / 1000 if s['latency'] else 0:.1f}s | cost ${s['cost']:.4f}")
        if s["key_runs"]:
            line += f" | dish_key identical across runs for {s['key_stable']}/{s['key_runs']} items"
        if s["abs_err"]:
            line += f" | portion error {statistics.mean(s['abs_err']):.0%} (on {len(s['abs_err'])} weighed items)"
        print(line)


if __name__ == "__main__":
    main()
