"""contracts/ matches the models, the app and the engine (plan §7, T46)."""
import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from api import schemas
from api.main import create_app

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
INDEX = json.loads((CONTRACTS / "samples" / "index.json").read_text())


@pytest.mark.parametrize("entry", [e for e in INDEX if e["model"]], ids=lambda e: e["file"])
def test_sample_matches_its_model(entry):
    name = entry["model"]
    model = list[getattr(schemas, name[1:-1])] if name.startswith("[") else getattr(schemas, name)
    TypeAdapter(model).validate_python(json.loads((CONTRACTS / "samples" / entry["file"]).read_text()))


def test_openapi_file_is_current(tmp_path):
    app = create_app(str(tmp_path / "x.db"), str(tmp_path / "keys"), api_key=None)
    stored = json.loads((CONTRACTS / "openapi.json").read_text())
    assert stored == app.openapi(), "run scripts/export_contracts.py"


def test_engine_results_match_the_result_contract(engine):
    from api import seed
    from conftest import records_of

    results = []
    for name in seed.CREDIT:
        results += engine.credit(*records_of(name)).values()
    for persona in seed.FRAUD.values():
        results.append(engine.fraud(persona["application"], "app1"))
    for result in results:
        schemas.DecisionResult.model_validate(result)
    with pytest.raises(ValidationError):
        schemas.DecisionResult.model_validate({**results[0], "surprise": 1})
