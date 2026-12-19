export const screenplay = {
  "script.skillDescription":
    "预览带出处的文字分镜，核对分镜表和声音清单，改编或审阅剧本。",
  "script.mode": "剧本",
  "script.scenes": "{count} 场",
  "script.cast": "{count} 位角色",
  "script.lines": "{count} 句对白",
  "script.time": "对白约 {seconds} 秒",
  "script.estimate": "按每秒 3.5 个汉字或 2.5 个英文单词估算，不含停顿和动作。",
  "script.outline": "分场目录",
  "script.characters": "按角色筛选",
  "script.notes": "开篇与设定",
  "script.edit": "编辑本场",
  "script.add": "添加一场",
  "script.empty": "从一段文字开始写剧本",
  "script.help":
    "让助手把故事改写成分场剧本，或添加第一场自己写。已有文字会保留在场景前。",
  "script.template":
    "## 场{number} 日 内 地点\n出场：角色名\n△ 动作\n角色名：对白",
  "script.example":
    "## 场{number} 夜 内 车站候车厅\n出场：林夏、陈舟\n△ 林夏把最后一张车票推过桌面。\n陈舟（轻声）：那你呢？",
  "script.assistant": "剧本助手",
  "script.assistantHint": "在对话中选择剧本任务，发送前可以修改要求。",
  "script.missing": "未列入出场名单的说话人有 {names}",
  "script.noCast": "这场还没有出场名单",
  "script.adapt": "改成剧本",
  "script.review": "审稿",
  "script.versionChanged": "正文已修改，草稿仍引用旧版。要换成最新保存的版本吗？",
  "script.updateReference": "更新引用并继续",
  "script.adaptPrompt":
    "请把引用的文本改写成可拍摄的分场剧本，保留情节、人物关系和原有对白。用 Markdown，每场以“## 场1 夜 内 地点”这样的场头开头，依次写“出场：人物”、“△ 动作”、“角色（语气）：对白”。先核对引用版本，再将新版本写回这个文本节点。若正文已变或节点被锁定，请停止并说明。只处理文字。",
  "script.reviewPrompt":
    "请按场次审阅引用的剧本，检查人物动机、对白节奏、出场名单、道具和时空连续性。引用具体原句并给出修改建议。只在对话里回复，不修改工程。",
} as const;

export const sceneHeading =
  /^##[ \t]+((场(?:景)?\s*)(\d{1,6})(?=[\s.:：·-]|$).*)$/iu;
export const castLine = /^(?:出场(?:人物)?|角色)\s*[:：]\s*(.*)$/iu;
export const sourceDelivery = /\s*[(（](?:画外音|画外|扩音器)[）)]$/u;
export const soundSource =
  /^(?:(?:车站|站台|地铁|机场|列车|车厢|公共|站内|校园|商场|应急)?广播(?:声|音|系统|通知)?|自动报站(?:声)?|(?:系统|电子|语音|手机)?提示音|系统提示|音效|环境音|背景音乐|警报声|铃声|汽笛声)$/u;
