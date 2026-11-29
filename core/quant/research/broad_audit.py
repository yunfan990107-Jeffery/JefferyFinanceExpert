"""Resolve engine-generated residual order IDs without changing executions."""
import re


def original_order_id(order_id: str) -> str:
    return re.sub(r'(?::r\d{8})+$','',order_id)
