/** Browser client for the FastAPI price API. Never invents prices. */

export type MandiItem = {
  mandi: string;
  state: string;
  district: string;
};

export type PriceQuote = {
  crop: string;
  mandi: string;
  state: string;
  district: string;
  variety: string;
  date: string;
  min_price: string | number | null;
  max_price: string | number | null;
  modal_price: string | number | null;
};

export type HistoryPoint = {
  date: string;
  variety: string;
  min_price: string | number | null;
  max_price: string | number | null;
  modal_price: string | number | null;
};

export type HistoryResponse = {
  crop: string;
  mandi: string;
  data_date: string;
  prices: HistoryPoint[];
};

export type ComparisonItem = {
  mandi: string;
  variety: string;
  date: string;
  min_price: string | number | null;
  max_price: string | number | null;
  modal_price: string | number | null;
  arrival_tonnes: string | number | null;
  latitude: number | null;
  longitude: number | null;
  distance_km: number | null;
};

export type ComparisonResponse = {
  crop: string;
  district: string;
  data_date: string;
  origin_mandi: string | null;
  mandis: ComparisonItem[];
};

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function apiBaseUrl(): string {
  const raw = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  return (raw || "http://127.0.0.1:8000").replace(/\/$/, "");
}

async function getJson<T>(path: string, query?: Record<string, string>): Promise<T> {
  const url = new URL(path, `${apiBaseUrl()}/`);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      url.searchParams.set(key, value);
    }
  }

  let response: Response;
  try {
    response = await fetch(url.toString(), {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
  } catch {
    throw new ApiError("Could not reach the price API. Is the backend running?", 0);
  }

  if (!response.ok) {
    let detail = `Request failed (${response.status}).`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (typeof body.detail === "string" && body.detail.trim()) {
        detail = body.detail.trim();
      }
    } catch {
      // keep status message
    }
    throw new ApiError(detail, response.status);
  }

  return (await response.json()) as T;
}

export function fetchCrops() {
  return getJson<{ data_date: string; crops: string[] }>("/crops");
}

export function fetchMandis(state?: string) {
  return getJson<{ data_date: string; mandis: MandiItem[] }>(
    "/mandis",
    state ? { state } : undefined,
  );
}

export function fetchLatestPrice(crop: string, mandi: string) {
  return getJson<PriceQuote>("/prices/latest", { crop, mandi });
}

export function fetchPriceHistory(crop: string, mandi: string, days = 30) {
  return getJson<HistoryResponse>("/prices/history", {
    crop,
    mandi,
    days: String(days),
  });
}

export function fetchCompare(crop: string, district: string, originMandi?: string) {
  const query: Record<string, string> = { crop, district };
  if (originMandi) {
    query.origin_mandi = originMandi;
  }
  return getJson<ComparisonResponse>("/compare", query);
}

/** Net rupees after transport and handling. Distance-null rows skip transport. */
export function netProfitRupees(options: {
  modalPrice: number | null;
  quantityQuintals: number;
  distanceKm: number | null;
  transportPerKmPerQuintal: number;
  handlingPerQuintal: number;
}): number | null {
  const { modalPrice, quantityQuintals, distanceKm, transportPerKmPerQuintal, handlingPerQuintal } =
    options;
  if (modalPrice === null || quantityQuintals <= 0) {
    return null;
  }
  const distance = distanceKm ?? 0;
  const perQuintal =
    modalPrice - transportPerKmPerQuintal * distance - handlingPerQuintal;
  return perQuintal * quantityQuintals;
}

export function toNumber(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function formatRupees(value: number | null): string {
  if (value === null) {
    return "—";
  }
  return new Intl.NumberFormat("en-IN", {
    maximumFractionDigits: 0,
  }).format(Math.round(value));
}

/** One modal point per market date for charts and 7-day comparison. */
export function dailyModalSeries(
  prices: HistoryPoint[],
): Array<{ date: string; modal: number; min: number | null; max: number | null }> {
  const byDate = new Map<
    string,
    { modal: number; min: number | null; max: number | null; variety: string }
  >();

  for (const point of prices) {
    const modal = toNumber(point.modal_price);
    if (modal === null) {
      continue;
    }
    const existing = byDate.get(point.date);
    if (!existing || point.variety < existing.variety) {
      byDate.set(point.date, {
        modal,
        min: toNumber(point.min_price),
        max: toNumber(point.max_price),
        variety: point.variety,
      });
    }
  }

  return Array.from(byDate.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([date, row]) => ({
      date,
      modal: row.modal,
      min: row.min,
      max: row.max,
    }));
}

export function changeVsDaysAgo(
  series: Array<{ date: string; modal: number }>,
  daysAgo: number,
): { amount: number; direction: "up" | "down" | "flat" } | null {
  if (series.length === 0) {
    return null;
  }
  const latest = series[series.length - 1];
  const target = addDays(latest.date, -daysAgo);
  let baseline = series[0];
  for (const point of series) {
    if (point.date <= target) {
      baseline = point;
    }
  }
  if (baseline.date === latest.date && series.length === 1) {
    return null;
  }
  const amount = latest.modal - baseline.modal;
  if (amount > 0) {
    return { amount, direction: "up" };
  }
  if (amount < 0) {
    return { amount, direction: "down" };
  }
  return { amount: 0, direction: "flat" };
}

function addDays(isoDate: string, delta: number): string {
  const date = new Date(`${isoDate}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + delta);
  return date.toISOString().slice(0, 10);
}
