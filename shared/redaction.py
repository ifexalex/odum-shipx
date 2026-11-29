"""Remove contact details from free text before it is stored or shown where it should not be (platform Phase 3a).

Provider error messages can echo the recipient: Meta's ``error_data.details`` names the number, an SES rejection the
address. The platform console shows such messages (delivery failure reasons, a gateway test's result), and platform
staff must not see tenants' customer contacts there.
"""

import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DIGIT_RUN = re.compile(r"\+?\d[\d\s()-]{5,}\d")
_SPACE = re.compile(r"\s+")


def redact_contacts(text: str, limit: int = 160) -> str:
    """``text`` on one line with emails and phone-number-shaped digit runs replaced, cut to ``limit`` characters."""
    cleaned = _EMAIL.sub("[email]", text)
    cleaned = _DIGIT_RUN.sub("[number]", cleaned)
    return _SPACE.sub(" ", cleaned).strip()[:limit]
