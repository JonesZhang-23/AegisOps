from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from app.dependencies import require_admin
from app.models.user import User
from app.schemas.research import ResearchTaskRequest, WikiResearchRequest
from app.services.research_memory_service import list_evidence, save_evidence
from app.services.research_eval_service import read_evaluation, read_history, summarize_evaluation
from app.services.research_task_service import ResearchTaskBusy, create_task, get_task, list_tasks, run_task
from app.services.wiki_research_service import run_wiki_research

router = APIRouter(
    prefix="/api/research", tags=["Wiki 研究"], dependencies=[Depends(require_admin)],
)


@router.post("/wiki")
async def wiki_research(request: WikiResearchRequest) -> dict:
    try:
        return await run_wiki_research(
            request.question, request.follow_up_queries, request.max_calls, request.report,
            public_query=request.public_query,
        )
    except TimeoutError as error:
        raise HTTPException(status_code=504, detail="Wiki 研究执行超时") from error
    except Exception as error:
        raise HTTPException(status_code=502, detail="Wiki 研究服务暂时不可用") from error


@router.get("/evaluations/retrieval")
def retrieval_evaluations() -> list[dict]:
    from app.services.retrieval_eval import read_runs
    return [{k: v for k, v in run.items() if k != "details"} for run in read_runs()]


@router.get("/evaluations/latest")
def latest_evaluation() -> dict:
    result = read_evaluation()
    if result is None:
        raise HTTPException(status_code=404, detail="尚未生成评测结果")
    return result


@router.get("/evaluations/history")
def evaluation_history() -> list[dict]:
    return [summarize_evaluation(snapshot) for snapshot in read_history()]


@router.post("/tasks", status_code=201)
def create_research_task(request: ResearchTaskRequest, user: User = Depends(require_admin)) -> dict:
    try:
        return create_task(user.id, request)
    except LookupError as error:
        raise HTTPException(status_code=404, detail="收藏证据不存在") from error


@router.get("/saved-evidence")
def list_saved_evidence(user: User = Depends(require_admin)) -> list[dict]:
    return list_evidence(user.id)


@router.put("/saved-evidence/{task_id}")
def save_research_evidence(task_id: UUID, user: User = Depends(require_admin)) -> dict:
    task = get_task(user.id, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="研究任务不存在")
    entry = save_evidence(user.id, task)
    if entry is None:
        raise HTTPException(status_code=409, detail="该任务没有可收藏的证据")
    return {"id": entry["id"], "saved_at": entry["saved_at"]}


@router.get("/tasks")
def list_research_tasks(user: User = Depends(require_admin)) -> list[dict]:
    return list_tasks(user.id)


@router.get("/tasks/{task_id}")
def read_research_task(task_id: UUID, user: User = Depends(require_admin)) -> dict:
    task = get_task(user.id, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="研究任务不存在")
    return task


@router.post("/tasks/{task_id}/run")
async def run_research_task(task_id: UUID, user: User = Depends(require_admin)) -> dict:
    try:
        task = await run_task(user.id, task_id)
    except ResearchTaskBusy as error:
        raise HTTPException(status_code=409, detail="研究任务正在运行") from error
    except TimeoutError as error:
        raise HTTPException(status_code=504, detail="研究超时，可从任务列表恢复") from error
    except Exception as error:
        raise HTTPException(status_code=502, detail="研究暂时中断，可从任务列表恢复") from error
    if task is None:
        raise HTTPException(status_code=404, detail="研究任务不存在")
    return task
