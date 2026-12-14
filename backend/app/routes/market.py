"""Read-only crop, mandi, and price routes."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import (
    ComparisonResponse,
    CropListResponse,
    HistoryResponse,
    MandiListResponse,
    PriceQuote,
)
from app.services.prices import compare_district, latest_price, list_crops, list_mandis, price_history

router = APIRouter(tags=["prices"])


@router.get("/crops", response_model=CropListResponse)
def get_crops(db: Session = Depends(get_db)) -> CropListResponse:
    """Return distinct crop names stored on price records."""
    result = list_crops(db)
    if result is None:
        raise HTTPException(status_code=404, detail="No crops are available.")
    return result


@router.get("/mandis", response_model=MandiListResponse)
def get_mandis(
    state: str | None = Query(default=None, description="Optional state filter."),
    db: Session = Depends(get_db),
) -> MandiListResponse:
    """Return distinct mandis from stored prices. ``mandi`` is the market name."""
    selected = _optional_text(state)
    result = list_mandis(db, selected)
    if result is None:
        if selected:
            raise HTTPException(status_code=404, detail=f"No mandis found for state '{selected}'.")
        raise HTTPException(status_code=404, detail="No mandis are available.")
    return result


@router.get("/prices/latest", response_model=PriceQuote)
def get_latest_price(
    crop: str = Query(..., min_length=1, description="Crop name. Matches the stored commodity."),
    mandi: str = Query(..., min_length=1, description="Mandi name. Matches the stored market."),
    db: Session = Depends(get_db),
) -> PriceQuote:
    """Return the newest stored price for a crop and mandi."""
    selected_crop = _required_text(crop, "crop")
    selected_mandi = _required_text(mandi, "mandi")
    result = latest_price(db, selected_crop, selected_mandi)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"No price found for {selected_crop} at {selected_mandi}.",
        )
    return result


@router.get("/prices/history", response_model=HistoryResponse)
def get_price_history(
    crop: str = Query(..., min_length=1),
    mandi: str = Query(..., min_length=1),
    days: int = Query(30, ge=1, description="Calendar days ending on the latest stored market date."),
    db: Session = Depends(get_db),
) -> HistoryResponse:
    """Return stored prices ordered by market date, oldest first."""
    selected_crop = _required_text(crop, "crop")
    selected_mandi = _required_text(mandi, "mandi")
    result = price_history(db, selected_crop, selected_mandi, days)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"No historical prices found for {selected_crop} at {selected_mandi}.",
        )
    return result


@router.get("/compare", response_model=ComparisonResponse)
def get_comparison(
    crop: str = Query(..., min_length=1),
    district: str = Query(..., min_length=1),
    origin_mandi: str | None = Query(
        default=None,
        description="Home mandi name. Distance uses haversine from this mandi's coordinates.",
    ),
    db: Session = Depends(get_db),
) -> ComparisonResponse:
    """Compare the latest stored price for each mandi in a district."""
    selected_crop = _required_text(crop, "crop")
    selected_district = _required_text(district, "district")
    home = _optional_text(origin_mandi)
    result = compare_district(
        db,
        selected_crop,
        selected_district,
        origin_mandi=home,
    )
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"No comparison prices found for {selected_crop} in {selected_district}.",
        )
    return result


def _required_text(value: str, label: str) -> str:
    text = value.strip()
    if not text:
        raise HTTPException(status_code=422, detail=f"{label} must not be empty.")
    return text


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None
