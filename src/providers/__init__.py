# -*- coding: utf-8 -*-
"""可插拔答案来源框架。

标准用法：
    from providers import load_config, build_registry
    config = load_config()
    registry = build_registry(config, callers)   # callers 由主程序注入
    answer, source = registry.first_answer(content, ctx)
"""
from .base import BaseProvider, ProviderContext
from .registry import ProviderRegistry
from .local_bank import LocalBankProvider
from .adapters import build_registry, load_config, DEFAULT_CONFIG_PATH

__all__ = [
    "BaseProvider",
    "ProviderContext",
    "ProviderRegistry",
    "LocalBankProvider",
    "build_registry",
    "load_config",
    "DEFAULT_CONFIG_PATH",
]
