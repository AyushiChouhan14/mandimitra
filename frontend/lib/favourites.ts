/** Crop and mandi favourites in localStorage (client-only). */

export const FAVOURITES_STORAGE_KEY = "mandimitra.favourites";

export type Favourites = {
  crops: string[];
  mandis: string[];
};

const EMPTY: Favourites = { crops: [], mandis: [] };

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

/** Safe read — never throws; returns empty lists if missing or invalid. */
export function readFavourites(): Favourites {
  if (typeof window === "undefined") {
    return { crops: [], mandis: [] };
  }
  try {
    const raw = window.localStorage.getItem(FAVOURITES_STORAGE_KEY);
    if (!raw) {
      return { crops: [], mandis: [] };
    }
    const parsed = JSON.parse(raw) as Partial<Favourites>;
    return {
      crops: isStringArray(parsed.crops) ? [...parsed.crops] : [],
      mandis: isStringArray(parsed.mandis) ? [...parsed.mandis] : [],
    };
  } catch {
    return { crops: [], mandis: [] };
  }
}

/** Safe write — ignores quota / private-mode failures. */
export function writeFavourites(next: Favourites): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.localStorage.setItem(
      FAVOURITES_STORAGE_KEY,
      JSON.stringify({
        crops: next.crops,
        mandis: next.mandis,
      }),
    );
  } catch {
    // ignore
  }
}

export function isFavourite(list: string[], name: string): boolean {
  const needle = name.trim().toLowerCase();
  if (!needle) {
    return false;
  }
  return list.some((item) => item.toLowerCase() === needle);
}

/** Toggle a name in the list; returns the new list (order preserved, new at end). */
export function toggleFavouriteName(list: string[], name: string): string[] {
  const trimmed = name.trim();
  if (!trimmed) {
    return list;
  }
  const folded = trimmed.toLowerCase();
  if (list.some((item) => item.toLowerCase() === folded)) {
    return list.filter((item) => item.toLowerCase() !== folded);
  }
  return [...list, trimmed];
}

/**
 * Favourites first (in saved order), then remaining items A–Z.
 * ``isFavourite`` marks which values get a star in the label.
 */
export function orderWithFavourites(
  values: string[],
  favouriteNames: string[],
): string[] {
  const available = new Set(values);
  const first = favouriteNames.filter((name) => available.has(name));
  const firstSet = new Set(first);
  const rest = values
    .filter((name) => !firstSet.has(name))
    .slice()
    .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
  return [...first, ...rest];
}

export { EMPTY as EMPTY_FAVOURITES };
