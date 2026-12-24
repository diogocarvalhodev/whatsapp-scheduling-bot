import hashlib
import hmac
import re

_SIGNATURE = re.compile(r"sha256=([0-9a-f]{64})")


def is_valid_signature(body: bytes, header: str, app_secret: str) -> bool:
    """Check X-Hub-Signature-256 against the raw body, in constant time."""
    match = _SIGNATURE.fullmatch(header)
    if match is None:
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, match[1])
