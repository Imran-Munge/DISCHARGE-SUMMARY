from __future__ import annotations

import hashlib
import secrets

import boto3
import phonenumbers
from phonenumbers.phonenumberutil import NumberParseException

from app.core.config import settings


class InvalidPhoneNumber(ValueError):
    pass


def normalize_phone(value: str, default_region: str | None = None) -> str:
    try:
        parsed = phonenumbers.parse(value, default_region or settings.OTP_DEFAULT_REGION)
    except NumberParseException as exc:
        raise InvalidPhoneNumber("Phone number is invalid") from exc
    if not phonenumbers.is_possible_number(parsed) or not phonenumbers.is_valid_number(parsed):
        raise InvalidPhoneNumber("Phone number is invalid")
    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


def otp_hash(code: str) -> str:
    if settings.APP_ENV.lower() not in {"development", "test"} and len(settings.OTP_HASH_SALT) < 32:
        raise RuntimeError("OTP_HASH_SALT must contain at least 32 characters outside development")
    return hashlib.sha256(f"{code}:{settings.OTP_HASH_SALT}".encode("utf-8")).hexdigest()


def generate_otp() -> str:
    return f"{secrets.randbelow(1000000):06d}"


def verify_otp_hash(code: str, expected_hash: str) -> bool:
    return secrets.compare_digest(otp_hash(code), expected_hash)


class SmsSender:
    def send(self, phone: str, code: str) -> None:
        raise NotImplementedError


class TestSmsSender(SmsSender):
    def send(self, phone: str, code: str) -> None:
        # Test harnesses inject an OTP delivery hook rather than relying on application logging.
        return None


class AwsSnsSmsSender(SmsSender):
    def send(self, phone: str, code: str) -> None:
        client = boto3.client("sns", region_name=settings.SMS_REGION)
        attributes: dict[str, str] = {
            "AWS.SNS.SMS.SMSType": settings.SMS_TRANSACTIONAL_TYPE,
        }
        if settings.SMS_SENDER_ID:
            attributes["AWS.SNS.SMS.SenderID"] = settings.SMS_SENDER_ID
        client.publish(
            PhoneNumber=phone,
            Message=f"Your Discharge Summary verification code is {code}. It expires in 5 minutes.",
            MessageAttributes={
                name: {"DataType": "String", "StringValue": value}
                for name, value in attributes.items()
            },
        )


def get_sms_sender() -> SmsSender:
    if settings.SMS_PROVIDER == "aws_sns":
        return AwsSnsSmsSender()
    return TestSmsSender()
