"""人工复核领域服务：低置信度预测转人工判定，修正结果凭「复核回流回执」幂等回流到标注工具。

回流链路保证：
1. 同一条复核的「提交复核」无论重复点击还是请求重试，只生成一份回流回执和一条标注样本；
2. 复核确认与样本写入分阶段落库，回执持续记录回流状态（处理中 / 样本处理中 / 已生效 / 失败）；
3. 写入中断或响应丢失后，可凭回执调用恢复接口幂等续做，已存在的样本只会被核对复用，
   不会重复写入，也不会让旧确认在模型侧重复计数；
4. 模型只消费标注工具中「已确认」的回流样本，写入失败或仍在处理中的改判不会冒充可用样本。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

LABEL_MODULE = "label_tool"
REVIEW_MODULE = "human_review"
SOURCE_MODULE = "human_review"

# 回流回执状态
BACKFLOW_NONE = "无需回流"        # 人工判定与原预测一致，不产生训练样本
BACKFLOW_PENDING = "回流处理中"   # 复核已确认，样本尚未核对到（写入中断/待恢复）
BACKFLOW_SAMPLE = "样本处理中"    # 回流样本已写入标注工具，尚未提交确认
BACKFLOW_EFFECTIVE = "样本已生效"  # 关联标注样本已确认，模型可使用且保留来历
BACKFLOW_FAILED = "回流失败"      # 最近一次写入失败，可凭回执恢复


class HumanReviewService(BaseModuleService):
    MODULE = REVIEW_MODULE
    ENTITY = "复核记录"
    OPERATION_TERM = "提交复核"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "原预测分类", "人工判定", "修正原因", "复核人", "登记编号", "负责人",
        "生效版本", "备注说明", "回流状态", "回流回执编号", "回流样本编号",
    ]
    REQUIRED_FIELDS = ["原预测分类", "人工判定", "修正原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交复核": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ------------------------------------------------------------------ actions

    def run_action(
        self,
        entry_id: int,
        action: str,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """重写 run_action：复核状态在本模块事务内落库，回流样本在事务外幂等对账。

        重复提交同一确认请求时，复核状态流转是幂等的，回流对账按复核身份去重，
        因此第二次调用返回同一份回执与同一条样本，不会新增训练样本。
        """
        with store.edit(self.MODULE):
            entry, msg = self._run_action_core(entry_id, action)
            if entry is not None and action == "提交复核":
                self._stamp_receipt(entry, idempotency_key)
                if self._is_correction(entry):
                    entry["回流状态"] = BACKFLOW_PENDING
                else:
                    entry["回流状态"] = BACKFLOW_NONE
                    entry["回流样本ID"] = None
                    entry["回流样本编号"] = ""

        if entry is not None and action == "提交复核" and self._is_correction(entry):
            receipt = self.reconcile_backflow(entry_id)
            fresh = store.find(self.MODULE, entry_id) or entry
            if receipt.get("ok"):
                message = (
                    f"{self.ENTITY}已提交复核；回流回执 {receipt['回执编号']} 对应样本 "
                    f"{receipt.get('样本编号') or receipt.get('样本ID')}（{receipt['回流状态']}），"
                    "可在标注工具按回执编号核对实际来源"
                )
            else:
                message = (
                    f"{self.ENTITY}已提交复核，但回流样本暂未保存：{receipt.get('错误', '未知错误')}；"
                    f"可凭回流回执 {receipt['回执编号']} 续做恢复，不会重复计入模型"
                )
            return fresh, message
        return entry, msg

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        return self._run_action_core(entry_id, action)

    def _run_action_core(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不在可执行范围内"

        if action == "提交复核":
            if entry.get("人工判定") != entry.get("原预测分类"):
                entry["abnormal"] = True
            else:
                entry["abnormal"] = False
            entry["复核人"] = entry.get("复核人") or entry.get("负责人", "系统")
            entry["status"] = "已确认"
            entry["pending"] = False
            return entry, f"{self.ENTITY}已{action}"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    # ------------------------------------------------------------- receipt model

    @staticmethod
    def receipt_no_for(review: dict[str, Any]) -> str:
        """回流回执编号按复核主键稳定生成：复核 H31 → 回执 H31。"""
        return f"H{int(review['id'])}"

    @staticmethod
    def idempotency_key_for(review: dict[str, Any]) -> str:
        return f"human_review:{int(review['id'])}:提交复核"

    def _stamp_receipt(self, review: dict[str, Any], client_key: str | None = None) -> None:
        review["回流回执编号"] = self.receipt_no_for(review)
        review["回流幂等键"] = self.idempotency_key_for(review)
        if client_key:
            review["最近请求键"] = str(client_key)[:128]

    @staticmethod
    def _is_correction(review: dict[str, Any]) -> bool:
        """改判 = 人工判定非空且不同于原预测分类，且修正依据与判定内容齐全（样本有效）。"""
        human = str(review.get("人工判定") or "").strip()
        original = str(review.get("原预测分类") or "").strip()
        reason = str(review.get("修正原因") or "").strip()
        return bool(human) and bool(reason) and human != original

    def _linked_label(self, review: dict[str, Any]) -> dict[str, Any] | None:
        """按全部来历标记查找这次改判已写入的唯一标注样本（兼容旧版备注格式）。"""
        review_id = int(review["id"])
        receipt_no = self.receipt_no_for(review)
        review_no = str(review.get("登记编号") or "").strip()
        legacy_marker = f"HUMA-{review_id:04d}"
        for row in store.rows(LABEL_MODULE):
            if row.get("来源复核ID") == review_id:
                return row
            if str(row.get("回流回执编号") or "") == receipt_no:
                return row
            source_no = str(row.get("来源复核编号") or "").strip()
            if review_no and source_no == review_no:
                return row
            note = str(row.get("备注说明") or "")
            if review_no and review_no in note:
                return row
            if legacy_marker in note:
                return row
        return None

    def _receipt_state(self, review: dict[str, Any], label: dict[str, Any] | None) -> str:
        if not self._is_correction(review):
            return BACKFLOW_NONE
        if review.get("status") == "已撤回":
            return "已撤回"
        if label is None:
            return BACKFLOW_FAILED if review.get("回流状态") == BACKFLOW_FAILED else BACKFLOW_PENDING
        if label.get("status") == "已确认":
            return BACKFLOW_EFFECTIVE
        return BACKFLOW_SAMPLE

    def build_receipt(self, review: dict[str, Any], error: str | None = None) -> dict[str, Any]:
        """汇总复核改判与关联标注样本，形成可核对的回流回执视图（只读）。"""
        label = self._linked_label(review)
        state = self._receipt_state(review, label)
        if error is None and state == BACKFLOW_FAILED:
            error = str(review.get("回流错误") or "") or None
        review_no = str(review.get("登记编号") or f"HUMA-{int(review['id']):04d}")
        receipt_no = self.receipt_no_for(review)
        return {
            "ok": state not in (BACKFLOW_FAILED, BACKFLOW_PENDING),
            "回执编号": receipt_no,
            "幂等键": review.get("回流幂等键") or self.idempotency_key_for(review),
            "复核ID": int(review["id"]),
            "复核编号": review_no,
            "回流状态": state,
            "状态说明": self._state_hint(state, label),
            "原预测分类": review.get("原预测分类", ""),
            "人工判定": review.get("人工判定", ""),
            "修正原因": review.get("修正原因", ""),
            "复核人": review.get("复核人", ""),
            "负责人": review.get("负责人", ""),
            "样本": label,
            "样本ID": label.get("id") if label else review.get("回流样本ID"),
            "样本编号": label.get("登记编号") if label else review.get("回流样本编号", ""),
            "样本状态": label.get("status") if label else "",
            "错误": error or review.get("回流错误", "") or "",
            "可恢复": state in (BACKFLOW_FAILED, BACKFLOW_PENDING) or label is None,
            "可确认样本": bool(label and label.get("status") != "已确认"),
            # 前端据此跳转标注工具列表，按回执/来源编号核对实际来源
            "来源查询": receipt_no,
        }

    @staticmethod
    def _state_hint(state: str, label: dict[str, Any] | None) -> str:
        if state == BACKFLOW_NONE:
            return "人工判定与原预测一致，本次确认不产生修正样本"
        if state == BACKFLOW_PENDING:
            return "复核已确认，回流样本保存尚未完成，可凭回执续做恢复"
        if state == BACKFLOW_FAILED:
            return "回流样本写入失败，已有成果不会丢失，恢复将幂等补写或核对原样本"
        if state == BACKFLOW_SAMPLE:
            return f"修正样本已写入标注工具（{label.get('登记编号', '') if label else ''}），提交标注确认后才会进入模型"
        if state == BACKFLOW_EFFECTIVE:
            return f"修正样本 {label.get('登记编号', '') if label else ''} 已确认生效，模型可按此来历使用"
        return "复核记录已撤回"

    def get_backflow_receipt(self, entry_id: int) -> dict[str, Any] | None:
        review = store.find(self.MODULE, entry_id)
        if review is None:
            return None
        return self.build_receipt(review)

    # ------------------------------------------------------- idempotent reconcile

    def reconcile_backflow(self, entry_id: int) -> dict[str, Any]:
        """幂等对账：确保这次改判恰好有一条带完整来历的标注样本，并回写回执状态。

        可由「提交复核」后的自动回流、重复提交、失败恢复接口共同调用。
        任何调用方重试都不会产生第二条样本。
        """
        review = store.find(self.MODULE, entry_id)
        if review is None:
            return {
                "ok": False, "回执编号": f"H{entry_id}", "复核ID": entry_id,
                "回流状态": BACKFLOW_FAILED, "错误": f"复核记录 {entry_id} 不存在",
                "样本": None, "样本ID": None, "样本编号": "",
            }

        receipt_no = self.receipt_no_for(review)
        self._stamp_receipt(review)

        if not self._is_correction(review):
            with store.edit(self.MODULE):
                current = store.find(self.MODULE, entry_id)
                if current is not None:
                    current["回流状态"] = BACKFLOW_NONE
                    current["回流样本ID"] = None
                    current["回流样本编号"] = ""
                    current["回流错误"] = ""
            return self.build_receipt(store.find(self.MODULE, entry_id) or review)

        try:
            label = self._ensure_label_sample(review)
        except Exception as exc:  # 写入失败必须落为可恢复状态，而不是让确认成果丢失
            # 异常也可能来自事务/补全环节；若已有有效关联样本，既有成果不得因重试失败而丢失
            existing = self._linked_label(review)
            if existing is not None and existing.get("标注类别") and existing.get("原始文本"):
                label = existing
            else:
                error = f"{type(exc).__name__}: {exc}"
                self._mark_review_backflow(entry_id, BACKFLOW_FAILED, error=error)
                return self.build_receipt(store.find(self.MODULE, entry_id) or review, error=error)

        # 样本已存在（含旧数据或并发先到的请求）：来历补全已在标注事务内完成，绝不新建第二条
        state = BACKFLOW_EFFECTIVE if label.get("status") == "已确认" else BACKFLOW_SAMPLE
        self._mark_review_backflow(
            entry_id,
            state,
            sample_id=label.get("id"),
            sample_no=label.get("登记编号", ""),
            error="",
        )
        return self.build_receipt(store.find(self.MODULE, entry_id) or review)

    def recover_backflow(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """客服凭回流回执续做/恢复原确认：幂等补写缺失样本或核对已有样本。"""
        review = store.find(self.MODULE, entry_id)
        if review is None:
            return None, f"{self.ENTITY} {entry_id} 不存在"
        if review.get("status") != "已确认":
            receipt = self.build_receipt(review)
            return receipt, f"复核尚未确认，请先对该记录执行「提交复核」（回执 {receipt['回执编号']}）"
        receipt = self.reconcile_backflow(entry_id)
        if receipt.get("ok"):
            return receipt, (
                f"回流回执 {receipt['回执编号']} 已续做：样本 {receipt.get('样本编号') or receipt.get('样本ID')} "
                f"当前为「{receipt['回流状态']}」，可打开标注工具按来源核对"
            )
        return receipt, f"回流恢复未完成：{receipt.get('错误', '未知错误')}，可再次重试"

    def _feedback_to_label_training(self, review: dict[str, Any]) -> None:
        """兼容旧调用名：回流写入已改为幂等对账，按复核身份复用唯一样本，不重复写入。"""
        self.reconcile_backflow(int(review["id"]))

    def _ensure_label_sample(self, review: dict[str, Any]) -> dict[str, Any]:
        """在标注工具事务内去重并创建回流样本；事务内再次核对，防并发重复写入。"""
        with store.edit(LABEL_MODULE):
            rows = store.rows(LABEL_MODULE)
            existing = self._linked_label(review)
            if existing is not None:
                # 旧版/并发写入的回流样本可能缺少来历字段，在同一事务内补齐并持久化，
                # 核对时复用原样本，保留这次真正生效的来历。
                self._repair_label_provenance(existing, review)
                return existing
            label_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            now = datetime.now(timezone.utc)
            review_no = str(review.get("登记编号") or f"HUMA-{int(review['id']):04d}")
            label = {
                "id": label_id,
                "原始文本": review.get("修正原因", ""),
                "标注类别": review.get("人工判定", ""),
                "标注人员": review.get("复核人") or review.get("负责人", "系统反馈"),
                "标注日期": now.strftime("%Y-%m-%d"),
                "登记编号": f"LABE-{label_id:04d}",
                "负责人": review.get("负责人", ""),
                "生效版本": review.get("生效版本", "v1.0"),
                "备注说明": f"来源：复核修正 {review_no}",
                "来源模块": SOURCE_MODULE,
                "来源类型": "复核改判回流",
                "来源复核ID": int(review["id"]),
                "来源复核编号": review_no,
                "回流回执编号": self.receipt_no_for(review),
                "回流幂等键": self.idempotency_key_for(review),
                "回流写入时间": now.strftime("%Y-%m-%d %H:%M"),
                "status": "草稿",
                "pending": True,
                "abnormal": False,
            }
            rows.append(label)
            return label

    @staticmethod
    def _repair_label_provenance(label: dict[str, Any], review: dict[str, Any]) -> None:
        """旧版/并发写入的回流样本可能缺少来历字段，核对时补齐，保留真正生效的来历。"""
        review_no = str(review.get("登记编号") or f"HUMA-{int(review['id']):04d}")
        label.setdefault("来源模块", SOURCE_MODULE)
        label.setdefault("来源类型", "复核改判回流")
        label.setdefault("来源复核ID", int(review["id"]))
        label.setdefault("来源复核编号", review_no)
        label.setdefault("回流回执编号", HumanReviewService.receipt_no_for(review))
        label.setdefault("回流幂等键", HumanReviewService.idempotency_key_for(review))
        note = str(label.get("备注说明") or "")
        if "来源：复核修正" not in note:
            label["备注说明"] = f"来源：复核修正 {review_no}" + (f"；{note}" if note else "")

    def _mark_review_backflow(
        self,
        entry_id: int,
        state: str,
        *,
        sample_id: int | None = None,
        sample_no: str = "",
        error: str = "",
    ) -> None:
        with store.edit(self.MODULE):
            current = store.find(self.MODULE, entry_id)
            if current is None:
                return
            self._stamp_receipt(current)
            current["回流状态"] = state
            current["回流错误"] = error
            if sample_id is not None:
                current["回流样本ID"] = sample_id
            if sample_no:
                current["回流样本编号"] = sample_no
            if state == BACKFLOW_FAILED and not error:
                current["回流错误"] = "回流样本未找到且补写失败"
