"""Clean text before it is stored for good."""

import re
from collections.abc import Iterable, Mapping, Sequence

type Json = bool | int | str | Sequence[Json] | Mapping[str, Json] | None

REDACTED = "[redacted]"
MIN_SECRET_LENGTH = 8

# A safety net for secrets we were not told about. Known values are the main defence.
_PATTERNS = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}"  # OpenAI, Anthropic, DeepSeek, Moonshot
    r"|AIza[A-Za-z0-9_-]{30,}"  # Google
    r"|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|AKIA[A-Z0-9]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    re.DOTALL,
)


class Redactor:
    """Removes known secret values and common credential formats.

    Known values shorter than MIN_SECRET_LENGTH are ignored: replacing a value
    such as "local" everywhere would corrupt ordinary text.
    """

    def __init__(self, secrets: Iterable[str]) -> None:
        usable = {s for s in secrets if len(s) >= MIN_SECRET_LENGTH}
        self._secrets = sorted(usable, key=len, reverse=True)

    def text(self, value: str) -> str:
        for secret in self._secrets:
            value = value.replace(secret, REDACTED)
        value = _PATTERNS.sub(REDACTED, value)
        # PostgreSQL cannot store NUL, and lone surrogates are not valid UTF-8.
        return value.replace("\x00", "\ufffd").encode("utf-8", "replace").decode("utf-8")

    def json(self, value: Json) -> Json:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Mapping):
            return {self.text(k): self.json(v) for k, v in value.items()}
        if isinstance(value, Sequence):
            return [self.json(v) for v in value]
        return value
