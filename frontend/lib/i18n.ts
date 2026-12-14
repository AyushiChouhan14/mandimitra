export type Locale = "en" | "hi";

export const navCopy = {
  en: {
    brand: "MandiMitra",
    home: "Home",
    compare: "Compare",
    ask: "Ask",
    alerts: "Alerts",
    language: "हिंदी",
    languageAria: "Switch to Hindi",
    sampleNote: "Sample board layout — not live mandi prices.",
    boardTitle: "Today’s rate board",
    boardSubtitle: "Flat cards, straw borders, clear numbers.",
    crop: "Crop",
    mandi: "Mandi",
    lastUpdated: "Board date",
  },
  hi: {
    brand: "मंडीमित्र",
    home: "होम",
    compare: "तुलना",
    ask: "पूछें",
    alerts: "अलर्ट",
    language: "English",
    languageAria: "अंग्रेज़ी में बदलें",
    sampleNote: "नमूना बोर्ड — ये वास्तविक मंडी भाव नहीं हैं।",
    boardTitle: "आज का भाव बोर्ड",
    boardSubtitle: "सादे कार्ड, पतली बॉर्डर, बड़े अंक।",
    crop: "फसल",
    mandi: "मंडी",
    lastUpdated: "बोर्ड तिथि",
  },
} as const;

export function otherLocale(locale: Locale): Locale {
  return locale === "en" ? "hi" : "en";
}
