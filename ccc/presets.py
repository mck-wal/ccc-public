"""Save and restore reusable step presets without execution settings."""

_NAME_LIMIT = 80
_FIELD_LIMITS = {"title": 200, "prompt": 100_000, "model": 200, "effort": 64}


def _name(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("预设名称不能为空")
    name = name.strip()
    if len(name) > _NAME_LIMIT:
        raise ValueError(f"预设名称不能超过{_NAME_LIMIT}个字符")
    return name


def _steps(steps):
    if not isinstance(steps, list) or not 2 <= len(steps) <= 30:
        raise ValueError("预设必须包含2至30个步骤")
    result = []
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise ValueError(f"第{index}步必须是字典")
        cleaned = {}
        for field, limit in _FIELD_LIMITS.items():
            value = step.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"第{index}步的{field}字段缺失或为空")
            if len(value) > limit:
                raise ValueError(f"第{index}步的{field}字段不能超过{limit}个字符")
            cleaned[field] = value
        result.append(cleaned)
    return result


def save(store, name, steps, overwrite=False):
    """Persist a validated, independent copy of the allowed fields."""
    name = _name(name)
    cleaned = _steps(steps)
    with store.lock:
        presets = dict(store.get("presets"))
        if name in presets and not overwrite:
            raise ValueError("同名预设已存在，未授权覆盖")
        presets[name] = cleaned
        store.set(presets=presets)


def load(store, name, catalog):
    """Return copied steps and one-based indices absent from the catalog."""
    name = _name(name)
    with store.lock:
        presets = store.get("presets")
        if name not in presets:
            raise ValueError("预设不存在")
        steps = _steps(presets[name])
    unmatched = [
        index
        for index, step in enumerate(steps, 1)
        if step["model"] not in catalog
        or step["effort"] not in catalog[step["model"]]
    ]
    return steps, unmatched


def remove(store, name):
    """Remove the named preset, reporting missing names explicitly."""
    name = _name(name)
    with store.lock:
        presets = dict(store.get("presets"))
        if name not in presets:
            raise ValueError("预设不存在")
        del presets[name]
        store.set(presets=presets)
