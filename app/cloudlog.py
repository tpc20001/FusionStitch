"""☁ LOG 自動上傳到你自己的 GitHub 私人倉庫（給 Claude 直接看，不用每次手動傳檔）.

設定：
  • cloudlog_repo  ：倉庫「帳號/名稱」，例如 tpc20001/FusionStitch-LOG（請建成 Private）
  • cloudlog_token ：GitHub「Fine-grained token」，只勾這一個倉庫、Contents = Read and write
  • cloudlog_on    ：開／關
每 30 分鐘（有在轉檔才傳；沒事做 3 小時傳一次）把最近一段 LOG 打包成 FS_LOG_*.zip，
放到倉庫的 <電腦名稱>/<日期>/ 底下。密碼、PIN、token 都不會被打包。
"""
from __future__ import annotations

import base64
import json
import threading
import time

import core

EVERY_BUSY = 30 * 60
EVERY_IDLE = 3 * 3600
_S = {"started": False, "last": 0.0, "msg": "", "ok": None, "busy": False, "n": 0}


def on() -> bool:
    return bool(core.cfg("cloudlog_on") and core.cfg("cloudlog_repo") and core.cfg("cloudlog_token"))


def status() -> dict:
    return {"on": on(), "repo": core.cfg("cloudlog_repo") or "", "has_token": bool(core.cfg("cloudlog_token")),
            "last": _S["last"], "msg": _S["msg"], "ok": _S["ok"], "busy": _S["busy"], "n": _S["n"]}


def _api(method: str, path: str, body: dict | None = None, timeout=60):
    import urllib.error
    import urllib.request
    import cloudupd
    tok = (core.cfg("cloudlog_token") or "").strip()
    req = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": f"FusionStitch/{core.APP_VERSION}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=cloudupd._ctx()) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read() or b"{}")
        except Exception:
            d = {}
        return e.code, d


def _why(code: int, d: dict) -> str:
    m = d.get("message", "") if isinstance(d, dict) else ""
    if code == 401:
        return "token 不對或過期了（重新產生一個貼上）"
    if code == 403:
        return "token 沒有寫入權限（Contents 要選 Read and write）" + (f"：{m}" if m else "")
    if code == 404:
        return "找不到倉庫：名稱打錯，或 token 沒有勾這個倉庫"
    return f"GitHub 回 {code}" + (f"：{m}" if m else "")


def upload_once(minutes: float = 35) -> dict:
    """打包最近 minutes 分鐘的 LOG，傳上去."""
    if _S["busy"]:
        return {"ok": False, "msg": "正在上傳"}
    repo = (core.cfg("cloudlog_repo") or "").strip().strip("/")
    if "/" not in repo or not core.cfg("cloudlog_token"):
        return {"ok": False, "msg": "還沒設定倉庫或 token"}
    _S["busy"] = True
    try:
        import webpc
        import srcrec
        r = webpc.logx_make(minutes=minutes)
        p = webpc._export_dir() / r["name"]
        data = p.read_bytes()
        pc = "".join(ch for ch in srcrec.pc() if ch.isalnum() or ch in "-_") or "PC"
        path = f"{pc}/{time.strftime('%Y-%m-%d')}/{r['name']}"
        code, d = _api("PUT", f"/repos/{repo}/contents/{path}",
                       {"message": f"{pc} LOG {r['from']}～{r['to']} V{core.APP_VERSION}",
                        "content": base64.b64encode(data).decode()})
        if code == 422:                                   # 同名檔已經在（同一分鐘傳兩次）：換名字
            path = path[:-4] + time.strftime("_%S.zip")
            code, d = _api("PUT", f"/repos/{repo}/contents/{path}",
                           {"message": f"{pc} LOG V{core.APP_VERSION}", "content": base64.b64encode(data).decode()})
        ok = code in (200, 201)
        _S.update(last=time.time(), ok=ok, msg=(f"✓ 已上傳 {path}（{len(data) // 1024} KB）" if ok else "✖ " + _why(code, d)))
        if ok:
            _S["n"] += 1
        core.log(f"cloudlog: {_S['msg']}")
        return {"ok": ok, "msg": _S["msg"]}
    except Exception as e:
        _S.update(last=time.time(), ok=False, msg=f"✖ 上傳失敗：{e}")
        core.log(f"cloudlog: {e}")
        return {"ok": False, "msg": _S["msg"]}
    finally:
        _S["busy"] = False


def _busy_now() -> bool:
    try:
        from PySide6.QtWidgets import QApplication
        q = getattr(QApplication.instance(), "_fs_queue", None)
        return any(j.status == "running" for j in (q.jobs if q else []))
    except Exception:
        return False


def start() -> None:
    if _S["started"]:
        return
    _S["started"] = True

    def loop():
        core.low_thread_priority()          # 🖱 背景雜事：排在畫面和你在用的程式後面
        time.sleep(90)
        last_busy = 0.0
        while True:
            try:
                if on():
                    b = _busy_now()
                    if b:
                        last_busy = time.time()
                    gap = time.time() - _S["last"]
                    recent = time.time() - last_busy < EVERY_BUSY + 300
                    if (recent and gap >= EVERY_BUSY) or gap >= EVERY_IDLE:
                        upload_once(minutes=min(gap / 60 + 5, 240) if _S["last"] else 60)
            except Exception as e:
                core.log(f"cloudlog loop: {e}")
            time.sleep(60)
    threading.Thread(target=loop, daemon=True, name="cloudlog").start()
