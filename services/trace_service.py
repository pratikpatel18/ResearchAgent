"""Repository functions. Added as each phase needs them; parameterised SQL only."""
import json
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def create_run(
    s: AsyncSession, query: str, report_type: str = "competitor_brief",
    config: dict | None = None, max_iterations: int = 3, api_key_id: uuid.UUID | None = None,
) -> uuid.UUID:
    row = await s.execute(
        text(
            "INSERT INTO research_runs (query, report_type, config, max_iterations, api_key_id) "
            "VALUES (:q, CAST(:rt AS report_type), CAST(:cfg AS jsonb), :mi, :ak) RETURNING id"
        ),
        {"q": query, "rt": report_type, "cfg": json.dumps(config or {}), "mi": max_iterations, "ak": api_key_id},
    )
    await s.commit()
    return row.scalar_one()


async def get_run(s: AsyncSession, run_id: uuid.UUID) -> dict | None:
    row = (await s.execute(text("SELECT * FROM research_runs WHERE id = :id"), {"id": run_id})).mappings().first()
    return dict(row) if row else None


async def update_run_status(
    s: AsyncSession, run_id: uuid.UUID, status: str, outcome: str | None = None,
    error_code: str | None = None, error_message: str | None = None,
) -> None:
    await s.execute(
        text(
            "UPDATE research_runs SET status = CAST(:st AS run_status), outcome = CAST(:oc AS run_outcome), "
            "error_code = :ec, error_message = :em, "
            "started_at = CASE WHEN :st = 'running' THEN now() ELSE started_at END, "
            "completed_at = CASE WHEN :st IN ('completed','failed','cancelled') THEN now() ELSE completed_at END "
            "WHERE id = :id"
        ),
        {"id": run_id, "st": status, "oc": outcome, "ec": error_code, "em": error_message},
    )
    await s.commit()
