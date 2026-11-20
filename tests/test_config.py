import pytest
from pydantic import ValidationError

from app.config import BASE_DIR, load_domain_config
from tests.conftest import make_settings


def test_domain_config_loads_and_validates():
    cfg = load_domain_config(BASE_DIR / "config")
    assert "fdc.nal.usda.gov" in cfg.trusted_sources.all_domains
    assert cfg.nutrition_defaults.activity_factors["sedentary"] == 1.2
    assert cfg.nutrition_defaults.source_agreement_threshold_pct == 15
    assert cfg.nutrition_defaults.weight_goal_calorie_pct["lose_weight"] == -15
    assert "sesame" in cfg.profile_options.ids("allergies")
    for allergen in ("nuts", "peanuts", "dairy", "gluten", "eggs", "soy", "shellfish", "fish"):
        assert cfg.allergens.allergens[allergen], allergen
    assert "gpt-6-luna" in cfg.pricing.models


def test_production_requires_real_secret_key():
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        make_settings(app_env="production")


def test_empty_env_values_count_as_unset(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENAI_API_KEY=\nOPENAI_MODEL=gpt-6-luna\n")
    settings = make_settings(_env_file=env)
    assert settings.openai_api_key is None
    assert settings.api_key_status()["openai"] is False


def test_upload_limit_sets_max_content_length():
    settings = make_settings(max_upload_mb=10)
    assert settings.max_content_length == 11 * 1024 * 1024


def test_invalid_yaml_config_fails_fast(tmp_path):
    for name in ("trusted_sources", "nutrition_defaults", "allergens", "pricing", "profile_options"):
        (tmp_path / f"{name}.yaml").write_text((BASE_DIR / "config" / f"{name}.yaml").read_text())
    (tmp_path / "trusted_sources.yaml").write_text("sources: []\n")
    with pytest.raises(ValidationError):
        load_domain_config(tmp_path)


def test_config_files_must_agree(tmp_path):
    """A new activity level without an activity factor must stop the app from starting."""
    for name in ("trusted_sources", "nutrition_defaults", "allergens", "pricing", "profile_options"):
        (tmp_path / f"{name}.yaml").write_text((BASE_DIR / "config" / f"{name}.yaml").read_text())
    opts = (tmp_path / "profile_options.yaml").read_text()
    (tmp_path / "profile_options.yaml").write_text(
        opts.replace("activity_levels:\n", "activity_levels:\n  - { id: couch_potato, label: Couch }\n")
    )
    with pytest.raises(ValidationError, match="couch_potato"):
        load_domain_config(tmp_path)
