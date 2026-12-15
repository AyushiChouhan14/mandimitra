# MandiMitra evaluation questions

`questions.json` holds scripted Ask-agent checks.

Language cases (UI `language` must drive the reply language):

| id | Question style | UI language | Expected reply |
|----|----------------|-------------|----------------|
| `hinglish_ui_en` | Hinglish | `en` | English |
| `hinglish_ui_hi` | Hinglish | `hi` | Hindi |
| `english_ui_hi` | English | `hi` | Hindi |
| `explicit_hindi_ui_en` | English + “reply in Hindi” | `en` | Hindi |

Example request body:

```json
{ "message": "Soybean ka bhav Bhopal mein?", "language": "en" }
```
