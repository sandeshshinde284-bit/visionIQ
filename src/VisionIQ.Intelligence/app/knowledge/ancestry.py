"""Resolve historical code identity from the authorized fix policy and the exact baseline.

No full-branch clone, shared object cache, model call, or fallback to newer history.
The cache holds only immutable commit IDs, not repository objects or credentials.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from app.defect.policy import load_policy
from app.defect.workspace import SHA, _fetch_historical, clone_credentials, run_git
from app.knowledge.historical import HistoricalCodeScope


def ancestry_resolver(settings) -> Callable[[str, str], HistoricalCodeScope]:
    @lru_cache(maxsize=4)
    def resolve(repository_id: str, base_sha: str) -> HistoricalCodeScope:
        if not settings.historical_execution_enabled or not settings.defect_policy_file:
            raise ValueError("Historical ancestry resolution is not configured")
        if not SHA.fullmatch(base_sha):
            raise ValueError("Historical baseline must be a full SHA")
        repository = load_policy(settings.defect_policy_file).repository(repository_id)
        if repository is None:
            raise ValueError("Historical repository is not authorized by the fix policy")
        source = repository.source
        parsed = urlsplit(source)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or "/_git/" not in parsed.path
        ):
            raise ValueError("Historical evidence requires an authorized HTTPS Git repository")
        token = settings.ado_read_pat
        credentials = clone_credentials(
            source, token.get_secret_value() if token else None, settings.ado_org_url
        )
        with tempfile.TemporaryDirectory(prefix="viq-history-") as folder:
            root = Path(folder)
            _fetch_historical(root, source, base_sha, credentials)
            ancestors = tuple(
                run_git(root / "candidate", ["rev-list", base_sha]).splitlines()
            )
        if base_sha not in ancestors or not all(SHA.fullmatch(sha) for sha in ancestors):
            raise ValueError("Historical ancestry could not be verified")
        return HistoricalCodeScope(source.rstrip("/"), ancestors)

    return resolve
