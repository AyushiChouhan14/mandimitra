import en from "@/locales/en.json";
import hi from "@/locales/hi.json";

export type Locale = "en" | "hi";

export type Messages = typeof en;
export type Copy = Omit<Messages, "crops"> & { crops: Record<string, string> };

export const LOCALE_STORAGE_KEY = "mandimitra.locale";

export const messages: Record<Locale, Copy> = {
  en: en as Copy,
  hi: hi as Copy,
};

/** @deprecated Prefer messages[locale]; kept for gradual call-site clarity. */
export const navCopy = messages;

export function otherLocale(locale: Locale): Locale {
  return locale === "en" ? "hi" : "en";
}

export function isLocale(value: string | null | undefined): value is Locale {
  return value === "en" || value === "hi";
}

export function readStoredLocale(): Locale | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const raw = window.localStorage.getItem(LOCALE_STORAGE_KEY);
    return isLocale(raw) ? raw : null;
  } catch {
    return null;
  }
}

export function writeStoredLocale(locale: Locale): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  } catch {
    // ignore quota / private mode
  }
}

/** Case-insensitive / alias lookup into the crops map. */
export function cropHindiName(
  storedName: string,
  crops: Record<string, string>,
): string | null {
  const needle = storedName.trim();
  if (!needle) {
    return null;
  }
  if (crops[needle]) {
    return crops[needle];
  }
  const folded = needle.toLowerCase();
  for (const [key, value] of Object.entries(crops)) {
    if (key.toLowerCase() === folded) {
      return value;
    }
  }
  // Soft match for names like "Soyabean Yellow" (longer keys first).
  const entries = Object.entries(crops).sort((a, b) => b[0].length - a[0].length);
  for (const [key, value] of entries) {
    const k = key.toLowerCase();
    if (
      folded === k ||
      folded.startsWith(`${k} `) ||
      folded.endsWith(` ${k}`) ||
      folded.includes(` ${k} `)
    ) {
      return value;
    }
  }
  return null;
}

/**
 * Show crop in both scripts, e.g. "Soyabean / सोयाबीन".
 * Value sent to the API stays the stored English/commodity name.
 */
export function formatCropLabel(
  storedName: string,
  crops: Record<string, string>,
): string {
  const hindi = cropHindiName(storedName, crops);
  if (!hindi) {
    return storedName;
  }
  return `${storedName} / ${hindi}`;
}
