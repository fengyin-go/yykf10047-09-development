# 偏差重新开启与处置回执轮次测试
"""覆盖 D22 场景：办结→重新开启→旧回执可查不可用→新回执继续复核→台账同步。"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing

import pytest

from app.seed import SEED_ROWS
from app.services.deviation import DeviationService
from app.services.observation import ObservationService
from app.services.receipt import ReceiptService
from app.store import store


def _free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _http_get(base: str, path: str) -> tuple[int, dict]:
    # 查询参数可能含中文（字段名），统一做 URL 编码。
    if "?" in path:
        head, query = path.split("?", 1)
        path = head + "?" + urllib.parse.urlencode(
            urllib.parse.parse_qsl(query)
        )
    try:
        with urllib.request.urlopen(base + path, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _http_post(base: str, path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


@pytest.fixture()
def api_server(tmp_path):
    """起一个真实 uvicorn 进程跑 HTTP 接口（环境无 httpx，不能用 TestClient）。"""
    port = _free_port()
    db_path = tmp_path / "api.sqlite3"
    import os
    env = dict(os.environ, WORKBENCH_DB=str(db_path), PYTHONPATH="/workspace/backend")
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
        ],
        cwd="/workspace/backend",
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            status, _ = _http_get(base, "/api/health")
            if status == 200:
                break
        except OSError:
            time.sleep(0.3)
    else:
        proc.terminate()
        raise RuntimeError("测试后端未在限定时间内就绪")
    yield base
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture()
def services(tmp_path):
    # store 是模块级单例；测试里把库文件切到临时路径并重新建表，避免污染默认库。
    store.path = tmp_path / "case.sqlite3"
    with closing(store.connect()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
        db.executemany(
            "INSERT OR IGNORE INTO modules VALUES (?,?)",
            [
                (name, json.dumps(rows, ensure_ascii=False))
                for name, rows in SEED_ROWS.items()
            ],
        )
    yield DeviationService(), ObservationService(), ReceiptService()


def _new_deviation(dev: DeviationService) -> int:
    entry, _ = dev.create_entry({
        "偏差描述": "D22 温控偏差",
        "发现时间": "2026-11-01",
        "影响评估": "复测数据待补",
        "纠正措施": "重新校准后复测",
        "负责人": "王负责",
    })
    return entry["id"]


def _open_round(rcp: ReceiptService, dev: DeviationService, did: int, round_no: int):
    receipt = rcp.round_receipt(did, round_no)
    assert receipt is not None
    result, _ = rcp.run_action(receipt["id"], "受理回执", {"受理时间": "2026-12-03"})
    assert result is not None and result["status"] == "已受理"
    return receipt


def _new_observation(obs: ObservationService, did: int, when: str):
    entry, _ = obs.create_entry({
        "观测时间": when,
        "观测指标": "培养温度",
        "测量数值": "37.0",
        "仪器编号": "恒温箱A",
        "负责人": "李经办",
        "关联偏差": did,
    })
    return entry


class TestReopenRound:
    def test_round_one_close_then_reopen_keeps_old_receipt(self, services):
        dev, obs, rcp = services
        did = _new_deviation(dev)
        assert dev.get_entry(did)["办理轮次"] == 1

        # 第一轮：提交确认自动开出 R1 回执，受理后观测凭回执确认，偏差办结。
        assert dev.run_action(did, "提交确认")[0]["status"] == "待确认"
        r1 = _open_round(rcp, dev, did, 1)
        o1 = _new_observation(obs, did, "2026-11-06")
        assert o1["办理轮次"] == 1
        result, message = obs.run_action(o1["id"], "记录确认", {"receipt_no": r1["回执编号"]})
        assert result is not None and result["status"] == "已确认"
        assert dev.get_entry(did)["status"] == "已确认"

        # 负责人发现迟到的复测证据，申请重新开启：回到处理中，轮次加一，开出 R2。
        result, message = dev.run_action(did, "重新开启")
        assert result is not None
        assert result["status"] == "处理中"
        assert result["办理轮次"] == 2
        r2 = rcp.round_receipt(did, 2)
        assert r2 is not None and r2["status"] == "待受理"
        assert r2["回执编号"] != r1["回执编号"]

        # 已签的上轮回执必须仍按原编号查阅，内容与状态都保留。
        old = rcp.find_by_number(r1["回执编号"])
        assert old is not None
        assert old["回执编号"] == r1["回执编号"]
        assert old["status"] == "已受理"
        assert old["办理轮次"] == 1

    def test_reopen_only_from_confirmed(self, services):
        dev, _, _ = services
        did = _new_deviation(dev)
        # 草稿/处理中均不允许重新开启。
        assert dev.run_action(did, "重新开启")[0] is None
        dev.run_action(did, "提交确认")
        assert dev.run_action(did, "重新开启")[0] is None

    def test_new_round_observation_cannot_use_old_receipt(self, services):
        dev, obs, rcp = services
        did = _new_deviation(dev)
        dev.run_action(did, "提交确认")
        r1 = _open_round(rcp, dev, did, 1)
        o1 = _new_observation(obs, did, "2026-11-06")
        obs.run_action(o1["id"], "记录确认", {"receipt_no": r1["回执编号"]})
        dev.run_action(did, "重新开启")

        # 重新开启后录入一条尚未确认的观测。
        o2 = _new_observation(obs, did, "2026-12-02")
        assert o2["status"] == "草稿" and o2["办理轮次"] == 2

        # 不能拿旧回执办完本轮：观测与偏差都保持原状。
        result, message = obs.run_action(o2["id"], "记录确认", {"receipt_no": r1["回执编号"]})
        assert result is None
        assert "旧回执" in message
        assert obs.get_entry(o2["id"])["status"] == "草稿"
        assert dev.get_entry(did)["status"] == "处理中"

        # 迟到的上一轮确认回包：旧回执本身也不能再受理/办理。
        stale, stale_msg = rcp.run_action(rcp.find_by_number(r1["回执编号"])["id"], "暂停办理")
        assert stale is None and "旧回执" in stale_msg

    def test_new_evidence_receipt_resumes_review(self, services):
        dev, obs, rcp = services
        did = _new_deviation(dev)
        dev.run_action(did, "提交确认")
        r1 = _open_round(rcp, dev, did, 1)
        o1 = _new_observation(obs, did, "2026-11-06")
        obs.run_action(o1["id"], "记录确认", {"receipt_no": r1["回执编号"]})
        dev.run_action(did, "重新开启")
        o2 = _new_observation(obs, did, "2026-12-02")

        # 新回执未受理前同样不能确认观测。
        r2 = rcp.round_receipt(did, 2)
        assert obs.run_action(o2["id"], "记录确认", {"receipt_no": r2["回执编号"]})[0] is None

        # 补齐新证据并受理新回执后，观测可凭新回执继续，偏差再次办结。
        _open_round(rcp, dev, did, 2)
        result, message = obs.run_action(o2["id"], "记录确认", {"receipt_no": r2["回执编号"]})
        assert result is not None and result["status"] == "已确认"
        assert result["关联回执"] == r2["回执编号"]
        assert dev.get_entry(did)["status"] == "已确认"

        # 历史确认仍能解释当时状态：第一轮观测保留已确认与旧回执号。
        history = obs.get_entry(o1["id"])
        assert history["status"] == "已确认"
        assert history["办理轮次"] == 1
        assert history["关联回执"] == r1["回执编号"]

    def test_pause_and_resume_sync_ledger_without_closing(self, services):
        dev, obs, rcp = services
        did = _new_deviation(dev)
        dev.run_action(did, "提交确认")
        _open_round(rcp, dev, did, 1)
        o1 = _new_observation(obs, did, "2026-11-06")
        obs.run_action(o1["id"], "记录确认", {"receipt_no": rcp.round_receipt(did, 1)["回执编号"]})
        dev.run_action(did, "重新开启")

        o2 = _new_observation(obs, did, "2026-12-02")
        paused, _ = obs.run_action(o2["id"], "暂停办理")
        assert paused["status"] == "处理中"
        # 暂停是补证前提交的动作，偏差不会因此被关闭。
        assert dev.get_entry(did)["status"] == "处理中"

        # 上一轮确认中断后恢复原处理。
        resumed, _ = obs.run_action(o2["id"], "恢复办理")
        assert resumed["status"] == "待确认"

        # 受理新回执同样不能关闭刚切到处理中的偏差。
        _open_round(rcp, dev, did, 2)
        assert dev.get_entry(did)["status"] == "处理中"

        actions = [row["action"] for row in dev.get_entry(did)["处置台账"]]
        assert "暂停办理" in actions and "恢复办理" in actions and "受理回执" in actions
        assert all(
            row["status"] != "已确认"
            for row in dev.get_entry(did)["处置台账"]
            if row["action"] in ("暂停办理", "恢复办理", "受理回执")
        )

    def test_ledger_is_append_only_and_round_tagged(self, services):
        dev, obs, rcp = services
        did = _new_deviation(dev)
        dev.run_action(did, "提交确认")
        r1 = _open_round(rcp, dev, did, 1)
        o1 = _new_observation(obs, did, "2026-11-06")
        obs.run_action(o1["id"], "记录确认", {"receipt_no": r1["回执编号"]})
        dev.run_action(did, "重新开启")
        before = len(dev.get_entry(did)["处置台账"])
        r2 = rcp.round_receipt(did, 2)
        rcp.run_action(r2["id"], "受理回执")
        ledger = dev.get_entry(did)["处置台账"]
        assert len(ledger) == before + 1
        assert [row["seq"] for row in ledger] == list(range(1, len(ledger) + 1))
        assert ledger[-1]["round"] == 2
        # 第一轮台账记录原样保留。
        assert any(row["round"] == 1 and row["action"] == "记录确认" for row in ledger)

    def test_observation_requires_receipt(self, services):
        dev, obs, rcp = services
        did = _new_deviation(dev)
        dev.run_action(did, "提交确认")
        o1 = _new_observation(obs, did, "2026-11-06")
        assert obs.run_action(o1["id"], "记录确认", {})[0] is None
        assert obs.run_action(o1["id"], "记录确认", {"receipt_no": "RC-9999-R1"})[0] is None

    def test_unknown_receipt_number_rejected(self, services):
        _, obs, rcp = services
        # 独立观测（无关联偏差）不能走回执确认。
        entry, _ = obs.create_entry({
            "观测时间": "2026-12-01", "观测指标": "X", "测量数值": "1",
            "仪器编号": "无", "负责人": "李经办",
        })
        result, message = obs.run_action(entry["id"], "记录确认", {"receipt_no": "RC-0001-R1"})
        assert result is None and "回执" in message


class TestLedgerApi:
    def test_ledger_endpoint_and_receipt_listing(self, api_server):
        base = api_server
        # 经通用登记接口创建 D22 偏差。
        created = _http_post(base, "/api/deviation", {"values": {
            "偏差描述": "D22 温控偏差",
            "发现时间": "2026-11-01",
            "影响评估": "复测数据待补",
            "纠正措施": "重新校准后复测",
            "负责人": "王负责",
        }})
        did = created["entry"]["id"]
        _http_post(base, f"/api/deviation/{did}/actions", {"action": "提交确认"})
        r1_no = ReceiptService.number_for(did, 1)
        r1_list = _http_get(base, f"/api/receipt?回执编号={r1_no}")[1]["items"]
        r1_id = next(row["id"] for row in r1_list if row["回执编号"] == r1_no)
        _http_post(base, f"/api/receipt/{r1_id}/actions", {"action": "受理回执"})

        obs_created = _http_post(base, "/api/observation", {"values": {
            "观测时间": "2026-11-06",
            "观测指标": "培养温度",
            "测量数值": "37.0",
            "仪器编号": "恒温箱A",
            "负责人": "李经办",
            "关联偏差": did,
        }})
        o1_id = obs_created["entry"]["id"]
        confirmed = _http_post(base, f"/api/observation/{o1_id}/actions", {
            "action": "记录确认", "context": {"receipt_no": r1_no},
        })
        assert confirmed["ok"] is True
        _http_post(base, f"/api/deviation/{did}/actions", {"action": "重新开启"})

        # 台账接口聚合偏差、各轮回执、关联观测与只追加动作。
        status, payload = _http_get(base, f"/api/deviation/{did}/ledger")
        assert status == 200
        assert payload["deviation"]["办理轮次"] == 2
        assert payload["deviation"]["status"] == "处理中"
        assert {row["回执编号"] for row in payload["receipts"]} == {
            ReceiptService.number_for(did, 1), ReceiptService.number_for(did, 2)
        }
        assert any(row["id"] == o1_id for row in payload["observations"])
        assert any(row["action"] == "重新开启" for row in payload["ledger"])

        # 旧回执按原编号仍能在通用列表接口查到。
        listed = _http_get(base, f"/api/receipt?回执编号={r1_no}")[1]
        assert any(item["回执编号"] == r1_no for item in listed["items"])

        # 重新开启后新建观测，动作接口经 context.receipt_no 传旧回执会被拒。
        o2 = _http_post(base, "/api/observation", {"values": {
            "观测时间": "2026-12-02",
            "观测指标": "培养温度",
            "测量数值": "37.1",
            "仪器编号": "恒温箱A",
            "负责人": "李经办",
            "关联偏差": did,
        }})["entry"]
        rejected = _http_post(base, f"/api/observation/{o2['id']}/actions", {
            "action": "记录确认", "context": {"receipt_no": r1_no},
        })
        assert rejected["ok"] is False and "旧回执" in rejected["message"]

        # 台账接口对不存在的偏差返回 404。
        assert _http_get(base, "/api/deviation/999999/ledger")[0] == 404
