from pathlib import Path

from sqlalchemy.orm import Session

from app.models.document import Document
from app.models.document_chunk import DocumentChunk

from app.services.vector_store_service import (
    upsert_document_chunks,
)

from app.services.text_splitter import split_text


def process_document(db: Session, document: Document) -> Document:
    document_id = document.id
    document.status = "processing"
    document.error_message = None
    db.commit()

    try:
        if document.file_type.lower() != "txt":
            raise ValueError("当前仅支持 TXT 文档")

        file_path = Path(document.file_path)

        if not file_path.is_file():
            raise FileNotFoundError(
                f"文档文件不存在：{file_path}"
            )

        text = file_path.read_text(encoding="utf-8-sig")
        chunks = split_text(text)

        if not chunks:
            raise ValueError("文档内容为空，无法处理")

        # 1. 替换 MySQL 中原有的文本块
        db.query(DocumentChunk).filter(
            DocumentChunk.document_id == document.id
        ).delete(synchronize_session=False)

        chunk_records = []

        for index, content in enumerate(chunks):
            db.add(
                DocumentChunk(
                    document_id=document.id,
                    chunk_index=index,
                    content=content,
                )
            )

            chunk_records.append(
                {
                    "chunk_index": index,
                    "content": content,
                }
            )

        # SQL 先 flush，Chroma 写入成功后在库锁内提交 SQL，最后发布 BM25 版本。
        document.status = "completed"
        document.error_message = None
        db.flush()
        upsert_document_chunks(
            document_id=document_id,
            knowledge_base_id=document.knowledge_base_id,
            chunks=chunk_records,
            db=db,
        )
        db.refresh(document)
        return document

    except Exception as exc:
        db.rollback()

        document = db.query(Document).filter(
            Document.id == document_id
        ).first()

        if document is not None and document.status == "processing":
            document.status = "failed"
            document.error_message = str(exc)[:2000]
            db.commit()
            db.refresh(document)

        raise
