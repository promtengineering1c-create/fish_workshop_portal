"""Unit-тесты криптографических утилит (core.security)."""

from __future__ import annotations

from core.security import (
    DEFAULT_OTP_DIGITS,
    generate_otp_code,
    generate_token,
    hash_otp_code,
    hash_token,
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