# -*- coding: utf-8 -*-
"""适配器工厂：把注入的调用函数按配置装配成注册表。

现有三个来源（题库 / 智谱两个模型 / 言溪）都用同一个通用注入型 provider，
差异完全由配置和注入的 caller 决定；将来接入全新来源，可在此新增专用子类，
或直接注入一个新 caller 并在配置登记。
"""
import os
import json

from .base import BaseProvider
from .registry import ProviderRegistry
from .local_bank import LocalBankProvider

DEFAULT_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "providers_config.json",
)


def load_config(path=None):
    """读取 provider 配置；文件缺失或损坏时返回空配置（注册表为空，不阻断启动）。"""
    path = path or DEFAULT_CONFIG_PATH
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"providers": []}


def build_registry(config, callers):
    """根据配置与注入调用表构建注册表。

    config ：load_config 返回的 dict；
    callers：{name: {"caller": fn, "enabled_check": fn}}，fn 由 smart_relay 提供。
    配置中 enabled=false、或没有注入 caller 的来源会被跳过。
    """
    reg = ProviderRegistry()
    for item in config.get("providers", []):
        name = item.get("name")
        if not name or not item.get("enabled", True):
            continue
        inject = callers.get(name)
        if not inject or inject.get("caller") is None:
            continue
        kind = item.get("kind", "generic")
        # kind=local 走专用类型：把只读、零网络的契约固定在类上，避免调用方漏配 kind 后
        # 被当成普通外部来源；其余来源沿用通用注入型 provider。
        if kind == "local":
            provider = LocalBankProvider(
                name=name,
                caller=inject.get("caller"),
                enabled_check=inject.get("enabled_check"),
            )
        else:
            provider = BaseProvider(
                name=name,
                caller=inject.get("caller"),
                enabled_check=inject.get("enabled_check"),
            )
        provider.kind = kind
        reg.register(provider)
    return reg
