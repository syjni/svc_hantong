from base64 import b64encode
from urllib.parse import parse_qs

import httpx

from app.sms import channels


def test_twilio_accepts_registered_destination_using_configured_sender(monkeypatch):
    account = "AC" + "1" * 32

    def receive(request):
        assert str(request.url) == f"https://api.twilio.com/2010-04-01/Accounts/{account}/Messages.json"
        assert request.headers["Authorization"] == "Basic " + b64encode(f"{account}:fake-token".encode()).decode()
        assert parse_qs(request.content.decode()) == {
            "To": ["+821012345678"], "From": ["+15550001234"], "Body": ["접수번호 123"],
        }
        return httpx.Response(201, json={"sid": "SM-example", "status": "queued"})

    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        monkeypatch.setattr(channels.httpx, "post", client.post)
        provider = channels.TwilioSmsChannel(account, "fake-token", "+15550001234")
        assert provider.send("010-1234-5678", "접수번호 123") == channels.SmsResult("ACCEPTED", "SM-example")
        assert provider.send("010-0000-1203", "가상 번호").status == "FAILED"


def test_solapi_reports_a_message_level_rejection(monkeypatch):
    def receive(request):
        assert str(request.url) == "https://api.solapi.com/messages/v4/send-many/detail"
        assert request.headers["Authorization"].startswith("HMAC-SHA256 apiKey=test-key, date=")
        return httpx.Response(200, json={"failedMessageList": [{"statusCode": "3040"}], "messageList": []})

    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        monkeypatch.setattr(channels.httpx, "post", client.post)
        result = channels.SolapiSmsChannel("test-key", "test-secret", "02-1234-5678").send("010-1234-5678", "접수번호 123")
        assert result.status == "FAILED"
