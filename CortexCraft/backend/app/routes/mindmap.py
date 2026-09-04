import io

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from requests.exceptions import ConnectionError as RequestsConnectionError, ReadTimeout as RequestsReadTimeout

from summarizer_app.mindmap import generate_mindmap, generate_tree, json_to_mermaid

router = APIRouter(prefix="/mindmap", tags=["mindmap"])


class MindmapTopicRequest(BaseModel):
    topic: str


@router.post("/upload")
async def upload_file(file: UploadFile = File(...)) -> dict:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Filename missing.")

    # Avoid reading twice: UploadFile.read() se better control ke liye underlying file read
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    bio = io.BytesIO(content)
    bio.filename = file.filename.lower()

    try:
        result = await run_in_threadpool(generate_mindmap, bio)
    except RequestsReadTimeout:
        raise HTTPException(
            status_code=504,
            detail="Ollama timed out responding. Please wait for model loading.",
        )
    except RequestsConnectionError:
        raise HTTPException(
            status_code=503,
            detail="Ollama server is unreachable. Please ensure `ollama serve` is running (localhost:11434).",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Mindmap generate failed: {e}")

    return {
        "filename": file.filename,
        **result,
    }


@router.post("/topic")
async def generate_for_topic(req: MindmapTopicRequest) -> dict:
    topic = (req.topic or "").strip()
    if not topic:
        raise HTTPException(status_code=400, detail="`topic` is required.")

    try:
        tree = await run_in_threadpool(generate_tree, topic)
        mermaid = json_to_mermaid(tree)
    except RequestsReadTimeout:
        raise HTTPException(
            status_code=504,
            detail="Ollama timed out responding. Please wait for model loading.",
        )
    except RequestsConnectionError:
        raise HTTPException(
            status_code=503,
            detail="Ollama server is unreachable. Please ensure `ollama serve` is running (localhost:11434).",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Mindmap topic generate failed: {e}")

    return {"topic": topic, "mermaid": mermaid, "tree": tree}
