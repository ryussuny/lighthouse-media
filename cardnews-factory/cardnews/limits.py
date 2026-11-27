# -*- coding: utf-8 -*-
"""G6 상한·스위치 · G8 이상 연속 → 계정 자동 일시정지(PRD_v2 §4). 표준 라이브러리만, 네트워크 호출 없음.

G6: STOP 파일 / 계정 paused / 자동 정지 / 계정 일일 상한 / 프로그램 전체 일일 상한 / 월 비용 상한 / Meta 게시 한도 조회값.
    판단에 필요한 것을 못 읽으면 막는다(fail-closed). 걸리면 '그날 중단'(보류함에는 넣지 않음).
G8: 같은 날 보류 3건 이상 또는 게시 실패 2회 → data/state/pause/<계정>.json 생성 + 알림. config/accounts 는 고치지 않는다.
    풀기는 사람 손: py -m cardnews.limits resume --account <계정>  (정지 파일은 지우지 않고 이름만 바꾼다)

원장: post_ledger {date, account_id, status: posted|unknown|dry_run|failed|blocked|resume}
      run_ledger  {date, account_id, status: held|...|resume, rehearsal}
      cost_ledger {date, anthropic:{calls}, higgsfield:{credits}}
"""
import datetime as dt
import json
import os

from . import config as C, ledger

LIMITS_FILE = os.path.join(C.CONFIG, "limits.json")
COUNTED = {"live": {"posted", "unknown"}, "dry_run": {"posted", "unknown", "dry_run"}}
INT_KEYS = ("program_daily_post_cap", "monthly_anthropic_calls_cap", "monthly_higgsfield_credits_cap",
            "g8_holds_per_day", "g8_publish_fails_per_day")
G8_DEFAULTS = {"g8_holds_per_day": 3, "g8_publish_fails_per_day": 2}  # 설정을 못 읽어도 G8 은 PRD 값으로 동작


class LimitsError(ValueError):
    pass


def pause_dir(ledger_dir=None):
    """원장 폴더 옆 state/pause (기본 data/state/pause = config.PAUSE_DIR)."""
    return os.path.join(os.path.dirname(os.path.abspath(ledger_dir or ledger.LEDGER_DIR)), "state", "pause")


def _day(v):
    """날짜는 'YYYY-MM-DD' 만 받는다. 아래 비교가 문자열 비교라 '20261115'·'2026-W47-1' 같은 다른 ISO 표기가
    섞이면 해당 줄이 조용히 빠져 상한이 꺼진다 → 거부(부르는 쪽은 막음·정지)."""
    try:
        ok = dt.date.fromisoformat(v).isoformat() == v
    except (TypeError, ValueError):
        ok = False
    if not ok:
        raise LimitsError(f"날짜 형식은 YYYY-MM-DD: {v!r}")
    return v


def load_limits(path=None):
    try:
        j = C.load_json(path or LIMITS_FILE)
        for k in INT_KEYS:
            v = j[k]
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise LimitsError(f"{k} 는 0 이상의 정수여야 함: {v!r}")
        _day(j["cost_count_from"])
    except LimitsError:
        raise
    except Exception as e:  # noqa: BLE001
        raise LimitsError(f"상한 설정 읽기 실패: {e!r}"[:200]) from e
    return j


# ---------- G6 ----------
def cost_reasons(limits, day, ledger_dir=None):
    """이번 달(cost_count_from 이후) 사용량이 상한에 닿았는지. 상한 0 = 사용이 1이라도 있으면 중단, 상한 N>0 = N 도달 시 중단."""
    _day(day)
    calls = credits = 0
    for r in ledger.read("cost_ledger", ledger_dir):
        d = _day(r["date"])
        if d[:7] != day[:7] or d < limits["cost_count_from"]:
            continue
        calls += r["anthropic"]["calls"]
        credits += r["higgsfield"]["credits"]
    out = []
    for name, used, cap in (("종량 API 호출", calls, limits["monthly_anthropic_calls_cap"]),
                            ("Higgsfield 크레딧", credits, limits["monthly_higgsfield_credits_cap"])):
        if (used > 0 and cap == 0) or (cap > 0 and used >= cap):
            out.append(f"월 비용 상한 도달 — {name} {used} / 상한 {cap}")
    return out


def cost_gate(day, ledger_dir=None, limits_path=None):
    """실행 시작 전에 보는 월 비용 상한. (ok, 사유)."""
    try:
        why = cost_reasons(load_limits(limits_path), day, ledger_dir)
    except Exception as e:  # noqa: BLE001
        return False, f"비용 상한 확인 불가 — 중단: {e!r}"[:200]
    return (not why), ("; ".join(why) if why else "비용 상한 안")


def _quota_reasons(q):
    try:
        used, total = q["quota_usage"], q["quota_total"]
        if not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in (used, total)):
            raise ValueError(q)
    except Exception:  # noqa: BLE001
        return [f"Meta 게시 한도 조회값 없음/형식 오류 — 중단: {q!r}"[:160]]
    return [f"Meta 게시 한도 도달 {used}/{total}"] if used >= total else []


def g6(acc, day, mode="dry_run", meta_quota=None, ledger_dir=None, limits_path=None, stop_file=None):
    """게시 직전 상한·스위치. (ok, 사유 목록)."""
    why = []
    gate_kw = {"stop_file": stop_file} if stop_file else {}
    ok, reason = C.run_gate(acc, pause_dir=pause_dir(ledger_dir), **gate_kw)
    if not ok:
        why.append(reason)
    if mode not in COUNTED:
        return False, why + [f"알 수 없는 mode {mode!r}"]
    try:
        lim = load_limits(limits_path)
        _day(day)
        posts = [r for r in ledger.read("post_ledger", ledger_dir)
                 if r.get("status") in COUNTED[mode] and _day(r.get("date")) == day]
        mine = sum(1 for r in posts if r.get("account_id") == acc["account_id"])
        if mine >= acc["daily_post_cap"]:
            why.append(f"계정 일일 상한 {mine}/{acc['daily_post_cap']}")
        if len(posts) >= lim["program_daily_post_cap"]:
            why.append(f"프로그램 전체 일일 상한 {len(posts)}/{lim['program_daily_post_cap']}")
        why += cost_reasons(lim, day, ledger_dir)
    except Exception as e:  # noqa: BLE001
        why.append(f"상한 확인 불가 — 중단: {e!r}"[:200])
    why += _quota_reasons(meta_quota)
    return (not why), why


def alert_once(key, day, notify, level, title, body, ledger_dir=None, **row):
    """같은 날 같은 key 의 알림은 1회. check_ledger 에 사유를 남긴다. 알렸으면 True."""
    try:
        seen = any(r.get("alert_key") == key and r.get("day") == day for r in ledger.read("check_ledger", ledger_dir))
    except Exception:  # noqa: BLE001 — 원장이 깨졌으면 알리는 쪽
        seen = False
    if seen:
        return False
    notify(level, title, body[:500])
    ledger.append("check_ledger", {**row, "pass": False, "reason": body[:500], "alert_key": key, "day": day}, ledger_dir)
    return True


# ---------- G8 ----------
def _since_resume(rows, account_id):
    """계정의 마지막 resume 표시 뒤의 줄만(원장은 추가만 하므로 순서가 곧 시간순)."""
    mine = [r for r in rows if r.get("account_id") == account_id]
    for i in range(len(mine) - 1, -1, -1):
        if mine[i].get("status") == "resume":
            return mine[i + 1:]
    return mine


def counts(account_id, day, ledger_dir=None):
    _day(day)
    holds = sum(1 for r in _since_resume(ledger.read("run_ledger", ledger_dir), account_id)
                if r.get("status") == "held" and not r.get("rehearsal") and _day(r.get("date")) == day)
    fails = sum(1 for r in _since_resume(ledger.read("post_ledger", ledger_dir), account_id)
                if r.get("status") == "failed" and _day(r.get("date")) == day)
    return holds, fails


def g8(account_id, day, notify=None, ledger_dir=None, limits_path=None):
    """{"paused", "tripped"(이번에 새로 정지), "holds", "publish_fails", "reason"}"""
    if notify is None:
        from . import alert
        notify = alert.send
    try:
        lim = load_limits(limits_path)
    except LimitsError:
        lim = G8_DEFAULTS
    holds = fails = None
    why = []
    try:
        holds, fails = counts(account_id, day, ledger_dir)
        if holds >= lim["g8_holds_per_day"]:
            why.append(f"같은 날 보류 {holds}건(기준 {lim['g8_holds_per_day']})")
        if fails >= lim["g8_publish_fails_per_day"]:
            why.append(f"같은 날 게시 실패 {fails}회(기준 {lim['g8_publish_fails_per_day']})")
    except Exception as e:  # noqa: BLE001
        why.append(f"원장 읽기 실패 — 안전 쪽으로 정지: {e!r}"[:200])
    path = os.path.join(pause_dir(ledger_dir), f"{account_id}.json")
    reason = "; ".join(why)
    out = {"paused": os.path.exists(path), "tripped": False, "holds": holds, "publish_fails": fails, "reason": reason}
    if out["paused"] or not why:
        return out
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"account_id": account_id, "day": day, "paused_at": ledger.now_iso(), "reason": reason}, f, ensure_ascii=False)
    out.update(paused=True, tripped=True)
    # 정지 파일을 먼저 만든다 — 알림이나 원장 기록이 실패해도 계정은 멈춰 있어야 한다.
    notify("error", f"[{account_id}] 자동 일시정지", f"{reason} — 풀기: py -m cardnews.limits resume --account {account_id}")
    ledger.append("check_ledger", {"gate": "G8", "pass": False, "reason": reason, "account_id": account_id}, ledger_dir)
    return out


def resume(account_id, day=None, ledger_dir=None):
    """사람이 푸는 명령. 정지 파일 이름만 바꾸고, 그 전 보류·실패는 다시 세지 않게 표시를 남긴다. 풀었으면 True."""
    path = os.path.join(pause_dir(ledger_dir), f"{account_id}.json")
    if not os.path.exists(path):
        return False
    day = day or dt.date.today().isoformat()
    for name in ("run_ledger", "post_ledger"):
        ledger.append(name, {"date": day, "account_id": account_id, "status": "resume", "stage": "G8",
                             "reason": "사람이 자동 정지를 풂"}, ledger_dir)
    os.replace(path, f"{path}.resumed-{dt.datetime.now().strftime('%Y%m%d%H%M%S%f')}")
    return True


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="G6·G8 상태 보기 / 자동 정지 풀기")
    ap.add_argument("action", choices=("status", "resume"))
    ap.add_argument("--account", required=True)
    a = ap.parse_args(argv)
    acc = C.load_account(a.account)
    day = dt.date.today().isoformat()
    if a.action == "resume":
        print("풀었음" if resume(a.account, day) else "자동 정지 상태가 아님")
        return 0
    ok, why = C.run_gate(acc)
    holds, fails = counts(a.account, day)
    cok, cwhy = cost_gate(day)
    print(json.dumps({"run_gate": [ok, why], "cost": [cok, cwhy], "holds_today": holds, "publish_fails_today": fails},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
