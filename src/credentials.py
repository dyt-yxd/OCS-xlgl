# -*- coding: utf-8 -*-
"""凭证管理：集中负责定位和读取各答案来源的 API 凭证。

从 smart_relay 抽出，目的：
1. 让「读取凭证」与「网络调用 / HTTP 服务」解耦，模块可在无网络环境单独测试；
2. 供 providers 包复用，避免凭证逻辑散落在多个适配器里。

凭证文件既可以放在本目录（答题系统），也可以放在上一级包根目录。
"""
import os

# 本模块位于「答题系统」目录，与 smart_relay 同级，故 __file__ 所在目录即 BASE
BASE = os.path.dirname(os.path.abspath(__file__))


def find_cred(name):
    """返回凭证文件的绝对路径：依次在本目录、上一级包根目录查找，都没有就给默认路径。"""
    for d in (BASE, os.path.dirname(BASE)):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return os.path.join(BASE, name)


def load_zhipu_key(required=True):
    """读取智谱 API Key。

    required=True（启动主服务时）：找不到文件或内容为空时打印提示并 SystemExit，
    保持与历史行为完全一致。
    required=False（测试/工具场景）：不抛异常，返回 None。
    """
    p = find_cred("zhipu_key.txt")
    if not os.path.exists(p):
        if not required:
            return None
        print("【缺少凭证】没有找到 zhipu_key.txt。")
        print("请先按「第一步」注册智谱、把你自己的 API Key 存成 zhipu_key.txt"
              "（放在包根目录，和 README 同一层），再启动小管家。")
        raise SystemExit(1)
    k = open(p, "r", encoding="utf-8-sig").read().strip()
    if not k:
        if not required:
            return None
        print("【凭证为空】zhipu_key.txt 里没有内容，请重新粘贴你的智谱 API Key 后再启动。")
        raise SystemExit(1)
    return k


def read_yanxi_token():
    """读取言溪 token；文件不存在或为空返回 None（言溪是可选来源，永不阻断启动）。"""
    p = find_cred("yanxi_token.txt")
    if os.path.exists(p):
        # utf-8-sig 兼容记事本保存的 BOM，避免 token 前多出 ﻿
        t = open(p, "r", encoding="utf-8-sig").read().strip()
        return t or None
    return None
