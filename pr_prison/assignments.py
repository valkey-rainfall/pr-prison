"""assignments.yaml: PR number -> attendee login, plus a shared pool.

    assignments:
      1234: alice
      1240: bob
    pool: [1301, 1302]

A missing file is fine (no assignments yet). A PR listed twice in
`assignments` is an error, because each PR must be in exactly one chunk.
Only room-level totals leave this module through state.json; logins are
used for nothing but counting attendees.
"""

from __future__ import annotations

from pathlib import Path

import yaml


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise ValueError(f"PR {key} is listed more than once (line {key_node.start_mark.line + 1})")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def parse_assignments(text):
    raw = yaml.load(text, Loader=_UniqueKeyLoader) or {}  # noqa: S506 - SafeLoader subclass
    if not isinstance(raw, dict):
        raise ValueError("the file must be a mapping with 'assignments' and 'pool'")
    if not isinstance(raw.get("assignments") or {}, dict):
        raise ValueError("'assignments' must be a mapping of PR number to login")
    if not isinstance(raw.get("pool") or [], list):
        raise ValueError("'pool' must be a list of PR numbers")
    unknown = set(raw) - {"assignments", "pool"}
    if unknown:
        raise ValueError(f"unknown keys: {', '.join(sorted(map(str, unknown)))}")
    mapping = {}
    for number, login in (raw.get("assignments") or {}).items():
        try:
            n = int(str(number).lstrip("#"))
        except ValueError:
            raise ValueError(f"bad PR number {number!r}") from None
        if not login or not isinstance(login, str):
            raise ValueError(f"PR {n} has no attendee login")
        mapping[n] = login.strip()
    pool = []
    for number in raw.get("pool") or []:
        try:
            n = int(str(number).lstrip("#"))
        except ValueError:
            raise ValueError(f"bad pool PR number {number!r}") from None
        if n not in pool:
            pool.append(n)
    warnings = []
    both = sorted(set(pool) & set(mapping))
    if both:
        warnings.append(f"{len(both)} pool PRs are also assigned")
    return {"loaded": True, "assigned": mapping, "pool": pool, "warnings": warnings}


def load_assignments(path):
    p = Path(path)
    if not p.is_file():
        return {"loaded": False, "assigned": {}, "pool": [], "warnings": []}
    try:
        return parse_assignments(p.read_text())
    except ValueError as e:
        return {"loaded": False, "assigned": {}, "pool": [], "warnings": [f"{p.name}: {e}"]}
    except yaml.YAMLError as e:
        # Do not echo YAML context: it can quote logins onto the screen.
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        return {"loaded": False, "assigned": {}, "pool": [], "warnings": [f"{p.name}: invalid YAML{where}"]}
