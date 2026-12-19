"""Fail-closed permission checks for automatically resumed sessions."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import ntpath
import os
import posixpath

from .paths import key as _windows_key

_APPROVAL_POLICIES = frozenset({"untrusted", "on-request", "never"})
_GRANULAR_REQUIRED = frozenset({"mcp_elicitations", "rules", "sandbox_approval"})
_GRANULAR_FIELDS = _GRANULAR_REQUIRED | {"skill_approval", "request_permissions"}
_METADATA = frozenset({".git", ".agents", ".codex", ".aws"})
_TEMP_FIELDS = {"slash_tmp": "excludeSlashTmp", "tmpdir": "excludeTmpdirEnvVar"}
_BUILTIN_PROFILE = {
    "workspaceWrite": ":workspace",
    "readOnly": ":read-only",
    "dangerFullAccess": ":danger-full-access",
}


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate object key")
        out[key] = value
    return out


def _reject_constant(_value):
    raise ValueError("non-finite JSON value")


def _strict_load(value):
    return json.loads(value, object_pairs_hook=_unique_object, parse_constant=_reject_constant)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def valid_approval(value):
    if isinstance(value, str):
        return value in _APPROVAL_POLICIES
    if not isinstance(value, dict) or set(value) != {"granular"}:
        return False
    granular = value["granular"]
    return (
        isinstance(granular, dict)
        and _GRANULAR_REQUIRED <= set(granular) <= _GRANULAR_FIELDS
        and all(type(flag) is bool for flag in granular.values())
    )


def _decode_saved(saved_sandbox_json, saved_approval):
    try:
        saved = _strict_load(saved_sandbox_json) if isinstance(saved_sandbox_json, str) else saved_sandbox_json
        _canonical(saved)
    except (TypeError, ValueError) as exc:
        raise PermissionError("Saved sandbox policy is invalid") from exc
    if not isinstance(saved, dict) or saved.get("type") not in ("managed", "disabled", "external"):
        raise PermissionError("Saved sandbox policy is unknown")
    if saved["type"] == "managed" and (
        not isinstance(saved.get("file_system"), dict) or saved.get("network") not in ("restricted", "enabled")
    ):
        raise PermissionError("Permission state is incomplete")
    try:
        approval = _strict_load(saved_approval) if (
            isinstance(saved_approval, str) and saved_approval.lstrip().startswith(("{", "["))
        ) else saved_approval
    except (TypeError, ValueError) as exc:
        raise PermissionError("Saved approval policy is invalid") from exc
    if not valid_approval(approval):
        raise PermissionError("Saved approval policy is invalid")
    return saved, approval


def permission_fingerprint(saved_sandbox_json, saved_approval):
    """Hash the recorded policy, not its possibly lossy legacy-wire projection.

    Stable object order; preserve permission rule-list order and every recorded flag.
    """
    saved, approval = _decode_saved(saved_sandbox_json, saved_approval)
    canonical = _canonical({"sandbox": saved, "approval": approval})
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _permission_path(value):
    if not isinstance(value, str):
        return None
    result = _windows_key(value)
    if result is not None:
        return ("windows", result)
    if os.name != "nt" and value.startswith("/") and not value.startswith("//") and not (
        any(part in (".", "..") for part in value.split("/"))
        or chr(0) in value or "\\" in value
    ):
        return ("posix", posixpath.normpath(value))
    return None


def _metadata_children(keys):
    result = set()
    for system, path in keys:
        join = ntpath.join if system == "windows" else posixpath.join
        result.update((system, join(path, basename)) for basename in _METADATA)
    return result


@dataclass(frozen=True)
class _LegacyScope:
    kind: str
    network: bool = False
    roots: tuple = ()
    root_keys: frozenset = frozenset()
    specials: frozenset = frozenset()


def _legacy_scope(saved, cwd):
    """Allow only a provable workspace policy, not an approximation of a custom profile."""
    if saved["type"] == "disabled":
        if set(saved) != {"type"}:
            raise PermissionError("Saved sandbox policy is unknown")
        return _LegacyScope("dangerFullAccess")
    if saved["type"] != "managed" or set(saved) != {"type", "file_system", "network"}:
        raise PermissionError("Saved sandbox policy cannot be restored exactly")

    fs = saved["file_system"]
    if (
        fs.get("type") != "restricted"
        or not set(fs) <= {"type", "entries", "read_only", "glob_scan_max_depth"}
        or fs.get("glob_scan_max_depth") is not None
    ):
        raise PermissionError("Managed file-system policy is unknown")
    entries = fs.get("entries")
    if not isinstance(entries, list) or not entries:
        raise PermissionError("Saved filesystem scope cannot be represented")
    roots = []
    root_keys = set()
    read_keys = set()
    skip_missing_reads = set()
    specials = set()
    global_read = False
    for entry in entries:
        if (
            not isinstance(entry, dict) or not {"path", "access"} <= set(entry)
            or not set(entry) <= {"path", "access", "missing_path_behavior"}
        ):
            raise PermissionError("Unknown filesystem entry")
        access = entry["access"]
        if access in ("none", "deny"):
            raise PermissionError("Saved filesystem denies cannot be represented")
        if access not in ("read", "write"):
            raise PermissionError("Unknown filesystem entry")
        place = entry["path"]
        if not isinstance(place, dict):
            raise PermissionError("Unknown filesystem entry")
        if entry.get("missing_path_behavior") is not None and (
            access != "read" or place.get("type") != "path" or entry["missing_path_behavior"] != "skip"
        ):
            raise PermissionError("Unknown filesystem entry")
        if place.get("type") == "path" and set(place) == {"type", "path"}:
            raw = place["path"]
            key = _permission_path(raw)
            if key is None or key in read_keys or key in root_keys:
                raise PermissionError("Unknown or ambiguous filesystem path")
            if access == "write":
                roots.append(raw)
                root_keys.add(key)
            else:
                read_keys.add(key)
                if entry.get("missing_path_behavior") == "skip":
                    skip_missing_reads.add(key)
            continue

        special = place.get("value")
        if (
            place.get("type") != "special" or set(place) != {"type", "value"}
            or not isinstance(special, dict) or set(special) != {"kind"}
        ):
            raise PermissionError("Unknown filesystem entry")
        target = special["kind"]
        if target == "root" and access == "read" and not global_read:
            global_read = True
        elif target in ("slash_tmp", "tmpdir") and access == "write" and target not in specials:
            specials.add(target)
        else:
            raise PermissionError("Unsupported special filesystem location")

    if not global_read:
        raise PermissionError("Saved filesystem scope cannot be represented")
    read_only = not (roots or specials)
    if "read_only" in fs and fs["read_only"] is not read_only:
        raise PermissionError("Saved filesystem scope cannot be represented")
    if read_only:
        if read_keys:
            raise PermissionError("Saved filesystem scope cannot be represented")
        return _LegacyScope("readOnly", saved["network"] == "enabled")

    # WorkspaceWrite implicitly grants cwd. Never synthesize a new writable cwd.
    cwd_key = _permission_path(cwd)
    if cwd_key is None or cwd_key not in root_keys or any(
        system != cwd_key[0] for system, _path in root_keys
    ):
        raise PermissionError("Working directory was not writable")

    # These four direct descendants are workspace-write's built-in metadata
    # protections. An arbitrary read rule is NOT redundant: a more specific
    # read can block writes through a broader writable root (including an
    # implicit temp root). Never drop one when translating to the legacy wire.
    # OpenAI codex-rs/protocol/src/permissions.rs workspace_write_template and
    # from_legacy_sandbox_policy_for_cwd define the legacy protection set.
    protected = _metadata_children(root_keys)
    if not read_keys <= protected or read_keys != skip_missing_reads or protected & root_keys:
        raise PermissionError("Saved filesystem read restrictions cannot be represented")

    # Also reject a writable descendant of a protected path. Do not silently
    # drop a conflicting explicit rule using basename-only comparisons.
    for system, root in root_keys:
        sep = "\\" if system == "windows" else "/"
        if any(source == system and root.startswith(path + sep) for source, path in protected):
            raise PermissionError("Saved filesystem read restrictions cannot be represented")

    return _LegacyScope(
        "workspaceWrite", saved["network"] == "enabled", tuple(roots),
        frozenset(root_keys), frozenset(specials),
    )


def workspace_resume_params(saved_permissions, cwd):
    """Project only the fully known legacy workspace-write shape already supported by CCC."""
    if not isinstance(saved_permissions, tuple) or len(saved_permissions) != 2:
        raise PermissionError("Permission state is incomplete")
    saved, _approval = _decode_saved(*saved_permissions)
    scope = _legacy_scope(saved, cwd)
    # Defaults can be safely reconstructed only for restricted network and
    # both legacy temp grants. Otherwise inherit and verify; never change them.
    if scope.kind == "workspaceWrite" and not scope.network and scope.specials == set(_TEMP_FIELDS):
        return {"sandbox": "workspace-write", "runtimeWorkspaceRoots": list(scope.roots)}
    return None


def _check_named_profile(resumed, expected):
    profile = resumed.get("activePermissionProfile")
    if profile is None:
        return
    if (
        not isinstance(profile, dict)
        or not set(profile) <= {"id", "extends"}
        or profile.get("id") != _BUILTIN_PROFILE[expected]
        or profile.get("extends") is not None
    ):
        # A named custom profile's full rules/reviewer origin are not present in
        # the legacy projection or in the old queue's saved DB permission pair.
        raise PermissionError("Resumed custom permission profile cannot be verified")


def _check_read_access(actual, field):
    if field in actual and actual[field] != {"type": "fullAccess"}:
        raise PermissionError("Resumed read access does not match the saved policy")


def verify(saved_sandbox_json, saved_approval, resumed):
    """Confirm the effective legacy-wire policy without widening original authority."""
    if not isinstance(resumed, dict):
        raise PermissionError("Permission state is incomplete")
    saved, approval = _decode_saved(saved_sandbox_json, saved_approval)
    scope = _legacy_scope(saved, resumed.get("cwd"))

    actual = resumed.get("sandbox")
    if not isinstance(actual, dict) or actual.get("type") != scope.kind:
        raise PermissionError("Resumed sandbox permissions do not match the saved policy")
    _check_named_profile(resumed, scope.kind)
    if scope.kind == "dangerFullAccess":
        if set(actual) != {"type"}:
            raise PermissionError("Codex returned an unknown or incomplete sandbox policy")
    else:
        if actual.get("networkAccess") is not scope.network:
            raise PermissionError("Network policy changed or could not be confirmed")
        if scope.kind == "readOnly":
            if set(actual) - {"type", "networkAccess", "access"}:
                raise PermissionError("Codex returned an unknown or incomplete sandbox policy")
            _check_read_access(actual, "access")
        else:
            if set(actual) - {"type", "networkAccess", "writableRoots", "readOnlyAccess", *_TEMP_FIELDS.values()}:
                raise PermissionError("Codex returned an unknown or incomplete sandbox policy")
            _check_read_access(actual, "readOnlyAccess")
            for temp, field in _TEMP_FIELDS.items():
                if actual.get(field) is not (temp not in scope.specials):
                    raise PermissionError("Temporary write scope changed")
            raw = actual.get("writableRoots")
            if not isinstance(raw, list):
                raise PermissionError("Missing write permissions")
            after = {_permission_path(path) for path in raw}
            if None in after or len(after) != len(raw):
                raise PermissionError("Write locations changed")
            after.add(_permission_path(resumed.get("cwd")))
            if after != scope.root_keys:
                raise PermissionError("Write locations changed")
            # When the server exposes selected runtime roots separately, they
            # are part of resolving built-in workspace permissions too.
            if "runtimeWorkspaceRoots" in resumed:
                raw_runtime = resumed["runtimeWorkspaceRoots"]
                if not isinstance(raw_runtime, list):
                    raise PermissionError("Runtime workspace roots do not match the saved policy")
                runtime = {_permission_path(path) for path in raw_runtime}
                if (
                    None in runtime or len(runtime) != len(raw_runtime) or not runtime <= scope.root_keys
                    or (not scope.network and scope.specials == set(_TEMP_FIELDS) and runtime != scope.root_keys)
                ):
                    raise PermissionError("Runtime workspace roots do not match the saved policy")

    current_approval = resumed.get("approvalPolicy")
    if not valid_approval(current_approval) or type(approval) is not type(current_approval) or approval != current_approval:
        raise PermissionError("Resumed approval policy does not match the saved policy")
    return True
