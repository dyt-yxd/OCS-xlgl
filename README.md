# OCS 小管家 · 本地多模型答题引擎

本地优先的**多模型答题辅助服务**。它把一道题分给六个通道依次尝试——本地规则守卫、本地计算引擎、本地题库、免费题库服务、双模型一致仲裁、最后一层模型保险——谁先给出可信答案就用谁，全程只在本机 `127.0.0.1` 上跑。

对外是一个兼容 OpenAI Chat Completions 形态的本地接口：任何能把题干 POST 过来的客户端、插件或自建前端都能接，`examples/` 里给了一份可直接改用的接入配置。**它只返回答案串，不代提交、不转发账号，也不做任何页面操作。**

![控制台](docs/images/console.png)

## 设计取向

不是"调用一下就返回"的简单转发，重点在**什么时候不该相信模型的答案**：

- **六层降级**：本地能算的一律本地算（0.01 秒级），本地算不了才联网，联网后两个模型答案不一致就交给第三方仲裁，仍然分歧就明确返回空串而不是瞎填。
- **空串优先于错答案**：答不上来时返回空字符串，让平台走"未搜索到"分支。填一个错误答案比留空更糟——错误会被当真答案写进答题框。
- **指纹尺子**：1964 道已核实题目压缩成约 270 KB 的指纹表随包发行。命中就直接给答案，不联网、不花钱。
- **只监听回环地址**：`bind 127.0.0.1`，同网段的其他机器访问不到，`/shutdown` 还要校验来源必须是本机。

## 界面

四个只读页面共用一份数据源，都不写任何文件。顶部那张是控制台：实时答题流水、来源构成、双厂商余额。错题本页（`/wrongbook`）汇总系统未答出的题，也是只读。

展示页把设计取向画成一张图：

![展示页](docs/images/showcase.png)

3D 沙盘是同一套模块的空间化表达，可拖拽、可拆解，所有几何体由代码生成，不依赖外部模型文件：

![3D 沙盘](docs/images/scene3d.png)

## 快速开始

需要 Python 3.8+。

### 方式一：图形入口（推荐）

仓库根目录有两个独立入口，双击即可，全程不用敲命令：

- **`启动小管家.bat` / `启动小管家.command`**：直接打开控制台，后台依次拉起免费题库（8060）、主服务（8765）、网页控制台（8770），全部就绪后自动用浏览器打开 `http://127.0.0.1:8770/`；已在运行的环节不会重复启动，全程不进安装向导。
- **`安装向导.bat` / `安装向导.command`**：单独跑安装向导，强制从第一页开始，用于首次安装或重新配置。默认是本地 Web 向导（深蓝主题）：Windows 优先用 Edge 独立窗口打开，找不到 Edge 退回系统浏览器；打不开会自动回退旧 tkinter 界面，也可用 `python install_wizard.py --tk` 强制旧界面。macOS 首次被拦就去「系统设置 → 隐私与安全性」点「仍要打开」。

向导里两个模式：

- **联网增强**：填智谱 Key，启用双模型仲裁与最后保险。
- **本地模式**：不填 Key、不联网，只启用本地规则、本地计算引擎和指纹尺子，零成本。DeepSeek、言溪在「高级」页：未配置时留空即可跳过；已配置时留空表示保持现有值，要关闭请点「移除」。

> 源码仓库不内置 tikuAdapter 可执行文件与任何 Key，向导会自动把免费题库判为不可用，不影响其余流程。

### 方式二：命令行

```bash
git clone https://github.com/dyt-yxd/OCS-xlgl.git
cd OCS-xlgl/src
pip install -r requirements.txt

# 填入智谱 API Key（免费额度足够日常用）
echo "你的Key" > zhipu_key.txt

python smart_relay.py
```

启动后监听 `http://127.0.0.1:8765`，`GET /status` 可确认身份。

网页控制台是**独立进程**，单独监听 `http://127.0.0.1:8770/`（控制台 / 展示页 / 3D 沙盘 / 错题本四个只读页面）。上面两个图形入口会把它一起拉起来；用命令行方式时想单独起控制台：

```bash
cd src/panel && python panel_server.py   # 打开 http://127.0.0.1:8770
```

要接自己的前端或插件，把 `examples/ocs_relay_config.json` 里的地址与题型字段对齐后直接用。

### 第一次使用：两个凭证文件放在哪

小管家只从两个位置找凭证，按顺序找，找到第一个就用：**先 `src/` 目录，再仓库根目录**（也就是和本 README、`启动小管家.bat` 同一层）。源码里对应的就是 `credentials.py` 的 `find_cred()`，没有别的搜索路径，环境变量也不参与。

| 文件名 | 用途 | 是否必需 |
| --- | --- | --- |
| `zhipu_key.txt` | 智谱 API Key，双模型仲裁与最后保险靠它 | 可选：不填就进本地模式 |
| `yanxi_token.txt` | 言溪仲裁 token，两模型分歧时的第三方 | 可选：不填则该来源跳过 |

两个文件都只做一件事：把密钥原文粘进去，**纯文本、单行、不加引号、不要写成 `key=xxx`**。可以带 BOM（记事本默认保存的那种），读取时会自动去掉；首尾空白和空行也会被清掉。文件内容是空的等于没配。

放好之后重启服务即可，启动日志会直接告诉你当前是哪一档：

- `【本地模式】没有找到 zhipu_key.txt 或内容为空` —— 只跑本地规则、计算引擎和指纹尺子，不联网。
- `言溪 token： 未配置` —— 言溪这一路没启用，分歧时退回 FlashX。

这两个文件名都写在 `.gitignore` 里，不会被提交；仓库里也不会放任何示例密钥文件，请不要把带真实 Key 的同名文件放进版本库。

凭证文件也支持 Windows DPAPI 加密（首行标记 `OCSDPAPI1`，正文 base64 密文），读取侧自动识别密文、兼容明文（明文只提示一行「建议迁移」）。手动迁移：`py -3.11 src\credentials.py --migrate`；非 Windows 平台会明确提示跳过，不会崩溃或改写文件。

安装向导「高级」页不回显 DeepSeek / 言溪凭证明文：`GET /api/advanced` 只返回是否已配置与掩码（长度 ≥12 时常量首 6 + `****` + 末 4，不足 12 位只给 `****`），输入框保持为空；留空 = 保持原文件不变，输入新值 = 覆盖，点「移除」并二次确认才清空。Web 与 `--tk` 旧界面语义一致，旧客户端传来的空字符串也按「不修改」处理。

## 目录结构

```
install_wizard.py    图形向导与控制台（十屏，仅用 Python 标准库，--console/--wizard 区分入口）
wizard_server.py     本地 Web 向导服务（只听 127.0.0.1 随机端口，/api 需一次性 token）
向导界面/            Web 向导前端（原生 HTML/CSS/JS，无 CDN）
启动小管家.bat        Windows 双击直接进控制台并自动拉起服务
启动小管家.command    macOS 同上
安装向导.bat        Windows 双击单独跑安装向导（强制第一页）
安装向导.command    macOS 同上
src/                 核心服务
  smart_relay.py     主服务：HTTP 入口、六层调度、提示词拼装
  uni_engine.py      大学课程本地计算引擎（数学/数据结构/概率/网络等）
  eng_guard.py       英语题型规则守卫
  answer_memory.py   作答记忆与题干清洗
  arith_eval.py      纯算术求值
  rules_newgen.py    规则表（外置配置 + 生成）
  image_formula.py   公式图片还原（可选 Pillow）
  _尺子.json         1964 条题目的指纹索引
  panel/             四个只读页面：控制台 / 展示页 / 3D 沙盘 / 错题本
    wrongbook.html   错题本页（/wrongbook）
    lib/             three.js 与后处理着色器（MIT，随仓库分发）
examples/            平台配置样例
docs/                设计与实测记录（约 3000 行，含每一轮踩坑与修复）
tools/build_ruler.py 从完整题库重建指纹尺子
测试/单元测试/test_wizard_server.py  Web 向导安全门/API/掩码单测（pytest，不写真实凭证）
```

## 实测数据

- 离线回归 2,015 道题：本地通道接走 1,141 道，**0 错**；其余交模型
- 408 真题探针 70 道，正确率 **58.6%**——这是模型本身的知识水位，不是脚本问题
- 英语题型守卫 v2：66 题实测 98.5%（65/66），守卫覆盖 40/66，覆盖内 40/40 全对
- 单题耗时（300 题实测，中位 0.02 秒 / 均值 0.56 秒 / p95 4.3 秒）；纯模型路径的英文阅读题中位 3.0 秒、p95 9.5 秒

上面这些数字都是本机实测；公开仓的 CI 只跑语法与静态检查（ruff check）。依赖题库与本地记忆库的单元测试在私密开发仓；公开仓只保留不依赖题库/记忆库的 Web 向导单测 `测试/单元测试/test_wizard_server.py`（pytest，全部用临时目录与假 Key）。

## 本地题库源 local_bank

`local_bank` 是跑在主服务进程内的**只读本地题库源**（`kind=local`），数据来自随仓库携带的 `src/bank_ruler.json`（1,964 条指纹题库），不联网、不需要密钥、不依赖 8060 本地题库服务。题干与选项按现有归一化口径精确匹配，选项乱序、全半角/标点差异不影响命中；同题干多选项集的歧义题保守不答。

- **默认开启**，在 `src/providers_config.json` 里排在 `tiku` 之前；`answer_memory` 人工记忆仍保持最高优先级。
- **怎么关**：把 `src/providers_config.json` 中 `local_bank` 的 `enabled` 改为 `false`；或设环境变量 `OCS_LOCAL_BANK=0` 应急关闭（不改配置文件）。关闭后链路与该源接入前逐项一致，自动回退到 tiku/模型。
- **只读不写**：命中只返回答案，不写记忆库、不改 `verify`、不进错题本；它与尺子同源，因此不充当“独立第二票”去和尺子互证。

错题本「订正答案」默认只改错题本、不写记忆库（防误点）。如需写回，在 `src/wrongbook_config.json` 写 `{"memory_feedback": true}` 或设环境变量 `OCS_WB_MEMORY_FEEDBACK=1`；打开后走 `answer_memory.human_correct`（verify=人工判系统对），10 秒内撤销会同步回退记忆库。

## 可选：把告警推到邮箱

不使用通知就跳过这节，程序行为完全不变。

在 `src/notify_config.json` 里写（这个文件不进库）：

```json
{
  "url": "mailto://账号:授权码@127.0.0.1:25/?to=收件人@example.com&mode=insecure&from=发件人@example.com",
  "triggers": {"pool_exhausted": true, "breaker_open": true, "balance_low": true, "batch_done": true},
  "balance_threshold": 10,
  "dedup_sec": 600,
  "timeout": 10
}
```

`url` 用 apprise 的写法，三处最容易漏：主机后面那个 `/` 路径段、`?to=` 收件人、`&from=` 发件人。缺任何一处 apprise 直接拒收。QQ 邮箱必须带 `from=`，且要等于登录的 QQ 邮箱，如 `mailtos://QQ号:授权码@smtp.qq.com?to=QQ号@qq.com&from=QQ号%40qq.com`（`@` 写成 `%40`）；漏了会被 QQ 的 SMTP 拒并报 `501 Mail from address must be same as authorization user`。

**填错了不会报错，只会静默失败**——程序照常答题，邮件一封不发，原因只落在日志里，两种样子：

- 格式不对（最常见是漏掉 `&from=`）：`[通知] ERROR 通知 URL 不被 apprise 接受（格式或凭据问题）: …`
- 格式过了但没发出去（地址通、认证错、被 SMTP 拒）：`[通知] WARNING 发送失败（不影响主链路） balance_low`——这条不会告诉你为什么。

余额提醒只在「正常 → 低于阈值」跨越时发一次，状态存在 `src/notify_state.json`，重启不重复发；余额回到阈值以上自动复位；改了通知配置会重新提醒一次。想立刻重收一封，删掉 `notify_state.json` 再启动。

测试与 git 钩子不要发真信：设环境变量 `OCS_NOTIFY_DISABLE=1` 后，`notify()` 入口直接返回 `False`（计入 skipped，只记一条 debug 日志），不碰 SMTP 也不改 `notify_state.json`；不设该变量时行为不变。`py -3.11 src/notify.py --test --sync` 同理，设了变量会输出「已禁用（OCS_NOTIFY_DISABLE），未发送」而不是「发送成功」。

## 已知限制

- 需要自己申请模型 Key，不内置任何额度
- 本地题库服务（tikuAdapter）是可选的，不装只是少一个免费源
- 遇到需要长链条推理的题目（如 408 里的拥塞控制计算）会答错，这是当前模型能力的边界
- 只在 Windows 与 macOS 上验证过，Linux 未测

## 免责声明

本项目用于**学习与研究**：多模型一致性校验、本地计算引擎、规则与指纹匹配的工程实现。

使用者应自行遵守所在学校、平台的服务条款与学术规范。作者不对使用本项目产生的任何后果负责，也不提供任何形式的答题正确性担保。

## License

MIT，见 [LICENSE](LICENSE)。
