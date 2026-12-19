"""Read choices from the installed official Codex app-server model catalog.

Availability in the picker is not evidence that a transport or quota route can
make a scheduled submission. Keep Web out of the established native pipeline.
"""
import re

_MAX_PAGES = 100
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_WEB_PREFIX = "chatgpt-web/"
_APPOINTMENT_MAX_CATALOG_AGE = 3600


def model_route(model):
    if not isinstance(model, str):
        return None
    if model.startswith(_WEB_PREFIX):
        return "web" if _IDENTIFIER.fullmatch(model[len(_WEB_PREFIX):]) else None
    return "native" if _IDENTIFIER.fullmatch(model) else None


class Catalog(dict):
    """Native choices for existing consumers, with a separate Web picker list."""
    def __init__(self):
        super().__init__()
        self.web = {}
        self.labels = {}
        self.default = ""


def fetch(rpc) -> Catalog:
    """Read native and Web choices; preserve the server's order and effort names."""
    catalog = Catalog()
    seen_cursors = set()
    params = {"limit": 100, "modelProvider": "openai", "includeHidden": False}
    for _ in range(_MAX_PAGES):
        page = rpc.call("model/list", params.copy())
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise ValueError("Invalid model/list response")
        for row in page["data"]:
            if not isinstance(row, dict):
                raise ValueError("Invalid model/list row")
            model = row.get("model")
            hidden = row.get("hidden")
            if not isinstance(model, str) or not model or not isinstance(hidden, bool):
                raise ValueError("Invalid model identity or visibility")
            route = model_route(model)
            if hidden or route is None or row.get("modelProvider", "openai") != "openai":
                continue
            options = row.get("supportedReasoningEfforts")
            default = row.get("defaultReasoningEffort")
            if not isinstance(options, list) or not isinstance(default, str):
                raise ValueError(f"Invalid reasoning metadata for {model}")
            efforts = []
            for option in options:
                if not isinstance(option, dict) or not isinstance(effort := option.get("reasoningEffort"), str):
                    raise ValueError(f"Invalid reasoning effort for {model}")
                if _IDENTIFIER.fullmatch(effort) and effort not in efforts:
                    efforts.append(effort)
            if default not in efforts:
                continue
            ordered = [default] + [effort for effort in efforts if effort != default]
            choices = catalog.web if route == "web" else catalog
            if model in choices and choices[model] != ordered:
                raise ValueError(f"Conflicting catalog entries for {model}")
            choices[model] = ordered
            label = row.get("displayName")
            catalog.labels[model] = (label if isinstance(label, str) and label.strip() and
                                     len(label) <= 160 and label.isprintable() else model)
            if row.get("isDefault") is True:
                if catalog.default and catalog.default != model:
                    raise ValueError("Conflicting default models")
                catalog.default = model
        cursor = page.get("nextCursor")
        if cursor is None:
            if not catalog and not catalog.web:
                raise ValueError("No visible supported model routes in catalog")
            return catalog
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise ValueError("Invalid or repeated model/list cursor")
        seen_cursors.add(cursor)
        params["cursor"] = cursor
    raise ValueError("Model catalog pagination limit exceeded")


def appointment_recommendation(native_models, server_default, refreshed_at, now):
    """Preselect a documented native recommendation, not an inferred version.

    The normal poll is every 30 minutes. If the snapshot is older than two
    polls or not yet attributable, keep Codex inheritance rather than guessing.
    """
    if (type(refreshed_at) is not int or refreshed_at <= 0
            or not 0 <= now - refreshed_at <= _APPOINTMENT_MAX_CATALOG_AGE
            or model_route(server_default) != "native"):
        return "", ""
    efforts = native_models.get(server_default)
    if not isinstance(efforts, (list, tuple)) or not efforts:
        return "", ""
    return server_default, "low" if "low" in efforts else ""


def configured_appointment_model(rpc, cwd, catalog):
    """Resolve an unqualified default on this workspace before creating a thread."""
    reply = rpc.call("config/read", {"cwd": str(cwd), "includeLayers": False})
    cfg = reply.get("config") if isinstance(reply, dict) else None
    if not isinstance(cfg, dict) or cfg.get("model_provider") not in (None, "openai"):
        raise ValueError("OpenAI appointment model provider is unverified")
    configured = cfg.get("model")
    model = configured if configured not in (None, "") else getattr(catalog, "default", "")
    if model_route(model) is None:
        raise ValueError("Default model route is unverified")
    return model
