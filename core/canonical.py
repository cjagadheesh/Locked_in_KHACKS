"""Canonical JSON (plan §4.2): sorted keys, no spaces, floats as fixed-precision strings."""
import hashlib, json, math


def _fix(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite number in canonical JSON")
        return format(value, ".10f")
    if isinstance(value, dict):
        return {k: _fix(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_fix(v) for v in value]
    return value


def canonical(obj):
    return json.dumps(_fix(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()
