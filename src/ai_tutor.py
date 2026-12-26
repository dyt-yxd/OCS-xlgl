# -*- coding: utf-8 -*-
"""《人工智能导论》新题专用领域兜底。

解决的问题：
1. 新题不在记忆库/题库里时，原来的两个免费 Flash 模型容易把教材固定术语写成近义词
   （隐含层/连接主义/局部连接/源领域/反向传播算法…），填空题按字符串判分直接 0 分；
2. 多选题容易把“看着都像”的干扰项一起选上（图像分割选了“基于特征”），判断题被
   绝对化表述带反（扫地机器人完全遍历路径规划）。

本模块只做三件事：
- 识别 AI 导论题；
- 给 DeepSeek 拼一份带规范术语和教材结论的强提示；
- 对模型输出做“教材固定表述”的确定性归一（只在对应题干命中时改，不乱改）。
"""
import re

# 强关键词：命中任意一个就视为 AI 导论题
AI_KEYWORDS = (
    "人工智能", "自然智能", "混合智能", "通用人工智能", "类脑", "图灵测试",
    "符号主义", "联结主义", "行为主义", "达特茅斯", "麦卡洛克", "皮茨",
    "神经元", "人工神经网络", "神经网络", "深度学习", "机器学习",
    "监督学习", "无监督学习", "半监督学习", "强化学习", "迁移学习", "集成学习",
    "智能体", "回报", "奖励函数", "马尔可夫决策", "Q-learning", "DQL", "DQN",
    "感知机", "多层感知机", "MLP", "激活函数", "损失函数", "梯度下降",
    "反向传播", "BP算法", "过拟合", "欠拟合", "正则化", "交叉验证",
    "混淆矩阵", "精确率", "召回率", "准确率", "F1值", "支持向量机", "SVM",
    "K-means", "K均值", "随机森林", "决策树", "贝叶斯网络", "朴素贝叶斯",
    "逻辑回归", "线性回归", "聚类中心", "降维", "主成分分析", "PCA",
    "卷积神经网络", "CNN", "循环神经网络", "RNN", "LSTM", "长短期记忆",
    "生成对抗网络", "GAN", "变分自动编码器", "变分自编码器", "VAE",
    "自编码器", "自注意力", "Transformer", "词向量", "注意力机制",
    "自然语言处理", "NLP", "语音识别", "机器翻译", "智能问答", "自动问答",
    "问答系统", "知识图谱", "知识表示", "谓词逻辑", "产生式", "语义网络",
    "专家系统", "计算机视觉", "机器视觉", "图像分割", "目标检测", "SLAM",
    "路径规划", "路径搜索", "A*算法", "启发式搜索", "机器人", "机械臂",
    "服务机器人", "工业机器人", "移动机器人", "扫地机器人",
)

# 弱关键词：题干里出现“智能/机器”又带这些词时也纳入
_AI_WEAK_RE = re.compile(
    r"(人工\s*智能|机器\s*学习|深度\s*学习|神经\s*网络|强化\s*学习|"
    r"智能\s*机器人|机器\s*翻译|语音\s*识别|计算机\s*视觉|智能\s*问答)"
)


def _compact(text):
    return re.sub(r"\s+", "", str(text or "")).lower()


def is_ai_question(content):
    """是不是《人工智能导论》类题目。宁宽勿窄：命中后交给更强的 DeepSeek 并不会变差。"""
    raw = str(content or "")
    low = raw.lower()
    for k in AI_KEYWORDS:
        if k.lower() in low:
            return True
    return bool(_AI_WEAK_RE.search(raw))


# 给模型看的教材口径（只写稳定结论，不写某一道题的答案）
GLOSSARY = (
    "规范术语（必须原样使用，不能写近义词）：隐藏层（不要写隐含层/隐层）、"
    "联结主义（不要写连接主义）、行为主义、符号主义、稀疏连接（CNN 不要写局部连接）、"
    "权值共享、误差反向传播算法（BP 全称）、决策超平面（SVM）、聚类中心（K-means 的 K 值指聚类中心个数）、"
    "偏置量（不要单写偏置）、权重、源域、目标域、人类智能、机器智能、"
    "编码器、解码器、生成器、判别器、遗忘门、输入门、输出门、"
    "智能体、环境、状态、奖励、动作、随机森林由多棵决策树组成。"
)

FACTS = (
    "教材固定结论（注意题目若问“不属于/错误/不正确”，要选与该结论相反的选项）：\n"
    "1. 人工智能 1956 年在达特茅斯会议上诞生；三大学派是符号主义、联结主义、行为主义。"
    "人工智能是研究模拟、延伸、扩展和学习人类智能的理论、方法、技术与应用系统。\n"
    "2. 谓词逻辑量词：全称量词表示“任意、所有”，存在量词表示“至少有一个”；"
    "蕴含式 P→Q 只有在 P 为真、Q 为假时才为假。\n"
    "3. 机器学习：监督学习用有标签数据，无监督学习用无标签数据；K-means 的 K 指聚类中心个数；"
    "SVM 在特征空间找最优/最大间隔决策超平面；随机森林集成多棵决策树；贝叶斯网络基于贝叶斯理论。\n"
    "4. 强化学习五个组成部分：智能体、环境、状态、奖励、动作；智能体与环境交互；"
    "学习目标是获得最大的累计回报（回报）。\n"
    "5. 多层感知机 MLP 相比单层感知机引入隐藏层（配合激活函数处理非线性）；"
    "BP 算法全称误差反向传播算法；人工神经网络训练的两类主要参数是权重和偏置量。\n"
    "6. CNN 两大特征是稀疏连接（局部连接不是本课程规范表述）和权值共享；"
    "RNN 适合处理文本、音频、视频等序列数据；LSTM 通过引入遗忘门、输入门、输出门缓解 RNN 梯度消失；"
    "GAN 由生成器和判别器组成；VAE 主体由编码器和解码器构成。\n"
    "7. 语言智能核心领域是自然语言处理；知识图谱节点代表实体、边代表关系；"
    "迁移学习中原始领域叫源域，新领域叫目标域；混合智能是人/动物智能与机器智能混合。\n"
    "8. 机器人：A* 算法在可采纳启发式下主要优势是能找到最优路径（搜索目标是选代价值 F 较小的节点）；"
    "SLAM 是在完全未知环境中同时定位和建图，不是只能在已知地图中进行；"
    "激光雷达、单目/双目相机都可用于 SLAM；回环/闭环检测可减少累积误差；"
    "扫地机器人完全遍历路径规划需同时满足遍历性和不重复性（对）。\n"
    "9. 机器人视觉中基本图像分割方法按边缘、阈值、区域划分；“基于特征的分割算法”不是本课程列出的基本方法。"
    "服务机器人的应用方向分为专业服务机器人和个人与家庭服务机器人。\n"
    "10. 智能问答系统按领域可划分为开放领域、特定领域、特定人问答、常用问题集自动问答。\n"
)

OUTPUT_RULES = {
    "judge": (
        "作答要求：先按定义核实陈述，不要因为句子没有问号就答错；"
        "陈述中出现“只能/完全/100%/任何/都/一定/不需要”等绝对化表述时先主动找反例。"
        "最后只输出“对”或“错”一个字。"
    ),
    "multi": (
        "作答要求：先写一行“判定标准：……”；再逐选项一行写“A：是/否”（每个选项都写）；"
        "对判“否”的选项再核实一次，防止漏选或把干扰项算进去；最后一行以“答案：”开头连写正确选项字母，"
        "如“答案：BCD”。不要默认全选。"
    ),
    "single": "作答要求：逐项排除明显错误项后，只输出一个正确选项字母（如 B）。",
    "blank": (
        "作答要求：严格按题干空格顺序作答；每个空只填规范术语本身，不要解释；"
        "多个空用 # 分隔、不要漏空、不要多填；不要照抄题干里的示例词。"
    ),
}


def build_prompt(stem, options, kind):
    """构造 AI 导论专用强提示。kind ∈ judge/multi/single/blank。"""
    kind = kind if kind in OUTPUT_RULES else "single"
    parts = [
        "你是《人工智能导论》课程的阅卷老师，严格按国内高校通用教材和题库标准答案作答。",
        GLOSSARY,
        FACTS,
        OUTPUT_RULES[kind],
        "题目：" + str(stem or "").strip(),
    ]
    if options and kind in ("single", "multi"):
        parts.append("选项：\n" + "\n".join(
            "%s. %s" % (chr(65 + i), str(o).strip()) for i, o in enumerate(options)))
    return "\n".join(parts)


def _norm(s):
    return re.sub(r"[\s，。、；：:,.!?！？（）()\[\]【】“”\"'‘’]", "", str(s or "")).lower()


def _fix_blank_part(qn, p):
    """单个空的教材规范词归一。只在题干上下文命中时改，避免误伤。"""
    t = str(p or "").strip()
    if not t:
        return t
    if ("多层感知机" in qn or "mlp" in qn) and t in ("隐含层", "隐层"):
        return "隐藏层"
    if t == "连接主义":
        return "联结主义"
    if t in ("反向传播算法", "反向传播") and ("bp" in qn or "全称" in qn):
        return "误差反向传播算法"
    if t == "超平面" and ("svm" in qn or "支持向量机" in qn):
        return "决策超平面"
    if t == "聚类" and ("k-means" in qn or "k均值" in qn) and ("k值" in qn or "k值" in qn or "k" in qn):
        return "聚类中心"
    if "迁移学习" in qn:
        if t in ("源领域", "源域"):
            return "源域"
        if t in ("目标领域", "目标域"):
            return "目标域"
    if "混合智能" in qn and t == "机器":
        return "机器智能"
    if "人工智能是研究" in qn and ("模拟" in qn or "延伸" in qn) and t in ("智能行为", "人的智能"):
        return "人类智能"
    if ("a*" in qn or "a＊" in qn) and ("代价值" in qn or "代价函数" in qn) and t == "低":
        return "小"
    if ("p→q" in qn or "p->q" in qn or "蕴含" in qn) and "q为假" in qn and "才为假" in qn and t == "假":
        return "真"
    if "局部连接" in t and ("cnn" in qn or "卷积神经网络" in qn):
        t = t.replace("局部连接", "稀疏连接")
    if t == "偏置" and ("神经网络" in qn or "参数" in qn or "训练" in qn or "权重" in qn):
        return "偏置量"
    if t == "权值" and ("训练" in qn or "参数" in qn):
        return "权重"
    return t


def canonicalize_blank(stem, answer):
    """把填空题模型答案按 AI 导论教材固定表述归一。"""
    qn = _norm(stem)
    raw = str(answer or "").strip()
    if not raw:
        return raw
    parts = [p.strip() for p in raw.split("#") if p.strip()]
    if not parts:
        return raw
    parts = [_fix_blank_part(qn, p) for p in parts]
    joined = "#".join(parts)

    # 结构化多空题：顺序/漏空按教材口径纠正
    if ("变分自动编码器" in qn or "变分自编码器" in qn or "vae" in qn) and (
            "主体" in qn or "构成" in qn or "组成" in qn):
        if set(parts) <= {"编码器", "解码器"}:
            return "编码器#解码器"
    if ("生成对抗网络" in qn or "gan" in qn) and ("由" in qn or "组成" in qn):
        if set(parts) <= {"生成器", "判别器"}:
            return "生成器#判别器"
    if ("cnn" in qn or "卷积神经网络" in qn) and ("两大特征" in qn or "两个特征" in qn):
        return "稀疏连接#权值共享"
    if ("lstm" in qn or "长短期记忆" in qn) and ("引入" in qn or "三个门" in qn or "三门" in qn) and len(parts) >= 3:
        if all(any(k in p for k in ("门",)) or p in ("遗忘", "输入", "输出") for p in parts):
            return "遗忘门#输入门#输出门"
    if "强化学习" in qn and ("五个" in qn or "五元" in qn or "组成" in qn) and (
            "强化学习的五个" in qn or "五个组成" in qn or "五个部分" in qn or "由" in qn):
        if len(parts) >= 4:
            return "智能体#环境#状态#奖励#动作"
    if "三大学派" in qn and len(parts) >= 3:
        canon = []
        for p in parts:
            if "符号" in p:
                canon.append("符号主义")
            elif "联结" in p or "连接" in p:
                canon.append("联结主义")
            elif "行为" in p:
                canon.append("行为主义")
        if len(canon) == 3:
            return "符号主义#联结主义#行为主义"
    return joined


def _find_letter(options, *keywords):
    hits = []
    for i, o in enumerate(options or []):
        on = _norm(o)
        if all(k in on for k in keywords):
            hits.append(chr(65 + i))
    return "".join(hits)


def canonicalize_single(stem, options, letter):
    """单选题的确定性教材结论纠正。"""
    qn = _norm(stem)
    if ("a*" in qn or "a＊" in qn) and ("主要优势" in qn or "优点" in qn):
        hit = _find_letter(options, "最优")
        if len(hit) == 1:
            return hit
    return letter


def canonicalize_multi(stem, options, letters):
    """多选题的确定性教材结论纠正。只在题干与选项字面都明确命中时出手。"""
    qn = _norm(stem)
    if "图像分割" in qn and "不属于" not in qn and "不是" not in qn:
        hit = ""
        for kw in ("边缘", "阈值", "区域"):
            got = _find_letter(options, kw)
            if got:
                hit += got
        if len(set(hit)) >= 2:
            return "".join(sorted(set(hit)))
    if (("服务机器人" in qn or "服务机器" in qn)
            and ("应用方向" in qn or "划分" in qn)
            and "不属于" not in qn and "不是" not in qn):
        hit = ""
        for opt in options or []:
            on = _norm(opt)
            if "专业服务" in on or "个人与家庭" in on or "个人和家庭" in on:
                hit += chr(65 + (options.index(opt)))
        if len(set(hit)) >= 2:
            return "".join(sorted(set(hit)))
    if ("智能问答" in qn and ("按领域" in qn or "可划分" in qn)
            and "不属于" not in qn and "不是" not in qn and len(options or []) >= 3):
        kinds = [("开放" in _norm(o)) or ("特定" in _norm(o)) or ("常用问题" in _norm(o))
                 or ("常见问题" in _norm(o)) for o in options or []]
        if sum(kinds) == len(options):
            return "".join(chr(65 + i) for i, ok in enumerate(kinds) if ok)
    return letters


def canonicalize_judge(stem, ans):
    """判断题的确定性教材结论纠正。只在题干字面精确命中时出手。"""
    qn = _norm(stem)
    if "扫地机器人" in qn and "完全遍历" in qn and "遍历性" in qn and "不重复性" in qn:
        return "对"
    if "slam" in qn:
        if ("只能在已知地图" in qn or "只能已知地图" in qn) and "不是" not in qn:
            return "错"
        if "完全未知" in qn and ("同时" in qn or ("定位" in qn and "建图" in qn)) and "不能" not in qn:
            return "对"
        if "视觉slam" in qn and "单目" in qn and ("只能" in qn or "不能" in qn) and "双目" in qn:
            return "错"
        if "激光雷达" in qn and "不能" in qn and "用" in qn:
            return "错"
        if ("回环检测" in qn or "闭环检测" in qn) and ("累积误差" in qn or "累计误差" in qn) and "不能" not in qn:
            return "对"
    return ans