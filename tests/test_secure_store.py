import sys

import pytest

from mailpilot import secure_store

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows-only")


def test_round_trip_and_ciphertext_hides_secret(tmp_path):
    p = tmp_path / "token.dpapi"
    secret = '{"refresh_token": "1//secret-value"}'
    secure_store.save_token(p, secret)
    assert b"secret-value" not in p.read_bytes()
    assert secure_store.load_token(p) == secret


def test_migrates_and_deletes_plaintext_token(tmp_path):
    (tmp_path / "token.json").write_text('{"refresh_token": "x"}')
    p = tmp_path / "token.dpapi"
    assert secure_store.load_token(p) == '{"refresh_token": "x"}'
    assert not (tmp_path / "token.json").exists()


def test_missing_token_returns_none(tmp_path):
    assert secure_store.load_token(tmp_path / "token.dpapi") is None


def test_tampered_ciphertext_fails(tmp_path):
    p = tmp_path / "token.dpapi"
    secure_store.save_token(p, "{}")
    p.write_bytes(p.read_bytes()[:-1] + b"\x00")
    with pytest.raises(OSError):
        secure_store.load_token(p)
