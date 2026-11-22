"""Local food table (cache): keys, hits, expiry, and never storing AI estimates. Uses a temporary SQLite file."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update

from app.db import init_db
from app.models import FoodItem, utcnow
from app.schemas.nutrition import FoodNutrition, NutrientValue, SourceRef
from app.services.nutrition.food_table import FoodTable, normalize_key


@pytest.fixture
def Session(tmp_path):
    return init_db(f"sqlite:///{tmp_path / 'sub' / 'test.db'}")


def make_food(source_type="usda", kcal=130.0, name="Rice, white, cooked") -> FoodNutrition:
    return FoodNutrition(
        canonical_name=name,
        per_100g={"kcal": NutrientValue.exact(kcal), "protein_g": NutrientValue.exact(2.7),
                  "carbs_g": NutrientValue.between(27, 29), "fat_g": NutrientValue.exact(0.3)},
        source_type=source_type,
        sources=[SourceRef(name="USDA FoodData Central", url="https://fdc.nal.usda.gov/food-details/1/nutrients")],
        confidence="high", fdc_id=1 if source_type == "usda" else None,
    )


@pytest.mark.parametrize("raw, key", [
    ("Rice, white, cooked", "rice white cooked"),
    ("  Dal  Tadka (lentils) ", "dal tadka lentils"),
    ("Stir-fried TOFU!", "stir fried tofu"),
    ("snake_case\tname\n", "snake case name"),
    ("Crème brûlée", "crème brûlée"),
    ("!!!", ""),
])
def test_normalize_key(raw, key):
    assert normalize_key(raw) == key


def test_init_db_creates_folder_and_uses_wal(tmp_path, Session):
    assert (tmp_path / "sub" / "test.db").exists()
    with Session() as s:
        assert s.execute(text("PRAGMA journal_mode")).scalar() == "wal"


def test_put_then_get_round_trip(Session):
    table = FoodTable(Session)
    original = make_food()
    table.put(["Rice, white, cooked", "Rice"], original)
    got = table.get("RICE white cooked")
    assert got.from_cache is True
    assert got.model_dump(exclude={"from_cache"}) == original.model_dump(exclude={"from_cache"})
    assert table.get("rice").canonical_name == "Rice, white, cooked"
    with Session() as s:
        rows = s.scalars(select(FoodItem).order_by(FoodItem.key)).all()
    assert [r.key for r in rows] == ["rice", "rice white cooked"]
    assert rows[0].aliases == ["rice white cooked", "rice"]


def test_miss_returns_none(Session):
    table = FoodTable(Session)
    assert table.get("unknown food") is None
    assert table.get("   ") is None


def test_hit_count_increments(Session):
    table = FoodTable(Session)
    table.put(["rice"], make_food())
    for _ in range(3):
        table.get("rice")
    with Session() as s:
        assert s.scalars(select(FoodItem.hit_count).where(FoodItem.key == "rice")).one() == 3


def _age(Session, key, days):
    with Session() as s:
        s.execute(update(FoodItem).where(FoodItem.key == key).values(refreshed_at=utcnow() - timedelta(days=days)))
        s.commit()


def test_old_web_entries_expire_but_usda_never_does(Session):
    table = FoodTable(Session)
    table.put(["biryani"], make_food("web", 180, "Chicken biryani"))
    table.put(["rice"], make_food("usda"))
    _age(Session, "biryani", 89)
    assert table.get("biryani") is not None
    _age(Session, "biryani", 91)
    _age(Session, "rice", 5000)
    assert table.get("biryani") is None
    assert table.get("rice") is not None
    # A fresh web result refreshes the stale row, so it is served again.
    table.put(["biryani"], make_food("web", 190, "Chicken biryani"))
    assert table.get("biryani").per_100g["kcal"].value == 190


def test_never_stores_llm_estimate(Session):
    table = FoodTable(Session)
    table.put(["mystery dish"], make_food("llm_estimate"))
    assert table.get("mystery dish") is None
    with Session() as s:
        assert s.scalars(select(FoodItem)).all() == []


def test_put_updates_existing_row(Session):
    table = FoodTable(Session)
    table.put(["rice"], make_food(kcal=130))
    table.put(["rice", ""], make_food(kcal=129))
    assert table.get("rice").per_100g["kcal"].value == 129
    with Session() as s:
        assert len(s.scalars(select(FoodItem)).all()) == 1


def test_parallel_puts_and_gets(Session):
    table = FoodTable(Session)

    def work(i):
        table.put(["shared", f"own {i}"], make_food(kcal=100 + i))
        return table.get(f"own {i}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(work, range(16)))
    assert all(r is not None for r in results)
    assert table.get("shared") is not None


def test_in_memory_sqlite_is_rejected():
    with pytest.raises(ValueError, match="In-memory"):
        init_db("sqlite://")
