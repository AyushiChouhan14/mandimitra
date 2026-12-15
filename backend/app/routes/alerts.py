"""Price alert CRUD routes (device-scoped via X-Device-Token)."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import AlertCreate, AlertItem, AlertListResponse
from app.services.alert_auth import require_device_token
from app.services.alerts import (
    AlertLimitError,
    AlertValidationError,
    create_alert,
    delete_alert,
    list_alerts,
)

router = APIRouter(tags=["alerts"])


@router.post("/alerts", response_model=AlertItem)
def post_alert(
    body: AlertCreate,
    db: Session = Depends(get_db),
    owner_token: str = Depends(require_device_token),
) -> AlertItem:
    """Create an active price alert for a known crop and mandi."""
    try:
        row = create_alert(
            db,
            crop=body.crop,
            mandi=body.mandi,
            target_price=body.target_price,
            direction=body.direction,
            owner_token=owner_token,
        )
    except AlertLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except AlertValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Never include owner_token in the response schema.
    return AlertItem(
        id=row.id,
        crop=row.crop,
        mandi=row.mandi,
        target_price=row.target_price,
        direction=row.direction,
        status="active",
        created_at=row.created_at,
        triggered_at=None,
        triggered_price=None,
        triggered_price_date=None,
    )


@router.get("/alerts", response_model=AlertListResponse)
def get_alerts(
    db: Session = Depends(get_db),
    owner_token: str = Depends(require_device_token),
) -> AlertListResponse:
    """List this device's alerts only (active and triggered)."""
    active, triggered = list_alerts(db, owner_token=owner_token)
    return AlertListResponse(active=active, triggered=triggered)


@router.delete("/alerts/{alert_id}", status_code=204)
def remove_alert(
    alert_id: int,
    db: Session = Depends(get_db),
    owner_token: str = Depends(require_device_token),
) -> None:
    """Delete one alert owned by this device. Other owners / legacy → 404."""
    if not delete_alert(db, alert_id, owner_token=owner_token):
        raise HTTPException(status_code=404, detail=f"No alert with id {alert_id}.")
