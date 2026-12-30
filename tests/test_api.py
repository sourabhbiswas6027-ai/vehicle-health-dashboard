"""Tests for multi-brand FastAPI endpoints, vehicle-change session reset, and manual details."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.main import create_app


def test_initial_state_no_vehicle_connected_and_generic_branding():
    app = create_app(auto_start_simulation=False)
    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 200
        assert "Vehicle Health Dashboard" in r.text
        assert "Kia Sonet" not in r.text

        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["title"] == "Vehicle Health Dashboard"
        assert r.json()["read_only"] is True
        assert r.json()["external_ai"] is False

        r = client.get("/api/state")
        assert r.status_code == 200
        state = r.json()
        assert state["vehicle"]["connected"] is False
        assert state["vehicle"]["display_name"] == "No vehicle connected"
        assert state["provider"]["connection_state"] == "stopped"


def test_vehicle_switching_resets_session_and_manual_details_label():
    app = create_app(auto_start_simulation=False)
    with TestClient(app) as client:
        r = client.get("/api/vehicles")
        assert r.status_code == 200
        vehicles = r.json()
        assert len(vehicles) >= 4

        # Start with Toyota Corolla
        r = client.post("/api/control/start", json={"provider": "simulator", "vehicle_id": "sim_toyota_corolla"})
        assert r.status_code == 200
        snap1 = r.json()
        assert snap1["vehicle"]["manufacturer"]["value"] == "Toyota"
        assert snap1["vehicle"]["is_simulated"] is True
        assert "turbo_boost_bar" not in snap1["vehicle"]["supported_sensors"]
        assert snap1["session"]["valid_samples"] >= 1

        # Switch to Volkswagen Virtus -> MUST auto-reset session statistics
        r = client.post("/api/control/vehicle", json={"vehicle_id": "sim_vw_virtus"})
        assert r.status_code == 200
        snap2 = r.json()
        assert snap2["vehicle"]["manufacturer"]["value"] == "Volkswagen"
        assert "turbo_boost_bar" in snap2["vehicle"]["supported_sensors"]
        assert snap2["session"]["valid_samples"] == 1
        assert "Vehicle changed" in (snap2["provider"]["last_session_reset_reason"] or "")

        # Switch to Unknown Vehicle -> identity fields unavailable, NOT guessed
        r = client.post("/api/control/vehicle", json={"vehicle_id": "sim_unknown_vehicle"})
        assert r.status_code == 200
        snap3 = r.json()
        assert snap3["vehicle"]["display_name"] == "Unknown Vehicle"
        assert snap3["vehicle"]["vin"]["value"] is None
        assert snap3["vehicle"]["manufacturer"]["value"] is None
        assert snap3["vehicle"]["identity_complete"] is False

        # Add optional user-provided details (fills missing fields cleanly, labeled user_provided)
        r = client.post(
            "/api/vehicle/details",
            json={"manufacturer": "Ford", "model": "Focus", "year": "2019", "notes": "User test note"},
        )
        assert r.status_code == 200
        snap4 = r.json()
        assert snap4["vehicle"]["manufacturer"]["value"] == "Ford"
        assert snap4["vehicle"]["manufacturer"]["source"] == "user_provided"
        assert snap4["vehicle"]["has_user_provided_fields"] is True
        assert snap4["vehicle"]["vin"]["value"] is None  # still Not available

        # Provider-reported/simulated fields take priority over manual fallback
        r = client.post("/api/control/vehicle", json={"vehicle_id": "sim_honda_city"})
        assert r.status_code == 200
        snap5 = r.json()
        assert snap5["vehicle"]["manufacturer"]["value"] == "Honda"
        assert snap5["vehicle"]["manufacturer"]["source"] == "simulated"

        # Clear manual details
        r = client.delete("/api/vehicle/details")
        assert r.status_code == 200
        assert r.json()["manual_vehicle_details"]["manufacturer"] is None

        # Disconnect returns to "No vehicle connected"
        r = client.post("/api/control/stop")
        assert r.status_code == 200
        assert r.json()["vehicle"]["connected"] is False
        assert r.json()["vehicle"]["display_name"] == "No vehicle connected"

        # WebSocket smoke test
        with client.websocket_connect("/ws/telemetry") as ws:
            msg = ws.receive_json()
            assert "vehicle" in msg
            assert "provider" in msg
            ws.send_text("ping")
            assert ws.receive_json() == {"type": "pong"}
