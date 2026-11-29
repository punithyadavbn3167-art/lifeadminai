
import os
import json
import hmac
import hashlib
import logging
import asyncio

from dotenv import load_dotenv
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import PlainTextResponse

from whatsapp.sender import send_whatsapp_message

from whatsapp.message_store import (
    claim_incoming_message,
    save_message_reply,
    mark_message_processed,
    mark_message_failed,
)

from agents.preference_service import handle_preference_message
from whatsapp.orchestrator import process_whatsapp_text


load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("lifeadmin.whatsapp")

router = APIRouter()

VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN")
APP_SECRET = os.getenv("WHATSAPP_APP_SECRET")


@router.get("/webhook/whatsapp")
async def verify_webhook(request: Request):
    """Verify the WhatsApp Cloud API webhook subscription."""

    params = request.query_params

    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    if mode == "subscribe" and token == VERIFY_TOKEN and challenge:
        return PlainTextResponse(challenge)

    raise HTTPException(
        status_code=403,
        detail="Webhook verification failed",
    )


def verify_signature(
    body: bytes,
    signature: str | None,
) -> bool:
    """Verify Meta's X-Hub-Signature-256 header."""

    if not APP_SECRET or not signature:
        return False

    expected = "sha256=" + hmac.new(
        APP_SECRET.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(expected, signature)


async def send_reply(
    recipient: str,
    message: str,
):
    """Send a WhatsApp reply through the configured sender."""

    if not message or not message.strip():
        raise ValueError("Cannot send an empty WhatsApp reply.")

    await send_whatsapp_message(
        recipient,
        message.strip(),
    )


async def process_text_message(
    sender: str,
    user_text: str,
    source_message_id: str | None = None,
) -> str:
    """
    Process an incoming text message.

    Preference handling runs first. Other messages are passed
    to the workflow orchestrator with their original WhatsApp
    message ID for workflow-level idempotency.
    """

    preference_result = handle_preference_message(
        user_id=sender,
        message=user_text,
    )

    if preference_result is not None:
        logger.info(
            "WhatsApp preference message handled for user %s.",
            sender,
        )

        return (
            preference_result.get("message")
            or "Your preference request was processed."
        )

    logger.info(
        "Sending WhatsApp message to workflow orchestrator for user %s.",
        sender,
    )

    workflow_result = await asyncio.to_thread(
        process_whatsapp_text,
        sender,
        user_text,
        source_message_id,
    )

    reply = workflow_result.get("message")

    if not reply:
        reply = (
            "I received your request, but could not prepare a response. "
            "Please try again."
        )

    logger.info(
        "WhatsApp workflow processing finished: status=%s",
        workflow_result.get("status"),
    )

    return reply


@router.post("/webhook/whatsapp")
async def receive_message(request: Request):
    """
    Receive and process incoming WhatsApp messages.

    Prepared replies are persisted before delivery.

    If delivery fails, a retry reuses the saved reply
    instead of executing the orchestrator again.
    """

    body = await request.body()

    signature = request.headers.get("X-Hub-Signature-256")

    if not verify_signature(body, signature):
        raise HTTPException(
            status_code=401,
            detail="Invalid webhook signature",
        )

    try:
        payload = json.loads(body)

    except json.JSONDecodeError:
        raise HTTPException(
            status_code=400,
            detail="Invalid JSON",
        )

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=400,
            detail="Invalid webhook payload",
        )

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})

            for message in value.get("messages", []):
                sender = message.get("from")
                message_id = message.get("id")
                message_type = message.get("type")

                logger.info(
                    "WhatsApp message received: id=%s type=%s",
                    message_id,
                    message_type,
                )

                if not sender or not message_id:
                    logger.warning(
                        "Skipping WhatsApp message without sender or ID."
                    )
                    continue

                try:
                    claim = claim_incoming_message(
                        message_id=message_id,
                        sender=sender,
                    )

                except Exception:
                    logger.exception(
                        "Unable to claim incoming WhatsApp message."
                    )

                    raise HTTPException(
                        status_code=500,
                        detail="Unable to process incoming message.",
                    )

                if not claim["claimed"]:
                    logger.info(
                        "Duplicate or currently processing message skipped: %s",
                        message_id,
                    )
                    continue

                try:
                    if message_type != "text":
                        logger.info(
                            "Message type not implemented yet: %s",
                            message_type,
                        )

                        mark_message_processed(message_id)
                        continue

                    user_text = (
                        message.get("text", {})
                        .get("body", "")
                        .strip()
                    )

                    if not user_text:
                        mark_message_processed(message_id)
                        continue

                    # Reuse a reply prepared during an earlier attempt.
                    reply = claim.get("reply_text")

                    if reply:
                        logger.info(
                            "Reusing saved WhatsApp reply for message %s.",
                            message_id,
                        )

                    else:
                        logger.info(
                            "Preparing a new reply for WhatsApp message %s.",
                            message_id,
                        )

                        reply = await process_text_message(
                            sender=sender,
                            user_text=user_text,
                            source_message_id=message_id,
                        )

                        if not reply or not reply.strip():
                            raise ValueError(
                                "Message processing returned an empty reply."
                            )

                        # Persist before attempting external delivery.
                        saved = save_message_reply(
                            message_id=message_id,
                            reply_text=reply,
                        )

                        if not saved:
                            raise RuntimeError(
                                "Unable to persist the prepared WhatsApp reply."
                            )

                    # Send either the newly prepared or recovered reply.
                    await send_reply(
                        recipient=sender,
                        message=reply,
                    )

                    processed = mark_message_processed(message_id)

                    if not processed:
                        raise RuntimeError(
                            "Unable to mark WhatsApp message as processed."
                        )

                    logger.info(
                        "WhatsApp message processed successfully: %s",
                        message_id,
                    )

                except Exception as error:
                    logger.exception(
                        "WhatsApp message processing or delivery failed: %s",
                        message_id,
                    )

                    try:
                        mark_message_failed(
                            message_id,
                            str(error),
                        )

                    except Exception:
                        logger.exception(
                            "Unable to record WhatsApp message failure: %s",
                            message_id,
                        )

                    # Continue processing other messages in the webhook.
                    continue

    return {"status": "received"}
