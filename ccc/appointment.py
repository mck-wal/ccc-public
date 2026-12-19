"""Local, validated defaults and private display labels for new appointments."""
from pathlib import Path


def directory(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value or value.startswith(("\\", "//")):
        raise ValueError("请选择有效的本机工作目录。")
    path = Path(value)
    try:
        if path.is_absolute() and path.is_dir():
            return str(path)
    except (OSError, ValueError):
        pass
    raise ValueError("工作目录不存在或无法访问。请展开高级选项选择目录，或在设置中指定默认目录。")


def preferred_directory(project_cwd="", configured="", *, home=None):
    """Never guess the project from recency or silently replace an invalid choice."""
    base = Path(home) if home is not None else Path.home()
    return project_cwd or configured or str(base / "Documents" / "Codex")


def title_preview(job):
    """A short queue-only label. Do not send this text as a native thread name."""
    if job.get("title"):
        return job["title"]
    first = next((line.strip() for line in job.get("prompt", "").splitlines() if line.strip()), "")
    first = " ".join(first.split())
    return first[:28] + ("…" if len(first) > 28 else "") if first else "新对话"


def model_label(job):
    return job.get("model") or "Codex 默认"


def native_model(model):
    return isinstance(model, str) and model.startswith("gpt-") and "/" not in model
