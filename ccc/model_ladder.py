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
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile

DEFAULT_SOURCE = "epoch_mirrorcode"
DOWNLOAD_URL = "https://epoch.ai/data/benchmark_data.zip"
DATA_URL = "https://epoch.ai/benchmarks/use-this-data"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
SOURCES = {
    DEFAULT_SOURCE: dict(title="Epoch AI · MirrorCode", category="编程", unit="percent",
       url="https://epoch.ai/benchmarks/mirrorcode", file="mirrorcode.csv",
       method="30 项长程程序复刻任务，每项测 3 次。显示整题通过率；不代表日常补全表现。"),
    "epoch_gpqa": dict(title="Epoch AI · GPQA Diamond", category="推理", unit="percent",
       url="https://epoch.ai/benchmarks/gpqa-diamond", file="gpqa_diamond.csv",
       method="研究生级科学推理题，显示正确率；不能代表所有推理任务。"),
    "epoch_eci": dict(title="Epoch AI · ECI", category="综合", unit="index",
       url="https://epoch.ai/eci", file="epoch_capabilities_index/eci_scores.csv",
       method="Epoch 自有综合能力指数，显示原始指数而非通过率；横轴随样本调整，无固定满分。"),
}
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


def cache_path():
    data = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME")
    base = Path(data) if data else Path.home() / ".cache"
    return base / "CodexControlCenter" / CACHE_NAME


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
            for key, spec in SOURCES.items():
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
                or len(snap["rows"]) > 2500 or _num(snap.get("axis_max"), 1, 500) is None):
            return None
        ids = set()
        for row in snap["rows"]:
            if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in
                    ("id", "model", "provider", "configuration", "date", "effort", "tier"))
                    or row["id"] in ids or row["tier"] not in ("S", "A", "B", "C")
                    or _num(row.get("score"), -500 if expected["unit"]=="index" else 0,
                            500 if expected["unit"]=="index" else 100) is None
                    or not isinstance(row.get("score"), (int, float))):
                return None
            ids.add(row["id"])
        return snap
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def load_cached(source=DEFAULT_SOURCE, *, path=None):
    if source not in SOURCES:
        raise ValueError("unknown leaderboard")
    return _read(Path(path) if path else cache_path(), source) or _read(BUNDLED, source)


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
    path = Path(path) if path else cache_path()
    tmp = None
    try:
        data = parse_archive((fetch or _download)())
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
