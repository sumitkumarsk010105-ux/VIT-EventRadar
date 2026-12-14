from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


class ConfigurationError(RuntimeError):
    pass


def tinyfish_key() -> str:
    # Keep the key local to the server. Do not set process-wide variables.
    try:
        values = dotenv_values(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    except (OSError, UnicodeError):
        raise ConfigurationError("Cannot read the project .env file.") from None
    key = (values.get("TINYFISH_API_KEY") or "").strip()
    if not key or not key.isascii() or not key.isprintable():
        raise ConfigurationError("Missing or invalid TINYFISH_API_KEY in the root .env file.")
    return key
