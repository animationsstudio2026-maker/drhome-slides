"""HTTP load against a running stack: `uvx locust -f loadtest/locustfile.py --host http://localhost:8000`.

Set PP_TOKEN to an API token (Settings -> API tokens). Hits the pages people and agents use most.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

from locust import HttpUser, between, task  # type: ignore[import-not-found]


class Operator(HttpUser):
    wait_time = between(0.5, 2)

    def on_start(self) -> None:
        self.client.headers["Authorization"] = f"Bearer {os.environ['PP_TOKEN']}"

    @task(5)
    def calendar_week(self) -> None:
        now = datetime.now(UTC)
        self.client.get(
            "/api/v1/calendar",
            params={"from": now.isoformat(), "to": (now + timedelta(days=7)).isoformat()},
            name="/calendar (week)",
        )

    @task(3)
    def coverage(self) -> None:
        self.client.get("/api/v1/coverage?days=7")

    @task(2)
    def publications(self) -> None:
        self.client.get("/api/v1/publications")

    @task(1)
    def analytics(self) -> None:
        self.client.get("/api/v1/analytics/overview?days=28")
