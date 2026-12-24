"""What a composition root hands to the entrypoints; free of cloud libraries."""

from dataclasses import dataclass

from calculator_core.application.ports.error_notifier import ErrorNotifier
from calculator_core.application.use_cases.get_history import GetHistory
from calculator_core.application.use_cases.perform_calculation import PerformCalculation
from calculator_core.config.settings import Settings


@dataclass(frozen=True)
class Container:
    settings: Settings
    notifier: ErrorNotifier
    perform_calculation: PerformCalculation | None
    get_history: GetHistory | None
