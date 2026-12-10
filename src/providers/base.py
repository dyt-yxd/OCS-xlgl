# -*- coding: utf-8 -*-
"""Provider 抽象基类与作答上下文。

设计要点：适配器本身不写网络逻辑，而是通过「依赖注入」接收一个调用函数（caller）。
这样既复用了 smart_relay 里久经考验的调用实现，又让新增来源只需实现同一接口、
在配置里登记，无需改动核心 decide —— 对扩展开放、对修改关闭。
"""


class ProviderContext:
    """一次作答的共享上下文，由调用方填充，避免每个适配器重复解析题面。"""

    def __init__(self, qtype="", has_options=False, is_math=False):
        self.qtype = qtype
        self.has_options = has_options
        self.is_math = is_math


class BaseProvider:
    """所有答案来源的统一接口。

    子类通过构造注入：
      caller(content, ctx) -> 答案字符串/None：真正干活的函数；
      enabled_check() -> bool：可选，判断当前是否可用（如凭证是否存在）。
    """

    name = "base"
    kind = "generic"  # bank=题库 / model=模型 / arbiter=仲裁 / local=本地

    def __init__(self, name=None, caller=None, enabled_check=None):
        self._caller = caller
        self._enabled_check = enabled_check
        if name:
            self.name = name

    def enabled(self):
        """当前来源是否可用。显式检查优先；否则只要注入了 caller 即视为可用。"""
        if self._enabled_check is not None:
            try:
                return bool(self._enabled_check())
            except Exception:
                return False
        return self._caller is not None

    def answer(self, content, ctx=None):
        """返回答案；未启用、无 caller 或调用异常时统一返回 None，绝不向上抛。"""
        if not self.enabled() or self._caller is None:
            return None
        try:
            result = self._caller(content, ctx)
        except Exception:
            return None
        if result is None:
            return None
        result = str(result).strip()
        return result or None
