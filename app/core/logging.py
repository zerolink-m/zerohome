import logging
import sys
import time
from collections import OrderedDict
from time import monotonic

from app.core.config import settings
from app.core.context import request_id_var


class ConsoleFormatter(logging.Formatter):
    converter = time.gmtime

    def __init__(self):
        super().__init__("%(asctime)s %(levelname)-8s %(component)s %(message)s", "%Y-%m-%dT%H:%M:%SZ")

    def formatMessage(self, record):
        record.component = record.name.removeprefix("app.").removeprefix("services.")
        message = super().formatMessage(record)
        request_id = getattr(record, "request_id", None) or request_id_var.get()
        return f"{message} request_id={request_id}" if request_id else message


class RepeatedWarnings:
    """Log the first failure and summarize continued repeats at most once a minute."""

    def __init__(self, logger: logging.Logger):
        self._logger = logger
        self._recent: OrderedDict[object, tuple[float, int]] = OrderedDict()

    def warn(self, key: object, message: str, *args) -> None:
        now = monotonic()
        previous = self._recent.pop(key, None)
        if previous is None:
            self._logger.warning(message, *args)
            if len(self._recent) >= 1024:
                self._recent.popitem(last=False)
            self._recent[key] = (now, 0)
            return
        logged_at, repeats = previous
        repeats += 1
        if now - logged_at >= 60:
            self._logger.warning(message + " repeats=%d", *args, repeats)
            logged_at, repeats = now, 0
        self._recent[key] = (logged_at, repeats)

    def clear(self, key: object) -> int | None:
        previous = self._recent.pop(key, None)
        return None if previous is None else previous[1]


class _StripWebSocketQuery(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple):
            return True
        if isinstance(record.msg, str) and '"WebSocket %s"' in record.msg:
            if len(args) >= 2 and isinstance(args[1], str):
                record.args = (args[0], args[1].partition("?")[0], *args[2:])
        return True


_strip_websocket_query = _StripWebSocketQuery()


def setup_logging():
    """Configure logging based on LOGGING_LEVEL and LOGGING_SCOPE settings."""

    for name in ("uvicorn", "uvicorn.error"):
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.setLevel(logging.NOTSET)
        server_logger.propagate = True
    # CursedMiddleware logs HTTP at response start with the request context.
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers.clear()
    access_logger.propagate = False
    logging.getLogger("uvicorn.error").addFilter(_strip_websocket_query)

    # Parse logging level
    level_map = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }
    level = level_map.get(settings.LOGGING_LEVEL.upper(), logging.INFO)

    # Configure root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)  # Default level for all loggers

    # Remove existing handlers
    root_logger.handlers.clear()

    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(ConsoleFormatter())
    console_handler.setLevel(logging.INFO)
    root_logger.addHandler(console_handler)

    # Configure specific loggers based on scope
    scope = settings.LOGGING_SCOPE.lower()

    if scope == "motion_detection":
        # Set DEBUG level for motion detection modules
        motion_loggers = [
            "app.services.motion_detection",
            "app.services.motion_lifecycle",
            "app.services.motion_cleanup",
            "app.services.object_tracker",
            "app.services.license_plate_ocr",
            "app.routers.motion",
        ]
        for logger_name in motion_loggers:
            logger = logging.getLogger(logger_name)
            logger.setLevel(logging.DEBUG)

        # Set console handler to DEBUG to show motion logs
        console_handler.setLevel(logging.DEBUG)

        # Suppress noisy libraries
        logging.getLogger("ultralytics").setLevel(logging.WARNING)
        logging.getLogger("easyocr").setLevel(logging.WARNING)
        logging.getLogger("PIL").setLevel(logging.WARNING)

    elif scope == "general":
        # General logging at configured level
        root_logger.setLevel(level)
        console_handler.setLevel(level)

        # Suppress noisy third-party libraries
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        logging.getLogger("asyncio").setLevel(logging.WARNING)
        logging.getLogger("multipart").setLevel(logging.WARNING)
        logging.getLogger("ultralytics").setLevel(logging.WARNING)
        logging.getLogger("easyocr").setLevel(logging.WARNING)
