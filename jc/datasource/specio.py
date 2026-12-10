"""spec 机制通用件：加载 spec、路径解析、HTTP。

接口规则（端点/参数/字段映射）只存在于 specs/*.json（D12），
代码仅含通用解析逻辑与领域归一化，接口变更时改 spec 不改代码。
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .. import config


class SpecError(Exception):
    """spec 缺失/不匹配/响应结构校验失败。"""


def load_spec(name: str, spec_dir: Path | None = None) -> dict:
    spec_dir = spec_dir or config.SPEC_DIR
    path = spec_dir / f"{name}.json"
    if not path.exists():
        raise SpecError(f"spec 不存在: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise SpecError(f"spec JSON 解析失败: {path}: {e}") from e


def resolve(obj: Any, path: str) -> Any:
    """按 'a.b.c' 取值；任一段缺失返回 None。"""
    cur = obj
    for seg in path.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            return None
        cur = cur[seg]
    return cur


def _flatten(items: list) -> list:
    out: list[Any] = []
    for it in items:
        if isinstance(it, list):
            out.extend(_flatten(it))
        else:
            out.append(it)
    return out


def resolve_list(obj: Any, path: str) -> list[Any]:
    """路径中允许 '*'（如 'value.matchInfoList.*'），递归拍平嵌套列表。"""
    parts = path.split(".")
    cur: list[Any] = [obj]
    for seg in parts:
        nxt: list[Any] = []
        for item in cur:
            if seg == "*":
                if isinstance(item, list):
                    nxt.extend(_flatten(item))
            elif isinstance(item, dict) and seg in item:
                nxt.append(item[seg])
        cur = nxt
    return cur


def check_success(payload: dict, spec: dict) -> None:
    """按 success_checks 校验响应。三种判据：equals（等值）、exists（非空）、not_empty（非空列表/串）。"""
    for chk in spec.get("success_checks", []):
        value = resolve(payload, chk["path"])
        if "equals" in chk and value != chk["equals"]:
            raise SpecError(
                f"响应成功判据失败: {chk['path']}={value!r} (期望 {chk['equals']!r}); "
                f"errorMessage={resolve(payload, 'errorMessage')!r}"
            )
        if chk.get("exists") and value in (None, ""):
            raise SpecError(
                f"响应成功判据失败: {chk['path']} 缺失; "
                f"errorMessage={resolve(payload, 'errorMessage')!r}"
            )
        if chk.get("not_empty") and not value:
            raise SpecError(
                f"响应成功判据失败: {chk['path']} 为空列表; "
                f"errorMessage={resolve(payload, 'errorMessage')!r}"
            )


def find_one(obj: Any, path: str, where: dict) -> Any:
    """按路径取列表，返回首个满足 where（字段等值，按字符串比较）的条目；无则 None。

    如 find_one(payload, "info.statistics.list.*", {"type": "预期进球(xG)"})。
    """
    for e in resolve_list(obj, path):
        if isinstance(e, dict) and all(str(e.get(k)) == str(v) for k, v in where.items()):
            return e
    return None


_last_request_ts = 0.0


def http_get_json(
    url: str,
    params: dict | None = None,
    extra_headers: dict | None = None,
    timeout: int | None = None,
    min_interval: float | None = None,
) -> dict:
    """GET 并解析 JSON。带浏览器头与进程内最小间隔保护（可按源放宽）。"""
    raw = http_get_text(url, params=params, extra_headers=extra_headers,
                        timeout=timeout, min_interval=min_interval)
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SpecError(f"响应不是有效 JSON: {url}: {e}") from e


def http_get_text(
    url: str,
    params: dict | None = None,
    extra_headers: dict | None = None,
    timeout: int | None = None,
    min_interval: float | None = None,
) -> str:
    """GET 返回文本（SSR 页面抓取用）。共享同一套最小间隔保护。"""
    global _last_request_ts
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    headers = dict(config.BROWSER_HEADERS)
    if extra_headers:
        headers.update(extra_headers)

    wait = (min_interval if min_interval is not None
            else config.REQUEST_MIN_INTERVAL_SEC) - (time.monotonic() - _last_request_ts)
    if wait > 0:
        time.sleep(wait)
    _last_request_ts = time.monotonic()

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout or config.HTTP_TIMEOUT_SEC) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise SpecError(f"HTTP {e.code}: {url}") from e
    except urllib.error.URLError as e:
        raise SpecError(f"网络错误: {url}: {e.reason}") from e
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
