"""Unit-тесты криптографических утилит (core.security)."""

from __future__ import annotations

import re

import pytest

from core.security import (
    DEFAULT_OTP_DIGITS,
    generate_api_secret,
    hash_api_secret,    
    generate_otp_code,
    generate_token,
    hash_otp_code,
    hash_token,
    verify_api_secret,
)


def test_generate_otp_code_format() -> None:
    codes = {generate_otp_code() for _ in range(50)}
    assert len(codes) > 1
    for code in codes:
        assert len(code) == DEFAULT_OTP_DIGITS
        assert code.isdigit()


def test_hash_otp_code_deterministic_and_domain_separated() -> None:
    base = hash_otp_code(10, "email_verify", "123456", secret="secret-a")
    same = hash_otp_code(10, "email_verify", "123456", secret="secret-a")

    assert base == same
    assert len(base) == 64  # SHA-256 hex

    # Доменная изоляция по user_id, purpose, code и secret
    assert base != hash_otp_code(11, "email_verify", "123456", secret="secret-a")
    assert base != hash_otp_code(10, "password_reset", "123456", secret="secret-a")
    assert base != hash_otp_code(10, "email_verify", "654321", secret="secret-a")
    assert base != hash_otp_code(10, "email_verify", "123456", secret="secret-b")


def test_generate_and_hash_token() -> None:
    t1 = generate_token()
    t2 = generate_token()

    assert t1 != t2
    assert len(t1) >= 32

    h1 = hash_token(t1)
    assert h1 == hash_token(t1)
    assert h1 != hash_token(t2)
    assert len(h1) == 64

def test_generate_api_secret_entropy_and_bounds() -> None:
    s1 = generate_api_secret(32)
    s2 = generate_api_secret(32)

    assert s1 != s2
    assert len(s1) >= 40

    with pytest.raises(ValueError, match="nbytes must be >= 16"):
        generate_api_secret(15)


def test_hash_and_verify_api_secret() -> None:
    pepper = "a" * 32
    raw = generate_api_secret(32)
    digest = hash_api_secret(raw, pepper=pepper)

    assert re.fullmatch(r"hmac-sha256:[0-9a-f]{64}", digest)
    assert digest == hash_api_secret(raw, pepper=pepper)
    assert digest != hash_api_secret(raw, pepper="b" * 32)

    assert verify_api_secret(raw, digest, pepper=pepper) is True
    assert verify_api_secret("wrong-secret", digest, pepper=pepper) is False
    assert verify_api_secret(raw, digest, pepper="b" * 32) is False


def test_verify_api_secret_handles_missing_and_malformed_hashes() -> None:
    pepper = "a" * 32
    raw = generate_api_secret(32)
    valid_hash = hash_api_secret(raw, pepper=pepper)

    assert verify_api_secret(raw, None, pepper=pepper) is False
    assert verify_api_secret(raw, "", pepper=pepper) is False
    assert verify_api_secret(raw, "no-colon-prefix", pepper=pepper) is False
    assert verify_api_secret(raw, f"sha512:{'0' * 64}", pepper=pepper) is False
    assert verify_api_secret("", valid_hash, pepper=pepper) is False
    assert verify_api_secret(raw, valid_hash, pepper="") is False

    with pytest.raises(ValueError, match="non-empty"):
        hash_api_secret("", pepper=pepper)
    with pytest.raises(ValueError, match="non-empty"):
        hash_api_secret(raw, pepper="")    