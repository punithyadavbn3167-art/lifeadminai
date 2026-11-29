
import asyncio
import logging

from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from auth.config import CORS_ALLOW_ORIGIN_REGEX, REQUIRE_HTTPS, get_cors_allow_origins
from auth.routes import router as auth_router
from voice.routes import router as voice_router
from whatsapp.webhook import router as whatsapp_router
from agents.workflow_routes import router as workflow_router
from agents.notification_routes import router as notification_router
from web_chat.routes import router as web_router

from agents.reminder_worker import process_and_deliver_due_reminders
from agents.task_store import initialize_tasks_table


logging.basicConfig(level=logging.INFO)

logger = logging.getLogger("lifeadmin")


async def reminder_worker_loop():
    """
    Automatically process due reminders and deliver notifications
    every 60 seconds.
    """

    logger.info("Reminder background worker started.")

    while True:
        try:
            result = await asyncio.to_thread(
                process_and_deliver_due_reminders
            )

            ready_count = result.get("newly_ready_count", 0)

            if ready_count:
                logger.info(
                    "%s reminders moved to READY_TO_NOTIFY.",
                    ready_count
                )

            delivery_result = result.get("delivery", {})

            simulated_count = delivery_result.get(
                "simulated_count", 0
            )

            if simulated_count:
                logger.info(
                    "%s reminder notifications simulated. "
                    "No real messages sent.",
                    simulated_count
                )

            blocked_count = delivery_result.get(
                "blocked_count", 0
            )

            if blocked_count:
                logger.warning(
                    "%s reminder notifications blocked.",
                    blocked_count
                )

            failed_count = delivery_result.get(
                "failed_count", 0
            )

            if failed_count:
                logger.warning(
                    "%s reminder notification attempts failed.",
                    failed_count
                )

        except Exception:
            logger.exception(
                "Reminder background worker encountered an error."
            )

        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Start and stop the reminder background worker
    with the FastAPI application.
    """

    initialize_tasks_table()

    worker_task = asyncio.create_task(
        reminder_worker_loop()
    )

    app.state.reminder_worker_task = worker_task

    try:
        yield

    finally:
        logger.info(
            "Stopping reminder background worker."
        )

        worker_task.cancel()

        with suppress(asyncio.CancelledError):
            await worker_task


app = FastAPI(
    title="LifeAdmin AI",
    description="WhatsApp-based Personal AI Assistant",
    version="1.0.0",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_cors_allow_origins(),
    allow_origin_regex=CORS_ALLOW_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Register application routers.

@app.middleware("http")
async def enforce_https_in_production(request: Request, call_next):
    if REQUIRE_HTTPS:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
        if proto != "https":
            return JSONResponse(
                status_code=403,
                content={"detail": "HTTPS is required in production mode."},
            )
    return await call_next(request)


app.include_router(auth_router)
app.include_router(voice_router)
app.include_router(whatsapp_router)
app.include_router(workflow_router)
app.include_router(notification_router)
app.include_router(web_router)


@app.get("/")
async def home():

    return {
        "message": "Welcome to LifeAdmin AI!",
        "application": "LifeAdmin AI",
        "status": "running"
    }


@app.get("/health")
async def health():

    return {
        "status": "healthy"
    }


@app.get("/status")
async def application_status():

    worker_task = getattr(
        app.state,
        "reminder_worker_task",
        None
    )

    return {
        "application": "LifeAdmin AI",
        "backend": "running",
        "voice_module": "registered",
        "whatsapp_module": "registered",
        "workflow_module": "registered",
        "notification_module": "registered",
        "reminder_worker": (
            "running"
            if worker_task and not worker_task.done()
            else "stopped"
        )
    }
