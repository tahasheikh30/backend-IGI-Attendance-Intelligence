from fastapi import APIRouter, File, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.api.dependencies import Admin, Uploads

router = APIRouter(prefix="/api", tags=["uploads"])


@router.post("/upload")
async def upload(admin: Admin, uploads: Uploads, file: UploadFile = File(...)) -> dict:
    uploads.validate_filename(file.filename)
    if file.size is not None:
        uploads.validate_size(file.size)  # refuse an oversized file before reading it into memory
    # Read one byte past the limit: a client that lies about (or omits) the size still cannot make us buffer more.
    contents = await file.read(uploads.max_bytes + 1)
    uploads.validate_size(len(contents))
    # Parsing and saving a spreadsheet is slow, blocking work: run it on a worker thread so it
    # cannot stall every other request on the event loop.
    return await run_in_threadpool(uploads.import_export, admin, contents, file.filename)


@router.get("/uploads")
def list_uploads(admin: Admin, uploads: Uploads) -> list[dict]:
    return uploads.history()


@router.delete("/uploads/{batch_id}")
def delete_upload(batch_id: int, admin: Admin, uploads: Uploads) -> dict:
    return uploads.delete(admin, batch_id)
