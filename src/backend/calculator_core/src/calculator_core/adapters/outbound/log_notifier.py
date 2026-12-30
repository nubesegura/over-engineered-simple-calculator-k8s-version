"""Alerts as one log line; a log-based alert of the project sends the e-mail."""

import logging

from calculator_core.application.ports.error_notifier import InternalErrorReport

logger = logging.getLogger("calculator_core.alerts")
# The alert must be written whatever LOG_LEVEL says.
logger.setLevel(logging.ERROR)

ALERT_EVENT = "internal_error"
_MAX_MESSAGE_CHARS = 1000


class LogErrorNotifier:
    """`notify` never raises."""

    def notify(self, report: InternalErrorReport) -> None:
        try:
            alert = {
                "service": report.service,
                "environment": report.environment,
                "error_type": report.error_type,
                "error_message": report.error_message[:_MAX_MESSAGE_CHARS],
                "correlation_id": report.correlation_id,
            }
            logger.error("Internal error.", extra={"event": ALERT_EVENT, "alert": alert})
        except Exception as error:  # a failed alert must never fail the request
            logger.warning("Could not write the error notification (%s).", type(error).__name__)
