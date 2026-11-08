"""Messaging adapters (SMS / Email / Push). Simulated: write to console log; mark delivered."""
import logging
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass

log = logging.getLogger("apmc.messaging")


@dataclass
class SendResult:
    ok: bool
    provider_ref: str | None = None
    error: str | None = None
    delivered: bool = False


class MessageChannel(ABC):
    name = "base"

    @abstractmethod
    def send(self, recipient: str, subject: str, body: str) -> SendResult: ...


class SimulatedSms(MessageChannel):
    name = "simulated-sms"

    def send(self, recipient, subject, body):
        if not recipient:
            return SendResult(False, error="No mobile number")
        digits = "".join(c for c in recipient if c.isdigit())
        if len(digits) < 10:
            return SendResult(False, error="Invalid mobile number")
        log.info("[SMS -> %s] %s", recipient, body[:300])
        print(f"[SIMULATED SMS -> {recipient}] {body[:300]}")  # visible in dev console
        return SendResult(True, provider_ref="SMS" + uuid.uuid4().hex[:10], delivered=True)


class SimulatedEmail(MessageChannel):
    name = "simulated-email"

    def send(self, recipient, subject, body):
        if not recipient or "@" not in recipient:
            return SendResult(False, error="No email address")
        log.info("[EMAIL -> %s] %s | %s", recipient, subject, body[:300])
        print(f"[SIMULATED EMAIL -> {recipient}] {subject}")
        return SendResult(True, provider_ref="EML" + uuid.uuid4().hex[:10], delivered=True)


class SimulatedPush(MessageChannel):
    name = "simulated-push"

    def send(self, recipient, subject, body):
        log.info("[PUSH -> user %s] %s", recipient, subject)
        return SendResult(True, provider_ref="PSH" + uuid.uuid4().hex[:10], delivered=True)
