"""复核回流回执接口：查询回执、凭回执幂等续做/恢复未完成的回流段。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.schemas import ActionResult
from app.services import service_for

router = APIRouter(prefix="/api/human_review", tags=["复核回流回执"])


@router.get("/{entry_id}/backflow")
def get_backflow_receipt(entry_id: int) -> dict:
    """读取某次复核确认的回流回执：改判内容、回流状态、关联标注样本与来历。"""
    service = service_for("human_review")
    receipt = service.get_backflow_receipt(entry_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"复核记录 {entry_id} 不存在")
    return receipt


@router.post("/{entry_id}/backflow/recover", response_model=ActionResult)
def recover_backflow(entry_id: int) -> ActionResult:
    """凭回执续做/恢复：幂等补写缺失样本或核对已有样本，重复调用结果一致且不新增样本。"""
    service = service_for("human_review")
    receipt, message = service.recover_backflow(entry_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=message)
    return ActionResult(ok=bool(receipt.get("ok", False)), message=message, entry=receipt)
