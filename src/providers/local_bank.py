# -*- coding: utf-8 -*-
"""kind=local 的本地题库 provider。

为什么需要独立类型而不是继续用通用 BaseProvider：
- 只读契约（不写 answer_memory、不碰 verify、不进错题本）需要在类型层面显式表达，
  代码审查与面板自检能直接识别这个来源；
- 与 kind=bank 的外部 HTTP 题库区分开：本来源零网络、零密钥、零外部依赖，
  审计时不必再去推断它的数据从哪里来。
"""

from .base import BaseProvider


class LocalBankProvider(BaseProvider):
    """进程内只读本地题库；具体查询逻辑由 smart_relay 注入的 caller 提供。"""

    name = "local_bank"
    kind = "local"
