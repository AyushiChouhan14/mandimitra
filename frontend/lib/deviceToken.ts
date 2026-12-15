/** Browser device token for Alerts API (X-Device-Token). Never log or display. */

export const DEVICE_TOKEN_STORAGE_KEY = "mandimitra.deviceToken";

const TOKEN_PATTERN = /^[A-Za-z0-9_-]{32,128}$/;

/** True when a stored value meets backend X-Device-Token rules. */
export function isValidDeviceToken(value: string): boolean {
  return TOKEN_PATTERN.test(value);
}

/**
 * 128-bit cryptographically random token, hex-encoded (32 URL-safe chars).
 * Hex keeps length ≥ 32 required by the API; base64url of 16 bytes would be too short.
 */
function generateDeviceToken(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  let out = "";
  for (const byte of bytes) {
    out += byte.toString(16).padStart(2, "0");
  }
  return out;
}

/**
 * Return the persistent device token for this browser, creating one if needed.
 * Safe on the server: returns null when ``window`` / localStorage is unavailable.
 */
export function getOrCreateDeviceToken(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const existing = window.localStorage.getItem(DEVICE_TOKEN_STORAGE_KEY);
    if (existing && isValidDeviceToken(existing)) {
      return existing;
    }
    const created = generateDeviceToken();
    window.localStorage.setItem(DEVICE_TOKEN_STORAGE_KEY, created);
    return created;
  } catch {
    // Private mode / quota — still return an in-memory token for this session.
    return generateDeviceToken();
  }
}
