"""Authentication through Codex's own official mechanisms.

The orchestrator never stores credentials. It only *reads* the login state via
``codex login status`` and reports how to fix it. Users authenticate once with
Codex itself:

* ChatGPT plan:      ``codex login`` (browser)
* Device flow:       ``codex login --device-auth``
* API key:           ``printenv OPENAI_API_KEY | codex login --with-api-key``
* Access token:      ``printenv CODEX_ACCESS_TOKEN | codex login --with-access-token``
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from enum import StrEnum


class AuthMode(StrEnum):
    CHATGPT = "chatgpt"
    API_KEY = "api_key"
    ACCESS_TOKEN = "access_token"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class AuthStatus:
    mode: AuthMode
    detail: str

    @property
    def authenticated(self) -> bool:
        return self.mode is not AuthMode.UNKNOWN


def probe_auth(binary: str = "codex") -> AuthStatus:
    """Run ``codex login status`` and classify the answer."""
    found = shutil.which(binary)
    if found is None:
        return AuthStatus(AuthMode.UNKNOWN, f"{binary!r} not found on PATH")
    try:
        completed = subprocess.run(
            [found, "login", "status"], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return AuthStatus(AuthMode.UNKNOWN, f"auth probe failed: {exc}")
    output = (completed.stdout or "") + (completed.stderr or "")
    output = output.strip()
    if completed.returncode != 0:
        return AuthStatus(AuthMode.UNKNOWN, output or "not logged in")
    lowered = output.lower()
    if "chatgpt" in lowered:
        return AuthStatus(AuthMode.CHATGPT, output.splitlines()[0])
    if "api key" in lowered:
        return AuthStatus(AuthMode.API_KEY, output.splitlines()[0])
    if "access token" in lowered:
        return AuthStatus(AuthMode.ACCESS_TOKEN, output.splitlines()[0])
    return AuthStatus(AuthMode.UNKNOWN, output or "unrecognized login status")


def login_instructions() -> str:
    return (
        "Not logged in to Codex. Authenticate once with Codex itself:\n"
        "  codex login                          # ChatGPT plan (browser)\n"
        "  codex login --device-auth            # headless / SSH\n"
        "  printenv OPENAI_API_KEY | codex login --with-api-key\n"
        "The orchestrator reuses that session; it never stores credentials."
    )