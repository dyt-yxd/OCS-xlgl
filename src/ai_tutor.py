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
    "深度优先", "广度优先", "一致代价", "启发函数", "状态空间", "博弈树",
    "极小极大", "极大极小", "Alpha-Beta", "剪枝", "不确定性推理", "贝叶斯公式", "贝叶斯网络",
    "证据理论", "模糊推理", "模糊集合", "隶属度", "遗传算法", "蚁群", "粒子群",
    "模拟退火", "群智能", "STRIPS", "位置编码", "多头注意力", "BERT", "GPT",
    "预训练", "微调", "语义分割", "实例分割", "IoU", "mAP", "NMS", "边界框", "池化",
    "ROC", "AUC", "PID", "全称量词", "存在量词", "Bel", "Pl", "基本概率分配",
    "Bagging", "Boosting", "ReLU", "Sigmoid", "Tanh", "Dropout", "Adam", "交叉熵", "BatchNorm",
    "开环控制", "闭环控制", "反馈控制",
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
    "智能体、环境、状态、奖励、动作、随机森林由多棵决策树组成；"
    "盲目搜索、启发式搜索、可采纳启发函数、极小极大、Alpha-Beta 剪枝、"
    "产生式规则、语义网络、框架、本体、贝叶斯网络、有向无环图、条件概率表、"
    "证据理论、mass 函数、信任函数、似然函数、模糊集合、隶属度、"
    "遗传算法、蚁群算法、粒子群算法、模拟退火、交叉验证、过拟合、欠拟合、正则化、偏差、方差、"
    "自注意力、多头注意力、位置编码、目标检测、边界框、IoU、语义分割、实例分割。"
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
    "11. 混合智能：可穿戴技术可无缝融合到用户日常生活，是未来实现人机混合智能的重要技术；"
    "脑机接口可实现大脑与外界的直接交流，或用思想操纵外部设备；"
    "外骨骼机器人技术核心部分包括构造材料、能量源、控制、驱动；"
    "混合智能强调人机协同取长补短，不是用计算机模拟人的机器代替人去完成任务。\n"
)

# 章节要点：覆盖待办清单 K1–K7，既给本地规则兜底，也给 DeepSeek 统一教材口径。
CHAPTER_NOTES = (
    "分章要点（按国内高校《人工智能导论》通用教材口径）：\n"
    "一、搜索与博弈：状态空间由状态、算子、初始状态和目标条件构成；深度优先搜索用栈（递归），"
    "不一定完备、不保证最优；广度优先搜索用队列逐层扩展，边代价相同时保证最优；一致代价搜索每次扩展代价最小节点。"
    "A* 评价函数 f(n)=g(n)+h(n)；启发函数可采纳（不高估真实代价）时 A* 能找到最优路径；"
    "极小极大搜索假设对手理性，Alpha-Beta 剪枝不改变搜索结果，只减少搜索节点、提高效率。\n"
    "二、知识表示与专家系统：常见知识表示有谓词逻辑、产生式规则、语义网络、框架、本体；"
    "产生式是 IF-THEN 规则，正向推理数据驱动，反向推理目标驱动；"
    "专家系统由知识库、推理机、工作存储（综合数据库）、人机接口、解释器、知识获取组成，核心是知识库与推理机；"
    "语义网络用节点表示概念/实体、有向弧表示关系；框架用槽和侧面表示属性及默认值。\n"
    "三、不确定性推理：贝叶斯公式 P(H|E)=P(E|H)P(H)/P(E)；贝叶斯网络是有向无环图，"
    "节点是随机变量，边表示条件依赖，用条件概率表（CPT）描述局部概率，联合分布可分解为各节点条件概率乘积；"
    "证据理论用 mass 函数、信任函数 Bel 和似然函数 Pl 表示不确定证据并合成；"
    "模糊集合用隶属度表示元素属于集合的程度，隶属度取值在 [0,1]，模糊推理含模糊化、模糊规则、模糊合成和去模糊化。\n"
    "四、规划与群智能：规划可用状态空间搜索或目标栈；STRIPS 用前提条件、添加表、删除表描述动作；"
    "遗传算法含种群、编码、适应度、选择、交叉、变异，不保证一定找到全局最优；"
    "蚁群算法依靠信息素正反馈和启发信息，信息素会挥发；粒子群算法用个体极值 pBest 与全局极值 gBest 更新速度和位置；"
    "模拟退火按 Metropolis 准则以一定概率接受较差解，用于跳出局部最优，温度逐步降低。\n"
    "五、模型评估与机器学习：混淆矩阵含 TP、FP、FN、TN；准确率=(TP+TN)/(TP+FP+FN+TN)，"
    "精确率=TP/(TP+FP)，召回率=TP/(TP+FN)，F1=2PR/(P+R)；ROC 横轴假正率 FPR、纵轴真正率 TPR，AUC 是 ROC 下面积；"
    "类别不平衡时不能只看准确率；过拟合表现为训练误差小、测试误差大、方差大，欠拟合表现为训练误差大、偏差大；"
    "L1 正则化产生稀疏权重，L2 正则化使权重平滑/衰减；Dropout、早停、数据增强、交叉验证可缓解过拟合；"
    "Bagging 主要降低方差，Boosting 主要降低偏差。\n"
    "六、Transformer 与注意力：自注意力用 Q、K、V，计算 softmax(QK^T/√d_k)V；"
    "除以 √d_k 是缩放，防止点积过大导致 softmax 饱和和梯度消失；多头注意力在多个表示子空间并行计算注意力；"
    "位置编码给序列注入顺序信息；Transformer 用编码器-解码器、残差连接和层归一化，不依赖 RNN 循环；"
    "BERT 是双向编码器（掩码语言模型），GPT 是自回归解码器；预训练后可在下游任务微调。\n"
    "七、计算机视觉与机器人：CNN 具有稀疏连接（局部连接）和权值共享，池化层通常无可训练参数；"
    "图像分类输出类别，目标检测同时输出位置边界框和类别，语义分割做像素级分类，实例分割区分同类不同实例；"
    "IoU 是预测框与真实框交集与并集之比，NMS 用于去除重复检测框，mAP 是目标检测常用评价指标；"
    "机器人路径规划常用 Dijkstra、A*、RRT 等，SLAM 在未知或未知先验环境中同时定位与建图，回环检测减少累积误差。"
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
        CHAPTER_NOTES,
        OUTPUT_RULES[kind],
        "题目：" + str(stem or "").strip(),
    ]
    if options and kind in ("single", "multi"):
        parts.append("选项：\n" + "\n".join(
            "%s. %s" % (chr(65 + i), str(o).strip()) for i, o in enumerate(options)))
    return "\n".join(parts)


def _norm(s):
    return re.sub(r"[\s，。、；：:,.!?！？（）()\[\]【】“”\"'‘’]", "", str(s or "")).lower()


def _kw_in(qn, k):
    """关键词命中，避免“无监督学习”误命中“监督学习”、“不属于”误命中“属于”。"""
    k = str(k or "")
    if not k:
        return False
    start = 0
    while True:
        idx = qn.find(k, start)
        if idx < 0:
            return False
        if idx == 0 or qn[idx - 1] not in "无或不未半" or k[0] in "无或不未半":
            return True
        start = idx + 1


def _has_any(qn, keys):
    return any(_kw_in(qn, k) for k in keys)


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


# ---------------------------------------------------------------------------
# K1–K7 本地确定性概念规则：题干/选项字面明确才出手，认不准返回 None 交 DeepSeek
# ---------------------------------------------------------------------------
def _option_texts(options):
    if isinstance(options, dict):
        return [str(options[k]) for k in sorted(options)]
    return [str(o) for o in (options or [])]


def _match_options(options, groups):
    opts = _option_texts(options)
    hits = []
    for i, o in enumerate(opts):
        on = _norm(o)
        for grp in groups:
            if isinstance(grp, str):
                grp = (grp,)
            keys = [_norm(k) for k in grp]
            if len(keys) == 1:
                k = keys[0]
                raw_o = str(o or "").strip()
                if raw_o[:1] in ("-", "−", "–", "—") and not k.startswith("-"):
                    continue
                if on == k:
                    hits.append(chr(65 + i))
                    break
                if any(neg + k in on for neg in ("不", "非", "无", "不能", "不可", "并非", "不是", "不一定", "未必", "没有", "不关心", "不关注", "不依赖", "不基于", "不使用", "不考虑", "不涉及", "不采用")):
                    continue
                if re.fullmatch(r"\d+(?:\.\d+)?", k):
                    if not re.search(r"(?<!\d)" + re.escape(k) + r"(?![\d.])", on):
                        continue
                if k.isascii() and k.isalpha():
                    ok = False
                    idx = on.find(k)
                    while idx != -1:
                        end = idx + len(k)
                        prev = on[idx - 1] if idx > 0 else ""
                        if ((not prev or not (prev.isascii() and (prev.isalnum() or prev in "-+")))
                                and (end >= len(on) or not (on[end].isascii() and on[end].isalnum()))):
                            ok = True
                            break
                        idx = on.find(k, idx + 1)
                    if not ok:
                        continue
            if all(k in on for k in keys):
                hits.append(chr(65 + i))
                break
    return hits


# (题干命中任一词, 题干任含一个上下文词, 目标选项关键词组)
_SINGLE_RULES = (
    (("专家系统",), ("组成", "包括", "核心", "部分"), (("知识库", "推理机"),)),
    (("深度优先搜索",), ("采用", "使用", "数据结构", "实现"), (("栈",), ("堆栈",))),
    (("广度优先搜索",), ("采用", "使用", "数据结构", "实现"), (("队列",),)),
    (("一致代价搜索",), ("扩展", "选择", "数据结构", "节点", "结点"), (("优先队列",), ("最小代价",), ("代价最小",))),
    (("语义网络",), ("节点", "结点", "表示", "组成", "关系"), (("节点", "关系"), ("结点", "关系"), ("有向图",), ("有向弧",))),
    (("框架",), ("知识表示", "槽", "侧面"), (("槽",), ("槽", "侧面"))),
    (("贝叶斯网络",), ("表示", "结构", "组成", "图"), (("有向无环图",), ("dag",), ("有向无环",))),
    (("模糊",), ("隶属", "属于", "程度"), (("隶属度",), ("隶属函数",))),
    (("遗传算法",), ("算子", "操作", "步骤"), (("选择", "交叉", "变异"),)),
    (("蚁群",), ("信息", "正反馈", "传递"), (("信息素",), ("正反馈",))),
    (("粒子群",), ("极值", "更新", "最优"), (("个体极值", "全局极值"), ("pbest", "gbest"), ("个体历史最优", "全局最优"))),
    (("模拟退火",), ("接受", "准则", "概率"), (("概率",), ("metropolis",), ("一定概率",))),
    (("alpha-beta", "alphabeta", "α-β"), ("剪枝", "作用", "优点", "说法"), (("不改变", "结果"), ("提高", "效率"), ("减少", "节点"), ("减少", "结点"))),
    (("a*", "a＊"), ("主要优势", "优点", "最优", "条件", "可采纳"), (("最优",), ("不高估",), ("可采纳",), ("小于等于", "真实"))),
    (("位置编码",), ("作用", "目的", "作用是什么", "用于"), (("顺序",), ("位置信息",), ("位置",))),
    (("自注意力", "缩放点积"), ("缩放", "除以", "sqrt", "√"), (("梯度消失",), ("softmax", "饱和"), ("点积过大",))),
    (("多头注意力",), ("作用", "意义", "优点", "好处"), (("子空间",), ("不同表示",), ("并行",))),
    (("bert",), ("模型", "特点", "基于", "是"), (("双向",), ("掩码",))),
    (("gpt",), ("模型", "特点", "基于", "是"), (("自回归",), ("解码器",))),
    (("目标检测",), ("任务", "输出", "包括", "同时"), (("位置", "类别"), ("边界框",), ("定位", "分类"))),
    (("iou",), ("定义", "计算", "表示", "指", "等于", "公式"), (("交集", "并集"), ("交并比",))),
    (("l1",), ("正则",), (("稀疏",),)),
    (("l2",), ("正则",), (("权重衰减",), ("平滑",), ("平方和",), ("平方",))),
    (("过拟合",), ("表现", "特点", "现象", "是指"), (("训练误差小", "测试误差大"), ("训练集", "测试集", "差"), ("方差", "大"))),
    (("欠拟合",), ("表现", "特点", "现象", "是指"), (("训练误差大",), ("偏差", "大"))),
    # K1 极小极大完整题
    (("极大极小", "极小极大", "minimax"), ("max", "极大节点", "极大层"), (("最大值",), ("极大值",), ("最大",))),
    (("极大极小", "极小极大", "minimax"), ("min", "极小节点", "极小层"), (("最小值",), ("极小值",), ("最小",))),
    # K2 谓词推理
    (("全称量词",), ("符号", "表示", "含义"), (("∀",), ("任意",), ("所有",))),
    (("存在量词",), ("符号", "表示", "含义"), (("∃",), ("存在",), ("至少一个",))),
    (("假言推理", "肯定前件"), ("结论", "推理", "得到"), (("q",), ("后件",))),
    # K3 证据理论
    (("证据理论",), ("信任函数", "bel"), (("所有", "子集", "之和"), ("包含于a",), ("b⊆a",))),
    (("证据理论",), ("似然函数",), (("交集", "非空"), ("不相交", "补集"), ("pl", "之和"))),
    (("证据理论",), ("mass", "基本概率分配", "基本可信度"), (("空集", "0"), ("之和", "1"), ("所有子集",))),
    # K4 STRIPS 规划
    (("strips",), ("动作", "操作", "组成", "包括"), (("前提", "效果"), ("前提条件",), ("效果",))),
    (("状态空间", "规划"), ("搜索", "方法", "包括"), (("状态", "动作"), ("状态空间",), ("目标", "路径"))),
    # K5 ROC / AUC
    (("roc",), ("横轴", "横坐标", "x轴"), (("假正率",), ("fpr",), ("假阳性率",))),
    (("roc",), ("纵轴", "纵坐标", "y轴"), (("真正率",), ("tpr",), ("真阳性率",))),
    (("auc",), ("含义", "定义", "表示", "指", "是什么"), (("roc", "面积"), ("roc曲线下面积",), ("曲线下面积",))),
    # K6 多头注意力
    (("多头注意力",), ("维度", "每个头", "单头"), (("dmodel/h",), ("d_model/h",), ("d/h",), ("除以", "头数"))),
    (("多头注意力",), ("作用", "意义", "优点", "好处", "本质"), (("子空间",), ("不同表示",), ("并行",))),
    # K7 检测指标与机器人控制
    (("map", "平均精度均值"), ("定义", "含义", "全称", "指标"), (("平均精度", "均值"), ("averageprecision",), ("mean", "average"))),
    (("nms", "非极大值抑制"), ("作用", "目的", "用于", "含义"), (("重复", "检测框"), ("抑制", "冗余"), ("保留", "最高"), ("去除", "重复"), ("抑制", "重复"))),
    (("pid",), ("控制", "组成", "含义", "包括"), (("比例", "积分", "微分"), ("p", "i", "d"))),
    (("开环控制",), ("特点", "含义", "是指"), (("没有反馈",), ("无反馈",), ("不反馈",))),
    (("闭环控制", "反馈控制"), ("特点", "含义", "是指"), (("反馈",), ("偏差",))),
    # 机器学习 / 深度学习
    (("监督学习",), ("数据", "标签", "特点", "需要", "使用", "采用", "属于", "算法"), (("有标签",), ("已标注",), ("线性回归",), ("逻辑回归",), ("决策树",), ("支持向量机",), ("svm",), ("朴素贝叶斯",), ("knn",), ("k近邻",), ("随机森林",), ("梯度提升",), ("神经网络",))),
    (("无监督学习",), ("数据", "标签", "特点", "使用", "采用", "需要", "属于", "算法"), (("无标签",), ("未标注",), ("聚类",), ("k-means",), ("k均值",), ("pca",), ("主成分分析",), ("dbscan",), ("高斯混合",), ("关联规则",), ("apriori",))),
    (("强化学习",), ("交互", "奖励", "学习", "特点"), (("环境", "奖励"), ("智能体", "环境"), ("试错",))),
    (("k-means", "k均值"), ("属于", "类型", "算法"), (("聚类",), ("无监督",))),
    (("bagging",), ("降低", "减少", "作用"), (("方差",),)),
    (("boosting",), ("降低", "减少", "作用"), (("偏差",),)),
    (("偏差",), ("高", "大"), (("欠拟合",), ("训练不足",))),
    (("方差",), ("高", "大"), (("过拟合",), ("训练误差小",))),
    (("l1",), ("正则",), (("稀疏",),)),
    (("l2",), ("正则",), (("权重衰减",), ("平滑",), ("平方",))),
    (("relu",), ("大于0", "大于零", ">0", "正数", "为正"), (("x",),)),
    (("relu",), ("小于0", "小于零", "<0", "负数", "为负"), (("0",),)),
    (("relu",), ("定义", "表达式", "公式"), (("max0x",), ("max", "0", "x"))),
    (("sigmoid",), ("范围", "输出", "值域"), (("01",), ("0到1",), ("0", "1"))),
    (("交叉熵",), ("用于", "适用于", "损失"), (("分类",),)),
    (("mse", "均方误差"), ("用于", "适用于", "损失"), (("回归",),)),
    (("adam",), ("属于", "是", "算法"), (("优化器",), ("自适应",))),
    (("dropout",), ("作用", "目的", "防止"), (("过拟合",),)),
    (("cnn", "卷积神经网络"), ("权值共享", "局部连接"), (("减少参数",), ("提取局部特征",), ("降低参数",))),
    (("池化层",), ("作用", "作用是什么", "特点"), (("降采样",), ("降维",), ("减少参数",), ("平移不变",))),
    (("lstm",), ("门", "包括", "组成"), (("遗忘门", "输入门", "输出门"), ("遗忘门",), ("输入门",))),
)

# (题干命中任一词, 题干任含一个上下文词, 类别成员关键词组, 最少命中数)
_MULTI_RULES = (
    (("专家系统",), ("组成", "包括", "部分"), (("知识库",), ("推理机",), ("人机接口",), ("工作存储",), ("综合数据库",), ("数据库",), ("解释器",), ("知识获取",)), 2),
    (("知识表示",), ("方法", "包括", "有", "方式"), (("谓词逻辑",), ("产生式",), ("语义网络",), ("框架",), ("本体",), ("面向对象",)), 2),
    (("不确定性推理",), ("方法", "包括", "有"), (("贝叶斯",), ("证据理论",), ("模糊",), ("可信度",), ("确定性因子",)), 2),
    (("群智能",), ("算法", "包括", "有"), (("蚁群",), ("粒子群",), ("蜂群",), ("鸟群",), ("鱼群",)), 2),
    ((), ("智能优化算法", "启发式优化算法"), (("遗传",), ("蚁群",), ("粒子群",), ("模拟退火",), ("禁忌搜索",), ("差分进化",), ("免疫算法",), ("人工蜂群",), ("鱼群",)), 2),
    ((), ("盲目搜索",), (("深度优先",), ("广度优先",), ("一致代价",), ("迭代加深",), ("回溯",)), 2),
    ((), ("启发式搜索",), (("a*",), ("a＊",), ("贪心最佳优先",), ("最佳优先",), ("ida*",), ("启发式",), ("双向搜索",)), 2),
    ((), ("评估指标", "性能指标"), (("准确率",), ("精确率",), ("召回率",), ("f1",), ("auc",), ("roc",), ("混淆矩阵",), ("灵敏度",), ("特异度",), ("均方误差",), ("平均绝对误差",)), 2),
    (("transformer",), ("组成", "包括", "组件", "结构"), (("编码器",), ("解码器",), ("自注意力",), ("多头注意力",), ("位置编码",), ("前馈",), ("残差",), ("层归一化",)), 2),
    (("过拟合",), ("解决", "防止", "缓解", "方法", "措施"), (("正则化",), ("dropout",), ("早停",), ("数据增强",), ("增加训练数据",), ("增加数据",), ("交叉验证",), ("集成学习",), ("降低模型复杂度",), ("简化模型",), ("减少参数",), ("减少特征",)), 2),
    (("目标检测",), ("算法", "方法", "包括"), (("yolo",), ("faster r-cnn",), ("faster rcnn",), ("ssd",), ("retinanet",), ("detr",), ("r-cnn",), ("rcnn",)), 2),
    (("证据理论",), ("概念", "组成", "包括", "指标"), (("mass",), ("信任函数",), ("似然函数",), ("dempster",), ("合成规则",), ("基本概率分配",), ("基本可信度",)), 2),
    (("roc", "auc"), ("指标", "包括", "评价", "含义"), (("真正率",), ("假正率",), ("auc",), ("roc曲线",), ("tpr",), ("fpr",), ("灵敏度",), ("特异度",)), 2),
    (("目标检测",), ("评价指标", "指标", "包括", "mAP"), (("精确率",), ("召回率",), ("iou",), ("map",), ("平均精度",)), 2),
    (("多头注意力",), ("优点", "作用", "包括", "特点"), (("子空间",), ("并行",), ("不同表示",), ("拼接",)), 2),
    (("机器人",), ("pid",), (("pid",), ("比例",), ("积分",), ("微分",), ("反馈",), ("闭环",), ("开环",)), 2),
    (("谓词逻辑",), ("组成", "包括", "要素", "表示"), (("个体",), ("谓词",), ("量词",), ("函数",), ("联结词",)), 2),
    (("strips", "规划"), ("组成", "包括", "要素", "三要素"), (("前提",), ("动作",), ("效果",), ("状态",), ("目标",)), 2),
    (("监督学习", "有监督"), ("算法", "包括", "有", "属于"), (("线性回归",), ("逻辑回归",), ("决策树",), ("支持向量机",), ("朴素贝叶斯",), ("knn",), ("k近邻",), ("随机森林",), ("神经网络",), ("梯度提升",), ("adaboost",)), 2),
    (("无监督学习",), ("算法", "包括", "有", "属于"), (("k-means",), ("k均值",), ("pca",), ("聚类",), ("主成分分析",), ("dbscan",), ("层次聚类",), ("高斯混合",), ("关联规则",)), 2),
    (("激活函数",), ("包括", "有", "常用"), (("relu",), ("sigmoid",), ("tanh",), ("softmax",), ("gelu",), ("elu",), ("swish",), ("leakyrelu",)), 2),
    (("优化器",), ("包括", "有", "常用"), (("sgd",), ("adam",), ("adamw",), ("rmsprop",), ("adagrad",), ("动量",), ("momentum",), ("nesterov",)), 2),
    (("lstm",), ("门", "包括", "组成"), (("遗忘门",), ("输入门",), ("输出门",)), 2),
    (("cnn", "卷积神经网络"), ("特点",), (("局部连接",), ("权值共享",), ("池化",), ("卷积",), ("平移不变",)), 2),
)


def _local_single(qn, options):
    if not options:
        return None
    if any(k in qn for k in ("不属于", "不是", "错误", "不正确", "不包括", "不包含", "不能", "不一定", "未必", "无需", "不用", "不需要", "无法", "并非", "不会", "不为")):
        return None
    if "不可" in qn.replace("不可变", ""):
        return None
    if "偏差" in qn and "方差" in qn and any(k in qn for k in ("都大", "都很大", "都较大", "都高", "都较高", "均大", "均较大", "均高", "同时大", "同时高")):
        return None
    # ReLU 导数题不能套用“x>0 输出 x”的规则
    if "relu" in qn and any(k in qn for k in ("导数", "斜率", "梯度")):
        if any(k in qn for k in ("大于0", "大于零", ">0", "正数", "为正")):
            hits = _match_options(options, [("1",)])
            if len(hits) == 1:
                return hits[0]
        if any(k in qn for k in ("小于0", "小于零", "<0", "负数", "为负")):
            hits = _match_options(options, [("0",)])
            if len(hits) == 1:
                return hits[0]
        return None
    if "relu" in qn and any(k in qn for k in ("大于0", "大于零", ">0", "正数", "为正")):
        hits = [chr(65 + i) for i, o in enumerate(options) if _norm(o) in ("x",)]
        if len(hits) == 1:
            return hits[0]
    # NMS：问“含义/全称”给名称，问“作用/目的/用于”给功能，二者不能混答
    if "nms" in qn or "非极大值抑制" in qn:
        if any(k in qn for k in ("全称", "中文含义", "中文名称", "含义", "缩写")):
            hits = _match_options(options, [("非极大值抑制",)])
            return hits[0] if len(hits) == 1 else None
        if any(k in qn for k in ("作用", "目的", "用于", "功能")):
            hits = _match_options(options, [("重复", "检测框"), ("冗余", "框"), ("抑制", "冗余"), ("抑制", "重复"), ("保留", "最高")])
            return hits[0] if len(hits) == 1 else None
    # IoU：区分“除以/比值”和“乘以”等干扰项
    if "iou" in qn and any(k in qn for k in ("定义", "计算", "表示", "指", "等于", "公式")):
        _ih = []
        for i, o in enumerate(options):
            on = _norm(o)
            if "交并比" in on or (("除以" in on or "之比" in on or "比值" in on) and "交" in on and "并" in on):
                _ih.append(chr(65 + i))
        if len(_ih) == 1:
            return _ih[0]
    for all_kw, any_kw, groups in _SINGLE_RULES:
        if (not all_kw or _has_any(qn, all_kw)) and (not any_kw or _has_any(qn, any_kw)):
            hits = _match_options(options, groups)
            if len(hits) == 1:
                return hits[0]
    return None


def _local_multi(qn, options):
    if not options:
        return None
    if any(k in qn for k in ("不属于", "不是", "错误", "不正确", "不包括", "不包含", "不能", "不一定", "未必", "无需", "不用", "不需要", "无法", "并非", "不会", "不为")):
        return None
    if "不可" in qn.replace("不可变", ""):
        return None
    # 专家系统“核心组成”只取知识库与推理机，避免把人机接口/数据库一并选入
    if "专家系统" in qn and "核心" in qn:
        hits = _match_options(options, [("知识库",), ("推理机",)])
        if hits:
            return "".join(hits)
        return None
    # 分类与回归指标必须分开，不能把 MSE/MAE 混进分类指标
    if any(k in qn for k in ("评估指标", "性能指标", "评价指标")):
        cls_kw = ("准确率", "精确率", "召回率", "f1", "auc", "roc", "混淆矩阵", "灵敏度", "特异度", "查准率", "查全率", "对数损失", "logloss", "kappa")
        reg_kw = ("均方误差", "均方根误差", "均方根", "平均绝对误差", "mse", "mae", "rmse", "mape", "决定系数", "解释方差", "r平方", "r2")
        if "分类" in qn and "回归" not in qn:
            hits = _match_options(options, [(k,) for k in cls_kw])
            if len(hits) >= 2:
                return "".join(sorted(set(hits)))
        if "回归" in qn and "分类" not in qn:
            hits = _match_options(options, [(k,) for k in reg_kw])
            if len(hits) >= 2:
                return "".join(sorted(set(hits)))
    for all_kw, any_kw, groups, min_hits in _MULTI_RULES:
        if (not all_kw or _has_any(qn, all_kw)) and _has_any(qn, any_kw):
            hits = _match_options(options, groups)
            if len(hits) >= min_hits:
                return "".join(hits)
    return None


def _local_judge(qn):
    # K1 搜索与博弈
    if ("a*" in qn or "a＊" in qn) and ("启发" in qn or "h" in qn):
        if any(k in qn for k in ("不可采纳", "高估")) and "不高估" not in qn and any(k in qn for k in ("最优", "保证")):
            if any(k in qn for k in ("不能保证", "无法保证", "不能", "无法", "不一定", "未必", "并非一定", "不是一定")):
                return "对"
            if any(k in qn for k in ("仍", "也能", "保证", "最优")):
                return "错"
        if any(k in qn for k in ("可采纳", "不高估")) and any(k in qn for k in ("最优", "保证")):
            if any(k in qn for k in ("不能", "不会", "无法", "不一定", "未必", "并非一定", "不是一定", "并不一定")):
                return "错"
            return "对"
    if "深度优先" in qn and any(k in qn for k in ("不一定", "未必", "不能", "无法", "不总能", "不能总", "不总是", "并非一定", "不是一定", "并不一定", "并非总能", "不是总能")) and any(k in qn for k in ("最优", "完备")):
        return "对"
    if "深度优先" in qn and any(k in qn for k in ("一定", "总能", "总是")) and any(k in qn for k in ("最优", "完备")) and not any(k in qn for k in ("不一定", "未必", "不能", "无法", "不总能", "不能总", "不总是", "并非", "不是", "并不")):
        return "错"
    if "广度优先" in qn and any(k in qn for k in ("不逐层", "不按层", "不是逐层", "不是按层")):
        return "错"
    if "广度优先" in qn and "队列" in qn and ("逐层" in qn or "按层" in qn) and not any(k in qn for k in ("不用", "不需要", "不逐层", "不按层")):
        return "对"
    if any(k in qn for k in ("alpha-beta", "alphabeta", "α-β", "αβ")):
        if any(k in qn for k in ("不改变", "不会改变", "不影响", "不会影响")) and any(k in qn for k in ("结果", "最优")):
            return "对"
        if any(k in qn for k in ("改变", "影响")) and any(k in qn for k in ("结果", "最优")):
            return "错"
        if any(k in qn for k in ("提高", "减少", "降低")) and any(k in qn for k in ("效率", "节点", "结点")):
            if any(k in qn for k in ("不能", "无法", "不会", "不提高", "不减少", "不降低")):
                return "错"
            return "对"
    # K2 知识表示与专家系统
    if "专家系统" in qn and "知识库" in qn and "推理机" in qn and not any(k in qn for k in ("不需要", "不包括", "不包含", "不是", "没有", "并非")):
        return "对"
    if "专家系统" in qn and any(k in qn for k in ("完全代替", "取代人类", "万能")):
        if any(k in qn for k in ("不能", "不会", "无法", "并非", "不可能")):
            return "对"
        return "错"
    if "语义网络" in qn and any(k in qn for k in ("节点", "结点")) and any(k in qn for k in ("关系", "弧")) and not any(k in qn for k in ("不是", "不包含", "没有", "并非", "不包括")):
        return "对"
    # K3 不确定性推理
    if "贝叶斯网络" in qn:
        if any(k in qn for k in ("有向无环", "dag")) and not any(k in qn for k in ("不是", "并非", "不属于", "没有")):
            return "对"
        if "有向环" in qn or ("无向图" in qn and "不是无向图" not in qn):
            if any(k in qn for k in ("不包含", "没有", "不存在", "不能", "无法")):
                return "对"
            return "错"
    if "模糊" in qn and "隶属" in qn:
        if any(k in qn for k in ("不是只能是0或1", "并非只能是0或1", "不是只能取0或1", "并非只能取0或1")):
            return "对"
        if any(k in qn for k in ("只能是0或1", "只能取0或1", "只能是0和1", "只能取0和1")):
            return "错"
        if any(k in qn for k in ("01", "0到1", "0和1之间", "0~1")) and not any(k in qn for k in ("不能", "不是", "并非", "不在")):
            return "对"
    # K4 规划与群智能
    if "遗传算法" in qn and any(k in qn for k in ("不一定", "未必", "不能", "无法", "并非一定", "不是一定", "并不一定", "并非总能", "不是总能")) and any(k in qn for k in ("全局最优", "最优解")):
        return "对"
    if "遗传算法" in qn and any(k in qn for k in ("一定", "必然", "总能")) and any(k in qn for k in ("全局最优", "最优解")) and not any(k in qn for k in ("不一定", "未必", "不能", "无法", "并非", "不是", "并不")):
        return "错"
    if "遗传算法" in qn and all(k in qn for k in ("选择", "交叉", "变异")) and not any(k in qn for k in ("不包括", "不包含", "没有", "不是", "并非", "不需要", "无需", "不用")):
        return "对"
    if "蚁群" in qn and "信息素" in qn and any(k in qn for k in ("正反馈", "反馈")) and "负反馈" not in qn and not any(k in qn for k in ("不使用", "没有", "不是", "不能", "并非", "不通过", "不依赖", "不利用", "无需")):
        return "对"
    if "模拟退火" in qn and any(k in qn for k in ("差解", "较差解", "劣解")):
        if any(k in qn for k in ("不会", "从不", "拒绝", "不能", "无法", "不接受", "并非", "不是", "并不")):
            return "错"
        if any(k in qn for k in ("概率", "可能")):
            return "对"
        if any(k in qn for k in ("一定", "总是", "必然", "总能")) and "不一定" not in qn and "未必" not in qn:
            return "错"
        if any(k in qn for k in ("接受", "允许")):
            return "对"
    if "模拟退火" in qn and any(k in qn for k in ("一定", "总是")) and "最优" in qn and not any(k in qn for k in ("不一定", "未必", "不能", "无法")):
        return "错"
    if "粒子群" in qn and any(k in qn for k in ("个体极值", "pbest", "全局极值", "gbest", "历史最优")) and any(k in qn for k in ("不跟踪", "没有", "不需要", "不记录", "不保存", "不维护")):
        return "错"
    if "粒子群" in qn and any(k in qn for k in ("个体极值", "pbest")) and any(k in qn for k in ("全局极值", "gbest")) and not any(k in qn for k in ("不包含", "没有", "不是", "并非", "不包括")):
        return "对"
    # K5 模型评估与机器学习
    if "过拟合" in qn:
        if "训练误差大" in qn and "测试" not in qn:
            return "错"
        if any(k in qn for k in ("训练误差小", "训练集表现好")) and any(k in qn for k in ("测试误差大", "测试集表现差", "泛化能力差")) and not any(k in qn for k in ("不是", "并非", "没有")):
            return "对"
        if "方差" in qn and any(k in qn for k in ("不大", "较小", "很小", "方差小", "方差低", "方差较低")) and "训练" not in qn:
            return "错"
        if "方差" in qn and "大" in qn and "训练" not in qn and not any(k in qn for k in ("不是", "并非", "不一定", "未必", "不大")):
            return "对"
    # bagging/boosting/l1 的否定判断统一放在下方分支处理，避免提前返回误判
    # K6 Transformer / 注意力
    if "transformer" in qn and ("rnn" in qn or "循环神经网络" in qn):
        if any(k in qn for k in ("必须", "只能", "依赖")):
            return "对" if any(k in qn for k in ("不需要", "不依赖", "不必", "不必须", "无需", "并非", "不是", "并不")) else "错"
    if "位置编码" in qn:
        if any(k in qn for k in ("不需要", "无需", "不必", "不提供", "无关", "不能提供", "不注入", "不包含", "不含", "不表示", "不能表示", "没有", "不具备", "不是", "并非")):
            return "错"
        if any(k in qn for k in ("顺序", "次序", "位置信息")):
            return "对"
    if ("自注意力" in qn or "缩放点积" in qn) and any(k in qn for k in ("缩放", "√", "sqrt", "除以")) and any(k in qn for k in ("梯度消失", "softmax", "点积过大", "稳定性", "稳定", "点积", "防止")):
        if "梯度消失" in qn:
            if any(k in qn for k in ("不能缓解", "无法缓解", "不会缓解", "不能避免", "无法避免", "不会避免", "不能防止", "无法防止", "不能解决", "无法解决", "不能减少", "无法减少", "不会减少", "不能抑制", "无法抑制")):
                return "错"
            if any(k in qn for k in ("不会导致", "不会引起", "避免", "防止", "缓解", "解决", "减少", "抑制", "不易")):
                return "对"
            if any(k in qn for k in ("导致", "引起", "造成", "产生", "加重", "加剧", "会出现", "存在")):
                return "错"
        if any(k in qn for k in ("不能", "不会", "无法", "不可以", "不需要", "无需", "不用")):
            return "错"
        return "对"
    if "bert" in qn and "自回归" in qn:
        if any(k in qn for k in ("不是", "并非", "不属于", "不采用", "不使用")):
            return "对"
        return "错"
    if "gpt" in qn and "自回归" in qn:
        if any(k in qn for k in ("不是", "并非", "不属于", "不采用", "不使用")):
            return "错"
        return "对"
    # K7 计算机视觉与机器人
    if "目标检测" in qn and any(k in qn for k in ("只需要分类", "不需要定位", "无需定位")):
        return "错"
    if "iou" in qn and "交集" in qn and "并集" in qn:
        if any(k in qn for k in ("不是", "并非", "不包括", "不等于", "并非等于")):
            return "错"
        if any(k in qn for k in ("之差", "之和", "相加", "减去", "并集减交集", "交集减并集", "交集加并集")):
            return "错"
        if any(k in qn for k in ("之比", "除以", "比值", "交并比", "比例", "/")):
            return "对"
    # K1 极小极大完整题
    if any(k in qn for k in ("极大极小", "极小极大", "minimax")):
        if "max" in qn and any(k in qn for k in ("取最小", "选最小", "最小值")):
            return "错"
        if "min" in qn and any(k in qn for k in ("取最大", "选最大", "最大值")):
            return "错"
        if any(k in qn for k in ("对手", "双方")) and any(k in qn for k in ("理性", "最坏", "最优")) and not any(k in qn for k in ("不理性", "不是理性", "并非理性")):
            return "对"
        if "max" in qn and any(k in qn for k in ("最大", "极大")):
            if any(k in qn for k in ("不取", "不是", "并非")):
                return "错"
            return "对"
        if "min" in qn and any(k in qn for k in ("最小", "极小")):
            if any(k in qn for k in ("不取", "不是", "并非")):
                return "错"
            return "对"
    # K2 谓词推理
    if "谓词逻辑" in qn and any(k in qn for k in ("量词", "个体", "谓词")) and not any(k in qn for k in ("不是", "不能", "无法", "不包括", "不包含")):
        return "对"
    if "全称量词" in qn and ("∀" in qn or "所有" in qn or "任意" in qn) and "存在" not in qn and not any(k in qn for k in ("不是", "并非", "不表示", "不包括")):
        return "对"
    if "存在量词" in qn and ("∃" in qn or "至少一个" in qn or "存在" in qn) and not any(k in qn for k in ("不是", "并非", "不表示", "不包括")):
        return "对"
    # K3 证据理论
    if "证据理论" in qn or "mass" in qn:
        if "空集" in qn:
            if re.search(r"(?:不为0(?!\d)|不是0(?!\d)|非0(?!\d)|大于0|正数)", qn):
                return "错"
            if re.search(r"(?<!不)(?:为|等于|=|是)0[1-9]", qn):
                return "错"
            if re.search(r"(?<!不)(?:为|等于|=|是)0(?![0-9])", qn):
                return "对"
        if ("bel" in qn or "信任函数" in qn) and ("pl" in qn or "似然函数" in qn):
            if re.search(r"(?:bel|信任函数).{0,16}(?:小于等于|不大于|≤|<=).{0,16}(?:pl|似然函数)", qn):
                return "对"
            if re.search(r"(?:pl|似然函数).{0,16}(?:小于等于|不大于|≤|<=).{0,16}(?:bel|信任函数)", qn):
                return "错"
            if re.search(r"(?:bel|信任函数).{0,16}(?:大于等于|大于|≥|>=).{0,16}(?:pl|似然函数)", qn):
                return "错"
            if re.search(r"(?:pl|似然函数).{0,16}(?:大于等于|大于|≥|>=).{0,16}(?:bel|信任函数)", qn):
                return "对"
    # K4 STRIPS / 状态空间规划
    if "strips" in qn and any(k in qn for k in ("前提", "效果")):
        if any(k in qn for k in ("不包括", "没有", "不包含", "不需要")):
            return "错"
        return "对"
    if "状态空间" in qn and "规划" in qn and any(k in qn for k in ("搜索", "动作", "状态")):
        if any(k in qn for k in ("不需要", "无需", "不用", "不能", "无法", "不包括")):
            return "错"
        return "对"
    # K5 ROC / AUC
    if "roc" in qn:
        if "横轴" in qn or "横坐标" in qn or "x轴" in qn:
            if any(k in qn for k in ("假正率", "fpr", "假阳性率")):
                return "错" if any(k in qn for k in ("不是", "错误", "不表示", "不代表", "并非", "不以", "不用", "未以", "并非以")) else "对"
            if any(k in qn for k in ("真正率", "tpr", "真阳性率")):
                return "对" if any(k in qn for k in ("不是", "不表示", "不代表", "并非", "不以", "不用", "未以", "并非以")) else "错"
        if "纵轴" in qn or "纵坐标" in qn or "y轴" in qn:
            if any(k in qn for k in ("真正率", "tpr", "真阳性率")):
                return "错" if any(k in qn for k in ("不是", "错误", "不表示", "不代表", "并非", "不以", "不用", "未以", "并非以")) else "对"
            if any(k in qn for k in ("假正率", "fpr", "假阳性率")):
                return "对" if any(k in qn for k in ("不是", "不表示", "不代表", "并非", "不以", "不用", "未以", "并非以")) else "错"
        if any(k in qn for k in ("左上角", "越靠近左上")):
            if any(k in qn for k in ("越差", "越不好", "越弱", "性能差", "性能不好", "远离", "右下", "左下", "越远", "不是", "并非", "不代表", "不表示")):
                return "错"
            return "对"
    if "auc" in qn:
        if any(k in qn for k in ("并非越大越好", "不是越大越好", "并非越接近1越好", "不是越接近1越好", "越大并非越好", "越大不是越好", "越大并非越优", "越大不是越优")):
            return "错"
        if any(k in qn for k in ("05", "0.5", "0．5")) and any(k in qn for k in ("完美", "最好", "性能最好")) and not any(k in qn for k in ("不是", "并非")):
            return "错"
        if any(k in qn for k in ("越大", "越接近1", "越接近 1")) and any(k in qn for k in ("越差", "越弱", "越不好", "性能越差")):
            return "错"
        if any(k in qn for k in ("越大", "越接近1", "越接近 1")) and any(k in qn for k in ("越好", "越优", "越强", "性能越好", "性能越强", "区分能力越强", "效果越好")) and not any(k in qn for k in ("越差", "越弱", "不好", "相反", "并非", "不是", "不代表", "不表示")):
            return "对"
        if "roc" in qn and "面积" in qn and any(k in qn for k in ("下", "曲线")):
            if any(k in qn for k in ("不是", "并非", "不等于", "不表示", "不代表")):
                return "错"
            return "对"
    # K6 多头注意力
    if "多头注意力" in qn:
        if any(k in qn for k in ("一次", "没有区别", "等价于单头", "不需要投影", "不能并行", "无法并行", "不能提高")) and not any(k in qn for k in ("一次并行", "可以一次", "能一次", "一次计算", "同时", "多个头")):
            return "错"
        if any(k in qn for k in ("子空间", "并行", "不同表示", "表达能力", "特征表示")) and not any(k in qn for k in ("没有", "不能", "无法", "不是", "并非", "不需要")):
            return "对"
    # K7 检测指标与机器人控制
    if "目标检测" in qn and any(k in qn for k in ("评价指标", "评估指标", "指标")) and any(k in qn for k in ("map", "iou", "精确率", "召回率", "平均精度")) and not any(k in qn for k in ("不是", "并非", "不包括", "不包含", "不能", "没有")):
        return "对"
    if "map" in qn and any(k in qn for k in ("平均精度", "均值")):
        if not any(k in qn for k in ("不是", "不表示", "不能", "并非", "不等于", "不意味着")):
            return "对"
    if "nms" in qn and any(k in qn for k in ("重复", "冗余", "抑制")):
        if any(k in qn for k in ("不用于", "不用", "不可", "不能用于", "并非", "不是", "不用于")):
            return "错"
        if not any(k in qn for k in ("不是", "不去除", "不抑制", "不能", "无法", "不会", "不需要")):
            return "对"
    if "pid" in qn:
        if any(k in qn for k in ("p表示积分", "p代表积分", "p是积分", "i表示比例", "i代表比例", "d表示比例", "d代表比例")):
            return "错"
        if any(k in qn for k in ("p表示比例", "p代表比例", "i表示积分", "i代表积分", "d表示微分", "d代表微分")):
            return "对"
        if any(k in qn for k in ("p表示", "p代表", "p是", "i表示", "i代表", "i是")) and "比例" not in qn and "积分" not in qn:
            return "错"
        if all(k in qn for k in ("比例", "积分", "微分")):
            return "对"
    if "开环控制" in qn:
        if any(k in qn for k in ("并非没有反馈", "不是没有反馈", "并非无反馈", "不是无反馈")):
            return "错"
        if any(k in qn for k in ("没有反馈", "无反馈", "不反馈")) and not any(k in qn for k in ("不是", "并非")):
            return "对"
        if "有反馈" in qn and not any(k in qn for k in ("没有反馈", "并非没有", "不是没有")):
            return "错"
    if "闭环控制" in qn or "反馈控制" in qn:
        if any(k in qn for k in ("并非没有反馈", "不是没有反馈", "并非无反馈", "不是无反馈")):
            return "对"
        if any(k in qn for k in ("没有反馈", "无反馈", "不反馈", "不依赖反馈", "不需要反馈", "无需反馈", "不必反馈", "不使用反馈", "不利用反馈", "不依靠反馈", "不基于反馈", "不用反馈", "不走反馈")):
            return "错"
        if any(k in qn for k in ("反馈", "偏差")) and not any(k in qn for k in ("不是", "并非")):
            return "对"
    # 机器学习 / 深度学习
    if "无监督学习" in qn and "标签" in qn:
        if any(k in qn for k in ("并非不需要标签", "不是不需要标签", "并非无需标签", "不是无需标签", "并非无标签", "不是无标签")):
            return "错"
        if any(k in qn for k in ("不需要标签", "无需标签", "不用标签", "不使用标签", "无标签", "没有标签", "不含标签", "不需要有标签", "无需有标签", "不需要人工标注", "无需人工标注", "不需要标注", "无需标注")):
            return "对"
        if any(k in qn for k in ("需要标签", "有标签", "使用有标签", "使用标签", "含有标签", "包含标签")):
            return "错"
    if _kw_in(qn, "监督学习") and "标签" in qn:
        if any(k in qn for k in ("并非不需要标签", "不是不需要标签", "并非无需标签", "不是无需标签")):
            return "对"
        if any(k in qn for k in ("不需要标签", "无需标签", "不用标签", "不使用标签", "没有标签", "无标签", "不含标签", "不一定需要标签", "不一定有标签", "未必需要标签", "未必有标签", "不是必须有标签", "不必有标签", "可有可无", "不需要有标签", "无需有标签", "不需要人工标注", "无需人工标注", "不需要标注", "无需标注")):
            return "错"
        return "对"
    if ("k-means" in qn or "k均值" in qn) and "标签" in qn:
        if any(k in qn for k in ("并非不需要标签", "不是不需要标签", "并非无需标签", "不是无需标签", "并非无需人工标注", "并非不需要人工标注")):
            return "错"
        if any(k in qn for k in ("不需要指定", "无需指定", "不用指定", "不需要给定", "不需要输入", "不必指定", "不用设定", "不需要事先", "无需事先")):
            return "错"
        if any(k in qn for k in ("不需要标签", "无需标签", "不用标签", "无标签", "无需人工标注", "不需要人工标注", "不需要有标签", "无需有标签", "不需要标注", "无需标注")):
            return "对"
        if any(k in qn for k in ("需要标签", "有标签", "使用标签")):
            return "错"
    if ("k-means" in qn or "k均值" in qn) and "无监督" in qn:
        if any(k in qn for k in ("不是无监督", "不属于无监督", "并非无监督", "并非属于无监督", "不是属于无监督", "并非是无监督", "不是无监督学习")):
            return "错"
        return "对"
    if ("k-means" in qn or "k均值" in qn) and _kw_in(qn, "监督学习"):
        if any(k in qn for k in ("不是", "不属于", "并非")):
            return "对"
        return "错"
    if "聚类" in qn and (_kw_in(qn, "监督学习") or "无监督学习" in qn):
        if any(k in qn for k in ("不属于监督学习", "不是监督学习", "不属于有监督", "不是有监督")):
            return "对"
        if "无监督学习" in qn and not any(k in qn for k in ("不是无监督", "不属于无监督", "非无监督", "不是无监督学习")):
            return "对"
        return "错"
    if ("k-means" in qn or "k均值" in qn) and any(k in qn for k in ("指定", "k值", "簇数", "k个簇")):
        if any(k in qn for k in ("不需要", "无需", "不用", "不必", "并非需要", "不是需要", "并非需要指定", "并非需要给定")):
            return "错"
        return "对"
    if "交叉验证" in qn and any(k in qn for k in ("评估", "选择", "泛化")):
        if any(k in qn for k in ("并非不能", "不是不能", "并不是不能")):
            return "对"
        if any(k in qn for k in ("不能", "无法", "不用于", "不可以", "不一定", "未必", "不用", "不需要", "不必要", "并非", "不是", "不适用")):
            return "错"
        return "对"
    if "bagging" in qn and "方差" in qn:
        if any(k in qn for k in ("不会增大", "不增大", "不会增加", "不增加")):
            return "对"
        if any(k in qn for k in ("并非", "不是")) and any(k in qn for k in ("降低", "减少", "减小")):
            return "错"
        if any(k in qn for k in ("不能降低", "无法降低", "不会降低", "不降低", "不能减少", "无法减少", "不会减少", "不减少", "不减小", "增大方差", "增加方差")):
            return "错"
        if any(k in qn for k in ("降低", "减少", "减小")):
            return "对"
    if "boosting" in qn and "偏差" in qn:
        if any(k in qn for k in ("不会增大", "不增大", "不会增加", "不增加")):
            return "对"
        if any(k in qn for k in ("并非", "不是")) and any(k in qn for k in ("降低", "减少", "减小")):
            return "错"
        if any(k in qn for k in ("不能降低", "无法降低", "不会降低", "不降低", "不能减少", "无法减少", "不会减少", "不减少", "不减小", "增大偏差", "增加偏差")):
            return "错"
        if any(k in qn for k in ("降低", "减少", "减小")):
            return "对"
    if "l2" in qn and "正则" in qn and "稀疏" in qn:
        if any(k in qn for k in ("不会产生稀疏", "不产生稀疏", "不能产生稀疏", "不会导致稀疏", "不稀疏", "不具有稀疏", "没有稀疏", "无稀疏", "不具备稀疏")):
            return "对"
        return "错"
    if "l1" in qn and "正则" in qn and "稀疏" in qn:
        if any(k in qn for k in ("不一定", "未必", "并非一定", "不是一定", "不保证", "不能保证", "不一定能")):
            return "对"
        if any(k in qn for k in ("一定", "必然", "必定", "保证能", "总能")):
            return "错"
        if any(k in qn for k in ("并非不具有稀疏", "不是不具有稀疏", "并非不稀疏", "不是不稀疏", "并非没有稀疏", "不是没有稀疏")):
            return "对"
        if any(k in qn for k in ("不稀疏", "不会产生稀疏", "不产生稀疏", "不能产生稀疏", "不会导致稀疏", "不能使", "不具有稀疏", "没有稀疏", "无稀疏", "不具备稀疏", "并非具有稀疏", "不是具有稀疏", "并非稀疏", "不是稀疏")):
            return "错"
        if any(k in qn for k in ("不会", "不能", "无法")):
            return "错"
        return "对"
    if "relu" in qn and "梯度消失" in qn:
        if any(k in qn for k in ("不能缓解", "无法缓解", "不能解决", "无法解决", "不会缓解", "不会解决", "不能避免", "无法避免")):
            return "错"
        if any(k in qn for k in ("导致梯度", "产生梯度", "引发梯度", "加剧梯度")) and not any(k in qn for k in ("不会", "不导致", "不产生", "不引发", "不加剧", "不能", "无法")):
            return "错"
        if any(k in qn for k in ("不会产生", "不会出现", "不会导致", "不产生", "不能导致", "无法导致", "缓解", "避免", "解决")):
            return "对"
        return None
    if "sigmoid" in qn and "梯度消失" in qn:
        if any(k in qn for k in ("并非", "不是", "不可能", "没有")):
            return "错"
        if any(k in qn for k in ("不会导致", "不会产生", "不会出现", "不能导致", "不能产生", "无法导致")):
            return "错"
        if any(k in qn for k in ("不能缓解", "无法缓解", "不会缓解", "不能解决", "无法解决", "不能避免", "无法避免")):
            return "对"
        if any(k in qn for k in ("缓解", "避免", "解决")):
            return "错"
        return "对"
    if "dropout" in qn and any(k in qn for k in ("测试", "推理")):
        if any(k in qn for k in ("并非随机", "不是随机", "并非丢弃", "不是丢弃", "并非进行", "不是进行")):
            return "对"
        if any(k in qn for k in ("不缩放", "不进行缩放", "不需要缩放", "不用缩放", "无需缩放", "不关闭", "不关闭dropout")):
            return "错"
        if any(k in qn for k in ("不丢弃", "不随机", "关闭", "缩放", "不进行", "不用")):
            return "对"
        if any(k in qn for k in ("随机丢弃", "丢弃", "仍然随机", "也随机", "继续随机")):
            return "错"
    if "池化" in qn and "可训练参数" in qn:
        if any(k in qn for k in ("并非没有", "不是没有", "并非无", "不是无", "并非无可训练", "不是无可训练")):
            return "错"
        if any(k in qn for k in ("没有", "无", "不含")):
            return "对"
        return "错"
    if ("cnn" in qn or "卷积神经网络" in qn) and any(k in qn for k in ("局部连接", "权值共享")):
        if any(k in qn for k in ("没有", "不具备", "不采用", "不具有", "不是", "并非")):
            return "错"
        return "对"
    if "lstm" in qn and "梯度消失" in qn:
        if any(k in qn for k in ("不能", "无法", "不会")) and any(k in qn for k in ("缓解", "解决", "避免", "抑制", "克服")):
            return "错"
        if any(k in qn for k in ("并非", "不是")) and any(k in qn for k in ("缓解", "解决", "避免", "抑制", "克服")):
            return "错"
        if any(k in qn for k in ("不能缓解", "无法缓解", "不会缓解", "不能解决", "无法解决", "不会解决", "不能避免", "无法避免")):
            return "错"
        if any(k in qn for k in ("导致梯度消失", "产生梯度消失", "加剧梯度消失")) and not any(k in qn for k in ("不会", "不导致", "不产生", "不加剧", "不能", "无法")):
            return "错"
        if any(k in qn for k in ("缓解", "解决", "避免", "抑制", "克服", "不会导致", "不会产生", "不会出现", "不产生", "不能导致", "无法导致")):
            return "对"
        return None
    if "adam" in qn:
        if any(k in qn for k in ("并非不能自适应", "不是不能自适应", "并非不能自动调整", "不是不能自动调整", "并非不能调整", "不是不能调整", "并非不能自动", "不是不能自动")):
            return "对"
        if any(k in qn for k in ("不是优化器", "不属于优化器", "并非优化器", "不是一种优化器", "不是自适应", "不属于自适应", "并非自适应", "不是一种自适应", "不能自适应", "不会自适应", "不能调整", "不能自动调整", "不能自动调整学习率")):
            return "错"
        if any(k in qn for k in ("不是随机梯度下降", "并非随机梯度下降", "不是只能用于分类", "不是只能做分类", "不只用于分类", "不只能用于分类", "不仅用于分类")):
            return "对"
        if any(k in qn for k in ("手动", "人工调整", "人为调整")) and any(k in qn for k in ("学习率", "调整", "调节")):
            return "对" if any(k in qn for k in ("不需要", "无需", "不用", "不必")) else "错"
        if "优化器" in qn and any(k in qn for k in ("是一种", "是一个", "属于", "是优化器")) and not any(k in qn for k in ("β", "参数", "学习率", "动量", "回归", "分类", "只能")):
            return "对"
    if "交叉熵" in qn and "回归" in qn and "分类" not in qn:
        if any(k in qn for k in ("并非不能用于回归", "不是不能用于回归", "并非不能用于", "并非不用于回归", "不是不用于回归")):
            return "错"
        if any(k in qn for k in ("不用于", "不是", "并非", "不能", "不适用")):
            return "对"
        return "错"
    if "交叉熵" in qn and "分类" in qn and "回归" not in qn:
        if any(k in qn for k in ("并非不能用于分类", "不是不能用于分类", "并非不能用于", "并非不用于分类", "不是不用于分类")):
            return "对"
        if any(k in qn for k in ("不用于", "不是", "并非", "不能", "不适用")):
            return "错"
        return "对"
    # 第8章混合智能：外骨骼核心组成判断
    if "外骨骼" in qn and all(k in qn for k in ("构造材料", "能量源", "控制", "驱动")):
        if any(k in qn for k in ("不包括", "不包含", "不是", "没有", "并非")):
            return "错"
        return "对"
    return None


def _local_blank(stem, qn):
    raw = str(stem or "")
    if "lstm" in qn and "门" in qn:
        gates = ("遗忘门", "输入门", "输出门")
        missing = [g for g in gates if g not in qn]
        if len(missing) == 1:
            return missing[0]
    if "无监督学习" in qn and re.search(r"(不需要|无需|不用|不使用)\s*[_＿]{2,}", raw):
        return "标签"
    if _kw_in(qn, "监督学习") and re.search(r"(需要|使用|采用)\s*[_＿]{2,}\s*[。.]?\s*$", raw):
        return "标签"
    if "深度优先搜索" in qn and not any(k in qn for k in ("不使用", "不采用", "不用", "不需要")) and re.search(r"深度优先搜索.{0,8}(?:采用|使用|用)\s*[_＿]+\s*(?:数据结构)?\s*(?:实现)?", raw):
        return "栈"
    if "广度优先搜索" in qn and not any(k in qn for k in ("不使用", "不采用", "不用", "不需要")) and re.search(r"广度优先搜索.{0,8}(?:采用|使用|用)\s*[_＿]+\s*(?:数据结构)?\s*(?:实现)?", raw):
        return "队列"
    if "专家系统" in qn and "知识库" in qn and "推理机" not in qn and re.search(r"专家系统.{0,10}(?:由|包括|包含).{0,10}知识库.{0,10}(?:和|与|及|、)\s*[_＿]+", raw):
        return "推理机"
    if "贝叶斯网络" in qn and not any(k in qn for k in ("不是", "并非", "不属于", "没有", "不能")) and "有向" not in qn and "无环" not in qn and re.search(r"[_＿]{2,}\s*图", str(stem or "")):
        return "有向无环"
    if "模糊集合" in qn and not any(k in qn for k in ("不是", "并非", "不称为", "不能")) and re.search(r"模糊集合.{0,24}(?:程度).{0,8}(?:称为|叫做|叫作|是)\s*[_＿]+", raw):
        return "隶属度"
    if "遗传算法" in qn and not any(k in qn for k in ("不包括", "不包含", "没有", "不是", "并非")) and "选择" in qn and "交叉" in qn and "变异" not in qn and re.search(r"遗传算法.{0,24}(?:选择|交叉).{0,12}(?:和|与|及|、)\s*[_＿]+", raw):
        return "变异"
    if "蚁群" in qn and not any(k in qn for k in ("不通过", "没有", "不是", "不能")) and re.search(r"蚁群.{0,12}(?:通过|利用|依靠)\s*[_＿]+\s*(?:进行|来)?信息传递", raw):
        return "信息素"
    if "位置编码" in qn and not any(k in qn for k in ("不需要", "无需", "不必", "不注入", "不提供", "无关")) and re.search(r"位置编码.{0,12}(?:注入|引入|提供)\s*[_＿]+\s*(?:位置)?信息", raw):
        return "顺序"
    if "最大池化" in qn and "平均池化" not in qn and "分别" not in qn and not any(k in qn for k in ("不是", "并非", "不能", "不取")) and re.search(r"最大池化.{0,12}(?:取|输出)\s*[_＿]+", raw):
        return "最大值"
    # K1 极小极大
    if any(k in qn for k in ("极大极小", "极小极大", "minimax")) and "复杂度" not in qn and not any(k in qn for k in ("不取", "不是", "并非")):
        if "max" in qn and re.search(r"max.{0,10}(?:取|选择|值).{0,8}[_＿]+", raw, re.I):
            return "最大值"
        if "min" in qn and re.search(r"min.{0,10}(?:取|选择|值).{0,8}[_＿]+", raw, re.I):
            return "最小值"
    # K2 谓词逻辑
    if "全称量词" in qn and not any(k in qn for k in ("不用", "不是", "并非", "不能")) and (re.search(r"全称量词.{0,12}[_＿]+\s*(?:表示|记作)", raw) or re.search(r"全称量词.{0,8}(?:符号|记作)(?:是|为)?\s*[_＿]+", raw)):
        return "∀"
    if "存在量词" in qn and not any(k in qn for k in ("不用", "不是", "并非", "不能")) and (re.search(r"存在量词.{0,12}[_＿]+\s*(?:表示|记作)", raw) or re.search(r"存在量词.{0,8}(?:符号|记作)(?:是|为)?\s*[_＿]+", raw)):
        return "∃"
    # K3 证据理论
    if "证据理论" in qn or "mass" in qn:
        if not any(k in qn for k in ("不记作", "不是", "并非")) and re.search(r"(?:信任函数|bel).{0,4}(?:记作|简记作?|符号是)\s*[_＿]+", raw, re.I):
            return "Bel"
        if not any(k in qn for k in ("不记作", "不是", "并非")) and re.search(r"(?:似然函数|pl).{0,4}(?:记作|简记作?|符号是)\s*[_＿]+", raw, re.I):
            return "Pl"
        if "mass" in qn and not any(k in qn for k in ("之和", "等于", "归一", "为1", "为0")):
            if (re.search(r"mass(?:函数)?\s*(?:是|称为|叫作|叫做)\s*[_＿]+", raw, re.I)
                    or re.search(r"[_＿]+\s*(?:称为|叫作|叫做)\s*(?:mass|基本概率分配)", raw, re.I)
                    or re.search(r"mass(?:函数)?(?:的)?(?:中文)?(?:名称|含义|全称)(?:是|为)\s*[_＿]+", raw, re.I)):
                return "基本概率分配"
    # K4 STRIPS
    if "strips" in qn and any(k in qn for k in ("前提", "效果", "三要素", "组成")):
        if re.search(r"[_＿]{2,}\s*(和|与|及)\s*效果", raw):
            return "前提条件"
        if re.search(r"前提条件?\s*(和|与|及)\s*[_＿]{2,}", raw):
            return "效果"
        if re.search(r"由\s*[_＿]{2,}\s*组成", raw):
            return "前提条件和效果"
        if any(k in qn for k in ("三要素", "组成", "包括")) and not re.search(r"[_＿]{2,}", raw):
            return "前提条件和效果"
    # K5 ROC / AUC
    if "roc" in qn:
        _xm = re.search(r"[_＿]{2,}", raw)
        _before = raw[:_xm.start()] if _xm else raw
        _lx = max(_before.rfind(k) for k in ("横轴", "横坐标", "x轴"))
        _ly = max(_before.rfind(k) for k in ("纵轴", "纵坐标", "y轴"))
        if "分别" in qn and _lx >= 0 and _ly >= 0:
            return None
        if _lx >= 0 or _ly >= 0:
            if _ly > _lx:
                return "真正率"
            if _lx >= 0:
                return "假正率"
        if any(k in qn for k in ("横轴", "横坐标", "x轴")):
            return "假正率"
        if any(k in qn for k in ("纵轴", "纵坐标", "y轴")):
            return "真正率"
    if "auc" in qn and not any(k in qn for k in ("不等于", "不是", "并非")):
        if re.search(r"auc.{0,6}(?:为|等于|取|=)?\s*0?\.?5\s*(?:时)?(?:表示|说明|相当于|意味着)\s*[_＿]+", raw, re.I):
            return "随机猜测"
        if re.search(r"auc.{0,6}(?:等于|为|取|=)?\s*[_＿]+\s*(?:时)?(?:表示|说明|相当于|意味着)\s*随机猜测", raw, re.I):
            return "0.5"
        if re.search(r"auc.{0,6}(?:的)?(?:含义|定义|全称)(?:是|为)?\s*[_＿]+", raw, re.I):
            return "ROC曲线下面积"
        if re.search(r"auc.{0,4}等于\s*[_＿]+", raw, re.I) and not any(k in qn for k in ("表示", "说明", "意味着", "相当于", "随机猜测")):
            return "ROC曲线下面积"
    # K6 多头注意力
    if "多头注意力" in qn and not any(k in qn for k in ("不是", "并非", "不能")):
        if re.search(r"(?:每个头|单头).{0,6}维度.{0,4}(?:为|是)\s*[_＿]+", raw):
            return "d_model/h"
        if "拼接" not in qn and any(k in qn for k in ("多个", "不同", "若干")) and re.search(r"(?:投影|映射|学习|形成|构成)(?:到|为|成)?(?:多个|不同|不同的|若干个|的)*\s*[_＿]+", raw):
            return "子空间"
    # K7 检测指标与机器人控制
    if "map" in qn and re.search(r"map.{0,8}(?:中文)?(?:全称|含义|称为)(?:是|为)?\s*[_＿]+", raw, re.I):
        return "平均精度均值"
    if "nms" in qn:
        if re.search(r"nms.{0,8}(?:的)?(?:作用|目的|功能)(?:是|为)?\s*[_＿]+", raw, re.I):
            return "去除重复检测框"
        if re.search(r"nms.{0,8}(?:的)?(?:全称|中文含义|中文名称|含义)(?:是|为)?\s*[_＿]+", raw, re.I):
            return "非极大值抑制"
    if "pid" in qn:
        _pm = re.search(r"[_＿]{2,}", raw)
        if _pm:
            _hits = list(re.finditer(r"(?<![a-z])([pid])\s*(?:表示|代表|指|是|为)", raw[:_pm.start()].lower()))
            if _hits:
                return {"p": "比例", "i": "积分", "d": "微分"}[_hits[-1].group(1)]
        if any(k in qn for k in ("i表示", "i代表", "i指", "i是", "i为")):
            return "积分"
        if any(k in qn for k in ("d表示", "d代表", "d指", "d是", "d为")):
            return "微分"
        if any(k in qn for k in ("p表示", "p代表", "p指", "p是", "p为")):
            return "比例"
        parts = ("比例", "积分", "微分")
        missing = [p for p in parts if p not in qn]
        if len(missing) == 1:
            return missing[0]
    # 机器学习 / 深度学习
    if "无监督学习" in qn and re.search(r"(属于|是一种|是)\s*[_＿]{2,}\s*学习", raw):
        return "无监督"
    if _kw_in(qn, "监督学习") and re.search(r"(属于|是一种|是)\s*[_＿]{2,}\s*学习", raw):
        return "监督"
    if "无监督学习" in qn and re.search(r"(?:通常|一般)?(?:使用|利用|输入|基于)\s*[_＿]+\s*的?数据", raw):
        return "无标签"
    if _kw_in(qn, "监督学习") and re.search(r"(?:通常|一般)?(?:使用|利用|输入|基于)\s*[_＿]+\s*的?数据", raw):
        return "有标签"
    if ("k-means" in qn or "k均值" in qn) and not any(k in qn for k in ("不是", "并非", "不属于")) and re.search(r"(?:k-means|k均值).{0,8}(?:属于|是一种|是)\s*[_＿]+\s*学习", raw, re.I):
        return "无监督"
    if "l1" in qn and "正则" in qn and not any(k in qn for k in ("不会", "不能", "无法", "不产生")) and re.search(r"l1.{0,10}正则.{0,8}(?:产生|得到|导致|获得)\s*[_＿]+\s*解?", raw, re.I):
        return "稀疏"
    if "bagging" in qn and re.search(r"bagging.{0,8}(?:主要)?降低\s*[_＿]+", raw, re.I):
        return "方差"
    if "boosting" in qn and re.search(r"boosting.{0,8}(?:主要)?降低\s*[_＿]+", raw, re.I):
        return "偏差"
    if "relu" in qn:
        _rm = re.search(r"[_＿]{2,}", raw)
        _rprefix = raw[:_rm.start()] if _rm else raw
        _deriv = any(k in _rprefix for k in ("导数", "斜率", "梯度"))
        _ppos = max((_rprefix.rfind(k) for k in ("大于0", "大于零", ">0", "正数", "为正")), default=-1)
        _pneg = max((_rprefix.rfind(k) for k in ("小于0", "小于零", "<0", "负数", "为负")), default=-1)
        if _ppos >= 0 or _pneg >= 0:
            if _pneg > _ppos:
                return "0"
            return "1" if _deriv else "x"
        if any(k in qn for k in ("定义", "表达式", "公式")) and "表示" not in qn and re.search(r"relu.{0,10}(?:定义|表达式|公式)(?:为|是|为：)?\s*[_＿]+", raw, re.I):
            return "max(0,x)"
    if "dropout" in qn and re.search(r"dropout.{0,12}(?:用于|用来|作用是|目的是|可以)?防止\s*[_＿]+", raw, re.I):
        return "过拟合"
    if "卷积" in qn and "池化" not in qn and re.search(r"卷积.{0,12}(?:减少|降低)\s*[_＿]+", raw):
        return "参数"
    if "adam" in qn and re.search(r"adam(?:优化器)?(?:算法)?\s*(?:是|属于|称为|叫做)(?:一种|一个|一类)?\s*[_＿]{2,}", raw, re.I):
        return "优化器"
    return None


def local_answer(stem, options, kind):
    """K1–K7 本地确定性概念规则入口。kind ∈ judge/multi/single/blank；认不准返回 None。"""
    kind = kind if kind in ("judge", "multi", "single", "blank") else "single"
    qn = _norm(stem).replace("非监督学习", "无监督学习")
    if kind == "judge":
        _dn = re.search(r"(?:并非|并不是|不是)(?:不是|不|没有|无|不能|不会|无法|不可以)", qn)
        if _dn:
            _dres = _local_judge(qn[:_dn.start()] + qn[_dn.end():])
            if _dres in ("对", "错"):
                return _dres
        _res = _local_judge(qn)
        if _res in ("对", "错"):
            _m = re.search(r"(?:该说法|这种说法|这一说法|上述说法|以上说法|此说法|这个说法|该表述|这种表述|上述表述|该判断|这一判断|该观点|这种观点|该结论|此结论)(是错误的|不正确|不对|有误|错误|是正确的|正确|对的)$", qn)
            if _m:
                _base = _local_judge(qn[:_m.start()])
                if _base in ("对", "错"):
                    return ("错" if _base == "对" else "对") if _m.group(1) in ("是错误的", "不正确", "不对", "有误", "错误") else _base
        return _res
    if kind == "multi":
        return _local_multi(qn, options)
    if kind == "single":
        return _local_single(qn, options)
    return _local_blank(stem, qn)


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
    if "图像分割" in qn and not any(k in qn for k in ("不属于", "不是", "不包括", "不包含", "不能", "错误", "不正确")):
        hit = ""
        for kw in ("边缘", "阈值", "区域"):
            got = _find_letter(options, kw)
            if got:
                hit += got
        if len(set(hit)) >= 2:
            return "".join(sorted(set(hit)))
    if (("服务机器人" in qn or "服务机器" in qn)
            and ("应用方向" in qn or "划分" in qn)
            and not any(k in qn for k in ("不属于", "不是", "不包括", "不包含", "不能", "错误", "不正确"))):
        hit = ""
        for opt in options or []:
            on = _norm(opt)
            if "专业服务" in on or "个人与家庭" in on or "个人和家庭" in on:
                hit += chr(65 + (options.index(opt)))
        if len(set(hit)) >= 2:
            return "".join(sorted(set(hit)))
    if ("智能问答" in qn and ("按领域" in qn or "可划分" in qn)
            and not any(k in qn for k in ("不属于", "不是", "不包括", "不包含", "不能", "错误", "不正确")) and len(options or []) >= 3):
        kinds = [("开放" in _norm(o)) or ("特定" in _norm(o)) or ("常用问题" in _norm(o))
                 or ("常见问题" in _norm(o)) for o in options or []]
        if sum(kinds) >= 2:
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