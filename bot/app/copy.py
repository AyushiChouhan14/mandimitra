"""User-facing bot strings (Hindi + English)."""

from __future__ import annotations

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "welcome": (
            "Namaste — I am MandiMitra.\n"
            "Ask about mandi prices, trends, nearby markets, weather, or sell / wait.\n\n"
            "Examples:\n"
            "• What is the soybean price in Bhopal?\n"
            "• Should I sell wheat in Indore or wait?\n"
            "• Compare onion prices near Indore.\n\n"
            "Choose your language:"
        ),
        "help": (
            "Commands:\n"
            "/start — welcome and language buttons\n"
            "/language — switch हिंदी / English\n"
            "/help — this message\n\n"
            "Send a text question, or a voice note. "
            "I use MandiMitra’s stored prices — guidance only, not a guarantee."
        ),
        "language_prompt": "Choose your language:",
        "language_saved": "Language set to English.",
        "btn_hi": "हिंदी",
        "btn_en": "English",
        "heard": "I heard: {text}",
        "try_again": "Something went wrong. Please try again in a moment.",
        "unsupported": "Please send a text message or a voice note.",
        "empty": "I need a short question about a crop and mandi.",
        "transcribe_fail": "I could not understand that voice note. Please try again or type your question.",
        "no_llm_key": "Voice notes need LLM_API_KEY for transcription. Please type your question for now.",
    },
    "hi": {
        "welcome": (
            "नमस्ते — मैं मंडी मित्र हूँ।\n"
            "मंडी भाव, रुझान, नज़दीकी मंडी, मौसम, या बेचें / रुकें — पूछ सकते हैं।\n\n"
            "उदाहरण:\n"
            "• भोपाल में सोयाबीन का भाव क्या है?\n"
            "• इंदौर में गेहूँ अभी बेचूँ या रुकूँ?\n"
            "• इंदौर के पास प्याज के भाव की तुलना करें।\n\n"
            "अपनी भाषा चुनें:"
        ),
        "help": (
            "कमांड:\n"
            "/start — स्वागत और भाषा बटन\n"
            "/language — हिंदी / English बदलें\n"
            "/help — यह संदेश\n\n"
            "टेक्स्ट सवाल या आवाज़ का संदेश भेजें। "
            "मैं मंडी मित्र के संग्रहीत भावों से जवाब देता हूँ — केवल सलाह, गारंटी नहीं।"
        ),
        "language_prompt": "अपनी भाषा चुनें:",
        "language_saved": "भाषा हिंदी सेट हो गई।",
        "btn_hi": "हिंदी",
        "btn_en": "English",
        "heard": "मैंने सुना: {text}",
        "try_again": "कुछ गड़बड़ हो गई। कृपया थोड़ी देर बाद फिर कोशिश करें।",
        "unsupported": "कृपया टेक्स्ट संदेश या आवाज़ का संदेश भेजें।",
        "empty": "फसल और मंडी के बारे में छोटा सवाल लिखें।",
        "transcribe_fail": "आवाज़ समझ नहीं आई। फिर कोशिश करें या सवाल लिखकर भेजें।",
        "no_llm_key": "आवाज़ के लिए LLM_API_KEY चाहिए। अभी सवाल लिखकर भेजें।",
    },
}


def t(language: str, key: str, **kwargs: object) -> str:
    code = "hi" if (language or "hi").strip().casefold().startswith("hi") else "en"
    template = MESSAGES[code].get(key) or MESSAGES["en"].get(key) or key
    if kwargs:
        return template.format(**kwargs)
    return template


def normalize_language(value: str | None) -> str:
    code = (value or "hi").strip().casefold()
    if code.startswith("en"):
        return "en"
    return "hi"
