
import os
from typing import Any

from dotenv import load_dotenv

load_dotenv()


class WhatsAppCloudNotificationProvider:
    """
    WhatsApp Cloud API provider.

    Current implementation is DRY-RUN ONLY.
    It does not make HTTP requests or send messages.
    """

    provider_name = "WHATSAPP_CLOUD_API"
    mode = "DRY_RUN"
    def __init__(self):
        self.access_token = os.getenv(
            "WHATSAPP_ACCESS_TOKEN"
        )

        self.phone_number_id = os.getenv(
            "WHATSAPP_PHONE_NUMBER_ID"
        )

        self.api_version = os.getenv(
            "WHATSAPP_API_VERSION"
        )

    def get_configuration_status(self) -> dict[str, Any]:
        missing = []

        if not self.access_token:
            missing.append("WHATSAPP_ACCESS_TOKEN")

        if not self.phone_number_id:
            missing.append("WHATSAPP_PHONE_NUMBER_ID")

        if not self.api_version:
            missing.append("WHATSAPP_API_VERSION")

        return {
            "configured": len(missing) == 0,
            "missing_variables": missing,
            "mode": "DRY_RUN"
        }

    def send_notification(
        self,
        recipient: str,
        message: str
    ) -> dict[str, Any]:
        """
        Prepare a WhatsApp notification without sending it.
        """

        if not recipient or not isinstance(recipient, str):
            return {
                "status": "INVALID_RECIPIENT",
                "provider": self.provider_name,
                "message": "A valid recipient is required."
            }

        if not message or not isinstance(message, str):
            return {
                "status": "INVALID_MESSAGE",
                "provider": self.provider_name,
                "message": "A valid notification message is required."
            }

        configuration = self.get_configuration_status()

        return {
            "status": "DRY_RUN",
            "provider": self.provider_name,
            "configuration": configuration,
            "recipient": recipient,
            "prepared_message": message,
            "message": (
                "WhatsApp notification prepared successfully. "
                "No real WhatsApp message was sent."
            ),
            "real_message_sent": False
        }
