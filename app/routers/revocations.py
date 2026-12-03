"""HTTP 路由：教务按组合编号撤回批错组合、查询冻结名单与撤回单列表。

语义要点（与 app.service.revoke_combo 对应）：
- ``POST /api/combos/{combo_id}/revoke`` 幂等：首次撤回执行原子作废并冻结名单；
  重复调用返回同一条撤回单与同一份名单（``already_revoked=true``）。
- ``GET /api/combos/{combo_id}/revocation`` 查询撤回单 + 受影响学号/必修课/原确认批次。
- ``GET /api/revocations`` 撤回单列表（教务总览）。
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.db import get_conn
from app.schemas import RevokeRequest
from app import service

router = APIRouter(prefix="/api", tags=["组合撤回（教务）"])


@router.get("/revocations", summary="撤回单列表（按撤回时间倒序）")
def list_revocations(conn: sqlite3.Connection = Depends(get_conn)):
    return {"revocations": service.list_revocations(conn)}


@router.post(
    "/combos/{combo_id}/revoke",
    summary="按组合编号撤回批错组合（幂等；重复撤回仍返回同一份受影响名单）",
)
def revoke_combo(
    combo_id: str,
    body: RevokeRequest | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return service.revoke_combo(
        conn,
        combo_id,
        reason=body.reason if body is not None else None,
        operator=body.operator if body is not None else None,
    )


@router.get(
    "/combos/{combo_id}/revocation",
    summary="查询某组合的撤回单与撤回时冻结的受影响名单",
)
def get_combo_revocation(combo_id: str, conn: sqlite3.Connection = Depends(get_conn)):
    return service.get_revocation(conn, combo_id)
