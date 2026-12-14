"""Haversine distance tests."""

from app.services.geo import haversine_km


def test_haversine_same_point_is_zero() -> None:
    assert haversine_km(22.72, 75.86, 22.72, 75.86) == 0.0


def test_haversine_indore_to_nearby_point() -> None:
    # Roughly Indore to a point ~55 km east.
    distance = haversine_km(22.72, 75.86, 22.72, 76.40)
    assert 50.0 < distance < 60.0
