"""Regression guard for the Phase 5 frontend export contract carried by v11."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "apps" / "api" / "tests"))
from test_phase8_docs import API_EXPORTS_AT_PHASE5, ROOT


def test_v11_frontend_reuses_the_pinned_api_export_surface_and_extends_health():
    source = (ROOT / "apps/frontend/src/lib/api.ts").read_text(encoding="utf8")
    exports = re.findall(r"^export (?:async )?(?:function|const|type|class) (\w+)", source, re.M)
    assert exports == API_EXPORTS_AT_PHASE5
    errors = (ROOT / "apps/frontend/src/lib/api-errors.ts").read_text(encoding="utf8")
    assert re.findall(r"^export (?:async )?(?:function|const|type|class) (\w+)", errors, re.M) == [
        "ApiError",
        "describeApiError",
    ]
    component = (ROOT / "apps/frontend/src/components/teaching-assistant-chat.tsx").read_text(encoding="utf8")
    assert 'fetchServiceHealth("private")' in component
    health_client = source.split("export async function fetchServiceHealth", 1)[1].split("\n}", 1)[0]
    assert '"/health"' in health_client and 'cacheMode' in health_client
    assert "info?.tutor_submission_keys" not in component
    assert "advertised === \"uuidv7\" || advertised === \"replay-only\"" in component
    health_type = (ROOT / "apps/frontend/src/lib/types.ts").read_text(encoding="utf8").split(
        "export type ServiceHealth = {", 1
    )[1].split("};", 1)[0]
    assert "tutor_submission_keys?: string;" in health_type
    baseline = json.loads((ROOT / "apps/api/tests/data/phase8_shared_baseline_v1.json").read_bytes())
    assert "test_frontend_public_api_contract.py" in baseline["main_test_symbols"]
