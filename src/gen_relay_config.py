# -*- coding: utf-8 -*-
import json, os

base = os.path.dirname(os.path.abspath(__file__))

MSG_HANDLER = r"""return (env)=>{
  let c='你是一名严谨的大学答题助手，只输出答案，不要任何解释、前缀或序号。\n';
  if(env.type==='single'){c+='这是【单选题】，只有一个正确选项。\n';}
  else if(env.type==='multiple'){c+='这是【多选题】，正确选项有2个或更多。请逐个判断每个选项，凡符合题意的都要选，切勿遗漏，也不要选无关选项。\n';}
  else if(env.type==='judgement'){c+='这是【判断题】。\n';}
  else if(env.type==='completion'){c+='这是【填空题】。请按空格顺序作答；若有多个空格，为每个空格分别给出答案，相邻答案之间用 # 分隔（示例：张三#李四#王五），只写答案内容。\n';}
  c+='题目：'+env.title;
  if(env.options){c+='\n选项：\n'+env.options;}
  if(env.type==='single'){c+='\n只输出正确选项的一个字母，如 A。';}
  else if(env.type==='multiple'){c+='\n只输出全部正确选项的字母并直接连写，如 ABC。';}
  else if(env.type==='judgement'){c+='\n只输出 对 或 错。';}
  else if(env.type==='completion'){c+='\n只输出答案，多个空用 # 分隔。';}
  else{c+='\n请直接给出答案。';}
  return [{role:'user',content:c}];
}"""

TOP_HANDLER = r"""return (res)=>{const a=res.choices&&res.choices[0]&&res.choices[0].message&&res.choices[0].message.content;return a?[undefined,String(a).trim()]:undefined;}"""

wrapper = {
    "name": "本地智能小管家",
    "homepage": "http://127.0.0.1:8765",
    "url": "http://127.0.0.1:8765/chat/completions",
    "method": "post",
    "type": "GM_xmlhttpRequest",
    "contentType": "json",
    "headers": {"Content-Type": "application/json"},
    "data": {
        "model": {"handler": "return (env)=>env.type"},
        "messages": {"handler": MSG_HANDLER}
    },
    "handler": TOP_HANDLER
}

out = os.path.join(base, "ocs_relay_config.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump([wrapper], f, ensure_ascii=False, separators=(",", ":"))

print("written", out, os.path.getsize(out))
with open(out, "r", encoding="utf-8") as f:
    reloaded = json.load(f)
print("wrappers:", len(reloaded), reloaded[0]["name"], reloaded[0]["url"])
