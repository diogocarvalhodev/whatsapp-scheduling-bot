import pytest

from bot.signature import is_valid_signature

# RFC 4231, test case 2: independent of the implementation under test.
BODY = b"what do ya want for nothing?"
SECRET = "Jefe"
DIGEST = "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"


def test_accepts_known_signature():
    assert is_valid_signature(BODY, f"sha256={DIGEST}", SECRET)


@pytest.mark.parametrize(
    "header",
    [
        "",
        DIGEST,
        f"sha1={DIGEST}",
        f"SHA256={DIGEST}",
        f"sha256={DIGEST[:-1]}",
        f"sha256={DIGEST}0",
        f"sha256={DIGEST}\n",
        f"sha256={DIGEST[:-1]}é",
        f"sha256={DIGEST[:-1]}٣",
        f"sha256={'0' * 64}",
    ],
)
def test_rejects_malformed_or_wrong_header(header):
    assert not is_valid_signature(BODY, header, SECRET)


def test_rejects_changed_byte_and_other_secret():
    assert not is_valid_signature(BODY[:-1] + b"!", f"sha256={DIGEST}", SECRET)
    assert not is_valid_signature(BODY, f"sha256={DIGEST}", "other")
