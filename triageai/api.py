"""HTTP API. It has no login, so keep it on your own machine."""
from collections.abc import Iterator
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import config, pipeline, service
from .gitrepo import GitRepo

app = FastAPI(title="TriageAI")


class BugReport(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=65_536)
    use_llm: bool = False


class Decision(BaseModel):
    decision: Literal["approve", "reject"]


def db() -> Iterator[psycopg.Connection]:
    with psycopg.connect(config.DATABASE_URL) as conn:
        yield conn


Conn = Annotated[psycopg.Connection, Depends(db)]


@app.get("/health")
def health(conn: Conn) -> dict:
    conn.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/stats")
def stats(conn: Conn) -> dict:
    return service.stats(conn, pipeline.repo_id(conn, config.REPO_SLUG))


@app.post("/triage", status_code=201)
def create(report: BugReport, conn: Conn) -> dict:
    rid = pipeline.repo_id(conn, config.REPO_SLUG)
    try:
        return service.triage(conn, rid, GitRepo(config.REPO_PATH), report.title, report.body, report.use_llm)
    except service.NotReady as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/triage/{triage_id}")
def read(triage_id: int, conn: Conn) -> dict:
    found = service.get(conn, pipeline.repo_id(conn, config.REPO_SLUG), triage_id)
    if found is None:
        raise HTTPException(404, "No such triage")
    return found


@app.post("/triage/{triage_id}/decision")
def decide(triage_id: int, body: Decision, conn: Conn) -> dict:
    rid = pipeline.repo_id(conn, config.REPO_SLUG)
    if service.get(conn, rid, triage_id) is None:
        raise HTTPException(404, "No such triage")
    if not service.decide(conn, rid, triage_id, body.decision == "approve"):
        raise HTTPException(409, "This triage already has a decision")
    return service.get(conn, rid, triage_id)
