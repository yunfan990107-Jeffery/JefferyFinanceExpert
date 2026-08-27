"""Domain exceptions shared by the quant backtesting modules."""


class QuantError(Exception):
    """Base exception for deterministic quant-platform failures."""


class ContractError(QuantError):
    """Raised when data violates a cross-module contract."""


class DataQualityError(QuantError):
    """Raised when blocking market-data quality checks fail."""


class StrategyValidationError(QuantError):
    """Raised when a strategy specification is invalid."""


class BacktestExecutionError(QuantError):
    """Raised when a backtest cannot complete safely."""
