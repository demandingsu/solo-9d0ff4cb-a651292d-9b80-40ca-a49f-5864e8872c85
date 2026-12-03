"""组合撤回（按组合编号）端到端测试。

覆盖需求：
- 按组合编号撤回；名单冻结「撤回时已落账的学号 / 必修课 / 原确认批次」；
- 重复撤回幂等返回同一份名单；
- 撤回后目录与新试算排除该组合；直接确认、旧试算单确认均拒绝 COMBO_REVOKED；
- 只作废用到该组合的抵认并释放占用记录，原批次其他抵认照常有效；
- 撤回事务失败时目录/抵认/占用/名单全部回滚原状；
- 确认与撤回交错（校验后写入前撤回的 TOCTOU，以及多线程真实竞争）。
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from app import service
from app.db import connect, init_db
from app.errors import APIError
from app.schemas import ConfirmBatchIn, SelectionIn
from app.seed import seed_database


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "revoke_test.db"))
    from app.main import app

    with TestClient(app) as c:
        yield c


def err(resp):
    return resp.json()["error"]


def post_confirm(client: TestClient, student_id: str, selections: list[dict]):
    return client.post(
        "/api/confirmations",
        json={"student_id": student_id, "selections": selections},
    )


def roster_sig(rev: dict) -> list[tuple]:
    return [
        (e["recognition_id"], e["student_id"], e["required_course_id"], e["batch_id"])
        for e in rev["roster"]
    ]


# ---------------------------------------------------------------- 名单与选择性作废

def test_revoke_freezes_roster_voids_only_combo_and_releases_records(client):
    # 整届学生都在用批错的 C21；S2026001 的确认批次里还混着同批 R6→C61
    r = post_confirm(client, "S2026001", [
        {"required_course_id": "R2", "combo_id": "C21"},
        {"required_course_id": "R6", "combo_id": "C61"},
    ])
    assert r.status_code == 201, r.text
    batch_s001 = r.json()["batch_id"]
    assert r.json()["confirmed_count"] == 2

    r = post_confirm(client, "S2026002", [
        {"required_course_id": "R2", "combo_id": "C21"},
    ])
    assert r.status_code == 201, r.text
    batch_s002 = r.json()["batch_id"]

    assert client.post("/api/students", json={"id": "S2026003", "name": "王婷"}).status_code == 201
    r = client.post("/api/students/S2026003/records", json={"ext_code": "MATH-EXT-01"})
    assert r.status_code == 201, r.text
    r = post_confirm(client, "S2026003", [
        {"required_course_id": "R2", "combo_id": "C21"},
    ])
    assert r.status_code == 201, r.text
    batch_s003 = r.json()["batch_id"]

    # 撤回前目录仍含 C21
    cat = client.get("/api/catalog").json()
    r2_before = next(c for c in cat["required_courses"] if c["id"] == "R2")
    assert "C21" in [c["id"] for c in r2_before["combos"]]
    assert cat["revoked_combos"] == []

    # 执行撤回（带原因/操作人）
    r = client.post("/api/combos/C21/revoke", json={
        "reason": "批错组合：单门外校高等数学与工程数学课程目标不一致",
        "operator": "教务-王老师",
    })
    assert r.status_code == 200, r.text
    rev = r.json()
    assert rev["id"].startswith("RV-")
    assert rev["combo_id"] == "C21"
    assert rev["already_revoked"] is False
    assert rev["affected_count"] == 3
    assert rev["student_count"] == 3
    assert rev["released_record_count"] == 3  # 每条 C21 抵认各占用 1 条 MATH-EXT-01

    # 名单按原 recognition 顺序冻结：学号 / 必修课 / 原确认批次齐全
    assert [(e["student_id"], e["required_course_id"], e["combo_id"]) for e in rev["roster"]] == [
        ("S2026001", "R2", "C21"),
        ("S2026002", "R2", "C21"),
        ("S2026003", "R2", "C21"),
    ]
    by_student = {e["student_id"]: e for e in rev["roster"]}
    e1 = by_student["S2026001"]
    assert e1["required_name"] == "工程数学"
    assert e1["batch_id"] == batch_s001  # 原确认批次
    assert e1["confirmed_at"]
    assert [rr["ext_code"] for rr in e1["released_records"]] == ["MATH-EXT-01"]
    assert by_student["S2026002"]["batch_id"] == batch_s002
    assert by_student["S2026003"]["batch_id"] == batch_s003

    # 重复撤回：同一条撤回单、同一份名单
    r2 = client.post("/api/combos/C21/revoke", json={"reason": "重复点击"})
    assert r2.status_code == 200
    rev2 = r2.json()
    assert rev2["id"] == rev["id"]
    assert rev2["already_revoked"] is True and rev2["repeated"] is True
    assert roster_sig(rev2) == roster_sig(rev)

    # GET 撤回查询与列表同样返回同一名单
    got = client.get("/api/combos/C21/revocation").json()
    assert got["id"] == rev["id"]
    assert roster_sig(got) == roster_sig(rev)
    lst = client.get("/api/revocations").json()["revocations"]
    assert len(lst) == 1
    assert lst[0]["id"] == rev["id"]
    assert set(lst[0]["affected_students"]) == {"S2026001", "S2026002", "S2026003"}

    # 目录排除 C21（R2 只剩 C22/C23），并在 revoked_combos 留痕
    cat = client.get("/api/catalog").json()
    r2_after = next(c for c in cat["required_courses"] if c["id"] == "R2")
    assert [c["id"] for c in r2_after["combos"]] == ["C22", "C23"]
    assert sum(len(c["combos"]) for c in cat["required_courses"]) == 13
    assert "C21" in cat["revoked_combo_ids"]
    rc = next(x for x in cat["revoked_combos"] if x["combo_id"] == "C21")
    assert rc["revocation_id"] == rev["id"] and rc["affected_count"] == 3
    assert rc["operator"] == "教务-王老师"

    # 只作废 C21 抵认：S2026001 同批次的 R6→C61 与种子 R3→C31 照旧
    s1 = client.get("/api/students/S2026001").json()
    conf1 = {g["required_course_id"]: g for g in s1["recognitions"]}
    assert set(conf1) == {"R3", "R6"}
    assert conf1["R3"]["combo_id"] == "C31"
    assert conf1["R6"]["combo_id"] == "C61"
    assert conf1["R6"]["batch_id"] == batch_s001  # 原批次里其他抵认仍属同一批次、仍有效
    assert {u["ext_code"] for u in conf1["R6"]["used_records"]} == {"POL-EXT-01"}

    s2 = client.get("/api/students/S2026002").json()
    assert {g["required_course_id"]: g["combo_id"] for g in s2["recognitions"]} == {"R3": "C31"}
    s3 = client.get("/api/students/S2026003").json()
    assert s3["recognitions"] == []

    # R6 占用的记录仍受保护（占用没有被误释放）
    pol = next(r for r in s1["records"] if r["ext_code"] == "POL-EXT-01")
    d = client.delete(f"/api/students/S2026001/records/{pol['id']}")
    assert d.status_code == 409 and err(d)["code"] == "RECORD_IN_USE"

    # 释放的 MATH-EXT-01 可被新组合改用：R1→C11 确认成功
    r = post_confirm(client, "S2026001", [
        {"required_course_id": "R1", "combo_id": "C11"},
    ])
    assert r.status_code == 201, r.text
    s1b = client.get("/api/students/S2026001").json()
    r1_conf = next(g for g in s1b["recognitions"] if g["required_course_id"] == "R1")
    assert {u["ext_code"] for u in r1_conf["used_records"]} == {"MATH-EXT-01"}

    # 后续新确认不改变撤回时冻结的名单
    got2 = client.get("/api/combos/C21/revocation").json()
    assert roster_sig(got2) == roster_sig(rev)


def test_planning_options_exclude_revoked_combo(client):
    client.post("/api/combos/C21/revoke")  # 无已落账抵认，空名单撤回
    conn = connect()
    try:
        state = service.state_for_planning(conn, "S2026001")
        r2_opts = [o["combo_id"] for o in state["options_by_req"]["R2"]]
        assert "C21" not in r2_opts
        # C22 只需 MATH-EXT-02（该生有）；C23 还需 MATH-EXT-03（该生无记录，本就不可选）
        assert r2_opts == ["C22"]
        assert "C21" in state["revoked"]
        # 其余必修选项不受影响
        r1_opts = [o["combo_id"] for o in state["options_by_req"]["R1"]]
        assert set(r1_opts) == {"C11", "C12"}  # C13 缺 MATH-EXT-03 记录
    finally:
        conn.close()


# ---------------------------------------------------------------- 撤回后所有入口拒绝

def test_revoked_combo_blocked_in_trial_direct_confirm_and_old_slip(client):
    # 撤回前先建一张含 C21 的旧试算单（当时合规）
    t = client.post("/api/trials", json={
        "student_id": "S2026002",
        "tentative": [{"required_course_id": "R2", "combo_id": "C21"}],
    }).json()
    tid = t["trial_id"]
    assert t["live_check"]["valid"] is True

    r = client.post("/api/combos/C21/revoke", json={"operator": "测试员"})
    assert r.status_code == 200
    rev = r.json()
    assert rev["affected_count"] == 0 and rev["roster"] == []

    cat = client.get("/api/catalog").json()
    r2 = next(c for c in cat["required_courses"] if c["id"] == "R2")
    assert "C21" not in [c["id"] for c in r2["combos"]]

    # 旧试算单复检：stale 且 COMBO_REVOKED
    g = client.get(f"/api/trials/{tid}").json()
    assert g["live_check"]["stale"] is True
    assert g["live_check"]["valid"] is False
    assert any(e["code"] == "COMBO_REVOKED" for e in g["live_check"]["errors"])

    # 凭旧试算单确认 → 409 整批退回，试算置 conflict
    c = client.post(f"/api/trials/{tid}/confirm")
    assert c.status_code == 409 and err(c)["code"] == "BATCH_INVALID"
    codes = [d["code"] for d in err(c)["details"]["errors"]]
    assert "COMBO_REVOKED" in codes
    assert client.get(f"/api/trials/{tid}").json()["status"] == "conflict"

    # 直接确认含 C21 的批次 → 409，一项也不写入
    c2 = post_confirm(client, "S2026002", [
        {"required_course_id": "R2", "combo_id": "C21"},
    ])
    assert c2.status_code == 409
    assert any(d["code"] == "COMBO_REVOKED" for d in err(c2)["details"]["errors"])

    # 新试算带 C21：创建响应内嵌错误、不产出对比方案
    t2 = client.post("/api/trials", json={
        "student_id": "S2026002",
        "tentative": [{"required_course_id": "R2", "combo_id": "C21"}],
    })
    assert t2.status_code == 201
    body = t2.json()
    assert any(e["code"] == "COMBO_REVOKED" for e in body["result"]["creation_errors"])
    assert body["result"]["with_tentative"] is None
    assert body["live_check"]["valid"] is False

    # 学生确认态始终只有种子 R3
    s2 = client.get("/api/students/S2026002").json()
    assert {g["required_course_id"]: g["combo_id"] for g in s2["recognitions"]} == {"R3": "C31"}

    # 同批夹带已撤回组合时整批拒绝：R4→C41 合法也不写入
    mixed = post_confirm(client, "S2026002", [
        {"required_course_id": "R2", "combo_id": "C21"},
        {"required_course_id": "R4", "combo_id": "C41"},
    ])
    assert mixed.status_code == 409
    mcodes = [d["code"] for d in err(mixed)["details"]["errors"]]
    assert "COMBO_REVOKED" in mcodes
    s2b = client.get("/api/students/S2026002").json()
    assert {g["required_course_id"] for g in s2b["recognitions"]} == {"R3"}

    # 其他有效组合照常可确认（R4→C41 需要 CS-EXT-01，种子记录具备）
    ok = post_confirm(client, "S2026002", [
        {"required_course_id": "R4", "combo_id": "C41"},
    ])
    assert ok.status_code == 201, ok.text

    # 重复撤回仍拿到同一条空名单
    again = client.post("/api/combos/C21/revoke").json()
    assert again["id"] == rev["id"]
    assert again["roster"] == [] and again["already_revoked"] is True


# ---------------------------------------------------------------- 端点边界与重置

def test_revocation_404s_and_reset_clears(client):
    r = client.post("/api/combos/C999/revoke", json={})
    assert r.status_code == 404 and err(r)["code"] == "COMBO_NOT_FOUND"

    g = client.get("/api/combos/C21/revocation")
    assert g.status_code == 404 and err(g)["code"] == "REVOCATION_NOT_FOUND"
    assert client.get("/api/revocations").json()["revocations"] == []

    assert post_confirm(client, "S2026001", [
        {"required_course_id": "R2", "combo_id": "C21"},
    ]).status_code == 201
    assert client.post("/api/combos/C21/revoke").status_code == 200
    assert len(client.get("/api/revocations").json()["revocations"]) == 1

    rst = client.post("/api/admin/reset-demo")
    assert rst.status_code == 200 and rst.json()["reset"] is True
    assert client.get("/api/revocations").json()["revocations"] == []
    cat = client.get("/api/catalog").json()
    assert sum(len(c["combos"]) for c in cat["required_courses"]) == 14
    r2 = next(c for c in cat["required_courses"] if c["id"] == "R2")
    assert "C21" in [c["id"] for c in r2["combos"]]
    # 重置后可再次撤回（新撤回单）
    assert client.post("/api/combos/C21/revoke").status_code == 200


# ---------------------------------------------------------------- 失败原子性

def test_revoke_failure_rolls_back_catalog_recognitions_occupancy_roster(client, monkeypatch):
    assert post_confirm(client, "S2026001", [
        {"required_course_id": "R2", "combo_id": "C21"},
    ]).status_code == 201

    conn = connect()
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM recognitions WHERE combo_id='C21'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM recognition_records rr"
            " JOIN recognitions g ON g.id=rr.recognition_id WHERE g.combo_id='C21'"
        ).fetchone()[0] == 1

        def _boom(_conn, _combo_id):
            raise RuntimeError("injected revocation failure")

        monkeypatch.setattr(service, "_delete_combo_recognitions", _boom)

        with pytest.raises(RuntimeError, match="injected revocation failure"):
            service.revoke_combo(conn, "C21", reason="应当失败")

        # 名单/撤回单未留下半截数据
        assert conn.execute(
            "SELECT COUNT(*) FROM combo_revocations WHERE combo_id='C21'"
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM revocation_affected").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM revocation_affected_records"
        ).fetchone()[0] == 0
        # 抵认与占用原样
        assert conn.execute(
            "SELECT COUNT(*) FROM recognitions WHERE combo_id='C21'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM recognition_records rr"
            " JOIN recognitions g ON g.id=rr.recognition_id WHERE g.combo_id='C21'"
        ).fetchone()[0] == 1
        # 目录仍含 C21
        cat = service.catalog(conn)
        r2 = next(c for c in cat["required_courses"] if c["id"] == "R2")
        assert any(c["id"] == "C21" for c in r2["combos"])
        # 占用映射仍是 C21
        occ = service.occupied_map(conn, "S2026001")
        assert any(o["combo_id"] == "C21" for o in occ.values())
    finally:
        conn.close()

    # HTTP 视角同样原状
    stu = client.get("/api/students/S2026001").json()
    assert {g["combo_id"] for g in stu["recognitions"]} == {"C31", "C21"}
    assert client.get("/api/combos/C21/revocation").status_code == 404
    cat = client.get("/api/catalog").json()
    r2 = next(c for c in cat["required_courses"] if c["id"] == "R2")
    assert "C21" in [c["id"] for c in r2["combos"]]


# ---------------------------------------------------------------- 确认/撤回交错

def test_toctou_confirm_validated_before_revocation_then_guard_rejects(client):
    # 先让 C21 在 S2026002 落账：撤回时名单应包含这条已落账抵认
    assert post_confirm(client, "S2026002", [
        {"required_course_id": "R2", "combo_id": "C21"},
    ]).status_code == 201

    conn_c = connect()
    try:
        # 1) 确认批次完成校验（模拟校验通过、尚未写入）
        resolved, errors = service.validate_selections(
            conn_c, "S2026001", [{"required_course_id": "R2", "combo_id": "C21"}]
        )
        assert errors == [] and "R2" in resolved

        # 2) 交错：另一连接上撤回 C21 并提交（名单冻结 S2026002 那条）
        conn_r = connect()
        try:
            rev = service.revoke_combo(conn_r, "C21")
            assert rev["affected_count"] == 1
            assert [e["student_id"] for e in rev["roster"]] == ["S2026002"]
        finally:
            conn_r.close()

        # 3) 旧校验结果进入写入事务 → 事务内撤回守卫拒绝整批
        with pytest.raises(APIError) as ei:
            service.apply_batch(conn_c, "S2026001", resolved)
        assert ei.value.code == "BATCH_INVALID"
        codes = [d["code"] for d in ei.value.details["errors"]]
        assert "COMBO_REVOKED" in codes

        # 4) S2026001 没有写入任何东西，种子 R3 照旧
        detail = service.student_detail(conn_c, "S2026001")
        assert {g["required_course_id"]: g["combo_id"] for g in detail["recognitions"]} == {
            "R3": "C31"
        }
    finally:
        conn_c.close()


def test_concurrent_confirm_and_revoke_serialize(tmp_path, monkeypatch):
    """多线程真实竞争：确认 C21 与撤回 C21 交错执行 12 轮。

    不变量：最终 C21 抵认清零、无孤儿占用链接、撤回单唯一且名单与实际落账历史一致；
    若确认先提交，它必须出现在撤回名单中并被同一撤回作废；若撤回先提交，
    确认必须收到 BATCH_INVALID(COMBO_REVOKED) 且无写入。
    """
    for round_no in range(12):
        db_path = tmp_path / f"race-{round_no}.db"
        monkeypatch.setenv("DB_PATH", str(db_path))

        c0 = connect()
        init_db(c0)
        seed_database(c0)
        c0.close()

        # 预置一条已落账的 C21（S2026002），保证撤回名单基线非空
        c_setup = connect()
        try:
            setup = service.confirm_selections(
                c_setup,
                ConfirmBatchIn(
                    student_id="S2026002",
                    selections=[SelectionIn(required_course_id="R2", combo_id="C21")],
                ),
            )
            assert setup["confirmed_count"] == 1
        finally:
            c_setup.close()

        barrier = threading.Barrier(2)
        result: dict[str, str] = {}

        def confirm_worker() -> None:
            c = connect()
            try:
                # 校验在屏障前完成，制造「校验已过、写入未发」的真实窗口
                resolved, errors = service.validate_selections(
                    c, "S2026001",
                    [{"required_course_id": "R2", "combo_id": "C21"}],
                )
                assert not errors
                barrier.wait()
                try:
                    service.apply_batch(c, "S2026001", resolved)
                    result["confirm"] = "committed"
                except APIError as exc:
                    result["confirm"] = exc.code
                    details = exc.details if isinstance(exc.details, dict) else {}
                    result["confirm_errors"] = [
                        d.get("code") for d in details.get("errors", []) if isinstance(d, dict)
                    ]
            except Exception as exc:  # noqa: BLE001
                result["confirm"] = f"ERROR:{exc!r}"
            finally:
                c.close()

        def revoke_worker() -> None:
            c = connect()
            try:
                barrier.wait()
                rev = service.revoke_combo(c, "C21")
                result["revoke"] = rev["id"]
            except Exception as exc:  # noqa: BLE001
                result["revoke"] = f"ERROR:{exc!r}"
            finally:
                c.close()

        t1 = threading.Thread(target=confirm_worker, name="confirm")
        t2 = threading.Thread(target=revoke_worker, name="revoke")
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        assert not t1.is_alive() and not t2.is_alive(), "交错线程超时"
        assert not str(result.get("confirm", "")).startswith("ERROR"), result
        assert not str(result.get("revoke", "")).startswith("ERROR"), result

        cq = connect()
        try:
            assert cq.execute(
                "SELECT COUNT(*) FROM recognitions WHERE combo_id='C21'"
            ).fetchone()[0] == 0
            orphan = cq.execute(
                "SELECT COUNT(*) FROM recognition_records rr"
                " WHERE rr.recognition_id NOT IN (SELECT id FROM recognitions)"
            ).fetchone()[0]
            assert orphan == 0
            rev = service.get_revocation(cq, "C21")
            students = sorted(e["student_id"] for e in rev["roster"])
            assert "S2026002" in students  # 预置的已落账抵认必在名单
            if result["confirm"] == "committed":
                assert "S2026001" in students
                assert rev["affected_count"] == 2
            else:
                assert result["confirm"] == "BATCH_INVALID", result
                assert "COMBO_REVOKED" in result.get("confirm_errors", []), result
                assert "S2026001" not in students
                assert rev["affected_count"] == 1
            # 重复查询名单完全一致（幂等快照）
            again = service.get_revocation(cq, "C21")
            assert [e["recognition_id"] for e in again["roster"]] == \
                   [e["recognition_id"] for e in rev["roster"]]
        finally:
            cq.close()
