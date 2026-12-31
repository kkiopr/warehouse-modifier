"""API tests for the warehouse modifier backend."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.providers.vision import (
    OpenAICompatibleVisionProvider,
    VisionConfig,
    VisionProviderError,
    get_vision_provider,
)
from backend.app.schemas import VisionExtractionPayload

client = TestClient(app)


class FakeVisionProvider:
    provider_name = "fake"
    model_name = "fake-vision-1"

    def __init__(self, payload: VisionExtractionPayload):
        self.payload = payload
        self.calls: list[tuple[int, str]] = []

    def extract_layout(self, image_bytes: bytes, content_type: str) -> VisionExtractionPayload:
        self.calls.append((len(image_bytes), content_type))
        return self.payload


def _synthetic_layout_body(**overrides) -> dict:
    body = {
        "n_aisles": 6,
        "slots_per_aisle": 10,
        "n_skus": 20,
        "n_cats": 4,
        "seed": 0,
        "base_orders": 300,
    }
    body.update(overrides)
    return body


def test_health_and_settings():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    r = client.get("/api/settings")
    assert r.status_code == 200
    assert "vision_configured" in r.json()


def test_synthetic_layout():
    r = client.post("/api/warehouse/synthetic", json=_synthetic_layout_body())
    assert r.status_code == 200
    data = r.json()
    assert data["n_aisles"] == 6
    assert data["slots_per_aisle"] == 10
    assert len(data["loc0"]) == 20
    assert len(set(data["loc0"])) == 20
    assert len(data["sku_catalog"]) == 20
    assert [s["id"] for s in data["sku_catalog"]] == list(range(20))


def test_optimize_endpoint_and_parity_fields():
    layout = client.post("/api/warehouse/synthetic", json=_synthetic_layout_body()).json()
    payload = {
        "warehouse": layout,
        "scenario": {
            "text": "Q4: category 0 x3 and SKU-001 +50%",
            "demand_deltas": [
                {"target_type": "category", "target": 0, "multiplier": 3.0},
                {"target_type": "sku", "target": "SKU-001", "multiplier": 1.5},
            ],
            "n_orders": 500,
            "seed": 10,
        },
        "K": 5,
        "time_limit": 0.15,
        "seed": 0,
        "solvers": ["vns", "alns"],
        "sample_routes": 3,
    }
    r = client.post("/api/optimize", json=payload)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["best_solver"] in ("vns", "alns")
    assert len(data["results"]) == 2
    assert {x["solver"] for x in data["results"]} == {"vns", "alns"}
    assert "snapshot" in data["baselines"]
    assert "forced_init" in data["baselines"]
    assert "full_abc" in data["baselines"]
    assert data["accuracy"]["delta_max_abs_error"] < 1e-5
    assert len(data["sku_frequencies"]) == 20
    assert len(data["sample_routes"]) == 3
    assert data["scenario_summary"]["resolved_deltas"][1]["matched_sku_ids"] == [1]

    for res in data["results"]:
        assert res["feasible"] is True
        assert res["valid"] is True
        assert res["moves"] <= res["k_eff"]
        assert len(set(res["loc"])) == 20
        assert res["proxy"] > 0
        assert res["travel"] > 0

    best = next(x for x in data["results"] if x["solver"] == data["best_solver"])
    assert len(data["best_loc"]) == 20
    assert len(data["moved_skus"]) == best["moves"]
    assert all(m["to_slot"] == data["best_loc"][m["sku_id"]] for m in data["moved_skus"])

    route = data["sample_routes"][0]
    assert route["strategy"] == "comb_optimal_front_cross_aisle"
    assert route["path"][0] == {"x": 0.0, "y": 0.0}
    assert route["path"][-1] == {"x": 0.0, "y": 0.0}
    assert route["distance"] > 0
    assert [s["pick_seq"] for s in route["stops"]] == list(range(1, len(route["stops"]) + 1))


def test_scenario_parse_endpoint():
    layout = client.post("/api/warehouse/synthetic", json=_synthetic_layout_body()).json()
    r = client.post(
        "/api/scenario/parse",
        json={
            "text": "categories 0 and 1 x3; SKU-002 +50%; category 99 x2",
            "warehouse": layout,
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    deltas = data["demand_deltas"]
    assert deltas == [
        {"target_type": "category", "target": 0, "multiplier": 3.0},
        {"target_type": "category", "target": 1, "multiplier": 3.0},
        {"target_type": "sku", "target": 2, "multiplier": 1.5},
    ]
    assert len(data["unresolved"]) == 1
    assert "category 99" in data["unresolved"][0]

    r = client.post(
        "/api/scenario/parse",
        json={"text": "double demand for all SKUs, SKU-001 triples"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["demand_deltas"] == [
        {"target_type": "all", "target": None, "multiplier": 2.0},
        {"target_type": "sku", "target": 1, "multiplier": 3.0},
    ]


def test_scenario_parse_ignores_non_demand_chat():
    r = client.post(
        "/api/scenario/parse",
        json={"text": "How do I improve picking routes in my warehouse?"},
    )
    assert r.status_code == 200
    assert r.json()["demand_deltas"] == []
    assert r.json()["unresolved"] == []


def test_optimize_unknown_target_returns_422():
    layout = client.post("/api/warehouse/synthetic", json=_synthetic_layout_body()).json()
    payload = {
        "warehouse": layout,
        "scenario": {
            "demand_deltas": [{"target_type": "sku", "target": "DOES-NOT-EXIST", "multiplier": 2.0}],
            "n_orders": 100,
            "seed": 10,
        },
        "K": 2,
        "time_limit": 0.05,
    }
    r = client.post("/api/optimize", json=payload)
    assert r.status_code == 422
    assert "no SKU matched" in r.json()["detail"]


def test_optimize_overflow_returns_422():
    layout = client.post(
        "/api/warehouse/synthetic",
        json=_synthetic_layout_body(n_aisles=4, slots_per_aisle=10, n_skus=30, capacity_down=1),
    ).json()
    # Now mark all but 10 slots inactive -> overflow
    layout["active_slots"] = list(range(10))
    r = client.post(
        "/api/optimize",
        json={
            "warehouse": layout,
            "scenario": {"demand_deltas": [], "n_orders": 100, "seed": 10},
            "K": 0,
            "time_limit": 0.05,
            "solvers": ["vns"],
        },
    )
    assert r.status_code == 422
    assert "infeasible" in r.json()["detail"]


def test_routes_endpoint_exact_comb_distance():
    layout = {
        "n_aisles": 2,
        "slots_per_aisle": 3,
        "pitch": 2.0,
        "loc0": [2, 0, 4],
        "sku_catalog": [
            {"id": 0, "name": "A"},
            {"id": 1, "name": "B"},
            {"id": 2, "name": "C"},
        ],
    }
    r = client.post(
        "/api/routes",
        json={"warehouse": layout, "orders": [[0, 2], [1], []]},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["routes"]) == 3
    # Order [0,2]: A at aisle0 depth3 (slot2), C at aisle1 depth2 (slot4):
    # 2*(3+2) + 2*pitch*1 = 10 + 4 = 14.
    assert data["routes"][0]["distance"] == pytest.approx(14.0)
    assert data["routes"][1]["distance"] == pytest.approx(2.0)  # B aisle0 depth1
    assert data["routes"][2]["distance"] == 0.0
    assert data["total_distance"] == pytest.approx(16.0)
    stops = data["routes"][0]["stops"]
    assert [s["sku_id"] for s in stops] == [0, 2]
    assert stops[0]["pick_seq"] == 1 and stops[1]["pick_seq"] == 2


def test_capacity_down_forced_moves_via_api():
    layout = client.post(
        "/api/warehouse/synthetic",
        json=_synthetic_layout_body(n_aisles=6, slots_per_aisle=10, n_skus=40, capacity_down=2),
    ).json()
    r = client.post(
        "/api/optimize",
        json={
            "warehouse": layout,
            "scenario": {"demand_deltas": [], "n_orders": 200, "seed": 10},
            "K": 0,
            "time_limit": 0.1,
            "solvers": ["vns"],
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["math"]["forced_count"] > 0
    assert data["math"]["k_eff"] == data["math"]["forced_count"]
    assert data["baselines"]["snapshot"]["feasible"] is False
    assert data["baselines"]["forced_init"]["feasible"] is True
    assert data["results"][0]["moves"] == data["math"]["forced_count"]


def test_extract_not_configured_returns_503(monkeypatch):
    for var in ("VISION_PROVIDER", "VISION_API_BASE", "VISION_API_KEY", "VISION_MODEL"):
        monkeypatch.delenv(var, raising=False)
    r = client.post(
        "/api/warehouse/extract",
        files={"file": ("layout.png", b"fake-png-bytes", "image/png")},
    )
    assert r.status_code == 503
    assert "not configured" in r.json()["detail"]


def test_extract_with_fake_provider_normalizes_layout():
    payload = VisionExtractionPayload.model_validate(
        {
            "n_aisles": 2,
            "slots_per_aisle": 4,
            "pitch": 2.5,
            "layout_type": "comb",
            "inactive_slots": [0, 3],
            "occupied_slots": [
                {"aisle": 0, "depth": 2, "sku": "SKU-A"},       # slot 1 active
                {"aisle": 0, "depth": 4, "sku": "INACTIVE"},    # slot 3 inactive
                {"aisle": 1, "depth": 1, "sku": "SKU-B"},       # slot 4 active
                {"aisle": 1, "depth": 1, "sku": "DUP-SLOT"},    # duplicate slot
                {"aisle": 0, "depth": 3, "sku": "SKU-A"},       # slot 2 active, duplicate label
            ],
            "notes": "test screenshot",
            "confidence": 0.8,
            "needs_review": False,
        }
    )
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"fake-png-bytes"
    fake = FakeVisionProvider(payload)
    app.dependency_overrides[get_vision_provider] = lambda: fake
    try:
        r = client.post(
            "/api/warehouse/extract",
            files={"file": ("wms-layout.png", png_bytes, "image/png")},
        )
    finally:
        app.dependency_overrides.clear()

    assert r.status_code == 200, r.text
    data = r.json()
    assert fake.calls == [(len(png_bytes), "image/png")]
    assert data["provider"] == "fake"
    assert data["model"] == "fake-vision-1"
    assert data["confidence"] == pytest.approx(0.8)
    assert data["needs_review"] is True  # warnings force review
    summary = data["summary"]
    assert summary["total_slots"] == 8
    assert summary["active_slots"] == 6
    assert summary["inactive_slots"] == 2
    assert summary["occupied_slots"] == 3
    assert summary["fill_rate_pct"] == pytest.approx(50.0)
    assert summary["unique_sku_labels"] == 2
    assert summary["warnings_count"] == len(data["warnings"])
    layout = data["layout"]
    assert layout["n_aisles"] == 2
    assert layout["slots_per_aisle"] == 4
    assert layout["pitch"] == pytest.approx(2.5)
    assert layout["active_slots"] == [1, 2, 4, 5, 6, 7]
    assert layout["loc0"] == [1, 4, 2]
    assert [s["name"] for s in layout["sku_catalog"]] == ["SKU-A", "SKU-B", "SKU-A"]
    assert any("inactive slot 3" in w for w in data["warnings"])
    assert any("duplicate occupied entry" in w for w in data["warnings"])
    assert any("duplicate SKU labels" in w for w in data["warnings"])


def test_extract_rejects_non_image_type():
    fake = FakeVisionProvider(
        VisionExtractionPayload(n_aisles=1, slots_per_aisle=1, occupied_slots=[])
    )
    app.dependency_overrides[get_vision_provider] = lambda: fake
    try:
        r = client.post(
            "/api/warehouse/extract",
            files={"file": ("layout.txt", b"not an image", "text/plain")},
        )
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 415


def test_extract_rejects_fake_image_bytes():
    fake = FakeVisionProvider(
        VisionExtractionPayload(n_aisles=1, slots_per_aisle=1, occupied_slots=[])
    )
    app.dependency_overrides[get_vision_provider] = lambda: fake
    try:
        r = client.post(
            "/api/warehouse/extract",
            files={"file": ("layout.png", b"<html>not a png</html>", "image/png")},
        )
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 400
    assert "not a valid image/png" in r.json()["detail"]


def test_extract_rejects_non_warehouse_payload():
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"fake-png-bytes"
    payload = VisionExtractionPayload.model_validate(
        {
            "n_aisles": 1,
            "slots_per_aisle": 1,
            "is_warehouse_layout": False,
            "occupied_slots": [],
            "notes": "not a warehouse map",
            "confidence": 0.0,
            "needs_review": True,
        }
    )
    fake = FakeVisionProvider(payload)
    app.dependency_overrides[get_vision_provider] = lambda: fake
    try:
        r = client.post(
            "/api/warehouse/extract",
            files={"file": ("not-wms.png", png_bytes, "image/png")},
        )
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 422
    assert "doesn't look like a usable WMS warehouse layout" in r.json()["detail"]


def test_extract_rejects_empty_warehouse_payload():
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"fake-png-bytes"
    fake = FakeVisionProvider(
        VisionExtractionPayload(n_aisles=2, slots_per_aisle=2, occupied_slots=[])
    )
    app.dependency_overrides[get_vision_provider] = lambda: fake
    try:
        r = client.post(
            "/api/warehouse/extract",
            files={"file": ("blank.png", png_bytes, "image/png")},
        )
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 422


def test_import_csv_layout_with_metadata():
    csv_text = (
        "# name: CSV warehouse\n"
        "# n_aisles: 3\n"
        "# slots_per_aisle: 4\n"
        "# pitch: 2.5\n"
        "# inactive_slots: 11\n"
        "# Inactive slots use 0-based slot ids.\n"
        "aisle,depth,sku,category\n"
        "1,1,SKU-A,0\n"
        "1,2,SKU-B,1\n"
        "2,1,SKU-A,0\n"
        "3,3,SKU-C,2\n"
    )
    r = client.post(
        "/api/warehouse/import",
        files={"file": ("layout.csv", csv_text.encode("utf-8"), "text/csv")},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["format"] == "csv"
    assert data["warnings"] == []
    assert "1-based" in data["notes"]
    layout = data["layout"]
    assert layout["name"] == "CSV warehouse"
    assert layout["n_aisles"] == 3
    assert layout["slots_per_aisle"] == 4
    assert layout["pitch"] == pytest.approx(2.5)
    assert layout["active_slots"] == [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert layout["loc0"] == [0, 1, 4, 10]
    assert [s["name"] for s in layout["sku_catalog"]] == ["SKU-A", "SKU-B", "SKU-A", "SKU-C"]
    assert [s["category"] for s in layout["sku_catalog"]] == [0, 1, 0, 2]
    summary = data["summary"]
    assert summary["total_slots"] == 12
    assert summary["active_slots"] == 11
    assert summary["inactive_slots"] == 1
    assert summary["occupied_slots"] == 4
    assert summary["unique_sku_labels"] == 3


def test_import_csv_zero_based_with_inferred_dimensions():
    csv_text = "aisle,depth,sku\n0,1,SKU-X\n1,2,SKU-Y\n"
    r = client.post(
        "/api/warehouse/import",
        files={"file": ("simple.csv", csv_text.encode("utf-8-sig"), "text/csv")},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    layout = data["layout"]
    assert layout["n_aisles"] == 2
    assert layout["slots_per_aisle"] == 2
    assert layout["loc0"] == [0, 3]
    assert layout["active_slots"] is None
    assert "Grid size inferred" in data["notes"]
    assert "no category values" in data["notes"]
    assert data["summary"]["fill_rate_pct"] == pytest.approx(50.0)


def test_import_csv_status_column_and_string_categories():
    csv_text = (
        "aisle,depth,sku,category,active\n"
        "0,1,SKU-A,Zone A,active\n"
        "0,2,SKU-B,Zone B,active\n"
        "1,1,,,inactive\n"
    )
    r = client.post(
        "/api/warehouse/import",
        files={"file": ("status.csv", csv_text.encode("utf-8"), "text/csv")},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    layout = data["layout"]
    assert layout["active_slots"] == [0, 1, 3]
    assert layout["loc0"] == [0, 1]
    assert [s["category"] for s in layout["sku_catalog"]] == [0, 1]
    assert data["summary"]["inactive_slots"] == 1


def test_import_json_friendly_format():
    payload = {
        "name": "JSON WH",
        "n_aisles": 2,
        "slots_per_aisle": 3,
        "pitch": 3.0,
        "inactive_slots": [5],
        "slots": [
            {"aisle": 1, "depth": 1, "sku": "SKU-1", "category": 0},
            {"aisle": 1, "depth": 3, "sku": "SKU-2", "category": "Zone B"},
            {"aisle": 2, "depth": 2, "sku": "SKU-3"},
        ],
    }
    r = client.post(
        "/api/warehouse/import",
        files={
            "file": (
                "layout.json",
                json.dumps(payload).encode("utf-8"),
                "application/json",
            )
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["format"] == "json"
    assert data["warnings"] == []
    layout = data["layout"]
    assert layout["name"] == "JSON WH"
    assert layout["loc0"] == [0, 2, 4]
    assert layout["active_slots"] == [0, 1, 2, 3, 4]
    assert [s["name"] for s in layout["sku_catalog"]] == ["SKU-1", "SKU-2", "SKU-3"]
    assert "no category" in data["notes"]
    assert data["summary"]["occupied_slots"] == 3
    assert data["summary"]["active_slots"] == 5


def test_import_json_full_warehouse_layout_roundtrip():
    layout = client.post("/api/warehouse/synthetic", json=_synthetic_layout_body(n_skus=12)).json()
    r = client.post(
        "/api/warehouse/import",
        files={
            "file": (
                "roundtrip.json",
                json.dumps(layout).encode("utf-8"),
                "application/json",
            )
        },
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["layout"] == layout
    assert data["format"] == "json"
    assert "full WarehouseLayout" in data["notes"]
    assert data["summary"]["occupied_slots"] == 12


def test_import_rejects_bad_files_with_helpful_errors():
    cases = [
        (
            "layout.txt",
            b"hello",
            "text/plain",
            415,
            "unsupported file type",
        ),
        (
            "empty.csv",
            b"",
            "text/csv",
            400,
            "file is empty",
        ),
        (
            "missing-columns.csv",
            b"depth,sku\n1,SKU-A\n",
            "text/csv",
            422,
            "missing required column",
        ),
        (
            "duplicate.csv",
            b"aisle,depth,sku\n1,1,SKU-A\n1,1,SKU-B\n",
            "text/csv",
            422,
            "duplicate occupied slot",
        ),
        (
            "out-of-range.csv",
            b"# n_aisles: 2\n# slots_per_aisle: 2\naisle,depth,sku\n1,1,SKU-A\n3,1,SKU-B\n",
            "text/csv",
            422,
            "outside the 2-aisle grid",
        ),
        (
            "no-skus.csv",
            b"aisle,depth,sku\n0,1,\n",
            "text/csv",
            422,
            "no occupied SKU placements",
        ),
        (
            "broken.json",
            b"{not json",
            "application/json",
            422,
            "invalid JSON",
        ),
    ]
    for filename, content, content_type, status, needle in cases:
        r = client.post(
            "/api/warehouse/import",
            files={"file": (filename, content, content_type)},
        )
        assert r.status_code == status, (filename, r.text)
        assert needle in r.json()["detail"], (filename, r.json())


def test_security_headers_and_api_no_store():
    r = client.get("/api/health")
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_rate_limiter_enforces_window():
    from backend.app.security import RateLimiter

    limiter = RateLimiter(window_seconds=60.0)
    assert limiter.check("ip:test", 2) == (True, 0.0)
    assert limiter.check("ip:test", 2) == (True, 0.0)
    allowed, retry_after = limiter.check("ip:test", 2)
    assert allowed is False
    assert retry_after > 0


def test_vision_provider_calls_openai_compatible_endpoint(monkeypatch):
    captured: dict = {}

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            content = "```json\n" + json.dumps(
                {
                    "n_aisles": 1,
                    "slots_per_aisle": 2,
                    "pitch": 3.0,
                    "layout_type": "comb",
                    "inactive_slots": [],
                    "occupied_slots": [{"aisle": 0, "depth": 1, "sku": "X"}],
                    "notes": "ok",
                    "confidence": 0.9,
                    "needs_review": False,
                }
            ) + "\n```"
            return {"choices": [{"message": {"content": content}}]}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured.update(url=url, json=json, headers=headers, timeout=timeout)
        return FakeResponse()

    monkeypatch.setattr("backend.app.providers.vision.httpx.post", fake_post)
    config = VisionConfig(
        provider="openai_compatible",
        api_base="http://localhost:11434/v1/",
        api_key="test-key",
        model="test-vlm",
        timeout=5.0,
        max_tokens=256,
    )
    provider = OpenAICompatibleVisionProvider(config)
    payload = provider.extract_layout(b"img-bytes", "image/png")
    assert payload.n_aisles == 1
    assert payload.occupied_slots[0].sku == "X"
    assert captured["url"] == "http://localhost:11434/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer test-key"
    assert captured["json"]["model"] == "test-vlm"
    user_content = captured["json"]["messages"][1]["content"]
    assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_vision_provider_flags_truncated_output(monkeypatch):
    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": '{"n_aisles": 1, "occupied_slots": ['},
                    }
                ]
            }

    monkeypatch.setattr(
        "backend.app.providers.vision.httpx.post",
        lambda *a, **k: FakeResponse(),
    )
    provider = OpenAICompatibleVisionProvider(
        VisionConfig(
            provider="openai_compatible",
            api_base="http://localhost:11434/v1",
            api_key=None,
            model="m",
            timeout=5.0,
            max_tokens=8192,
        )
    )
    with pytest.raises(VisionProviderError, match="VISION_MAX_TOKENS"):
        provider.extract_layout(b"x", "image/png")


def test_vision_provider_http_error_raises(monkeypatch):
    class FakeResponse:
        status_code = 401
        text = "unauthorized"

    monkeypatch.setattr(
        "backend.app.providers.vision.httpx.post",
        lambda *a, **k: FakeResponse(),
    )
    provider = OpenAICompatibleVisionProvider(
        VisionConfig(
            provider="openai_compatible",
            api_base="http://localhost:11434/v1",
            api_key=None,
            model="m",
            timeout=5.0,
            max_tokens=0,
        )
    )
    with pytest.raises(VisionProviderError):
        provider.extract_layout(b"x", "image/png")
