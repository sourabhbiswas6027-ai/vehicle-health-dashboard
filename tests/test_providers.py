"""Tests for multi-brand SimulatorProvider profiles, capabilities, and ImportedSampleProvider."""

from __future__ import annotations

import pytest

from backend.models import IdentitySource, ScenarioId, SourceType
from backend.providers.importer import ImportedSampleProvider
from backend.providers.simulator import SCENARIOS, SIMULATED_VEHICLES, SimulatorProvider


def test_disconnected_simulator_reports_no_vehicle_connected():
    sim = SimulatorProvider(initial_vehicle="sim_toyota_corolla", seed=1)
    profile = sim.get_vehicle_profile()
    assert profile.connected is False
    assert profile.display_name == "No vehicle connected"
    assert profile.supported_sensors == []


def test_multi_brand_vehicles_and_capability_gating():
    sim = SimulatorProvider(seed=42)
    vehicles = sim.list_vehicles()
    assert len(vehicles) == len(SIMULATED_VEHICLES) >= 4
    makes = {v.manufacturer for v in vehicles}
    assert {"Toyota", "Volkswagen", "Honda", None}.issubset(makes)

    sim.connect()

    # Naturally aspirated Toyota: NO turbo boost
    sim.set_vehicle("sim_toyota_corolla")
    profile_toy = sim.get_vehicle_profile()
    assert profile_toy.manufacturer.value == "Toyota"
    assert profile_toy.manufacturer.source == IdentitySource.SIMULATED
    assert "turbo_boost_bar" not in profile_toy.supported_sensors
    frame_toy = sim.read_frame(now=1000.0)
    assert frame_toy is not None
    assert frame_toy.sensors["turbo_boost_bar"].supported is False
    assert frame_toy.sensors["turbo_boost_bar"].available is False
    assert frame_toy.sensors["turbo_boost_bar"].value is None

    # Turbocharged VW: turbo boost IS supported
    sim.set_vehicle("sim_vw_virtus")
    profile_vw = sim.get_vehicle_profile()
    assert profile_vw.manufacturer.value == "Volkswagen"
    assert "turbo_boost_bar" in profile_vw.supported_sensors
    frame_vw = sim.read_frame(now=1001.0)
    assert frame_vw is not None
    assert frame_vw.sensors["turbo_boost_bar"].supported is True
    assert frame_vw.sensors["turbo_boost_bar"].available is True

    # Unknown vehicle: NO identity guessed, limited capabilities
    sim.set_vehicle("sim_unknown_vehicle")
    profile_unk = sim.get_vehicle_profile()
    assert profile_unk.identity_complete is False
    assert profile_unk.display_name == "Unknown Vehicle"
    for field in (
        profile_unk.vin,
        profile_unk.manufacturer,
        profile_unk.model,
        profile_unk.year,
        profile_unk.engine,
        profile_unk.variant,
    ):
        assert field.value is None
        assert field.source == IdentitySource.UNAVAILABLE
    frame_unk = sim.read_frame(now=1002.0)
    assert frame_unk is not None
    assert frame_unk.sensors["turbo_boost_bar"].supported is False
    assert frame_unk.sensors["intake_air_temp_c"].supported is False
    assert frame_unk.sensors["airflow_g_s"].supported is False
    assert frame_unk.sensors["fuel_consumption_l_per_100km"].supported is False
    assert frame_unk.sensors["speed_kmh"].available is True


def test_all_nine_scenarios_adapt_to_vehicle_capabilities():
    sim = SimulatorProvider(initial_vehicle="sim_vw_virtus", seed=42)
    assert len(sim.list_scenarios()) == 9
    sim.connect()

    for info in SCENARIOS:
        sim.set_scenario(info.id)
        frame = sim.read_frame(now=1000.0)
        assert frame is not None
        assert frame.source_type == SourceType.SIMULATED

        if info.id == ScenarioId.DIAGNOSTIC_FAULT.value:
            # Turbo vehicle emits P0299
            assert any(d.code == "P0299" for d in frame.dtcs)

    # Non-turbo vehicle emits P0171 instead of turbo underboost P0299
    sim.set_vehicle("sim_honda_city")
    sim.set_scenario(ScenarioId.DIAGNOSTIC_FAULT.value)
    frame_na = sim.read_frame(now=1005.0)
    assert frame_na is not None
    assert any(d.code == "P0171" for d in frame_na.dtcs)
    assert not any(d.code == "P0299" for d in frame_na.dtcs)


def test_connection_interruption_drops_and_resumes():
    sim = SimulatorProvider(initial_scenario=ScenarioId.CONNECTION_INTERRUPTION.value, seed=1)
    sim.connect()
    states = [sim.read_frame(now=1000.0 + i) is not None for i in range(18)]
    assert True in states
    assert False in states


def test_importer_detects_capabilities_and_partial_metadata():
    imp = ImportedSampleProvider(max_frames=10)
    with pytest.raises(ValueError):
        imp.load_samples([])

    count = imp.load_samples(
        [{"speed_kmh": 42.5, "rpm": 1900}],
        vehicle_meta={"manufacturer": "Subaru", "model": "Impreza"},
    )
    assert count == 1
    imp.connect()
    profile = imp.get_vehicle_profile()
    assert profile.manufacturer.value == "Subaru"
    assert profile.vin.value is None
    assert profile.identity_complete is False
    assert profile.supported_sensors == ["speed_kmh", "rpm"]

    frame = imp.read_frame(now=500.0)
    assert frame is not None
    assert frame.source_type == SourceType.IMPORTED
    assert frame.sensors["speed_kmh"].value == 42.5
    assert frame.sensors["turbo_boost_bar"].supported is False
    assert frame.sensors["turbo_boost_bar"].available is False
