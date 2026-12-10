# -*- coding: utf-8 -*-
"""Provider 注册表：按配置顺序持有来源，并提供降级编排。"""

from .base import BaseProvider, ProviderContext


class ProviderRegistry:
    """以名称登记 provider，保留注册顺序（即配置里的优先级）。"""

    def __init__(self):
        self._providers = {}
        self._order = []

    def register(self, provider):
        if not isinstance(provider, BaseProvider):
            raise TypeError("只能注册 BaseProvider 子类")
        if provider.name not in self._providers:
            self._order.append(provider.name)
        self._providers[provider.name] = provider
        return provider

    def get(self, name):
        return self._providers.get(name)

    def names(self):
        """按优先级返回全部来源名。"""
        return list(self._order)

    def providers(self):
        return [self._providers[n] for n in self._order]

    def enabled_providers(self):
        """当前可用的来源（保持顺序）。"""
        return [p for p in self.providers() if p.enabled()]

    def first_answer(self, content, ctx=None):
        """降级链核心：按优先级依次询问，第一个给出非空答案的来源胜出。

        返回 (答案, 来源名)；全部未给出则返回 (None, None)。
        单个来源异常已在 BaseProvider.answer 内吞掉，不会中断整条链。
        """
        if ctx is None:
            ctx = ProviderContext()
        for provider in self.providers():
            ans = provider.answer(content, ctx)
            if ans:
                return ans, provider.name
        return None, None
