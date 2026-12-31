import json

from ledger.providers.errors import parse_error_fields, provider_error_from_exception


class _PlaidLikeError(Exception):
    def __init__(self, body: str) -> None:
        self.body = body
        super().__init__(
            "(400)\nReason: Bad Request\nHTTP response headers: HTTPHeaderDict({'X-Request-Id': 'abc'})\n"
            f"HTTP response body: {body}"
        )


def test_parse_error_fields_reads_plaid_body_and_nested_error():
    assert parse_error_fields(
        {
            "error_type": "ITEM_ERROR",
            "error_code": "ITEM_LOGIN_REQUIRED",
            "error_message": "the login details of this item have changed",
            "request_id": "req-1",
        }
    ) == ("ITEM_LOGIN_REQUIRED", "the login details of this item have changed")
    assert parse_error_fields(
        {"error": {"error_code": "INSTITUTION_DOWN", "error_message": "try later"}}
    ) == ("INSTITUTION_DOWN", "try later")


def test_provider_error_from_exception_keeps_only_code_and_message():
    body = json.dumps(
        {
            "error_type": "ITEM_ERROR",
            "error_code": "ITEM_LOGIN_REQUIRED",
            "error_message": "the login details of this item have changed",
            "display_message": "Please reconnect",
            "request_id": "req-123",
        }
    )
    parsed = provider_error_from_exception(_PlaidLikeError(body))
    assert parsed.error_code == "ITEM_LOGIN_REQUIRED"
    assert parsed.error_message == "the login details of this item have changed"
    assert "request_id" not in parsed.summary()
    assert "HTTP response" not in parsed.summary()
    assert "display_message" not in parsed.summary()
