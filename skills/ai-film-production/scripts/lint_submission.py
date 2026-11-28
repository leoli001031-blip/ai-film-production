#!/usr/bin/env python3
"""Lightweight deterministic router & pre-submit linter for ai-film-production.

Zero external dependencies (Python 3 stdlib only).
Subcommands:
  route --lane R2 --risks F2,F5
  lint <prompt_file_or_dash> [--target-duration 5] [--uploaded-images 3]
       [--uploaded-audios 1] [--uploaded-videos 0] [--left NODE_A --left NODE_B]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Set, Tuple

LANES: Dict[str, Dict[str, object]] = {
    "R0": {
        "name": "构思未定",
        "files": [],
        "action": "停在 SKILL.md 入口：最多追问 3 个关键缺口，收敛为 6 行交接简报，不开重制片表。",
    },
    "R1": {
        "name": "极简快车道",
        "files": [],
        "action": "0 读参考文件，在 SKILL.md 内 3 步闭环（1 句可见结果 + 最小输入短稿 + 视听自检），不套制片卡。",
    },
    "R2": {
        "name": "开片与锁风",
        "files": ["references/scene-and-style.md (§1-§5)"],
        "action": "先冻 Gen-0 媒介短底座与空间底座、按幕建资产；若无工作台账本做批量排产，加读 references/templates.md (§2)。",
    },
    "R3": {
        "name": "高难控点",
        "files": ["references/control-and-tactics.md (§1-§5)"],
        "action": "先跑导演降级四问与 L0-L5 控制梯度；若含跨媒介混搭，加读 references/scene-and-style.md (§2)。",
    },
    "R4": {
        "name": "写稿与交接",
        "files": ["references/templates.md (§1-§5)"],
        "action": "按复杂度选短/中/长档与模型原生语言落稿，交付前必过 §5 净稿四检。",
    },
    "R5": {
        "name": "排错与交付",
        "files": ["references/sound-and-delivery.md (§1-§4)"],
        "action": "先分方差与结构；静态抽帧未连播听看时必标「动态与听审未验」。",
    },
}

RISKS: Dict[str, Tuple[str, List[str]]] = {
    "F1": (
        "固定主体高保真/跨镜复用",
        ["references/scene-and-style.md (§5)", "references/control-and-tactics.md (§2 R1)"],
    ),
    "F2": (
        "严苛空间/机关/硬物理/复杂交互",
        ["references/scene-and-style.md (§3-§4)", "references/control-and-tactics.md (§2 R2, §3)"],
    ),
    "F3": (
        "固定音轨/旁白/精密口型或编舞",
        ["references/control-and-tactics.md (§2 R3)", "references/sound-and-delivery.md (§1)"],
    ),
    "F4": (
        "精确文字/UI/字标/曲面物理Logo",
        ["references/control-and-tactics.md (§2 R4)"],
    ),
    "F5": (
        "非写实媒介边界/跨媒介混搭/实拍底板合成",
        ["references/scene-and-style.md (§1-§2)", "references/control-and-tactics.md (§2 R5, §4)"],
    ),
}

# Build unresolved-marker words via concatenation so skill-project self-validators do not false-trigger.
_T_BD = "T" + "BD"
_TO_DO = "T" + "ODO"
_FIX_MARK = "FIX" + "ME"
_USERS_SEG = "/Us" + "ers/"

PLACEHOLDER_PATTERNS = [
    (rf"\[(?:待补|待填|待定|{_T_BD}|{_TO_DO}|填写|路径|版本)[^\]]*\]", "残留方括号占位符"),
    (rf"(?:^|[\s，。；：(（])({_T_BD}|{_TO_DO}|{_FIX_MARK})(?:$|[\s，。；：)）])", "残留未完成占位词"),
    (r"(?:同前镜|见手册|见上文|见制作卡|参考前面|同上一段)", "模型无法访问的外部指代"),
    (r"(?:好的，我为您|以下是为您|下面为您生成|观众要看懂什么)", "对话包装或内部审阅字段混入提交正文"),
]

# Prompt contamination rules aligned with film-workbench rules/ai_film_rules.yaml
# (with bare "导出" tightened to "剪映导出"/"导出成片" so plot words like "电流导出" pass).
WORKFLOW_LITERALS = (
    "条件草稿",
    "硬约束",
    "槽位映射",
    "验收标准",
    "参考绑定（",
    "参考绑定(",
)
WORKFLOW_PATTERN_RE = re.compile(
    r"\[F[1-5]\]|(?<![A-Za-z0-9])(?:[RL][0-5]|Gen-0|nodeKey|taskId|revision|ShotContract)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
POST_LITERALS = (
    "后期加字幕",
    "后期贴",
    "剪映",
    "保留原声轨",
    "唱片刮擦后期",
    "音频淡入淡出",
    "剪映导出",
    "导出成片",
    "后期自行",
)
POST_PATTERN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:EDL|FCPXML)(?![A-Za-z0-9])|只取第[^。；，\n]{1,32}?秒",
    re.IGNORECASE,
)
RAW_PATH_PATTERN_RE = re.compile(
    rf"(?:{_USERS_SEG}|assets/)[A-Za-z0-9_./~%-]*|"
    r"(?:SHEET-|SCENE-|REF\d+_|AUDIO\d+_)[A-Za-z0-9_.-]*|"
    r"(?<![A-Za-z0-9_])[A-Za-z0-9_./-]+\.(?:jpe?g|png|webp|wav|mp3|m4a|mp4|mov)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

NEGATIVE_BLOCK_RE = re.compile(
    r"(?im)^\s*(?:\[?(?:negative\s*prompt|negative|反向提示词|负向提示词|负面提示词)\]?\s*[:：])"
)

# Brace placeholder tokenization (atomic so {{Node "AUDIO06_..."}} is never re-parsed as Audio 6 or speech quotes).
BRACE_TOKEN_RE = re.compile(
    r"\{\{[^{}\n]*?\}\}|\{\{[^{}\n，。；！？,;!?]*\}?|\}\}|"
    r"\{(?:slot:|Node\s|Image\s|Audio\s|Video\s)[^{}\n，。；！？,;!?]*\}?",
    re.IGNORECASE,
)
NODE_QUOTED_RE = re.compile(r'^Node\s+"([^"\n]+)"$', re.IGNORECASE)
NODE_KEY_RE = re.compile(r"^Node\s+([A-Za-z0-9_-]+)$", re.IGNORECASE)
NODE_UNQUOTED_BAD_RE = re.compile(r"^Node\s+.+$", re.IGNORECASE)
BRACE_SLOT_RE = re.compile(r"^(?:slot\s*:\s*)?(Image|Audio|Video)\s+(\d+)$", re.IGNORECASE)

# Outside-brace numbered slot patterns with strict word boundaries.
# English slots require either `@` prefix or whitespace before the number, and trailing non-identifier boundary,
# preventing false positives on AUDIO06 / AUDIO06_Act4 / Image2K / Video1080p.
EN_SLOT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:@(Image|Audio|Video)[ \t]*(\d+)|(Image|Audio|Video)[ \t]+(\d+))(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
ZH_SLOT_RE = re.compile(r"(图|音频|音轨|视频)[ \t]*(\d+)")
ZH_KIND_MAP = {"图": "image", "音频": "audio", "音轨": "audio", "视频": "video"}

# Left compound-noun prefixes before "图" that are NOT reference slot prefixes (e.g. 构图1, 配图2, 三视图1).
ZH_IMAGE_BLOCKED_LEFT_SINGLE = set("构配视插贴草线底截拼意企地蓝版试贪妄动静力")
ZH_IMAGE_BLOCKED_LEFT_MULTI = (
    "缩略",
    "示意",
    "效果",
    "设计",
    "设定",
    "流程",
    "平面",
    "剖面",
    "透视",
    "鸟瞰",
    "俯视",
    "仰视",
    "正视",
    "侧视",
    "背视",
    "三视",
    "多视",
    "概念",
    "审阅",
    "对比",
    "分镜",
    "网格",
)
# Right suffix exclusions after Chinese slot digits (e.g. 图2K, 视频1080p, 视频4K, 视频2秒后, 3图4音, 构图16:9).
ZH_SLOT_BLOCKED_RIGHT_RE = re.compile(
    r"^(?:[A-Za-z0-9_]|[:：/×xX*]\d|\.\d|"
    r"[ \t]*(?:秒|毫秒|分钟|小时|倍|张(?![开嘴口望扬])|幅|枚|个|段|条|路|音|图|次|遍|轮|套|组|宫格|像素|%|fps|Hz|kHz|dB|bit|ms|px|K|k|P|p))"
)

# Time span regex supporting both seconds (0-3.8s, 3.8–6.8秒) and mm:ss (0:00-0:05, 00:05–00:12).
TIME_SPAN_RE = re.compile(
    r"(?:(?P<s_mm>\d+):(?P<s_ss>\d{2}(?:\.\d+)?)\s*[-–—~至到]\s*(?P<e_mm>\d+):(?P<e_ss>\d{2}(?:\.\d+)?)"
    r"|(?P<start>\d+(?:\.\d+)?)\s*(?:s|sec|秒)?\s*[-–—~至到]\s*(?P<end>\d+(?:\.\d+)?)\s*(?:s|sec|秒))",
    re.IGNORECASE,
)

# Shot-level declared total duration (ignores local sub-durations like 音轨时长3s / 停顿时长1.5s).
EXPLICIT_TOTAL_DUR_RE = re.compile(
    r"(?:目标总时长|目标时长|总时长|镜长|成片时长|视频时长|本镜时长|Target\s+Duration|Total\s+Duration)"
    r"\s*[:：=]?\s*(?:(?P<mm>\d+):(?P<ss>\d{2}(?:\.\d+)?)|(?P<sec>\d+(?:\.\d+)?)\s*(?:s|sec|秒))",
    re.IGNORECASE,
)
BARE_DUR_RE = re.compile(
    r"(?:时长|Duration)\s*[:：=]?\s*(?:(?P<mm>\d+):(?P<ss>\d{2}(?:\.\d+)?)|(?P<sec>\d+(?:\.\d+)?)\s*(?:s|sec|秒))",
    re.IGNORECASE,
)
LOCAL_DUR_PREFIX_RE = re.compile(
    r"(?:音轨|音频|停顿|语音|对白|旁白|音乐|特效|前奏|静音|余量|延迟|过渡|淡入|淡出|单句|有效|原声|源|片段|坏段|缓冲|停留|持续|间隔|局部|单段|"
    r"audio|pause|clip|segment|voice|speech|sfx)\s*$",
    re.IGNORECASE,
)

# Silent shot hints & speech quotes (includes 「」 and 『』; excludes short 1-char SFX or visual text labels).
SILENT_HINT_RE = re.compile(r"(?:无声|静音|无台词|闭口无台词|全程闭口|silent|no\s+dialogue)", re.IGNORECASE)
WHOLE_SILENT_RE = re.compile(
    r"(?:全程|全片|整镜|本镜|全段)\s*(?:无声|静音|无台词|闭口无台词|闭口不说话|无对白)|(?:^|[，。；\n])\s*(?:静音镜头|无声镜头)",
    re.IGNORECASE,
)
DIALOGUE_CUE_RE = re.compile(r"(?:对口型|对白|人声台词|台词为|开口说|念出|说出|原声|来电语音|语音)", re.IGNORECASE)
QUOTED_SPEECH_RE = re.compile(r"(?:“([^”\n]{2,})”|\"([^\"\n]{2,})\"|「([^」\n]{2,})」|『([^』\n]{2,})』)")
VISUAL_OR_SFX_BEFORE_RE = re.compile(
    r"(?:字标|文字|招牌|牌匾|门牌|标语|标牌|屏显|字样|字幕|报幕|演职|标题|棕榈|印着|写着|显示|卡片|滑轨|甩门|发出|响起)"
    r"[^，。；！？\n]{0,10}$"
)
VISUAL_OR_SFX_AFTER_RE = re.compile(r"^[^，。；！？\n]{0,12}(?:字标|字样|文字|字幕|演职|报幕|标语|招牌|牌匾|标题|声|响|音效|拟音)")

# Style-hijack regexes (tightened: "定格动画" instead of bare "定格"; local clause negation on BOTH sides).
NON_PHOTOREAL_RE = re.compile(
    r"(?:3A\s*游戏(?:镜头|镜|画面)?|游戏\s*CG|3D(?:\s*游戏)?(?:\s*CG)?|2D|赛璐璐|手绘|纸片动画|定格动画|粘土定格|偶动画|平涂|水彩|像素风|非写实|"
    r"cel[\s-]*shaded|hand[\s-]*drawn|stop[\s-]*motion(?:\s*animation)?)",
    re.IGNORECASE,
)
PHOTOREAL_LEAK_RE = re.compile(
    r"(?:(?:35\s*mm\s*)?(?:胶片颗粒|film\s+grain)|8K\s*IMAX|变形宽银幕光斑|anamorphic\s*lens\s*flare|"
    r"皮肤毛孔|skin\s*pores|实拍电影质感|photorealistic|照片级写实|真人实拍|(?<!非)写实(?:摄影|风格|镜头))",
    re.IGNORECASE,
)
CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！!？?\n：:]")
LOCAL_NEGATION_RE = re.compile(
    r"(?:绝无|没有|避免|禁止|拒绝|绝非|不要|不带|不含|杜绝|禁用|严禁|无|非|禁|不|without|no|never)"
    r"\s*(?:任何|明显的?|一丝|出现|使用|采用|带有|残留|保留|混入)?\s*$",
    re.IGNORECASE,
)
LOCAL_NEG_COORD_RE = re.compile(
    r"(?:绝无|没有|避免|禁止|拒绝|绝非|不要|不带|不含|杜绝|禁用|严禁|无|非|禁|不|without|no|never)"
    r"\s*(?:任何|明显的?|一丝|出现|使用|采用|带有|残留|保留|混入)?"
    r"(?:[^，,。；;！!？?\n：:]{1,20}?(?:、|与|和|及|或|\s+or\s+|\s+and\s+))+\s*$",
    re.IGNORECASE,
)
POSITIVE_OVERRIDE_RE = re.compile(r"(?:保留|使用|采用|带有|呈现|加入|叠加|锁定|切换|切入|转入|进入)")


def _is_locally_negated(text: str, start: int) -> bool:
    """Return True only when the token at `start` is negated in its immediate local clause."""
    window = text[max(0, start - 60) : start]
    parts = CLAUSE_SPLIT_RE.split(window)
    clause = parts[-1] if parts else window
    if LOCAL_NEGATION_RE.search(clause):
        return True
    m = LOCAL_NEG_COORD_RE.search(clause)
    if m and not POSITIVE_OVERRIDE_RE.search(m.group(0)):
        return True
    return False


def _is_valid_zh_slot(line: str, kind_word: str, start: int, end: int) -> bool:
    left = line[:start]
    right = line[end:]
    if left and left[-1].isdigit():
        return False
    if kind_word == "图" and left:
        if left[-1] in ZH_IMAGE_BLOCKED_LEFT_SINGLE:
            return False
        if any(left.endswith(p) for p in ZH_IMAGE_BLOCKED_LEFT_MULTI):
            return False
    if ZH_SLOT_BLOCKED_RIGHT_RE.search(right):
        return False
    return True


def _parse_dur_match(m: re.Match[str]) -> float:
    if m.group("mm") is not None:
        return int(m.group("mm")) * 60.0 + float(m.group("ss"))
    return float(m.group("sec"))


def _extract_declared_duration(text: str) -> float | None:
    m = EXPLICIT_TOTAL_DUR_RE.search(text)
    if m:
        return _parse_dur_match(m)
    for bm in BARE_DUR_RE.finditer(text):
        prefix = text[max(0, bm.start() - 16) : bm.start()]
        if LOCAL_DUR_PREFIX_RE.search(prefix):
            continue
        return _parse_dur_match(bm)
    return None


def cmd_route(args: argparse.Namespace) -> int:
    raw_lanes = [x.strip().upper() for part in (args.lane or []) for x in part.split(",") if x.strip()]
    raw_risks = [x.strip().upper() for part in (args.risks or []) for x in part.split(",") if x.strip()]

    unknown_lanes = [x for x in raw_lanes if x not in LANES]
    unknown_risks = [x for x in raw_risks if x not in RISKS]
    if unknown_lanes or unknown_risks:
        print(
            json.dumps(
                {"error": "invalid_route_args", "unknown_lanes": unknown_lanes, "unknown_risks": unknown_risks},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2

    if not raw_lanes:
        if not raw_risks:
            raw_lanes = ["R1"]
        elif any(r in {"F2", "F4", "F5"} for r in raw_risks):
            raw_lanes = ["R3"]
        elif "F1" in raw_risks:
            raw_lanes = ["R2"]
        else:
            raw_lanes = ["R5"]

    override_note = None
    if "R1" in raw_lanes and raw_risks:
        raw_lanes = [l for l in raw_lanes if l != "R1"]
        if not raw_lanes:
            if any(r in {"F2", "F4", "F5"} for r in raw_risks):
                raw_lanes = ["R3"]
            elif "F1" in raw_risks:
                raw_lanes = ["R2"]
            else:
                raw_lanes = ["R5"]
        override_note = f"命中事前风险开关 F1–F5，已自动退出 R1 快车道并切换至 {','.join(raw_lanes)}，按风险锚点补读参考。"

    files: List[str] = []
    seen: Set[str] = set()
    actions: List[str] = []
    for lane in raw_lanes:
        info = LANES[lane]
        actions.append(f"[{lane} {info['name']}] {info['action']}")
        for f in info["files"]:  # type: ignore[index]
            if f not in seen:
                seen.add(f)
                files.append(f)

    risk_summary: List[str] = []
    for r in raw_risks:
        label, rfiles = RISKS[r]
        risk_summary.append(f"[{r}] {label}")
        for f in rfiles:
            if f not in seen:
                seen.add(f)
                files.append(f)

    result = {
        "lanes": raw_lanes,
        "risks": risk_summary,
        "override": override_note,
        "must_read": files,
        "actions": actions,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def lint_text(
    text: str,
    target_duration: float | None = None,
    uploaded_counts: Dict[str, int | None] | None = None,
    left_nodes: List[str] | None = None,
) -> Dict[str, object]:
    errors: List[str] = []
    warnings: List[str] = []
    lines = text.splitlines()

    # Pass 0: Parse & mask brace placeholders atomically per line
    detected_nodes: List[str] = []
    detected_nodes_seen: Set[str] = set()
    slot_sets: Dict[str, Set[int]] = {"image": set(), "audio": set(), "video": set()}
    masked_lines: List[str] = []

    for idx, line in enumerate(lines, 1):
        chars = list(line)
        for m in BRACE_TOKEN_RE.finditer(line):
            tok = m.group(0)
            if tok.startswith("{{") and tok.endswith("}}"):
                inner = tok[2:-2].strip()
                mq = NODE_QUOTED_RE.fullmatch(inner)
                mk = NODE_KEY_RE.fullmatch(inner) if not mq else None
                ms = BRACE_SLOT_RE.fullmatch(inner) if not (mq or mk) else None
                if mq or mk:
                    name = mq.group(1) if mq else mk.group(1)  # type: ignore[union-attr]
                    if name not in detected_nodes_seen:
                        detected_nodes_seen.add(name)
                        detected_nodes.append(name)
                elif ms:
                    slot_sets[ms.group(1).lower()].add(int(ms.group(2)))
                elif NODE_UNQUOTED_BAD_RE.fullmatch(inner):
                    errors.append(
                        f"L{idx} [净稿#4 节点占位符语法错误]: `{tok}` 缺少引号或含非法字符，请改用 `{{{{Node \"节点名\"}}}}` 或 `{{{{Node <nodeKey>}}}}`"
                    )
                else:
                    errors.append(f"L{idx} [净稿#4 非法占位符]: 无法识别的占位符 `{tok}`")
            else:
                errors.append(f"L{idx} [净稿#4 破损占位符]: 占位符花括号不完整 `{tok}`")
            for pos in range(m.start(), m.end()):
                chars[pos] = " "
        masked_lines.append("".join(chars))

    masked_text = "\n".join(masked_lines)

    # 1. Strip chat wrappers, draft placeholders & workbench-aligned contamination
    for idx, (line, mline) in enumerate(zip(lines, masked_lines), 1):
        for pat, desc in PLACEHOLDER_PATTERNS:
            m = re.search(pat, line, re.IGNORECASE)
            if m:
                errors.append(f"L{idx} [净稿#1 {desc}]: 命中 `{m.group(0).strip()}`")

        for lit in WORKFLOW_LITERALS:
            if lit in line:
                errors.append(f"L{idx} [净稿#1 工作流污染词]: 命中 `{lit}`")
        wm = WORKFLOW_PATTERN_RE.search(mline)
        if wm:
            errors.append(f"L{idx} [净稿#1 内部标识泄露]: 命中 `{wm.group(0)}`")

        for lit in POST_LITERALS:
            if lit in line:
                errors.append(f"L{idx} [净稿#1 后期剪辑指令污染]: 命中 `{lit}`")
        pm = POST_PATTERN_RE.search(line)
        if pm:
            errors.append(f"L{idx} [净稿#1 后期剪辑指令污染]: 命中 `{pm.group(0)}`")

        for rm in RAW_PATH_PATTERN_RE.finditer(mline):
            errors.append(f"L{idx} [净稿#1 本地路径/原始文件名泄露]: 命中 `{rm.group(0)}`")

    # 2. Standalone negative prompt block
    for idx, line in enumerate(lines, 1):
        if NEGATIVE_BLOCK_RE.search(line):
            errors.append(f"L{idx} [净稿#2 误粘负向框]: 正文中出现独立负向提示词标题 `{line.strip()}`")

    # 3. Duration math & multi-track interval merging
    spans: List[Tuple[int, float, float]] = []
    for idx, mline in enumerate(masked_lines, 1):
        for m in TIME_SPAN_RE.finditer(mline):
            if m.group("s_mm") is not None:
                s = int(m.group("s_mm")) * 60.0 + float(m.group("s_ss"))
                e = int(m.group("e_mm")) * 60.0 + float(m.group("e_ss"))
            else:
                s = float(m.group("start"))
                e = float(m.group("end"))
            if e <= s:
                errors.append(f"L{idx} [净稿#3 时长异常]: 时间区间 {s:g}-{e:g}s 结束不大于开始")
            else:
                spans.append((idx, s, e))

    declared = target_duration if target_duration is not None else _extract_declared_duration(masked_text)

    merged_spans: List[Tuple[float, float, int, int]] = []
    if spans:
        max_end = max(e for _, _, e in spans)
        if declared is not None and abs(max_end - declared) > 0.25:
            errors.append(
                f"[净稿#3 时长不闭合]: 逐拍最大结束时间 {max_end:g}s 与目标/声明总时长 {declared:g}s 不一致"
            )
        for idx, s, e in sorted(spans, key=lambda x: (x[1], x[2])):
            if merged_spans and s <= merged_spans[-1][1] + 0.25:
                ps, pe, fl, ll = merged_spans[-1]
                if e > pe:
                    merged_spans[-1] = (ps, e, fl, idx)
            else:
                merged_spans.append((s, e, idx, idx))
        if merged_spans[0][0] <= 0.25 and len(merged_spans) >= 2:
            for (s1, e1, _, l1), (s2, e2, l2, _) in zip(merged_spans, merged_spans[1:]):
                if s2 > e1 + 0.25:
                    warnings.append(
                        f"L{l1}->L{l2} [时长空档]: 合并区间后 {e1:g}s 到 {s2:g}s 之间存在时间缺口，请确认是否遗漏"
                    )

    # 4. Reference slot & --left node bijection (NO artificial image-count ceiling!)
    for mline in masked_lines:
        for m in EN_SLOT_RE.finditer(mline):
            kind = (m.group(1) or m.group(3)).lower()
            num = int(m.group(2) or m.group(4))
            slot_sets[kind].add(num)
        for m in ZH_SLOT_RE.finditer(mline):
            kind_word = m.group(1)
            if _is_valid_zh_slot(mline, kind_word, m.start(), m.end()):
                slot_sets[ZH_KIND_MAP[kind_word]].add(int(m.group(2)))

    uploaded_counts = uploaded_counts or {}
    slot_summary: Dict[str, List[int]] = {}
    has_any_numbered_slots = any(slot_sets.values())

    for kind in ("image", "audio", "video"):
        nums = sorted(slot_sets[kind])
        cap = uploaded_counts.get(kind)
        if nums:
            slot_summary[kind] = nums
            if 0 in nums:
                errors.append(f"[净稿#4 槽位编号错误]: {kind} 引用出现 0 号槽位，编号应从 1 开始")
            positive_nums = [n for n in nums if n > 0]
            if positive_nums:
                expected_contiguous = list(range(1, max(positive_nums) + 1))
                missing_mid = [n for n in expected_contiguous if n not in positive_nums]
                if missing_mid:
                    warnings.append(
                        f"[净稿#4 槽位断号]: {kind} 引用了 {positive_nums}，缺少中间编号 {missing_mid}，请核对是否漏绑或沿用旧号"
                    )
            if cap is not None:
                if cap == 0 or (positive_nums and max(positive_nums) > cap):
                    errors.append(f"[净稿#4 槽位越界]: {kind} 引用最大编号 {max(nums)} 超过实传数量 {cap}")
                missing_cap = [n for n in range(1, cap + 1) if n not in positive_nums]
                if missing_cap:
                    errors.append(
                        f"[净稿#4 槽位漏引]: {kind} 实传 {cap} 个，但正文未引用槽位 {missing_cap}（存在空槽）"
                    )
        elif cap is not None and cap > 0:
            # If the prompt uses numbered slots elsewhere or has no {{Node ...}} refs at all, missing all uploaded slots is a hard error.
            if has_any_numbered_slots or not detected_nodes:
                errors.append(
                    f"[净稿#4 槽位漏引]: {kind} 实传 {cap} 个，但正文未引用槽位 {list(range(1, cap + 1))}（存在空槽）"
                )

    # Bidirectional symmetric difference for --left vs {{Node ...}}
    if left_nodes:
        left_set = {x.strip() for x in left_nodes if x and x.strip()}
        node_set = set(detected_nodes)
        unused_left = sorted(left_set - node_set)
        unbound_nodes = sorted(node_set - left_set)
        if unused_left:
            errors.append(
                f"[净稿#4 节点漏引]: --left 已连线但正文未引用 {unused_left}（存在空槽或画布残边）"
            )
        if unbound_nodes:
            errors.append(
                f"[净稿#4 节点未连线]: 正文引用了 {{{{Node ...}}}} 但不在 --left 列表中 {unbound_nodes}"
            )
    elif detected_nodes and not has_any_numbered_slots:
        provided_caps = [c for c in uploaded_counts.values() if c is not None]
        if provided_caps and sum(provided_caps) != len(detected_nodes):
            warnings.append(
                f"[净稿#4 节点数量提示]: 声明实传总数 {sum(provided_caps)} 与正文 {{{{Node ...}}}} 节点数 {len(detected_nodes)} 不一致，建议传 --left 做 1:1 双向校验"
            )

    # 5. Semantic lints (warnings only)
    # 5a. Silent shot speech quotes (masks out {{Node "..."}} first; avoids false-flagging segmented dialogue shots)
    has_dialogue_cues = bool(DIALOGUE_CUE_RE.search(masked_text))
    whole_shot_silent = (
        bool(WHOLE_SILENT_RE.search(masked_text))
        or (bool(SILENT_HINT_RE.search(masked_text)) and not has_dialogue_cues)
    )
    for idx, mline in enumerate(masked_lines, 1):
        line_is_silent = whole_shot_silent or (
            bool(SILENT_HINT_RE.search(mline)) and not bool(DIALOGUE_CUE_RE.search(mline))
        )
        if not line_is_silent:
            continue
        for qm in QUOTED_SPEECH_RE.finditer(mline):
            before = mline[max(0, qm.start() - 20) : qm.start()]
            after = mline[qm.end() : min(len(mline), qm.end() + 12)]
            if VISUAL_OR_SFX_BEFORE_RE.search(before) or VISUAL_OR_SFX_AFTER_RE.search(after):
                continue
            warnings.append(
                f"L{idx} [无声镜引号提醒]: 稿件声明无声/无台词，但出现引号内容 `{qm.group(0)}`，小心误触发配音或对口型"
            )

    # 5b. Style hijack check (filters local negation on BOTH NON_PHOTOREAL_RE and PHOTOREAL_LEAK_RE)
    is_non_photoreal = any(
        not _is_locally_negated(masked_text, m.start()) for m in NON_PHOTOREAL_RE.finditer(masked_text)
    )
    if is_non_photoreal:
        for idx, mline in enumerate(masked_lines, 1):
            for pm in PHOTOREAL_LEAK_RE.finditer(mline):
                if not _is_locally_negated(mline, pm.start()):
                    warnings.append(f"L{idx} [反风格劫持提醒]: 非写实稿件中疑似混入写实配方 `{pm.group(0)}`")

    return {
        "ok": len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "detected_slots": slot_summary,
        "detected_nodes": detected_nodes,
        "detected_duration_spans": [[s, e] for _, s, e in spans],
        "merged_duration_spans": [[s, e] for s, e, _, _ in merged_spans],
    }


def cmd_lint(args: argparse.Namespace) -> int:
    if args.file == "-":
        text = sys.stdin.read()
    else:
        p = Path(args.file)
        if not p.is_file():
            print(f"ERROR: file not found: {args.file}", file=sys.stderr)
            return 2
        text = p.read_text(encoding="utf-8")

    result = lint_text(
        text,
        target_duration=args.target_duration,
        uploaded_counts={
            "image": args.uploaded_images,
            "audio": args.uploaded_audios,
            "video": args.uploaded_videos,
        },
        left_nodes=args.left or None,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="ai-film-production deterministic router and submission linter")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_route = sub.add_parser("route", help="Return required reference files and anchors for lanes & risks")
    p_route.add_argument("--lane", action="append", help="Lane ID(s): R0..R5 (comma-separated or repeatable)")
    p_route.add_argument("--risks", action="append", help="Risk flag(s): F1..F5 (comma-separated or repeatable)")
    p_route.set_defaults(func=cmd_route)

    p_lint = sub.add_parser("lint", help="Run deterministic pre-submit lint on a prompt file or stdin (-)")
    p_lint.add_argument("file", help="Path to prompt text file, or '-' for stdin")
    p_lint.add_argument("--target-duration", type=float, default=None, help="Expected total duration in seconds")
    p_lint.add_argument("--uploaded-images", type=int, default=None, help="Actual uploaded image count")
    p_lint.add_argument("--uploaded-audios", type=int, default=None, help="Actual uploaded audio count")
    p_lint.add_argument("--uploaded-videos", type=int, default=None, help="Actual uploaded video count")
    p_lint.add_argument(
        "--left",
        action="append",
        default=[],
        help="Upstream node display name or nodeKey connected via --left (repeatable, checks 1:1 bijection with {{Node ...}})",
    )
    p_lint.set_defaults(func=cmd_lint)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
