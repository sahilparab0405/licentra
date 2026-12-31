import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import Engine

from app.core.errors import ProblemError
from app.core.tenancy import tenant_connect
from app.jobs import queue
from app.jobs.schemas import JobResponse
from app.modules.identity.dependencies import get_active_org_context, get_engine
from app.modules.identity.service import ActiveOrgContext

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])


@router.get("/{job_id}", status_code=200, response_model=JobResponse)
def get_job(
    job_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> JobResponse:
    """Retrieve observable job state using active-org document-equivalent read access."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        job = queue.get_job_by_id(conn, org_id=context.org.id, job_id=job_id)
    if job is None:
        raise ProblemError(
            status_code=404,
            code="job_not_found",
            title="Job not found",
        )
    return job
