"""
Tests for restocking API endpoints.
"""
from datetime import date, timedelta

import pytest

import main


@pytest.fixture(autouse=True)
def clear_restock_orders():
    """Submitted orders live in a module-level list, so reset it around each test."""
    main.restock_orders.clear()
    yield
    main.restock_orders.clear()


@pytest.fixture
def forecasts(client):
    """Demand forecasts keyed by SKU."""
    return {f["item_sku"]: f for f in client.get("/api/demand").json()}


def gap(forecast):
    """Mirror of the server's demand gap rule: growth over current demand, minimum 1."""
    return max(forecast["forecasted_demand"] - forecast["current_demand"], 1)


class TestRestockRecommendations:
    """Test suite for GET /api/restocking/recommendations."""

    def test_recommendations_structure(self, client):
        """Test the response has the expected fields and types."""
        response = client.get("/api/restocking/recommendations?budget=1000")
        assert response.status_code == 200

        data = response.json()
        for key in ["budget", "total_cost", "remaining", "max_budget", "items"]:
            assert key in data
        assert isinstance(data["items"], list)

        for item in data["items"]:
            for key in ["sku", "name", "trend", "gap", "quantity", "unit_cost", "line_total", "lead_time_days"]:
                assert key in item
            assert isinstance(item["quantity"], int)
            assert item["quantity"] >= 1
            assert abs(item["line_total"] - item["quantity"] * item["unit_cost"]) < 0.01

    def test_zero_budget_returns_no_items(self, client):
        """Test that a budget of 0 recommends nothing."""
        data = client.get("/api/restocking/recommendations?budget=0").json()
        assert data["items"] == []
        assert data["total_cost"] == 0
        assert data["max_budget"] > 0

    def test_large_budget_fills_every_gap(self, client, forecasts):
        """Test that a budget above max_budget fills every item's full gap."""
        data = client.get("/api/restocking/recommendations?budget=1000000").json()

        assert len(data["items"]) == len(forecasts)
        for item in data["items"]:
            assert item["quantity"] == gap(forecasts[item["sku"]])
        assert abs(data["total_cost"] - data["max_budget"]) < 0.01

    def test_exact_max_budget_fills_every_gap(self, client, forecasts):
        """Test that a budget of exactly max_budget is enough for everything."""
        max_budget = client.get("/api/restocking/recommendations?budget=0").json()["max_budget"]
        data = client.get(f"/api/restocking/recommendations?budget={max_budget}").json()

        assert len(data["items"]) == len(forecasts)
        assert data["remaining"] == 0

    def test_increasing_trend_items_come_first(self, client):
        """Test that items are ranked increasing, then stable, then decreasing."""
        data = client.get("/api/restocking/recommendations?budget=1000000").json()
        order = {"increasing": 0, "stable": 1, "decreasing": 2}
        ranks = [order[item["trend"]] for item in data["items"]]
        assert ranks == sorted(ranks)

    def test_mid_budget_partially_fills_last_item(self, client, forecasts):
        """Test that the item that doesn't fit gets a partial quantity and filling stops."""
        data = client.get("/api/restocking/recommendations?budget=1000").json()

        assert len(data["items"]) >= 1
        last = data["items"][-1]
        assert last["trend"] == "increasing"
        assert last["quantity"] < gap(forecasts[last["sku"]])
        # Every item before the partial one is fully filled.
        for item in data["items"][:-1]:
            assert item["quantity"] == gap(forecasts[item["sku"]])

    @pytest.mark.parametrize("budget", [1, 50, 999.99, 2500, 4000])
    def test_total_never_exceeds_budget(self, client, budget):
        """Test that the recommended total is within budget."""
        data = client.get(f"/api/restocking/recommendations?budget={budget}").json()
        assert data["total_cost"] <= budget
        assert abs(data["remaining"] - (budget - data["total_cost"])) < 0.01

    def test_negative_budget_rejected(self, client):
        """Test that a negative budget is a validation error."""
        response = client.get("/api/restocking/recommendations?budget=-1")
        assert response.status_code == 422

    @pytest.mark.parametrize("budget", ["inf", "nan", "2000000000"])
    def test_non_finite_or_huge_budget_rejected(self, client, budget):
        """Test that infinite, NaN and over-cap budgets are validation errors, not 500s."""
        response = client.get(f"/api/restocking/recommendations?budget={budget}")
        assert response.status_code == 422

    def test_exact_unit_budget_buys_that_many_units(self, client, forecasts):
        """Test that a budget of exactly N units of the top item buys N units (no float under-buy)."""
        top = client.get("/api/restocking/recommendations?budget=1000000").json()["items"][0]
        budget = round(3 * top["unit_cost"], 2)
        data = client.get(f"/api/restocking/recommendations?budget={budget}").json()
        assert data["items"][0]["sku"] == top["sku"]
        assert data["items"][0]["quantity"] == 3

    def test_missing_budget_rejected(self, client):
        """Test that budget is required."""
        response = client.get("/api/restocking/recommendations")
        assert response.status_code == 422


class TestRestockOrders:
    """Test suite for POST and GET /api/restocking/orders."""

    def test_no_orders_initially(self, client):
        """Test that the order list starts empty."""
        response = client.get("/api/restocking/orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_order(self, client, forecasts):
        """Test submitting a valid order."""
        payload = {
            "budget": 5000,
            "items": [{"sku": "WDG-001", "quantity": 10}, {"sku": "MTR-304", "quantity": 1}],
        }
        response = client.post("/api/restocking/orders", json=payload)
        assert response.status_code == 201

        order = response.json()
        assert order["order_number"] == "RST-0001"
        assert order["status"] == "Submitted"
        assert len(order["items"]) == 2

        expected_total = 10 * forecasts["WDG-001"]["unit_cost"] + forecasts["MTR-304"]["unit_cost"]
        assert abs(order["total_cost"] - expected_total) < 0.01

    def test_order_lead_time_is_slowest_item(self, client, forecasts):
        """Test that lead time is the max of the items' lead times."""
        payload = {
            "budget": 5000,
            "items": [{"sku": "FLT-405", "quantity": 1}, {"sku": "CTL-330", "quantity": 1}],
        }
        order = client.post("/api/restocking/orders", json=payload).json()

        expected_lead = max(forecasts["FLT-405"]["lead_time_days"], forecasts["CTL-330"]["lead_time_days"])
        assert order["lead_time_days"] == expected_lead

        submitted = date.fromisoformat(order["submitted_date"])
        assert submitted == date.today()
        assert date.fromisoformat(order["expected_delivery"]) == submitted + timedelta(days=expected_lead)

    def test_created_order_appears_in_list_newest_first(self, client):
        """Test that submitted orders are listed, newest first."""
        client.post("/api/restocking/orders", json={"budget": 100, "items": [{"sku": "GSK-203", "quantity": 1}]})
        client.post("/api/restocking/orders", json={"budget": 100, "items": [{"sku": "FLT-405", "quantity": 1}]})

        orders = client.get("/api/restocking/orders").json()
        assert [o["order_number"] for o in orders] == ["RST-0002", "RST-0001"]

    def test_unknown_sku_rejected(self, client):
        """Test that an order with a SKU not in the forecast is rejected."""
        response = client.post(
            "/api/restocking/orders",
            json={"budget": 1000, "items": [{"sku": "NOPE-999", "quantity": 1}]},
        )
        assert response.status_code == 400
        assert "unknown sku" in response.json()["detail"].lower()
        assert client.get("/api/restocking/orders").json() == []

    def test_over_budget_rejected(self, client):
        """Test that an order costing more than its budget is rejected."""
        response = client.post(
            "/api/restocking/orders",
            json={"budget": 10, "items": [{"sku": "WDG-001", "quantity": 100}]},
        )
        assert response.status_code == 400
        assert "exceeds budget" in response.json()["detail"].lower()
        assert client.get("/api/restocking/orders").json() == []

    def test_duplicate_sku_rejected(self, client):
        """Test that the same SKU twice in one order is rejected."""
        response = client.post(
            "/api/restocking/orders",
            json={"budget": 1000, "items": [{"sku": "WDG-001", "quantity": 1}, {"sku": "WDG-001", "quantity": 2}]},
        )
        assert response.status_code == 400
        assert client.get("/api/restocking/orders").json() == []

    def test_infinite_budget_order_rejected_and_not_stored(self):
        """Test that an Infinity budget is rejected before the order is saved.

        Validation rejects it, but FastAPI's default 422 handler then can't
        JSON-encode the echoed Infinity input and responds 500. Bare Infinity
        isn't valid JSON, so we only assert the request fails and nothing is stored.
        """
        from fastapi.testclient import TestClient
        with TestClient(main.app, raise_server_exceptions=False) as raw_client:
            response = raw_client.post(
                "/api/restocking/orders",
                content='{"budget": Infinity, "items": [{"sku": "WDG-001", "quantity": 1}]}',
                headers={"Content-Type": "application/json"},
            )
            assert response.status_code >= 400
            assert raw_client.get("/api/restocking/orders").json() == []

    def test_client_price_is_ignored(self, client, forecasts):
        """Test that the server uses its own prices, not any sent by the client."""
        response = client.post(
            "/api/restocking/orders",
            json={"budget": 10000, "items": [{"sku": "MTR-304", "quantity": 2, "unit_cost": 0.01}]},
        )
        assert response.status_code == 201
        line = response.json()["items"][0]
        assert line["unit_cost"] == forecasts["MTR-304"]["unit_cost"]

    @pytest.mark.parametrize("payload", [
        {"budget": 100, "items": []},
        {"budget": 100, "items": [{"sku": "WDG-001", "quantity": 0}]},
        {"budget": -1, "items": [{"sku": "WDG-001", "quantity": 1}]},
    ])
    def test_invalid_payload_rejected(self, client, payload):
        """Test that empty orders, zero quantities and negative budgets are validation errors."""
        response = client.post("/api/restocking/orders", json=payload)
        assert response.status_code == 422

    def test_recommendations_can_be_ordered(self, client):
        """Test that whatever the recommender suggests is a valid order at the same budget."""
        rec = client.get("/api/restocking/recommendations?budget=3000").json()
        payload = {
            "budget": rec["budget"],
            "items": [{"sku": i["sku"], "quantity": i["quantity"]} for i in rec["items"]],
        }
        response = client.post("/api/restocking/orders", json=payload)
        assert response.status_code == 201
        assert abs(response.json()["total_cost"] - rec["total_cost"]) < 0.01
