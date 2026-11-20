"""Run REAL food recognition on the evaluation photos and grade it against the answer key.

Usage (from nutrition_guide/):
    .venv/bin/python scripts/try_recognition.py                 # all photos in labels.yaml
    .venv/bin/python scripts/try_recognition.py masala_dosa.jpg # just one
    .venv/bin/python scripts/try_recognition.py --version v2    # try a different prompt version

This makes paid OpenAI calls (~$0.001 each) and writes to instance/llm_calls.jsonl.
"""

from __future__ import annotations

import argparse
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

DATASET = ROOT / "evals" / "dataset"


def matches(name: str, words: list[str]) -> bool:
    n = name.lower()
    return any(w.lower() in n for w in words)


def grade(items, label) -> dict:
    eaten = [i for i in items if i.likely_eaten]
    found = [any(matches(i.name, e["any_of"]) for i in eaten) for e in label["expected"]]
    allowed = label["expected"] + label.get("optional", [])
    extra = [i.name for i in eaten if not any(matches(i.name, a["any_of"]) for a in allowed)]
    bad = [i.name for i in eaten if matches(i.name, label.get("must_not", []))]
    return {"recall": sum(found) / len(found) if found else 1.0, "missed": [
        e["any_of"][0] for e, ok in zip(label["expected"], found) if not ok], "extra": extra, "decorations": bad}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--version", default=None, help="prompt version (default: active)")
    ap.add_argument("--note", default="", help="optional user note to send with every photo")
    args = ap.parse_args()

    settings = Settings()
    if settings.openai_api_key is None:
        sys.exit("OPENAI_API_KEY is not set in .env")
    domain = load_domain_config(settings.config_dir)
    prompt = PromptRegistry(settings.prompts_dir, settings.config_dir / "prompts.yaml").get("food_recognition", args.version)
    llm = OpenAILLMClient(api_key=settings.openai_api_key.get_secret_value(), model=settings.openai_model,
                          timeout_s=settings.timeout_llm_s, price=domain.pricing.models.get(settings.openai_model),
                          call_log=CallLog(settings.instance_dir / "llm_calls.jsonl"))

    labels = yaml.safe_load((DATASET / "labels.yaml").read_text())["images"]
    if args.files:
        labels = [lab for lab in labels if lab["file"] in args.files]

    print(f"Prompt {prompt.name}/{prompt.version} (hash {prompt.content_hash}) on {settings.openai_model}\n")
    totals = {"cost": 0.0, "latency": [], "recall": []}
    for label in labels:
        path = DATASET / "images" / label["file"]
        image = prepare_image(path.read_bytes(), max_side=settings.image_max_side_px)
        print(f"━━ {label['file']}  ({image.original_bytes // 1024} KB -> {len(image.jpeg) // 1024} KB, "
              f"{image.width}x{image.height})")
        try:
            out = recognize_food(image, args.note, llm=llm, prompt=prompt, trace_id=uuid.uuid4().hex)
        except NotFoodError:
            print("   NOT FOOD (unexpected)\n")
            continue
        r, call = out.result, out.call
        print(f"   Title: {r.dish_title}   [quality: {r.image_quality}]")
        for i in r.items:
            flag = "" if i.likely_eaten else "   (maybe not eaten)"
            print(f"   - {i.name:<38} {i.est_grams:>5.0f} g  {i.household_unit:<28} {i.confidence:<6} "
                  f"composite={i.is_composite_dish!s:<5} usda='{i.usda_query}'{flag}")
        for a in r.assumptions:
            print(f"   * {a}")
        g = grade(r.items, label)
        print(f"   Grade: found {g['recall']:.0%} of expected"
              + (f" | missed: {g['missed']}" if g["missed"] else "")
              + (f" | extra: {g['extra']}" if g["extra"] else "")
              + (f" | DECORATION LISTED: {g['decorations']}" if g["decorations"] else ""))
        print(f"   Cost: ${call.cost_usd or 0:.5f}  ({call.input_tokens} in / {call.output_tokens} out, "
              f"{call.reasoning_tokens} reasoning)  Time: {call.latency_ms / 1000:.1f}s\n")
        totals["cost"] += call.cost_usd or 0
        totals["latency"].append(call.latency_ms)
        totals["recall"].append(g["recall"])

    if totals["latency"]:
        n = len(totals["latency"])
        print(f"SUMMARY: {n} photos | avg recall {sum(totals['recall']) / n:.0%} | "
              f"avg time {sum(totals['latency']) / n / 1000:.1f}s | total cost ${totals['cost']:.5f} "
              f"(~${totals['cost'] / n:.5f} per photo)")


if __name__ == "__main__":
    main()
