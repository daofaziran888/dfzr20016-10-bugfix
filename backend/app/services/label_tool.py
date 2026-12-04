"""标注工具领域服务：为意图分类模型提供训练数据标注，支持人工标注和复核回流标注。

复核改判回流生成的样本带稳定来历（来源复核、回流回执编号、幂等键），
只有执行「提交标注」变为「已确认」后才成为模型可用样本；
确认时会把人工复核侧的回流状态推进到「样本已生效」，来历字段始终保留。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

HUMAN_REVIEW_MODULE = "human_review"


class LabelToolService(BaseModuleService):
    MODULE = "label_tool"
    ENTITY = "标注数据"
    OPERATION_TERM = "提交标注"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "原始文本", "标注类别", "标注人员", "标注日期", "登记编号", "负责人",
        "生效版本", "备注说明", "来源模块", "来源复核编号", "回流回执编号",
    ]
    # 跨模块来源核对时允许命中的字段，配合 /api/label_tool?source=H31 使用
    SOURCE_FIELDS = ["登记编号", "来源模块", "来源复核编号", "回流回执编号", "备注说明"]
    REQUIRED_FIELDS = ["原始文本", "标注类别", "标注人员"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交标注": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [f for f in self.REQUIRED_FIELDS if not str(values.get(f) or "").strip()]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["标注日期"] = entry.get("标注日期") or date.today().strftime("%Y-%m-%d")
        entry["登记编号"] = entry.get("登记编号") or f"LABE-{entry['id']:04d}"
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def run_action(
        self,
        entry_id: int,
        action: str,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """分离本模块修改和跨模块关键词同步、复核回执状态推进。"""
        with store.edit(self.MODULE):
            entry, msg = self._run_action_core(entry_id, action)
        if entry and action == "提交标注":
            # 重复确认同一条样本时，副作用只执行一次：关键词同步幂等，复核状态同步幂等
            self._sync_to_keywords(entry)
            self._sync_review_backflow_state(entry)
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

        if action == "提交标注":
            already_confirmed = entry.get("status") == "已确认"
            entry["标注日期"] = date.today().strftime("%Y-%m-%d")
            entry["status"] = "已确认"
            entry["pending"] = False
            if already_confirmed:
                return entry, f"{self.ENTITY}此前已提交标注，返回同一份确认结果"
            return entry, f"{self.ENTITY}已提交标注"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def _sync_to_keywords(self, label: dict[str, Any]) -> None:
        """已确认的标注数据自动同步生成关键词条目；按来源标记幂等去重。"""
        category = label.get("标注类别", "")
        text = label.get("原始文本", "")
        if not category or not text:
            return
        source_marker = f"从标注数据自动生成 LABE-{label['id']:04d}"
        with store.edit("keyword_lib"):
            kw_rows = store.rows("keyword_lib")
            if any(source_marker in str(row.get("备注说明", "")) for row in kw_rows):
                return
            kw_id = max((int(row.get("id", 0)) for row in kw_rows), default=0) + 1
            kw_rows.append({
                "id": kw_id,
                "关键词": text[:50],
                "所属类别": category,
                "匹配权重": "1.0",
                "添加日期": date.today().strftime("%Y-%m-%d"),
                "登记编号": f"KEYW-{kw_id:04d}",
                "负责人": label.get("标注人员", "系统"),
                "生效版本": "v1.0",
                "备注说明": source_marker,
                "status": "草稿",
                "pending": True,
                "abnormal": False,
            })

    def _sync_review_backflow_state(self, label: dict[str, Any]) -> None:
        """回流样本确认生效后，把人工复核回执推进到「样本已生效」，来历字段保留不动。"""
        review_id = label.get("来源复核ID")
        if not review_id or str(label.get("来源模块", "")) != "human_review":
            return
        with store.edit(HUMAN_REVIEW_MODULE):
            review = store.find(HUMAN_REVIEW_MODULE, int(review_id))
            if review is None:
                return
            review["回流状态"] = "样本已生效"
            review["回流样本ID"] = label.get("id")
            review["回流样本编号"] = label.get("登记编号", "")
            review["回流错误"] = ""

    def get_training_dataset(self) -> list[dict[str, str]]:
        """模型训练样本唯一来源：标注工具中已确认的样本。

        复核改判不再直接从 human_review 行取数——那样会把回流写入失败或仍在
        处理中的改判冒充成可用样本。回流样本经标注确认后已在 label_tool 中，
        并携带来历，因此这里天然只返回真正生效的样本。
        """
        dataset: list[dict[str, str]] = []
        for row in store.rows(self.MODULE):
            if row.get("status") == "已确认":
                text = row.get("原始文本", "")
                label = row.get("标注类别", "")
                if text and label:
                    dataset.append({"text": text, "label": label})
        return dataset

    def get_label_distribution(self) -> dict[str, int]:
        distribution: dict[str, int] = {}
        for row in store.rows(self.MODULE):
            cat = row.get("标注类别", "未分类")
            distribution[cat] = distribution.get(cat, 0) + 1
        return distribution
