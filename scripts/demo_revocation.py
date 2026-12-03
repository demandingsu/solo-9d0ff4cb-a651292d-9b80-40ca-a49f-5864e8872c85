#!/usr/bin/env python3
"""组合撤回端到端演示脚本：对正在运行的 API（默认 http://127.0.0.1:8000）跑完整剧情。

剧情（对应题面「批错的抵认组合可能已经用在整届学生身上」）：
  0. 重置标准演示数据；
  1. 模拟批错组合 C21（R2 工程数学 → 单门外校高数）已被整届使用：
     S2026001 的一批 [R2→C21, R6→C61]（同批含其他抵认）、S2026002、S2026003 各确认 C21；
     另为 S2026004 建一张含 C21 的旧试算单（尚未确认）；
  2. 教务按组合编号 POST /api/combos/C21/revoke → 事务内冻结名单、作废 3 条已落账抵认、
     释放 3 条 MATH-EXT-01 占用；同批 R6→C61 与种子 R3→C31 照旧；
  3. 重复撤回 / GET 撤回单 / 列表 → 同一条单、同一份名单；
  4. 撤回后：目录无 C21；旧试算单复检 COMBO_REVOKED，确认被 409 拒绝并置 conflict；
     直接确认 C21、新试算带 C21 均被拒；夹带 C21 的混合批一项也不写入；
  5. 改用释放的记录：S2026001 试算并确认 [R1→C11, R2→C22]，
     R1→C11 正好用上从 C21 释放的 MATH-EXT-01（80h），全剧补修回到最优 56 学时；
  6. 撤回名单在后续操作后保持不变；未知组合/未撤回查询返回 404。

用法：python3 scripts/demo_revocation.py [BASE_URL]
退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    tag = "PASS" if cond else "FAIL"
    print(f"  [{tag}] {msg}")
    if not cond:
        FAILURES.append(msg)


def call(method: str, path: str, body=None):
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8")
    try:
        payload = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        payload = raw
    print(f"\n>>> {method} {path} -> HTTP {status}")
    if body is not None:
        print("    请求: " + json.dumps(body, ensure_ascii=False))
    return status, payload


def print_roster(rev: dict) -> None:
    print(f"  撤回单 {rev['id']}  组合 {rev['combo_id']}  撤回时间 {rev['revoked_at']}"
          f"  操作人 {rev.get('operator') or '（未填写）'}")
    if rev.get("reason"):
        print(f"  撤回原因：{rev['reason']}")
    print(f"  汇总：受影响抵认 {rev['affected_count']} 条 / 学号 {rev['student_count']} 名 / "
          f"释放修课记录 {rev['released_record_count']} 条")
    for e in rev["roster"]:
        recs = "、".join(
            f"{r['ext_code']}({r['hours']}h)" for r in e.get("released_records", [])
        ) or "无"
        print(f"    #{e['seq']} 学号 {e['student_id']} {e.get('student_name') or ''} | "
              f"必修课 {e['required_course_id']} {e.get('required_name') or ''} | "
              f"组合 {e['combo_id']} {e.get('combo_name') or ''} | "
              f"原确认批次 {e['batch_id']} | 落账 {e.get('confirmed_at')} | 释放记录 {recs}")


def wait_for_health() -> None:
    print(f"等待服务就绪：{BASE}/health")
    for _ in range(30):
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=3) as resp:
                if resp.status == 200:
                    print("  服务已就绪。")
                    return
        except Exception:
            time.sleep(1)
    raise SystemExit("服务在 30 秒内未就绪，请先启动 API（docker compose up 或 uvicorn）")


def main() -> int:
    wait_for_health()

    try:
        with urllib.request.urlopen(BASE + "/docs", timeout=5) as resp:
            docs_html = resp.read().decode("utf-8", errors="replace")
        check(resp.status == 200 and "swagger" in docs_html.lower(), "GET /docs 返回 Swagger UI")
    except Exception as exc:  # noqa: BLE001
        check(False, f"GET /docs 可访问：{exc}")

    status, data = call("POST", "/api/admin/reset-demo")
    check(status == 200 and data.get("reset") is True, "重置演示数据成功")
    print("    播种计数：" + json.dumps(data.get("seeded", {}), ensure_ascii=False))

    # ============================================================
    # 0. 铺垫：批错组合 C21 已被整届学生使用；另有一张含 C21 的旧试算单
    # ============================================================
    print("\n" + "=" * 78)
    print("铺垫：批错组合 C21（R2 工程数学 ← 单门 MATH-EXT-01 高等数学 80h）已用于整届")
    print("=" * 78)

    status, _ = call("POST", "/api/students", {"id": "S2026003", "name": "王婷"})
    check(status in (201, 409), "新建学生 S2026003 王婷（或已存在）")
    status, rec = call("POST", "/api/students/S2026003/records", {"ext_code": "MATH-EXT-01"})
    check(status == 201, "S2026003 登记外校记录 MATH-EXT-01（80h）")

    status, _ = call("POST", "/api/students", {"id": "S2026004", "name": "李华"})
    check(status in (201, 409), "新建学生 S2026004 李华（旧试算单持有者）")
    status, _ = call("POST", "/api/students/S2026004/records", {"ext_code": "MATH-EXT-01"})
    check(status == 201, "S2026004 登记外校记录 MATH-EXT-01（80h）")

    # 撤回前的旧试算单：S2026004 暂选 R2→C21，当时合规、尚未落账
    status, told = call("POST", "/api/trials", {
        "student_id": "S2026004",
        "tentative": [{"required_course_id": "R2", "combo_id": "C21"}],
    })
    check(status == 201 and told["live_check"]["valid"] is True,
          "撤回前为 S2026004 建立含 C21 的旧试算单（当时合规）")
    tid_old = told["trial_id"]
    print(f"    旧试算单 {tid_old}（撤回后将凭它确认，应被拒绝）")

    # S2026001：同一确认批次里 C21 与 R6→C61 两项（用于验证同批其他抵认存活）
    status, b1 = call("POST", "/api/confirmations", {
        "student_id": "S2026001",
        "selections": [
            {"required_course_id": "R2", "combo_id": "C21"},
            {"required_course_id": "R6", "combo_id": "C61"},
        ],
    })
    check(status == 201 and b1["confirmed_count"] == 2,
          "S2026001 批次确认 [R2→C21, R6→C61]（同一原确认批次）")
    batch_s001 = b1["batch_id"]

    status, b2 = call("POST", "/api/confirmations", {
        "student_id": "S2026002",
        "selections": [{"required_course_id": "R2", "combo_id": "C21"}],
    })
    check(status == 201, "S2026002 批次确认 R2→C21")
    batch_s002 = b2["batch_id"]

    status, b3 = call("POST", "/api/confirmations", {
        "student_id": "S2026003",
        "selections": [{"required_course_id": "R2", "combo_id": "C21"}],
    })
    check(status == 201, "S2026003 批次确认 R2→C21（整届第三名学号）")
    batch_s003 = b3["batch_id"]

    status, cat_before = call("GET", "/api/catalog")
    r2_before = next(c for c in cat_before["required_courses"] if c["id"] == "R2")
    check("C21" in [c["id"] for c in r2_before["combos"]], "撤回前 GET /api/catalog 中 R2 仍含 C21")

    # ============================================================
    # 1. 教务按组合编号撤回
    # ============================================================
    print("\n" + "=" * 78)
    print("撤回：POST /api/combos/C21/revoke（按组合编号，单事务原子生效）")
    print("=" * 78)

    status, rev = call("POST", "/api/combos/C21/revoke", {
        "reason": "批错组合：外校《高等数学》与本校《工程数学》课程目标/大纲不一致，"
                  "该组合认定无效，需撤回并释放占用记录",
        "operator": "教务-王老师",
    })
    check(status == 200, "撤回请求返回 200")
    check(rev.get("id", "").startswith("RV-"), f"生成撤回单编号 {rev.get('id')}")
    check(rev.get("affected_count") == 3, f"名单含撤回时已落账的 3 条相关抵认（实际 {rev.get('affected_count')}）")
    check(rev.get("student_count") == 3, f"涉及 3 个学号（实际 {rev.get('student_count')}）")
    check(rev.get("released_record_count") == 3, f"释放 3 条被占用修课记录（实际 {rev.get('released_record_count')}）")
    roster_students = [e["student_id"] for e in rev.get("roster", [])]
    check(roster_students == ["S2026001", "S2026002", "S2026003"],
          f"名单学号顺序与落账一致：{roster_students}")
    e1 = next(e for e in rev["roster"] if e["student_id"] == "S2026001")
    check(e1["required_course_id"] == "R2" and e1["required_name"] == "工程数学",
          "名单条目含必修课编号与名称（R2 工程数学）")
    check(e1["batch_id"] == batch_s001, f"S2026001 条目携带原确认批次 {e1['batch_id']}")
    check(next(e for e in rev["roster"] if e["student_id"] == "S2026002")["batch_id"] == batch_s002,
          "S2026002 条目携带其原确认批次")
    check(next(e for e in rev["roster"] if e["student_id"] == "S2026003")["batch_id"] == batch_s003,
          "S2026003 条目携带其原确认批次")
    check(all(any(r["ext_code"] == "MATH-EXT-01" for r in e["released_records"])
              for e in rev["roster"]),
          "每条名单都记录了释放的 MATH-EXT-01 占用明细")
    print("\n  --- 撤回时冻结的受影响名单 ---")
    print_roster(rev)
    print(f"\n  服务说明：{rev.get('message')}")

    # ============================================================
    # 2. 重复撤回 / 查询：同一份名单
    # ============================================================
    print("\n" + "=" * 78)
    print("幂等核对：重复撤回、GET 撤回单、GET 撤回列表")
    print("=" * 78)

    status, rev_again = call("POST", "/api/combos/C21/revoke", {"operator": "教务-王老师"})
    check(status == 200 and rev_again["id"] == rev["id"], "重复撤回返回同一条撤回单")
    check(rev_again.get("already_revoked") is True, "响应标记 already_revoked=true")
    sig = lambda d: [(e["recognition_id"], e["student_id"], e["batch_id"]) for e in d["roster"]]
    check(sig(rev_again) == sig(rev), "重复撤回得到完全相同的名单（recognition/学号/批次）")

    status, rev_get = call("GET", "/api/combos/C21/revocation")
    check(status == 200 and rev_get["id"] == rev["id"] and sig(rev_get) == sig(rev),
          "GET /api/combos/C21/revocation 查到同一份名单")

    status, lst = call("GET", "/api/revocations")
    check(status == 200 and len(lst["revocations"]) == 1
          and lst["revocations"][0]["id"] == rev["id"],
          "GET /api/revocations 列表恰好包含这一条撤回单")
    check(set(lst["revocations"][0]["affected_students"]) == {"S2026001", "S2026002", "S2026003"},
          "列表摘要含全部受影响学号")

    # ============================================================
    # 3. 撤回后状态：目录排除；只作废 C21；同批其他抵认存活；占用释放
    # ============================================================
    print("\n" + "=" * 78)
    print("撤回生效核对：目录排除 C21；抵认选择性作废；同批次其他抵认照常")
    print("=" * 78)

    status, cat = call("GET", "/api/catalog")
    r2_after = next(c for c in cat["required_courses"] if c["id"] == "R2")
    r2_ids = [c["id"] for c in r2_after["combos"]]
    check(r2_ids == ["C22", "C23"], f"目录 R2 可用组合仅剩 {r2_ids}（C21 已排除）")
    check("C21" in cat.get("revoked_combo_ids", []), "目录响应 revoked_combo_ids 留痕 C21")
    rc = next((x for x in cat["revoked_combos"] if x["combo_id"] == "C21"), None)
    check(rc is not None and rc["revocation_id"] == rev["id"],
          "revoked_combos 中可查 C21 的撤回单与影响计数")

    status, s1 = call("GET", "/api/students/S2026001")
    conf1 = {g["required_course_id"]: g for g in s1["recognitions"]}
    check(set(conf1) == {"R3", "R6"}, f"S2026001 确认态仅剩种子 R3→C31 与同批 R6→C61：{sorted(conf1)}")
    check(conf1["R6"]["combo_id"] == "C61" and conf1["R6"]["batch_id"] == batch_s001,
          "原批次 [R2→C21, R6→C61] 中的 R6→C61 照常有效且批次号不变")
    check({u["ext_code"] for u in conf1["R6"]["used_records"]} == {"POL-EXT-01"},
          "R6→C61 对 POL-EXT-01 的占用未受影响")
    print(f"    S2026001 现有确认：" + json.dumps(
        {k: v["combo_id"] for k, v in conf1.items()}, ensure_ascii=False))

    status, s2 = call("GET", "/api/students/S2026002")
    check({g["required_course_id"]: g["combo_id"] for g in s2["recognitions"]} == {"R3": "C31"},
          "S2026002 的 R2→C21 已作废，种子 R3→C31 照旧")
    status, s3 = call("GET", "/api/students/S2026003")
    check(s3["recognitions"] == [], "S2026003 的 R2→C21 已作废（新学生本无其他确认）")
    status, s4 = call("GET", "/api/students/S2026004")
    check(s4["recognitions"] == [], "S2026004 始终只有试算、未落账，确认态为空")

    # ============================================================
    # 4. 所有入口拒绝 C21：旧试算单、直接确认、新试算、混合批
    # ============================================================
    print("\n" + "=" * 78)
    print("撤回后拦截：旧试算单确认 / 直接确认 / 新试算 / 含 C21 的混合批")
    print("=" * 78)

    status, told_now = call("GET", f"/api/trials/{tid_old}")
    lc = told_now["live_check"]
    print(f"    旧试算 {tid_old} 复检：stale={lc['stale']} valid={lc['valid']}")
    for e in lc["errors"]:
        print(f"      预检：[{e['code']}] {e['message']}")
    check(lc["valid"] is False and any(e["code"] == "COMBO_REVOKED" for e in lc["errors"]),
          "旧试算单复检检出 COMBO_REVOKED")

    status, reject_old = call("POST", f"/api/trials/{tid_old}/confirm")
    codes_old = [d["code"] for d in reject_old.get("error", {}).get("details", {}).get("errors", [])]
    check(status == 409 and reject_old["error"]["code"] == "BATCH_INVALID"
          and "COMBO_REVOKED" in codes_old,
          f"凭旧试算单确认被拒（409 BATCH_INVALID，明细 {codes_old}）")
    status, told_final = call("GET", f"/api/trials/{tid_old}")
    check(told_final["status"] == "conflict", "旧试算单状态置为 conflict")

    status, reject_direct = call("POST", "/api/confirmations", {
        "student_id": "S2026002",
        "selections": [{"required_course_id": "R2", "combo_id": "C21"}],
    })
    codes_direct = [d["code"] for d in reject_direct.get("error", {}).get("details", {}).get("errors", [])]
    check(status == 409 and "COMBO_REVOKED" in codes_direct,
          f"直接确认 C21 被拒（409，{codes_direct}）")

    status, trial_new = call("POST", "/api/trials", {
        "student_id": "S2026002",
        "tentative": [{"required_course_id": "R2", "combo_id": "C21"}],
    })
    ce = trial_new["result"]["creation_errors"]
    check(any(e["code"] == "COMBO_REVOKED" for e in ce)
          and trial_new["result"]["with_tentative"] is None,
          "新试算引用 C21 时内嵌 COMBO_REVOKED 且不产出对比方案（即排除该组合）")

    status, mixed = call("POST", "/api/confirmations", {
        "student_id": "S2026002",
        "selections": [
            {"required_course_id": "R2", "combo_id": "C21"},
            {"required_course_id": "R4", "combo_id": "C41"},
        ],
    })
    mcodes = [d["code"] for d in mixed.get("error", {}).get("details", {}).get("errors", [])]
    check(status == 409 and "COMBO_REVOKED" in mcodes,
          f"含 C21 的混合批整批退回（错误码 {mcodes}）")
    status, s2b = call("GET", "/api/students/S2026002")
    check({g["required_course_id"] for g in s2b["recognitions"]} == {"R3"},
          "混合批中合法的 R4→C41 也一项未写入；S2026002 仍只有种子 R3")

    # 其他有效组合不受撤回影响：S2026002 的 R4→C41（CS-EXT-01）确认成功
    status, ok_other = call("POST", "/api/confirmations", {
        "student_id": "S2026002",
        "selections": [{"required_course_id": "R4", "combo_id": "C41"}],
    })
    check(status == 201, "未被撤回的其他组合 R4→C41 仍可正常确认")

    # ============================================================
    # 5. 改用释放的记录：S2026001 用 MATH-EXT-01（原 C21 占用）走最优组合
    # ============================================================
    print("\n" + "=" * 78)
    print("改用释放的记录：S2026001 试算并确认 [R1→C11, R2→C22]")
    print("  （R1→C11 的构件 MATH-EXT-01 正是被撤回 C21 释放的那条 80h 记录）")
    print("=" * 78)

    status, reuse_trial = call("POST", "/api/trials", {
        "student_id": "S2026001",
        "tentative": [
            {"required_course_id": "R1", "combo_id": "C11"},
            {"required_course_id": "R2", "combo_id": "C22"},
        ],
    })
    check(status == 201 and reuse_trial["live_check"]["valid"] is True,
          "改用释放记录的新试算合规（记录均空闲、组合有效）")
    plan = reuse_trial["result"]["with_tentative"]
    t = plan["totals"]
    print(f"  方案合计：补修 {t['makeup_hours']} 学时 / 补修课程 {t['makeup_course_count']} 门 / "
          f"抵认 {t['recognized_hours']}/{t['required_hours']}")
    for it in plan["items"]:
        mark = {"confirmed": "已确认", "tentative": "暂选", "optimized": "自由最优", "none": "全补"}.get(
            it["status"], it["status"])
        codes_used = [u["ext_code"] for u in it["used_records"]]
        print(f"    · [{mark}] {it['required_code']} {it['required_name']}：必修 {it['required_hours']} / "
              f"抵认 {it['recognized_hours']} / 补修 {it['makeup_hours']} ← {it['combo_id']} "
              f"{it['combo_name'] or ''}  占用 {codes_used}")
    choice = {it["required_course_id"]: (it["combo_id"], it["makeup_hours"]) for it in plan["items"]}
    check(choice["R1"] == ("C11", 16), "R1→C11：用释放的 MATH-EXT-01 抵 80h，补修 16")
    check(choice["R2"] == ("C22", 40), "R2→C22：用 MATH-EXT-02 抵 40h，补修 40")
    check(t["makeup_hours"] == 56, "该方案总补修回到全局最优 56 学时")
    r1_item = next(it for it in plan["items"] if it["required_course_id"] == "R1")
    check("MATH-EXT-01" in [u["ext_code"] for u in r1_item["used_records"]],
          "R1→C11 确实复用了从 C21 释放的 MATH-EXT-01")

    tid_reuse = reuse_trial["trial_id"]
    status, reuse_conf = call("POST", f"/api/trials/{tid_reuse}/confirm")
    check(status == 201 and reuse_conf["confirmed_count"] == 2,
          "复用释放记录的整批确认成功（201，2 项）")
    print("    确认结果批次：" + reuse_conf["batch_id"])

    status, s1final = call("GET", "/api/students/S2026001")
    final_conf = {g["required_course_id"]: g["combo_id"] for g in s1final["recognitions"]}
    check(final_conf == {"R3": "C31", "R6": "C61", "R1": "C11", "R2": "C22"},
          f"S2026001 最终抵认态：{final_conf}（被撤的 C21 不在其中，释放记录已被新抵认使用）")
    r1_final = next(g for g in s1final["recognitions"] if g["required_course_id"] == "R1")
    check({u["ext_code"] for u in r1_final["used_records"]} == {"MATH-EXT-01"},
          "落账后 R1→C11 正式占用原 C21 释放的 MATH-EXT-01（一条记录仍只被用一次）")

    # 名单冻结不受后续操作影响
    status, rev_later = call("GET", "/api/combos/C21/revocation")
    check(sig(rev_later) == sig(rev), "复用与新确认之后，撤回名单仍是撤回当时的同一份")

    # ============================================================
    # 6. 边界：未知组合 / 未撤回查询
    # ============================================================
    print("\n" + "=" * 78)
    print("边界：未知组合撤回 404；未撤回组合查询 404")
    print("=" * 78)
    status, nf1 = call("POST", "/api/combos/C999/revoke", {})
    check(status == 404 and nf1["error"]["code"] == "COMBO_NOT_FOUND", "撤回不存在的组合 → 404 COMBO_NOT_FOUND")
    status, nf2 = call("GET", "/api/combos/C61/revocation")
    check(status == 404 and nf2["error"]["code"] == "REVOCATION_NOT_FOUND",
          "查询未撤回组合 C61 的撤回单 → 404 REVOCATION_NOT_FOUND（C61 仍正常可用）")

    print("\n" + "=" * 78)
    if FAILURES:
        print(f"撤回演示完成，但有 {len(FAILURES)} 项断言失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部撤回演示断言通过 ✅")
    print("  已演示：按编号撤回 → 冻结名单（学号/必修课/原批次）→ 重复撤回同名单 →")
    print("  目录/新试算/直接确认/旧试算确认全部排除 C21 → 仅作废 C21 抵认并释放记录、")
    print("  同批其他抵认有效 → 用释放记录完成最优补修方案确认。")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
