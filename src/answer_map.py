# -*- coding: utf-8 -*-
"""把言溪返回的答案（文字/字母/混合）统一映射成选项字母。"""
import re

def parse_options(options):
    """返回 [(字母, 选项正文), ...]，如 [('A','人民民主专政'), ...]"""
    result = []
    if not options:
        return result
    # 按 A. / A、 / A） / A) 之类切分
    lines = re.split(r"[\n\r]+", options)
    pat = re.compile(r"^\s*([A-Za-z])\s*[\.、\)）:：]\s*(.+)$")
    for ln in lines:
        m = pat.match(ln)
        if m:
            result.append((m.group(1).upper(), m.group(2).strip()))
    if not result:
        # 兜底：连续找 A.xxx B.xxx
        for m in re.finditer(r"([A-Za-z])\s*[\.、\)）:：]\s*([^A-Za-z\n]+?)(?=[A-Za-z]\s*[\.、\)）:：]|$)", options):
            result.append((m.group(1).upper(), m.group(2).strip()))
    if not result:
        # 兜底 2：OCS 真实选项常无字母前缀，按行顺序编号 A/B/C...
        plain = [ln.strip() for ln in lines
                 if ln.strip() and not ln.strip().startswith(("只输出", "确定就"))]
        if len(plain) >= 2:
            result = [(chr(ord("A") + i), text) for i, text in enumerate(plain)]
    return result

def clean_text(s):
    return re.sub(r"[\s，。、；;（）()\[\]【】\"'<>]+", "", str(s))

def to_letters(answer, options, qtype):
    opts = parse_options(options)
    valid_letters = [c for c, _ in opts]
    letter_set = set(valid_letters)
    raw = str(answer).strip()

    # 拆成多个片段（多选/填空常见 #、换行、逗号、顿号分隔）
    parts = [p.strip() for p in re.split(r"[#\n\r,，、;；]+", raw) if p.strip()]
    if not parts:
        parts = [raw]

    # 情况1：整个答案就是一串字母（如 BCD / BCDE）
    compact = re.sub(r"[\s#\n\r,，、;；]+", "", raw).upper()
    if compact and re.fullmatch(r"[A-Z]+", compact):
        good = [ch for ch in compact if ch in letter_set]
        return "".join(sorted(set(good), key=valid_letters.index)) if good else None

    # 情况2：文字片段，逐个匹配选项
    hit = []
    for p in parts:
        p_clean = clean_text(p)
        # 片段本身是字母
        if re.fullmatch(r"[A-Z]+", p_clean.upper()):
            for ch in p_clean.upper():
                if ch in letter_set and ch not in hit:
                    hit.append(ch)
            continue
        matched = None
        for letter, otext in opts:
            o_clean = clean_text(otext)
            if not o_clean:
                continue
            # 短文本要求完全相等，长度>=2 才允许包含匹配，避免单字误匹配
            if p_clean and (p_clean == o_clean or
                            (len(p_clean) >= 2 and (p_clean in o_clean or o_clean in p_clean))):
                matched = letter
                break
        if matched and matched not in hit:
            hit.append(matched)
    if hit:
        return "".join(sorted(hit, key=valid_letters.index))
    return None


if __name__ == "__main__":
    cases = [
        ("人民民主专政", "A.人民民主专政\nB.无产阶级专政\nC.人民代表大会制度\nD.民主集中制", "single"),
        ("BCDE\n", "A.人民代表大会制度\nB.多党合作制度\nC.民族区域自治制度\nD.基层群众自治制度", "multiple"),
        ("全心全意为人民服务", "A.全心全意为人民服务\nB.立党为公\nC.执政为民\nD.实事求是", "single"),
        ("敬业#\n诚信#\n友善", "A.富强民主文明和谐\nB.自由平等公正法治\nC.爱国敬业诚信友善", "multiple"),
        ("BCD", "A.人民代表大会制度\nB.多党合作制度\nC.民族区域自治制度\nD.基层群众自治制度", "multiple"),
    ]
    for ans, opts, qt in cases:
        print(f"输入={ans!r:20} -> {to_letters(ans, opts, qt)!r}")
