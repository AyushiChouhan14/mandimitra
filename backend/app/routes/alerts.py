"""Price alert CRUD routes."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import AlertCreate, AlertItem, AlertListResponse
from app.services.alerts import (
    AlertValidationError,
    create_alert,
    delete_alert,
    list_alerts,
)

router = APIRouter(tags=["alerts"])


@router.post("/alerts", response_model=AlertItem)
def post_alert(body: AlertCreate, db: Session = Depends(get_db)) -> AlertItem:
    """Create an active price alert for a known crop and mandi."""
    try:
        row = create_alert(
            db,
            crop=body.crop,
            mandi=body.mandi,
            target_price=body.target_price,
            direction=body.direction,
        )
    except AlertValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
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
def get_alerts(db: Session = Depends(get_db)) -> AlertListResponse:
    """List alerts split into active and triggered."""
    active, triggered = list_alerts(db)
    return AlertListResponse(active=active, triggered=triggered)


@router.delete("/alerts/{alert_id}", status_code=204)
def remove_alert(alert_id: int, db: Session = Depends(get_db)) -> None:
    """Delete one alert by id."""
    if not delete_alert(db, alert_id):
        raise HTTPException(status_code=404, detail=f"No alert with id {alert_id}.")
