# gps_service.py
from datetime import datetime, timezone
from app.database import Database
from app.utils import safe_objectid, log_audit


# ------------------------------
# Helpers
# ------------------------------

def _now():
    """Return timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def validate_coords(lat, lon):
    """
    Validates latitude & longitude.
    Returns (lat, lon, err_code)
    """
    try:
        lat = float(lat)
        lon = float(lon)
    except Exception:
        return None, None, "invalid_format"

    if not (-90 <= lat <= 90):
        return None, None, "lat_out_of_range"

    if not (-180 <= lon <= 180):
        return None, None, "lon_out_of_range"

    return lat, lon, None


# ------------------------------
# Core GPS Save Function
# ------------------------------

def save_gps_point(
        trip_id=None,
        driver_id=None,
        vehicle_id=None,
        latitude=None,
        longitude=None,
        speed=None,
        status=None,
        timestamp=None
):
    """
    Centralized & model-aligned GPS saving logic.

    Ensures:
    - Safe coordinates
    - Safe timestamps
    - Non-destructive write to Trip & Parcel models
    - Inserts raw point into gps_tracking
    - No tracking history overwrite
    """

    gps_col = Database.get_collection("gps_tracking")
    trips_col = Database.get_collection("trips")
    parcels_col = Database.get_collection("parcels")

    # ------------------------------
    # Validate Coordinates
    # ------------------------------
    lat, lon, err = validate_coords(latitude, longitude)
    if err:
        return {
            "success": False,
            "error": "coord_validation_failed",
            "detail": err,
        }

    # ------------------------------
    # Normalize Speed
    # ------------------------------
    try:
        speed_val = float(speed) if speed is not None else None
    except Exception:
        speed_val = None  # Do NOT crash ingestion pipeline

    # ------------------------------
    # Normalize Status
    # ------------------------------
    status = str(status).strip() if status else None

    # ------------------------------
    # Normalize Timestamp
    # ------------------------------
    ts = timestamp or _now()
    if not isinstance(ts, datetime):
        ts = _now()

    # ------------------------------
    # Build Document for DB Insert
    # ------------------------------
    doc = {
        "trip_id": safe_objectid(trip_id) if trip_id else None,
        "driver_id": safe_objectid(driver_id) if driver_id else None,
        "vehicle_id": safe_objectid(vehicle_id) if vehicle_id else None,
        "latitude": lat,
        "longitude": lon,
        "speed": speed_val,
        "status": status,
        "timestamp": ts,
        "created_at": _now(),
    }

    # ------------------------------
    # Save GPS point (raw event log)
    # ------------------------------
    try:
        res = gps_col.insert_one(doc)
        gps_id = res.inserted_id
    except Exception as e:
        log_audit(
            driver_id or "system",
            "gps_insert_error",
            f"Failed to insert GPS: {e}",
            str(trip_id),
        )
        return {"success": False, "error": "db_insert_failed", "detail": str(e)}

    # ------------------------------
    # Update Trip + Parcels Snapshot (Model-aligned)
    # ------------------------------
    try:
        if trip_id:
            tid = safe_objectid(trip_id)

            # Update Trip snapshot (safe, non-destructive)
            trips_col.update_one(
                {"_id": tid},
                {
                    "$set": {
                        "current_lat": lat,
                        "current_lon": lon,
                        "last_updated": ts,
                    }
                },
            )

            # Update all parcels in the trip (no tracking history overwrite)
            parcels_col.update_many(
                {"trip_id": tid},
                {
                    "$set": {
                        "current_lat": lat,
                        "current_lon": lon,
                        "last_updated": ts,
                    }
                },
            )

    except Exception as e:
        log_audit(
            driver_id or "system",
            "gps_update_error",
            f"Failed to update snapshots: {e}",
            str(trip_id),
        )

    # ------------------------------
    # Return success
    # ------------------------------
    return {
        "success": True,
        "gps_id": str(gps_id),
        "timestamp": ts.isoformat(),
    }
