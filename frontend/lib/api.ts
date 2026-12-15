/** Browser client for the FastAPI price API. Never invents prices. */

import { getOrCreateDeviceToken } from "@/lib/deviceToken";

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
  is_sample?: boolean;
  /** True when the market date is more than 3 days before today. */
  is_stale?: boolean;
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
  /** True when ``data_date`` is more than 3 days before today. */
  is_stale?: boolean;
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
  coord_source?: string | null;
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

let warnedMissingApiBase = false;

export function apiBaseUrl(): string {
  const raw = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  if (!raw && typeof console !== "undefined" && !warnedMissingApiBase) {
    warnedMissingApiBase = true;
    console.warn(
      "NEXT_PUBLIC_API_BASE_URL is missing; falling back to http://127.0.0.1:8000. " +
        "Set it in frontend/.env.local.",
    );
  }
  return (raw || "http://127.0.0.1:8000").replace(/\/$/, "");
}

export type HealthResponse = {
  status: string;
  sample_mode?: boolean;
};

export function fetchHealth() {
  return getJson<HealthResponse>("/health");
}

async function parseApiError(response: Response, href: string): Promise<ApiError> {
  let detail = `Request failed (${response.status}) for ${href}.`;
  try {
    const body = (await response.json()) as { detail?: string };
    if (typeof body.detail === "string" && body.detail.trim()) {
      detail = `${body.detail.trim()} (${href})`;
    }
  } catch {
    // keep status message
  }
  return new ApiError(detail, response.status);
}

/** Optional extra headers (e.g. X-Device-Token for alerts only). */
type RequestExtras = {
  headers?: Record<string, string>;
};

async function getJson<T>(
  path: string,
  query?: Record<string, string>,
  extras?: RequestExtras,
): Promise<T> {
  const url = new URL(path, `${apiBaseUrl()}/`);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      url.searchParams.set(key, value);
    }
  }
  const href = url.toString();

  let response: Response;
  try {
    response = await fetch(href, {
      headers: {
        Accept: "application/json",
        ...extras?.headers,
      },
      cache: "no-store",
    });
  } catch {
    throw new ApiError(
      `Could not reach the price API at ${href}. Is the backend running?`,
      0,
    );
  }

  if (!response.ok) {
    throw await parseApiError(response, href);
  }

  return (await response.json()) as T;
}

async function postJson<T>(
  path: string,
  body: Record<string, unknown>,
  extras?: RequestExtras,
): Promise<T> {
  const href = new URL(path, `${apiBaseUrl()}/`).toString();

  let response: Response;
  try {
    response = await fetch(href, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
        ...extras?.headers,
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });
  } catch {
    throw new ApiError(
      `Could not reach the price API at ${href}. Is the backend running?`,
      0,
    );
  }

  if (!response.ok) {
    throw await parseApiError(response, href);
  }

  return (await response.json()) as T;
}

async function deleteJson(path: string, extras?: RequestExtras): Promise<void> {
  const href = new URL(path, `${apiBaseUrl()}/`).toString();

  let response: Response;
  try {
    response = await fetch(href, {
      method: "DELETE",
      headers: {
        Accept: "application/json",
        ...extras?.headers,
      },
      cache: "no-store",
    });
  } catch {
    throw new ApiError(
      `Could not reach the price API at ${href}. Is the backend running?`,
      0,
    );
  }

  if (!response.ok) {
    throw await parseApiError(response, href);
  }
}

/** Header required by secured alert routes. Never attach to other endpoints. */
function deviceTokenHeaders(): Record<string, string> {
  const token = getOrCreateDeviceToken();
  if (!token) {
    throw new ApiError(
      "Alerts need a browser device token. Open this page in a browser and try again.",
      401,
    );
  }
  return { "X-Device-Token": token };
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

export type AlertDirection = "above" | "below";

export type AlertItem = {
  id: number;
  crop: string;
  mandi: string;
  target_price: string | number;
  direction: AlertDirection | string;
  status: "active" | "triggered" | string;
  created_at: string;
  triggered_at: string | null;
  triggered_price: string | number | null;
  triggered_price_date: string | null;
};

export type AlertListResponse = {
  active: AlertItem[];
  triggered: AlertItem[];
};

export function fetchAlerts() {
  return getJson<AlertListResponse>("/alerts", undefined, {
    headers: deviceTokenHeaders(),
  });
}

export function createAlert(body: {
  crop: string;
  mandi: string;
  target_price: number;
  direction: AlertDirection;
}) {
  return postJson<AlertItem>("/alerts", body, {
    headers: deviceTokenHeaders(),
  });
}

export function deleteAlert(alertId: number) {
  return deleteJson(`/alerts/${alertId}`, {
    headers: deviceTokenHeaders(),
  });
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

export type WeatherDay = {
  date: string;
  temp_max: number;
  temp_min: number;
  rain_probability: number;
  rain_mm: number;
};

export type WeatherResponse = {
  mandi: string | null;
  latitude: number;
  longitude: number;
  coord_source: string | null;
  days: WeatherDay[];
  rain_warning: boolean;
  rain_warning_reason_en: string;
  rain_warning_reason_hi: string;
};

export function fetchWeather(mandi: string) {
  return getJson<WeatherResponse>("/weather", { mandi });
}

export type ForecastDayRange = {
  date: string;
  point: number;
  low: number;
  high: number;
};

export type ForecastBlock = {
  method: string;
  days: ForecastDayRange[];
  range_low: number;
  range_high: number;
};

export type SignalReason = {
  en: string;
  hi: string;
};

export type SignalResponse = {
  crop: string;
  mandi: string;
  data_date: string;
  is_stale?: boolean;
  signal: "Sell" | "Wait" | "Watch" | string;
  expected_range_low: number | null;
  expected_range_high: number | null;
  confidence: "low" | "medium" | "high" | string;
  confidence_note: string;
  confidence_note_en?: string;
  confidence_note_hi?: string;
  reasons: SignalReason[];
  forecast: ForecastBlock | null;
  history_days: number;
  disclaimer: string;
};

export function fetchSignal(crop: string, mandi: string) {
  return getJson<SignalResponse>("/signal", { crop, mandi });
}

export type ChatToolCall = {
  name: string;
  arguments: Record<string, unknown>;
  result: Record<string, unknown>;
};

export type ChatResponse = {
  answer: string;
  tools_used: ChatToolCall[];
  log_id: number | null;
  language: string;
  disclaimer: string;
};

/** Send the UI language so the agent replies in en/hi regardless of Hinglish questions. */
export function postChat(message: string, language: "en" | "hi" = "en") {
  return postJson<ChatResponse>("/chat", {
    message,
    language,
  });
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

/** Format the expected 7-day range for UI; missing bounds show an em dash. */
export function formatSignalRange(
  low: number | null | undefined,
  high?: number | null,
  forecast?: ForecastBlock | null,
): string {
  const rangeLow = low ?? forecast?.range_low ?? null;
  const rangeHigh = high ?? forecast?.range_high ?? null;
  if (rangeLow === null || rangeHigh === null) {
    return "—";
  }
  return `${formatRupees(rangeLow)} – ${formatRupees(rangeHigh)}`;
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
