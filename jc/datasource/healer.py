"""LLM spec 自愈（P3，v0.3.1）。

约束（用户 2026-11-11 指定）：
1. 密钥只存 data/llm_secret.json（不进任何代码文件、不进 git、不进交接包）；
   文件缺失/JSON 损坏/无 api_key → 自愈功能整体关闭（不影响采集主流程）。
2. 模型锁定 deepseek-flash（本模块唯一允许的模型，配置文件不可覆盖）。
3. 每次实际调用 LLM 必须写 data/healer.log。

流程（D12）：接口失效（SpecError）→ 携带旧 spec + 错误 + 原始报文调模型
→ 生成候选 spec → 本地结构校验 + 对留档报文试解析 → 写入
specs/candidates/ 待人工确认（`jc heal --apply` 应用，旧 spec 自动备份）。
LLM 只产候选，绝不自动上线。
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .. import config
from . import specio

MODEL_NAME = "deepseek-flash"          # 用户指定：本模块唯一允许的模型
DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
MAX_RAW_CHARS = 6000                   # 送入模型的原始报文截断长度
LLM_TIMEOUT_SEC = 120

REQUIRED_KEYS = ("request", "field_map")


@dataclass
class LLMConfig:
    base_url: str
    api_key: str


def secret_path() -> Path:
    return config.DATA_DIR / "llm_secret.json"


def healer_log_path() -> Path:
    return config.DATA_DIR / "healer.log"


def candidates_dir() -> Path:
    return config.SPEC_DIR / "candidates"


def load_llm_config() -> LLMConfig | None:
    """读取密钥文件；任何异常都返回 None（自愈默认关闭）。"""
    try:
        raw = json.loads(secret_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    key = str(raw.get("api_key") or "").strip()
    if not key:
        return None
    if str(raw.get("model") or "").strip() not in ("", MODEL_NAME):
        healer_write_log(f"警告：密钥文件 model={raw.get('model')!r} 被忽略，"
                         f"本模块锁定 {MODEL_NAME}")
    return LLMConfig(base_url=str(raw.get("base_url") or DEFAULT_BASE_URL).rstrip("/"),
                     api_key=key)


def healer_write_log(message: str) -> None:
    ts = datetime.now().isoformat(timespec="seconds")
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(healer_log_path(), "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {message}\n")
    except OSError:
        pass    # 日志失败不影响主流程


# ---------------- 校验 ----------------

def validate_candidate(spec: dict) -> list[str]:
    problems: list[str] = []
    if not isinstance(spec, dict):
        return ["候选不是 JSON 对象"]
    for key in REQUIRED_KEYS:
        if key not in spec:
            problems.append(f"缺必需键 {key}")
    req = spec.get("request")
    if isinstance(req, dict):
        if not isinstance(req.get("url"), str) or not req["url"].startswith("http"):
            problems.append("request.url 非法")
    else:
        problems.append("request 不是对象")
    fm = spec.get("field_map")
    if not isinstance(fm, dict) or not fm:
        problems.append("field_map 为空或不是对象")
    return problems


def dry_check_against_payload(spec: dict, payload: dict | None) -> list[str]:
    """用留档原始报文试解析：列表路径能取出条目、字段路径能解析出值。"""
    if not payload:
        return []                       # 无留档报文时跳过（不算失败）
    problems: list[str] = []
    list_path = spec.get("days_path") or spec.get("bookmakers_path") or ""
    items_path = spec.get("matches_path") or spec.get("paging", {}).get("items_path") or ""
    try:
        rows = specio.resolve_list(payload, list_path) if list_path else []
        if not rows:
            problems.append(f"列表路径 {list_path} 解析不出条目")
        sample = rows[0] if rows else {}
        if items_path:
            inner = specio.resolve_list(sample, items_path)
            if not inner:
                problems.append(f"条目路径 {items_path} 解析不出比赛")
            sample = inner[0] if inner else sample
        resolved = 0
        for src in spec.get("field_map", {}).values():
            if specio.resolve(sample, str(src)) not in (None, ""):
                resolved += 1
        if spec.get("field_map") and resolved == 0:
            problems.append("field_map 所有路径在样例条目上均解析失败")
    except Exception as e:              # noqa: BLE001 - 校验器要兜住一切解析异常
        problems.append(f"试解析异常: {e}")
    return problems


# ---------------- LLM 调用 ----------------

def _default_transport(cfg: LLMConfig, body: dict) -> dict:
    """真实调用 deepseek-flash；测试注入替身替换本函数。"""
    req = urllib.request.Request(
        f"{cfg.base_url}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {cfg.api_key}"},
        method="POST")
    with urllib.request.urlopen(req, timeout=LLM_TIMEOUT_SEC) as resp:
        return json.loads(resp.read().decode("utf-8"))


SYSTEM_PROMPT = (
    "你是接口适配规则（spec）修复器。输入是一个 JSON spec（描述某 HTTP 接口的"
    "端点/参数/字段映射）、一次失败信息、以及该接口最近一次的真实响应报文。"
    "请对照报文修正 spec 中失效的部分，保持其余部分与旧 spec 一致，"
    "输出修正后的完整 spec JSON。只输出 JSON，不要任何解释文字。\n"
    "spec 路径语义（务必遵守）：days_path/bookmakers_path 从响应报文根开始"
    "（可用通配符 * 展开数组）；matches_path 相对每个 days 条目；field_map 的"
    "每个值是相对单个比赛条目的取值路径（如 'had.h' 表示条目内 had 对象的 h 字段）。"
    "不要把相对路径改写成绝对路径。"
)

RETRY_PROMPT = "上一次候选未通过本地校验：%s\n请严格按路径语义修正后重新输出完整 spec JSON。"


def _call_model(cfg: LLMConfig, body: dict, transport) -> dict:
    resp = transport(cfg, body)
    content = resp["choices"][0]["message"]["content"].strip()
    if content.startswith("```"):   # 容错：剥离代码围栏
        content = content.strip("`")
        if content.lower().startswith("json"):
            content = content[4:]
    return json.loads(content)


def heal(spec_name: str, error: str, raw_payload: dict | None = None,
         transport=_default_transport, max_attempts: int = 2) -> Path | None:
    """执行一次自愈（校验失败会把原因回传模型重试一次）。

    返回候选 spec 文件路径；未启用/失败返回 None。
    """
    cfg = load_llm_config()
    if cfg is None:
        return None                     # 未启用：不调用、不写日志（用户约定）

    try:
        old = specio.load_spec(spec_name)
    except specio.SpecError as e:
        old = {"name": spec_name, "error_loading_old_spec": str(e)}

    healer_write_log(f"调用自愈 spec={spec_name} model={MODEL_NAME} 原因={error[:200]}")
    raw_txt = ""
    if raw_payload is not None:
        raw_txt = json.dumps(raw_payload, ensure_ascii=False)[:MAX_RAW_CHARS]
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content":
            f"旧 spec：\n{json.dumps(old, ensure_ascii=False)}\n\n"
            f"失败信息：\n{error}\n\n"
            f"最近一次真实响应报文（可能截断）：\n{raw_txt or '（无留档）'}"},
    ]

    problems: list[str] = []
    candidate: dict | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            candidate = _call_model(cfg, {
                "model": MODEL_NAME, "messages": messages,
                "temperature": 0, "response_format": {"type": "json_object"},
            }, transport)
        except Exception as e:              # noqa: BLE001
            healer_write_log(f"失败：模型调用/解析异常（第{attempt}次） {e}")
            return None
        problems = (validate_candidate(candidate)
                    + dry_check_against_payload(candidate, raw_payload))
        if not problems:
            break
        if attempt < max_attempts:
            healer_write_log(f"第{attempt}次候选未过校验，回传原因重试："
                             + "；".join(problems)[:200])
            messages.append({"role": "assistant",
                             "content": json.dumps(candidate, ensure_ascii=False)})
            messages.append({"role": "user", "content": RETRY_PROMPT % "；".join(problems)})

    if problems:
        healer_write_log("失败：候选未通过本地校验 " + "；".join(problems))
        return None

    candidates_dir().mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = candidates_dir() / f"{spec_name}_{ts}.json"
    out.write_text(json.dumps(candidate, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    healer_write_log(f"成功：候选已生成 {out}（待人工确认，jc heal --apply 应用）")
    return out


def apply_candidate(candidate_path: Path | str) -> Path:
    """人工确认后应用候选：旧 spec 备份到 candidates/backup_*，候选转正。"""
    candidate_path = Path(candidate_path)
    candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
    name = str(candidate.get("name") or candidate_path.stem.rsplit("_", 1)[0])
    target = config.SPEC_DIR / f"{name}.json"
    if target.exists():
        candidates_dir().mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = candidates_dir() / f"backup_{name}_{ts}.json"
        backup.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
    target.write_text(json.dumps(candidate, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    healer_write_log(f"应用候选 {candidate_path} → {target}")
    return target
