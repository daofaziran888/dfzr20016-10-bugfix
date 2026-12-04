"""Regression tests for review -> label backflow idempotency and failure recovery.

Covers the defect described in the task:
- repeated submit after a lost/interrupted response must write exactly one sample;
- the same confirmation request returns the same receipt and sample;
- a missing/failed sample write is recoverable by the receipt without duplicates;
- in-progress samples are checkable but never used by prediction;
- confirmed backflow samples keep their provenance and enter the model exactly once;
- legacy rows without provenance fields are adopted, not duplicated;
- HTTP receipt/filter endpoints expose the same contract.
"""
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest


@pytest.fixture(autouse=True)
def isolated_store():
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tf:
        db_path = tf.name
    os.environ["WORKBENCH_DB"] = db_path
    for mod in [k for k in list(sys.modules) if k.startswith("app")]:
        del sys.modules[mod]
    yield
    try:
        os.unlink(db_path)
    except OSError:
        pass
    triage = os.path.join(os.path.dirname(db_path), "triage.sqlite3")
    try:
        os.unlink(triage)
    except OSError:
        pass


def _seed_row(module: str, **fields):
    from app.store import store
    with store.edit(module):
        rows = store.rows(module)
        nid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry = {"id": nid, "pending": False, "abnormal": False}
        entry.update(fields)
        rows.append(entry)
    return nid


def _seed_h31_review():
    """The H31 scenario: review primary key 31 / receipt H31."""
    from app.store import store
    with store.edit("human_review"):
        store.rows("human_review").append({
            "id": 31,
            "status": "草稿",
            "pending": True,
            "abnormal": False,
            "原预测分类": "播放体验",
            "人工判定": "内容检索",
            "修正原因": "H31 搜索关键词没有对应结果",
            "复核人": "客服小王",
            "登记编号": "HUMA-0031",
            "负责人": "客服小王",
            "生效版本": "v1.0",
            "备注说明": "H31 场景",
        })


def _h31_labels():
    from app.store import store
    return [r for r in store.rows("label_tool") if r.get("回流回执编号") == "H31"]


class TestBackflowIdempotency:

    def test_duplicate_submit_writes_exactly_one_sample(self, isolated_store):
        from app.services.human_review import HumanReviewService
        from app.store import store
        _seed_h31_review()
        svc = HumanReviewService()

        entry1, msg1 = svc.run_action(31, "提交复核")
        entry2, msg2 = svc.run_action(31, "提交复核")

        assert entry1["status"] == entry2["status"] == "已确认"
        assert entry1["回流回执编号"] == entry2["回流回执编号"] == "H31"
        assert entry1["回流样本ID"] == entry2["回流样本ID"]
        assert _h31_labels().__len__() == 1
        label = _h31_labels()[0]
        assert label["登记编号"] == entry1["回流样本编号"]
        assert label["来源复核ID"] == 31
        assert label["来源复核编号"] == "HUMA-0031"
        assert label["回流幂等键"] == "human_review:31:提交复核"
        # 重复请求给出同一份确认结果（同编号、同样本），消息都指明同一回执
        assert "H31" in msg1 and "H31" in msg2
        assert store.find("human_review", 31)["回流状态"] == "样本处理中"

    def test_same_request_key_returns_same_result_over_http(self, isolated_store):
        from fastapi.testclient import TestClient
        from app.main import app
        _seed_h31_review()
        client = TestClient(app)

        r1 = client.post("/api/human_review/31/actions",
                         json={"action": "提交复核", "idempotency_key": "confirm-h31"})
        r2 = client.post("/api/human_review/31/actions",
                         headers={"Idempotency-Key": "confirm-h31"},
                         json={"action": "提交复核"})
        assert r1.status_code == r2.status_code == 200
        b1, b2 = r1.json(), r2.json()
        assert b1["ok"] and b2["ok"]
        assert b1["entry"]["回流样本ID"] == b2["entry"]["回流样本ID"]
        assert len(_h31_labels()) == 1

    def test_concurrent_duplicate_clicks_create_one_sample(self, isolated_store):
        from app.services.human_review import HumanReviewService
        _seed_h31_review()
        barrier = threading.Barrier(2)
        errors: list[Exception] = []

        def click():
            try:
                barrier.wait(timeout=5)
                HumanReviewService().run_action(31, "提交复核")
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=click) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert not errors, errors
        assert len(_h31_labels()) == 1

    def test_equal_verdict_creates_no_sample(self, isolated_store):
        from app.services.human_review import HumanReviewService
        from app.store import store
        _seed_row("human_review", id=42, 原预测分类="账户登录", 人工判定="账户登录",
                  修正原因="判定一致", 复核人="t", 登记编号="HUMA-0042",
                  负责人="t", 生效版本="v1", 备注说明="", status="草稿",
                  pending=True, abnormal=False)
        entry, _ = HumanReviewService().run_action(42, "提交复核")
        assert entry["回流状态"] == "无需回流"
        assert not [r for r in store.rows("label_tool") if r.get("来源复核ID") == 42]


class TestBackflowRecovery:

    def test_recover_missing_sample_recreates_single(self, isolated_store):
        from app.services.human_review import HumanReviewService
        from app.store import store
        _seed_h31_review()
        svc = HumanReviewService()
        svc.run_action(31, "提交复核")
        assert len(_h31_labels()) == 1

        # 数据库里没有保存样本（写入回滚/丢失），但复核已确认、响应已丢失
        with store.edit("label_tool"):
            store.rows("label_tool")[:] = [
                r for r in store.rows("label_tool") if r.get("回流回执编号") != "H31"
            ]
        assert svc.get_backflow_receipt(31)["回流状态"] == "回流处理中"

        receipt, message = svc.recover_backflow(31)
        assert receipt["ok"] and receipt["回流状态"] == "样本处理中"
        first_id = receipt["样本ID"]
        # 客服凭回执多次续做/重试：始终只有一条
        for _ in range(3):
            receipt, _ = svc.recover_backflow(31)
        assert len(_h31_labels()) == 1
        assert receipt["样本ID"] == first_id or receipt["样本"]["id"] == first_id

    def test_failed_write_is_recoverable_and_keeps_receipt(self, isolated_store):
        from app.services.human_review import HumanReviewService
        from app.store import store
        _seed_h31_review()
        svc = HumanReviewService()
        svc.run_action(31, "提交复核")
        with store.edit("label_tool"):
            store.rows("label_tool")[:] = [
                r for r in store.rows("label_tool") if r.get("回流回执编号") != "H31"
            ]

        def boom(_review):
            raise RuntimeError("simulated disk failure")

        svc._ensure_label_sample = boom  # type: ignore[method-assign]
        receipt = svc.reconcile_backflow(31)
        assert receipt["ok"] is False
        assert receipt["回流状态"] == "回流失败"
        assert "simulated disk failure" in receipt["错误"]
        assert store.find("human_review", 31)["回流状态"] == "回流失败"
        assert not _h31_labels()

        # 其他请求失败后的重试恢复：写入恢复后恰好补一条
        del svc._ensure_label_sample
        receipt, message = svc.recover_backflow(31)
        assert receipt["ok"] and receipt["回流状态"] == "样本处理中"
        assert len(_h31_labels()) == 1
        assert "H31" in message

    def test_existing_valid_sample_survives_later_failure(self, isolated_store):
        from app.services.human_review import HumanReviewService
        _seed_h31_review()
        svc = HumanReviewService()
        svc.run_action(31, "提交复核")
        label_id = _h31_labels()[0]["id"]

        def boom(_review):
            raise RuntimeError("other request failed")

        svc._ensure_label_sample = boom  # type: ignore[method-assign]
        receipt = svc.reconcile_backflow(31)
        # 已有有效成果不得因重试失败而丢失或被标记为不可恢复
        assert receipt["ok"] and receipt["回流状态"] == "样本处理中"
        assert receipt["样本"]["id"] == label_id
        assert len(_h31_labels()) == 1

    def test_legacy_row_without_provenance_is_adopted_not_duplicated(self, isolated_store):
        from app.services.human_review import HumanReviewService
        from app.store import store
        _seed_h31_review()
        svc = HumanReviewService()
        svc.run_action(31, "提交复核")
        # 模拟旧版本代码写入的样本：只有备注里的 HUMA-0031 来源标记
        with store.edit("label_tool"):
            rows = store.rows("label_tool")
            rows[:] = [r for r in rows if r.get("回流回执编号") != "H31"]
            nid = max(int(r["id"]) for r in rows) + 1
            rows.append({
                "id": nid, "原始文本": "H31 搜索关键词没有对应结果", "标注类别": "内容检索",
                "标注人员": "旧版回流", "标注日期": "2026-12-01", "登记编号": f"LABE-{nid:04d}",
                "负责人": "客服小王", "生效版本": "v1.0",
                "备注说明": "来源：复核修正 HUMA-0031",
                "status": "草稿", "pending": True, "abnormal": False,
            })
            legacy_id = nid

        receipt = svc.reconcile_backflow(31)
        assert receipt["样本ID"] == legacy_id
        assert receipt["样本"]["回流回执编号"] == "H31"
        assert receipt["样本"]["来源复核ID"] == 31
        linked = [r for r in store.rows("label_tool")
                  if r.get("来源复核ID") == 31 or "HUMA-0031" in str(r.get("备注说明", ""))]
        assert len(linked) == 1


class TestSampleLifecycleAndModel:

    def test_processing_sample_not_in_dataset_or_prediction(self, isolated_store):
        from app.services.human_review import HumanReviewService
        from app.services.label_tool import LabelToolService
        from app.services.intent_predict import IntentPredictService
        _seed_h31_review()
        HumanReviewService().run_action(31, "提交复核")

        dataset = LabelToolService().get_training_dataset()
        assert not any(d["text"] == "H31 搜索关键词没有对应结果" for d in dataset)

        # 仅有一个无关关键词样本时，草稿回流样本（及未回流的复核行）不得影响预测
        _seed_row("category", 类别名称="播放体验", 关键词集="视频播放卡顿",
                  优先级="1", 启用状态="已启用", status="已确认", 登记编号="C1",
                  负责人="t", 生效版本="v1", 备注说明="")
        _seed_row("keyword_lib", 关键词="视频播放卡顿", 所属类别="播放体验",
                  匹配权重="1.0", status="已确认", 登记编号="K1", 添加日期="2026-12-03",
                  负责人="t", 生效版本="v1", 备注说明="")
        _seed_row("category", 类别名称="内容检索", 关键词集="",
                  优先级="2", 启用状态="已启用", status="已确认", 登记编号="C2",
                  负责人="t", 生效版本="v1", 备注说明="")
        result = IntentPredictService().predict_intent("H31 搜索关键词没有对应结果")
        assert result["需人工复核"] is True
        assert result["预测分类"] != "内容检索" or "低置信度" in str(result["预测分类"])

    def test_confirmed_backflow_sample_becomes_effective_with_provenance(self, isolated_store):
        from app.services.human_review import HumanReviewService
        from app.services.label_tool import LabelToolService
        from app.services.intent_predict import IntentPredictService
        _seed_h31_review()
        hr = HumanReviewService()
        hr.run_action(31, "提交复核")
        label = _h31_labels()[0]

        updated, msg = LabelToolService().run_action(label["id"], "提交标注")
        assert updated["status"] == "已确认"
        assert updated["回流回执编号"] == "H31"
        assert updated["来源复核编号"] == "HUMA-0031"

        receipt = hr.get_backflow_receipt(31)
        assert receipt["回流状态"] == "样本已生效" and receipt["ok"]
        from app.store import store
        assert store.find("human_review", 31)["回流状态"] == "样本已生效"

        dataset = LabelToolService().get_training_dataset()
        assert {"text": "H31 搜索关键词没有对应结果", "label": "内容检索"} in dataset

        # 模型随后确认该样本时，真正生效的来历就是这条回流样本
        _seed_row("category", 类别名称="内容检索", 关键词集="搜索,检索",
                  优先级="1", 启用状态="已启用", status="已确认", 登记编号="C9",
                  负责人="t", 生效版本="v1", 备注说明="")
        _seed_row("threshold", 参数名称="min_confidence", 当前阈值="0.05", status="已确认",
                  生效时间="2026-12-03", 调整原因="x", 登记编号="T1", 负责人="t",
                  生效版本="v1", 备注说明="")
        _seed_row("threshold", 参数名称="confidence_margin", 当前阈值="0.01", status="已确认",
                  生效时间="2026-12-03", 调整原因="x", 登记编号="T2", 负责人="t",
                  生效版本="v1", 备注说明="")
        result = IntentPredictService().predict_intent("H31 搜索关键词没有对应结果")
        assert result["预测分类"] == "内容检索"
        assert result["参考样本"] == "H31 搜索关键词没有对应结果"

    def test_failed_write_review_never_counts_as_model_sample(self, isolated_store):
        """数据库没有保存样本、复核响应丢失后的恢复场景：旧确认不能直接被模型计数。"""
        from app.services.intent_predict import IntentPredictService
        from app.services.label_tool import LabelToolService
        # 一条已确认的改判复核，但回流样本写入失败（label_tool 中没有对应行）
        _seed_row("human_review", id=77, 原预测分类="播放体验", 人工判定="内容检索",
                  修正原因="独特恢复校验文本量子", 复核人="t", 登记编号="HUMA-0077",
                  负责人="t", 生效版本="v1", 备注说明="", status="已确认",
                  pending=False, abnormal=True, 回流状态="回流失败")
        dataset = LabelToolService().get_training_dataset()
        assert not any(d["text"] == "独特恢复校验文本量子" for d in dataset)

        _seed_row("category", 类别名称="播放体验", 关键词集="视频",
                  优先级="1", 启用状态="已启用", status="已确认", 登记编号="C1",
                  负责人="t", 生效版本="v1", 备注说明="")
        _seed_row("keyword_lib", 关键词="视频播放", 所属类别="播放体验",
                  匹配权重="1.0", status="已确认", 登记编号="K1", 添加日期="2026-12-03",
                  负责人="t", 生效版本="v1", 备注说明="")
        result = IntentPredictService().predict_intent("独特恢复校验文本量子")
        assert result["需人工复核"] is True

    def test_repeated_label_confirm_does_not_duplicate_keyword(self, isolated_store):
        from app.services.label_tool import LabelToolService
        from app.store import store
        svc = LabelToolService()
        entry, missing = svc.create_entry({
            "原始文本": "退款进度很慢", "标注类别": "支付退款", "标注人员": "标注员A",
        })
        assert not missing
        svc.run_action(entry["id"], "提交标注")
        svc.run_action(entry["id"], "提交标注")
        svc.run_action(entry["id"], "提交标注")
        markers = [r for r in store.rows("keyword_lib")
                   if f"LABE-{entry['id']:04d}" in str(r.get("备注说明", ""))]
        assert len(markers) == 1


class TestBackflowHttpAndFilters:

    def test_receipt_and_source_filter_endpoints(self, isolated_store):
        from fastapi.testclient import TestClient
        from app.main import app
        _seed_h31_review()
        client = TestClient(app)
        client.post("/api/human_review/31/actions", json={"action": "提交复核"})

        r = client.get("/api/human_review/31/backflow")
        assert r.status_code == 200
        receipt = r.json()
        assert receipt["回执编号"] == "H31"
        assert receipt["回流状态"] == "样本处理中"
        assert receipt["样本"]["回流回执编号"] == "H31"

        r = client.get("/api/label_tool", params={"source": "H31"})
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 1 and items[0]["回流回执编号"] == "H31"

        r = client.get("/api/label_tool", params={"回流回执编号": "H31"})
        assert len(r.json()["items"]) == 1

        r = client.post("/api/human_review/31/backflow/recover")
        assert r.status_code == 200 and r.json()["ok"] is True
        assert len([i for i in client.get("/api/label_tool", params={"source": "H31"}).json()["items"]]) == 1

        assert client.get("/api/human_review/4040/backflow").status_code == 404

    def test_label_list_source_filter_service(self, isolated_store):
        from app.services.label_tool import LabelToolService
        _seed_h31_review()
        from app.services.human_review import HumanReviewService
        HumanReviewService().run_action(31, "提交复核")
        items, total = LabelToolService().list_entries(source="H31")
        assert total == 1 and items[0]["id"] == _h31_labels()[0]["id"]
        items, total = LabelToolService().list_entries(source="HUMA-0031")
        assert total == 1
