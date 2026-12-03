# -*- coding: utf-8 -*-
"""
图片/公式还原模块
- OCS 对超星 <img> 形式的公式只能传出图片 URL，模型无法识别
- 本模块下载这些图片（带 Referer 绕防盗链），用免费视觉模型 glm-4v-flash 识别成 LaTeX
- 并发识别 + 结果缓存，再把 LaTeX 替换回题目，使其变成可读公式文字
"""
import re, os, io, json, base64, urllib.request, time
from concurrent.futures import ThreadPoolExecutor
try:
    from PIL import Image
except Exception:  # Pillow 没装：只是图片公式还原不可用，文字题照常，服务不能因此起不来
    Image = None
# 原始公式图尺寸极小（约 20-70px），直接 OCR 极易错；放大后再识别准确率显著提升
SCALE = 4

BASE = os.path.dirname(os.path.abspath(__file__))
ZHIPU_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
VISION_MODEL = "glm-4v-flash"

def _load_vision_key():
    # 凭证缺失时不崩溃：识图请求失败会被 recognize 捕获并返回 None，不影响主流程
    p = os.path.join(BASE, "zhipu_key.txt")
    if os.path.exists(p):
        return open(p, "r", encoding="utf-8-sig").read().strip()
    return ""

KEY = _load_vision_key()

# 超星图片/公式 URL（latex 渲染图、origin 静态图）
# 域名前必须有边界（evilchaoxing.com 不算），结尾排除中文标点，避免把句号吞进 URL
URL_RE = re.compile(
    r'https?://(?:[a-zA-Z0-9\-]+\.)*chaoxing\.com/(?:ananas|star3)'
    r'[^\s)）\x22\x27>。，、；：！？]+',
    re.I)

_cache = {}

def clean_vision(s):
    s = str(s).strip()
    s = re.sub(r"^```(?:[a-zA-Z]+)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    for d in ["\\[", "\\]", "\\(", "\\)", "$$", "$"]:
        s = s.replace(d, "")
    return s.strip()

def download(url, timeout=30):
    req = urllib.request.Request(url, headers={
        "Referer": "https://mooc1-api.chaoxing.com/",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def recognize(url, timeout=60):
    if Image is None:
        return None
    if url in _cache:
        return _cache[url]
    last = None
    for _ in range(3):
        try:
            raw = download(url)
            # 关键：原图多为透明背景 RGBA（透明像素占 80%+），直接 convert("RGB")
            # 会把透明背景填成黑色，黑字消失、模型看成“全黑”。先合成到白色背景。
            img = Image.open(io.BytesIO(raw))
            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                bg.alpha_composite(rgba)
                img = bg.convert("RGB")
            else:
                img = img.convert("RGB")
            # 再放大：原图仅 20-70px，小图直接 OCR 会大量错认
            w, h = img.size
            img = img.resize((w * SCALE, h * SCALE), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
            body = {"model": VISION_MODEL, "temperature": 0.01,
                    "messages": [{"role": "user", "content": [
                        {"type": "text",
                         "text": "识别图片中的数学公式，只输出对应的 LaTeX 源码，不要任何解释、不要 $ 或代码块包裹。"},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ]}]}
            req = urllib.request.Request(
                ZHIPU_URL, data=json.dumps(body).encode("utf-8"),
                headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                res = json.loads(r.read().decode("utf-8"))
            out = clean_vision(res["choices"][0]["message"]["content"])
            _cache[url] = out
            return out
        except Exception as e:
            last = e
            time.sleep(1.5)
    print("[识图] 失败:", url, repr(last))
    # 失败不写入缓存：多为临时限流，后续遇到应允许重试
    return None

def restore(content, max_workers=1):
    """把题目里所有超星图片 URL 还原成 LaTeX，返回 (新文本, 成功识别数)。

    采用串行识别并加小延迟：视觉请求与文本模型请求叠加时，并发容易触发
    账号 QPS 限流，导致识别失败、题目残缺；串行更稳，每题仅多花几秒。
    """
    urls = list(dict.fromkeys(URL_RE.findall(content)))
    if not urls:
        return content, 0
    results = []
    for u in urls:
        results.append(recognize(u))
        time.sleep(0.25)
    out = content
    ok = 0
    for u, latex in zip(urls, results):
        if latex:
            out = out.replace(u, " " + latex + " ")
            ok += 1
        else:
            out = out.replace(u, " ")
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out, ok
