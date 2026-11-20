"""Prompt registry (OPS-1): prompts are versioned YAML files, not strings hidden in code.

    prompts/food_recognition/v1.yaml   <- the prompt text + model params
    config/prompts.yaml                <- which version is active

Every LLM call logs the prompt name, version AND a short content hash. The hash catches
the classic mistake of editing a prompt file without bumping its version.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from string import Template

import yaml
from pydantic import BaseModel, Field


class PromptParams(BaseModel):
    reasoning_effort: str | None = None
    max_output_tokens: int = Field(default=2000, ge=100, le=32000)
    image_detail: str = "auto"


class Prompt(BaseModel):
    name: str
    version: str
    description: str = ""
    changelog: list[str] = []
    params: PromptParams = PromptParams()
    instructions: str
    user_template: str

    @property
    def content_hash(self) -> str:
        text = f"{self.instructions}\n---\n{self.user_template}\n---\n{self.params.model_dump_json()}"
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    def render_user(self, **values: str) -> str:
        """Fill $placeholders in the user template. Missing values raise an error (no silent blanks)."""
        return Template(self.user_template).substitute(**values).strip()


class PromptRegistry:
    def __init__(self, prompts_dir: Path, active_config: Path):
        self._dir = prompts_dir
        with active_config.open(encoding="utf-8") as fh:
            self._active: dict[str, str] = (yaml.safe_load(fh) or {}).get("active", {})
        self._cache: dict[tuple[str, str], Prompt] = {}
        # Fail fast at startup if an active prompt is missing or invalid.
        for name in self._active:
            self.get(name)

    def active_version(self, name: str) -> str:
        if name not in self._active:
            raise KeyError(f"No active version configured for prompt '{name}' in config/prompts.yaml")
        return self._active[name]

    def get(self, name: str, version: str | None = None) -> Prompt:
        version = version or self.active_version(name)
        key = (name, version)
        if key not in self._cache:
            path = self._dir / name / f"{version}.yaml"
            if not path.exists():
                raise FileNotFoundError(f"Prompt file not found: {path}")
            with path.open(encoding="utf-8") as fh:
                prompt = Prompt(**yaml.safe_load(fh))
            if prompt.name != name or prompt.version != version:
                raise ValueError(f"{path} declares {prompt.name}/{prompt.version}, expected {name}/{version}")
            self._cache[key] = prompt
        return self._cache[key]
