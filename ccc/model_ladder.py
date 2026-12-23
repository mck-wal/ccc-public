"""Read-only public benchmark snapshots. Importing and loading never go online."""
from __future__ import annotations

import csv
from datetime import date, datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile

DEFAULT_SOURCE = "epoch_eci"
ARENA_DATA_URL = "https://huggingface.co/datasets/lmarena-ai/leaderboard-dataset"
DOWNLOAD_URL = "https://epoch.ai/data/benchmark_data.zip"
DATA_URL = "https://epoch.ai/benchmarks/use-this-data"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
SOURCES = {
    "epoch_mirrorcode": dict(title="Epoch AI · MirrorCode", category="编程", unit="percent",
       url="https://epoch.ai/benchmarks/mirrorcode", file="mirrorcode.csv",
       method="30 项长程程序复刻任务，每项测 3 次。显示整题通过率；不代表日常补全表现。"),
    "epoch_gpqa": dict(title="Epoch AI · GPQA Diamond", category="推理", unit="percent",
       url="https://epoch.ai/benchmarks/gpqa-diamond", file="gpqa_diamond.csv",
       method="研究生级科学推理题，显示正确率；不能代表所有推理任务。"),
    "epoch_eci": dict(title="Epoch AI · ECI", category="综合", unit="index",
       url="https://epoch.ai/eci", file="epoch_capabilities_index/eci_scores.csv",
       method="Epoch 自有综合能力指数，显示原始指数而非通过率；横轴随样本调整，无固定满分。"),
    "arena_vision": dict(title="Arena · 视觉理解", category="视觉理解", unit="rating",
       url="https://arena.ai/leaderboard/chat/vision", config="vision", subset="overall",
       reference_title="MMMU · 多学科看图答题", reference_url="https://mmmu-benchmark.github.io/#leaderboard",
       method="用户对模型读图回答的偏好排名，不测生成图片。不同于有标准答案的视觉考试。"),
    "arena_writing": dict(title="Arena · 创意写作", category="写作", unit="rating",
       url="https://arena.ai/leaderboard/chat/text/creative-writing", config="text", subset="creative_writing",
       reference_title="EQ-Bench · 创意写作", reference_url="https://eqbench.com/creative_writing.html",
       method="用户对创意写作回答的偏好排名，不能代表所有中文小说风格。"),
}
EPOCH_SOURCES = {k: spec for k, spec in SOURCES.items() if "file" in spec}
BUNDLED = Path(__file__).with_name("model_ladder_seed.json")
CACHE_NAME = "model-ladder-v1.json"
VERSION = 1
ZIP_MAX = 12_000_000
CSV_MAX = 2_000_000
CACHE_MAX = 2_000_000
_TIERS = "分档按与榜首的分差：5 以内 S、15 以内 A、30 以内 B，其余 C。仅便于阅读，不是显著性检验。"
_EFFORT = re.compile(r"_(none|minimal|low|medium|high|xhigh|max|ultra|standard|default|adaptive)$", re.I)
_ID = re.compile(r"[A-Za-z0-9._-]{1,105}\Z")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class FeedError(RuntimeError):
    """The network response didn't produce a usable full snapshot."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def cache_path(source=DEFAULT_SOURCE):
    data = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME")
    base = Path(data) if data else Path.home() / ".cache"
    return base / "CodexControlCenter" / (CACHE_NAME if source in EPOCH_SOURCES else f"model-ladder-v1-{source}.json")


def _text(value, maxlen=140):
    return " ".join(str(value or "").split())[:maxlen]


def _day(s):
    s = _text(s)
    m = _STAMP.match(s)
    if not m:
        return ""
    try:
        return date.fromisoformat(m.group()).isoformat()
    except ValueError:
        return ""


def _num(v, lo, hi):
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
        return x if math.isfinite(x) and lo <= x <= hi else None
    except (TypeError, ValueError, OverflowError):
        return None


def _rows(content, spec):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
    idx = spec["unit"] == "index"
    required = ({"Model", "Display name", "eci", "date", "Organization", "eci_ci_low", "eci_ci_high"}
                if idx else {"id", "Model version", "Organization", "mean_score", "Started at", "stderr"})
    if not required.issubset(reader.fieldnames or ()):
        raise FeedError("上游数据表的字段已变更")
    out = {}
    for raw in reader:
        version = _text(raw.get("Model" if idx else "Model version"))
        name = _text(raw.get("Display name")) or version
        ident = version.casefold() if idx else _text(raw.get("id"), 120)
        metric = _num(raw.get("eci" if idx else "mean_score"), -500 if idx else 0, 500 if idx else 1)
        if not ident or not name or metric is None or (not idx and not _ID.fullmatch(ident)):
            continue
        known_effort = None if idx else _EFFORT.search(version)
        stderr = None if idx else _num(raw.get("stderr"), 0, 1)
        ci_low = _num(raw.get("eci_ci_low"), -500, metric) if idx else None
        ci_high = _num(raw.get("eci_ci_high"), metric, 500) if idx else None
        row = dict(id=ident, model=name, provider=_text(raw.get("Organization")) or "未注明",
                   score=metric if idx else metric * 100,
                   effort=known_effort.group(1) if known_effort else "",
                   configuration=version if not idx else _text(raw.get("model_versions"), 230),
                   date=_day(raw.get("date" if idx else "Started at")),
                   seconds_per_task=None, run_cost_usd=None, ci_low=ci_low, ci_high=ci_high,
                   stderr_pct=None if stderr is None else 100 * stderr)
        if ident in out and out[ident] != row:
            raise FeedError("上游同一记录的成绩或配置冲突")
        out[ident] = row
        if len(out) > 2500:
            raise FeedError("榜单超过可处理上限")
    if not out:
        raise FeedError("上游没有可显示的有效成绩")
    return sorted(out.values(), key=lambda x: (-x["score"], x["model"].casefold(), x["id"]))


def parse_archive(payload, fetched_at=None):
    if len(payload) > ZIP_MAX:
        raise FeedError("上游数据超过体积限制")
    now = fetched_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    tracks = {}
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            for key, spec in EPOCH_SOURCES.items():
                name = spec["file"]
                if z.namelist().count(name) != 1:
                    raise FeedError("上游压缩包缺少唯一的预期数据表")
                info = z.getinfo(name)
                if info.file_size > CSV_MAX:
                    raise FeedError("上游数据表超过体积限制")
                with z.open(info) as f:
                    data = f.read(CSV_MAX + 1)
                if len(data) > CSV_MAX:
                    raise FeedError("上游数据表超过体积限制")
                rows = _rows(data, spec)
                top = rows[0]["score"]
                for row in rows:
                    gap = top - row["score"]
                    row["tier"] = "S" if gap <= 5 else "A" if gap <= 15 else "B" if gap <= 30 else "C"
                index = spec["unit"] == "index"
                tracks[key] = dict(source=key, title=spec["title"], category=spec["category"],
                                   url=spec["url"], method=spec["method"] + " " + _TIERS,
                                   updated_at=now, newest_date=max(r["date"] for r in rows),
                                   unit=spec["unit"], axis_max=max(25, 25*math.ceil(max([top] + [r["ci_high"] for r in rows if r["ci_high"] is not None])/25)) if index else 100,
                                   date_kind="发布日期" if index else "测试日期",
                                   attribution="Epoch AI · Capabilities & benchmarking · CC BY 4.0",
                                   license_url=LICENSE_URL, data_url=DATA_URL, rows=rows)
    except (OSError, KeyError, ValueError, RuntimeError, zipfile.BadZipFile, csv.Error) as exc:
        if isinstance(exc, FeedError):
            raise
        raise FeedError("无法验证上游榜单文件") from exc
    return {"version": VERSION, "tracks": tracks}


def _read(path, source):
    try:
        with path.open("rb") as f:
            data = f.read(CACHE_MAX + 1)
        if len(data) > CACHE_MAX:
            return None
        payload = json.loads(data)
        if payload["version"] != VERSION:
            return None
        snap = payload["tracks"][source]
        expected = SOURCES[source]
        if (not isinstance(snap, dict) or snap.get("source") != source
                or snap.get("url") != expected["url"] or snap.get("unit") != expected["unit"]
                or not isinstance(snap.get("rows"), list) or not snap["rows"]
                or len(snap["rows"]) > 2500 or _num(snap.get("axis_max"), 1, 5000 if expected["unit"]=="rating" else 500) is None):
            return None
        ids = set()
        for row in snap["rows"]:
            if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in
                    ("id", "model", "provider", "configuration", "date", "effort", "tier"))
                    or row["id"] in ids or row["tier"] not in (("",) if expected["unit"]=="rating" else ("S", "A", "B", "C"))
                    or _num(row.get("score"), -500 if expected["unit"]=="index" else 0,
                            500 if expected["unit"]=="index" else (5000 if expected["unit"]=="rating" else 100)) is None
                    or not isinstance(row.get("score"), (int, float))):
                return None
            if expected["unit"] == "rating" and (
                    type(row.get("rank")) is not int or not 1 <= row["rank"] <= len(snap["rows"])
                    or type(row.get("votes")) is not int or row["votes"] < 0
                    or row["date"] != snap.get("newest_date") or not _day(row["date"])
                    or _num(row.get("ci_low"), 0, row["score"]) is None
                    or _num(row.get("ci_high"), row["score"], 5000) is None):
                return None
            ids.add(row["id"])
        return snap
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def load_cached(source=DEFAULT_SOURCE, *, path=None):
    if source not in SOURCES:
        raise ValueError("unknown leaderboard")
    cached = _read(Path(path) if path else cache_path(source), source)
    if source in EPOCH_SOURCES and cached:
        return cached
    seed = _read(BUNDLED, source)
    if cached and seed and seed.get("newest_date","") > cached.get("newest_date",""):
        return seed
    return cached or seed


def _download():
    req = Request(DOWNLOAD_URL, headers={"Accept": "application/zip, application/octet-stream",
                                         "User-Agent": "CCC-Benchmark-Reader/1"})
    with build_opener(_NoRedirect).open(req, timeout=8) as response:
        if response.geturl() != DOWNLOAD_URL or response.status != 200:
            raise FeedError("上游没有返回预期的榜单文件")
        return response.read(ZIP_MAX + 1)


def refresh(source=DEFAULT_SOURCE, *, path=None, fetch=None):
    """Download and replace the cache only after each expected table validates."""
    if source not in SOURCES:
        raise ValueError("unknown leaderboard")
    path = Path(path) if path else cache_path(source)
    tmp = None
    try:
        if source in EPOCH_SOURCES:
            data = parse_archive((fetch or _download)())
        else:
            snap = fetch_arena(source, fetch=fetch)
            previous = load_cached(source, path=path)
            if previous and snap["newest_date"] < previous["newest_date"]:
                raise FeedError("上游返回了较旧的快照，已保留原榜单。")
            data = {"version": VERSION, "tracks": {source: snap}}
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=".model-ladder-", suffix=".tmp", delete=False) as w:
            tmp = Path(w.name)
            json.dump(data, w, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if tmp.stat().st_size > CACHE_MAX:
            raise FeedError("榜单缓存超过体积限制")
        tmp.replace(path)
        return data["tracks"][source]
    except (OSError, ValueError) as exc:
        raise FeedError("更新失败：无法读取来源或保存快照；原有榜单未替换。") from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _arena_page(url, timeout):
    req = Request(url, headers={"Accept":"application/json", "User-Agent":"CCC-Benchmark-Reader/1"})
    with build_opener(_NoRedirect).open(req, timeout=timeout) as response:
        if response.status != 200 or response.geturl() != url:
            raise FeedError("未收到预期的 Arena 数据页")
        raw = response.read(650_001)
    if len(raw) > 650_000:
        raise FeedError("Arena 数据页超过大小限制")
    return json.loads(raw)


def _whole(value, low, high):
    n = _num(value, low, high)
    if n is None or not n.is_integer():
        raise FeedError("Arena 数据中的整数不合法")
    return int(n)


def fetch_arena(source, fetch=None):
    """Fetch one complete official snapshot, never merge ranks across categories or dates."""
    spec = SOURCES[source]
    page = fetch or _arena_page
    deadline = time.monotonic() + 65
    rows, ids, date_key, total = [], set(), "", None
    while total is None or len(rows) < total:
        left = deadline - time.monotonic()
        if left <= 0:
            raise FeedError("Arena 榜单更新超时")
        url = "https://datasets-server.huggingface.co/filter?" + urlencode({
            "dataset":"lmarena-ai/leaderboard-dataset", "config":spec["config"], "split":"latest",
            "where": '"category"=' + repr(spec["subset"]), "offset":len(rows), "length":100})
        # Retry one transient timeout on the same page, not HTTP refusals or invalid snapshots.
        try:
            payload = page(url, min(15, left))
        except (TimeoutError, URLError) as err:
            if not isinstance(err, TimeoutError) and not isinstance(getattr(err,"reason",None), TimeoutError):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FeedError("Arena 榜单更新超时") from err
            payload = page(url, min(15, remaining))
        if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list) or payload.get("partial") is True:
            raise FeedError("Arena 数据页结构不完整")
        count = _whole(payload.get("num_rows_total"), 1, 2500)
        if total is not None and total != count:
            raise FeedError("Arena 正在换榜，稍后再试")
        total = count
        if len(payload["rows"]) != min(100, total-len(rows)):
            raise FeedError("Arena 返回了不完整的分页")
        for item in payload["rows"]:
            r = item.get("row") if isinstance(item,dict) else None
            if not isinstance(r,dict) or item.get("truncated_cells") or r.get("category") != spec["subset"]:
                raise FeedError("Arena 返回了错误的分类或不完整的记录")
            model, org = _text(r.get("model_name")), _text(r.get("organization"))
            day = _day(r.get("leaderboard_publish_date"))
            score = _num(r.get("rating"), 0, 5000)
            if not model or not day or score is None or (date_key and day != date_key):
                raise FeedError("Arena 配置缺失，或记录不属于同一版本")
            date_key = day
            ident = (org + "/" + model).casefold()
            if ident in ids:
                raise FeedError("Arena 分页存在重复配置")
            ids.add(ident)
            lo, hi = _num(r.get("rating_lower"),0,score), _num(r.get("rating_upper"),score,5000)
            if lo is None or hi is None:
                raise FeedError("Arena 评分区间不合法")
            rows.append(dict(id=ident, model=model, provider=org or "未注明", configuration=model, effort="",
                             score=score, ci_low=lo, ci_high=hi, stderr_pct=None, date=day, tier="",
                             rank=_whole(r.get("rank"),1,total), votes=_whole(r.get("vote_count"),0,1000000000)))
    rows.sort(key=lambda r:(r["rank"],-r["score"],r["id"]))
    if not rows or rows[0]["rank"] != 1 or time.monotonic() > deadline:
        raise FeedError("Arena 未取得完整榜单")
    return dict(source=source, title=spec["title"], category=spec["category"], url=spec["url"],
                unit="rating", method=spec["method"]+" 名次（含并列）、评分、区间和票数取自 Arena，不与其他榜单相加。",
                axis_max=50*math.ceil(max(r["ci_high"] for r in rows)/50) or 50, date_kind="榜单日期",
                updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), newest_date=date_key,
                attribution="Arena · Leaderboard Dataset · CC BY 4.0（CCC 已筛选分类并整理展示）",
                license_url=LICENSE_URL, data_url=ARENA_DATA_URL, rows=rows)
