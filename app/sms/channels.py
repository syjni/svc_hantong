import hmac
import os
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

import httpx

DeliveryStatus = Literal["SIMULATED", "ACCEPTED", "FAILED", "UNCONFIRMED"]


@dataclass(frozen=True)
class SmsResult:
    status: DeliveryStatus
    provider_id: str | None = None


class SmsChannel(Protocol):
    def send(self, to_number: str, body: str) -> SmsResult: ...


class MockSmsChannel:
    def send(self, to_number: str, body: str) -> SmsResult:
        return SmsResult("SIMULATED")


def _phone_digits(value: str) -> str:
    return re.sub(r"[+()\s.-]", "", value)


def _e164(value: str) -> str:
    digits = _phone_digits(value)
    return "+82" + digits[1:] if digits.startswith("0") else "+" + digits


def _provider_response(url: str, **kwargs) -> dict | SmsResult:
    try:
        response = httpx.post(url, timeout=5, **kwargs)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        return SmsResult("UNCONFIRMED" if exc.response.status_code >= 500 else "FAILED")
    except (httpx.RequestError, ValueError):
        return SmsResult("UNCONFIRMED")
    return payload if isinstance(payload, dict) else SmsResult("UNCONFIRMED")


class TwilioSmsChannel:
    def __init__(self, account: str, token: str, sender: str) -> None:
        self.account, self.token, self.sender = account, token, sender

    def send(self, to_number: str, body: str) -> SmsResult:
        if re.fullmatch(r"\+82100000[0-9]{4}", _e164(to_number)):
            return SmsResult("FAILED")
        result = _provider_response(
            f"https://api.twilio.com/2010-04-01/Accounts/{self.account}/Messages.json",
            auth=(self.account, self.token), data={"To": _e164(to_number), "From": self.sender, "Body": body},
        )
        if isinstance(result, SmsResult):
            return result
        if result.get("status") in {"failed", "undelivered"}:
            return SmsResult("FAILED", result.get("sid"))
        return SmsResult("ACCEPTED", result["sid"]) if result.get("sid") else SmsResult("UNCONFIRMED")


class SolapiSmsChannel:
    def __init__(self, api_key: str, secret: str, sender: str) -> None:
        self.api_key, self.secret, self.sender = api_key, secret, sender

    def send(self, to_number: str, body: str) -> SmsResult:
        digits = _phone_digits(to_number)
        if digits.startswith("82"):
            digits = "0" + digits[2:]
        if not re.fullmatch(r"010[0-9]{8}", digits) or digits.startswith("0100000"):
            return SmsResult("FAILED")
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        salt = secrets.token_hex(16)
        signature = hmac.new(self.secret.encode(), (timestamp + salt).encode(), "sha256").hexdigest()
        authorization = f"HMAC-SHA256 apiKey={self.api_key}, date={timestamp}, salt={salt}, signature={signature}"
        result = _provider_response(
            "https://api.solapi.com/messages/v4/send-many/detail", headers={"Authorization": authorization},
            json={"messages": [{"to": digits, "from": _phone_digits(self.sender), "text": body}]},
        )
        if isinstance(result, SmsResult):
            return result
        if result.get("failedMessageList"):
            return SmsResult("FAILED")
        messages = result.get("messageList") or []
        if messages and messages[0].get("statusCode") == "2000" and messages[0].get("messageId"):
            return SmsResult("ACCEPTED", messages[0]["messageId"])
        return SmsResult("UNCONFIRMED")


def build_sms_channel() -> SmsChannel:
    provider = os.getenv("SMS_PROVIDER", "mock").strip().lower()
    if provider == "mock":
        return MockSmsChannel()
    if provider == "twilio":
        account, token, sender = (os.getenv(key, "").strip() for key in (
            "PHONE_ACCOUNT_SID", "PHONE_AUTH_TOKEN", "PHONE_NUMBER",
        ))
        if not re.fullmatch(r"AC[0-9a-fA-F]{32}", account) or not token or not re.fullmatch(r"\+[1-9][0-9]{7,14}", sender):
            raise ValueError("Twilio 문자 설정을 확인해 주세요.")
        return TwilioSmsChannel(account, token, sender)
    if provider == "solapi":
        api_key, secret, sender = (os.getenv(key, "").strip() for key in (
            "SOLAPI_API_KEY", "SOLAPI_API_SECRET", "SOLAPI_SENDER",
        ))
        if not api_key or not secret or not re.fullmatch(r"[0-9]{8,11}", _phone_digits(sender)):
            raise ValueError("솔라피 문자 설정을 확인해 주세요.")
        return SolapiSmsChannel(api_key, secret, sender)
    raise ValueError("SMS_PROVIDER는 mock, twilio 또는 solapi여야 해요.")
