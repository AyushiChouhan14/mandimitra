"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import {
  type Copy,
  type Locale,
  messages,
  otherLocale,
  readStoredLocale,
  writeStoredLocale,
} from "@/lib/i18n";

type LanguageContextValue = {
  locale: Locale;
  copy: Copy;
  toggleLocale: () => void;
  setLocale: (locale: Locale) => void;
};

const LanguageContext = createContext<LanguageContextValue | null>(null);

export function LanguageProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>("en");
  const [ready, setReady] = useState(false);

  useEffect(() => {
    const stored = readStoredLocale();
    if (stored) {
      setLocaleState(stored);
    }
    setReady(true);
  }, []);

  useEffect(() => {
    if (!ready) {
      return;
    }
    writeStoredLocale(locale);
    document.documentElement.lang = locale === "hi" ? "hi" : "en";
    document.documentElement.classList.toggle("locale-hi", locale === "hi");
  }, [locale, ready]);

  const setLocale = useCallback((next: Locale) => {
    setLocaleState(next);
  }, []);

  const toggleLocale = useCallback(() => {
    setLocaleState((current) => otherLocale(current));
  }, []);

  const value = useMemo(
    () => ({
      locale,
      copy: messages[locale],
      toggleLocale,
      setLocale,
    }),
    [locale, toggleLocale, setLocale],
  );

  return (
    <LanguageContext.Provider value={value}>{children}</LanguageContext.Provider>
  );
}

export function useLanguage(): LanguageContextValue {
  const context = useContext(LanguageContext);
  if (!context) {
    throw new Error("useLanguage must be used inside LanguageProvider");
  }
  return context;
}
