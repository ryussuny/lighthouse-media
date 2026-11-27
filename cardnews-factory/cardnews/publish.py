# -*- coding: utf-8 -*-
"""게시 — dry-run/스텁 전용. 실제 Meta·인스타 호출 코드는 이 파일에 없다(통신 라이브러리 import 0, 토큰 읽기 0).

mode="live" 는 항상 LiveDisabled. transport 는 StubTransport 만 받는다(실통신 객체를 끼워 넣지 못하게).
순서: 결과 폴더 점검 → 같은 내용 재게시 확인 → G6(상한·스위치) → 호출 계획을 스텁에 기록 → post_ledger 한 줄.
게시 실패(스텁 흉내)는 G8 로 간다.

호출 순서 근거: developers.facebook.com/docs/instagram-platform/content-publishing/ (2026-11-27 열람)
  ① 장마다 POST /<IG_ID>/media {image_url, is_carousel_item=true}  ② POST /<IG_ID>/media {media_type=CAROUSEL, children, caption}
  ③ POST /<IG_ID>/media_publish {creation_id}.  원문 조건: 이미지는 공개 서버의 JPEG 만 — 지금 결과물은 PNG 이고 공개 주소가 없다(실게시 전 할 일).
  content_publishing_limit 응답 필드 이름(quota_usage·quota_total)은 원문 참조 페이지가 404 라 미확인.

CLI: py -m cardnews.publish --account test --dir data/out/<날짜>/test
"""
import datetime as dt
import hashlib
import json
import os

from . import caption as CAP, config as C, ledger, limits

STUB_QUOTA = {"quota_usage": 0, "quota_total": 50}  # 스텁 값(실조회 아님). 원문에 50·100 두 값이 있어 작은 쪽
CARD_NAMES = [f"card_{i}.png" for i in range(1, 6)]
REQUIRED_GATES = ("G1", "G2", "G3", "G5", "G7", "G4(design 후)", "G7(design 후)", "CAPTION")


class LiveDisabled(RuntimeError):
    pass


class PublishError(RuntimeError):
    pass


class StubTransport:
    """호출을 기록만 한다. fail_at="media_publish" 처럼 주면 그 단계에서 실패를 흉내낸다."""

    def __init__(self, fail_at=None, quota=None):
        self.calls, self.fail_at = [], fail_at
        self.quota = STUB_QUOTA if quota is None else quota

    def call(self, method, path, params):
        self.calls.append({"method": method, "path": path, "params": params})
        step = path.rsplit("/", 1)[-1]
        if step == self.fail_at:
            raise PublishError(f"스텁 실패 흉내: {step}")
        if step == "content_publishing_limit":
            return dict(self.quota)
        return {"id": f"stub-{len(self.calls)}"}


def check_result_dir(result_dir, acc):
    """게시할 수 있는 결과 폴더인지. (사유 목록, manifest, caption, 내용 sha256)."""
    from PIL import Image
    errs, h = [], hashlib.sha256()
    try:
        with open(os.path.join(result_dir, "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
        with open(os.path.join(result_dir, "캡션.txt"), encoding="utf-8") as f:
            caption = f.read().strip()
        if m.get("account_id") != acc["account_id"]:
            errs.append(f"결과 폴더의 계정 {m.get('account_id')!r} ≠ {acc['account_id']!r}")
        if m.get("rehearsal") or "rehearsal" in os.path.normpath(os.path.abspath(result_dir)).split(os.sep):
            errs.append("리허설 결과물은 게시 불가")
        if m.get("posted") is not False:
            errs.append("manifest posted 가 false 가 아님")
        passed = {g.get("gate"): g.get("pass") for g in m.get("gates", [])}
        miss = [g for g in REQUIRED_GATES if passed.get(g) is not True]
        if miss:
            errs.append(f"관문 통과 기록 없음: {miss}")
        errs += CAP.check_caption({"caption": caption, "sources": m.get("sources"), "hashtags": m.get("hashtags"),
                                   "cards": m.get("cards", [])})
        h.update(caption.encode("utf-8"))
        for name in CARD_NAMES:
            p = os.path.join(result_dir, name)
            with Image.open(p) as im:
                if im.size != (1080, 1350):
                    errs.append(f"{name} 크기 {im.size}")
            with open(p, "rb") as f:
                h.update(f.read())
    except Exception as e:  # noqa: BLE001
        return errs + [f"결과 폴더 읽기 실패: {e!r}"[:200]], None, None, None
    return errs, m, caption, h.hexdigest()


def publish(result_dir, acc, mode="dry_run", transport=None, day=None, ledger_dir=None, notify=None,
            limits_path=None, stop_file=None):
    """반환 {"status": dry_run|blocked|failed, "reasons", "calls", "g8"}"""
    if mode != "dry_run":
        raise LiveDisabled(f"실제 게시는 비활성(mode={mode!r}). 이 판에는 실통신 코드가 없다.")
    transport = StubTransport() if transport is None else transport
    if type(transport) is not StubTransport:
        raise LiveDisabled("transport 는 StubTransport 만 허용")
    if notify is None:
        from . import alert
        notify = alert.send
    day = day or dt.date.today().isoformat()
    aid = acc["account_id"]

    def done(status, reasons, sha=None, kw=None, g8=None):
        ledger.append("post_ledger", {"date": day, "account_id": aid, "kw": kw, "status": status, "mode": mode,
                                      "content_sha256": sha, "result_dir": result_dir, "ig_media_id": None,
                                      "reason": "; ".join(reasons)[:500]}, ledger_dir)
        if status == "failed":   # 실패 줄을 쓴 뒤에 세야 이번 실패가 포함된다
            g8 = limits.g8(aid, day, notify=notify, ledger_dir=ledger_dir, limits_path=limits_path)
        return {"status": status, "reasons": reasons, "calls": transport.calls, "g8": g8}

    errs, m, caption, sha = check_result_dir(result_dir, acc)
    if errs:
        limits.alert_once(f"publish_blocked:{aid}:{sha or result_dir}", day, notify, "warn",
                          f"[{aid}] 게시 차단 — 결과물 점검", "; ".join(errs), ledger_dir, gate="PUBLISH", account_id=aid)
        return done("blocked", errs, sha)
    kw = m.get("kw")
    try:
        dup = any(r.get("content_sha256") == sha and r.get("status") in limits.COUNTED[mode]
                  for r in ledger.read("post_ledger", ledger_dir))
    except Exception as e:  # noqa: BLE001
        return {"status": "blocked", "reasons": [f"post_ledger 읽기 실패 — 중단: {e!r}"[:200]], "calls": [], "g8": None}
    if dup:
        return done("blocked", ["같은 내용이 이미 처리됨(재게시 금지)"], sha, kw)
    ig = f"/{acc.get('ig_user_id') or 'IG_USER_ID'}"
    try:
        quota = transport.call("GET", f"{ig}/content_publishing_limit", {})
    except PublishError as e:
        quota = None
        quota_err = str(e)
    else:
        quota_err = None
    ok, why = limits.g6(acc, day, mode=mode, meta_quota=quota, ledger_dir=ledger_dir, limits_path=limits_path,
                        stop_file=stop_file)
    if not ok:
        why = why + ([quota_err] if quota_err else [])
        limits.alert_once(f"g6:{aid}:" + "|".join(sorted(w.split(" — ")[0].split(":")[0] for w in why)), day, notify, "warn",
                          f"[{aid}] 상한·스위치 — 오늘 게시 중단", "; ".join(why), ledger_dir, gate="G6", account_id=aid)
        return done("blocked", why, sha, kw)
    try:
        children = []
        for name in CARD_NAMES:
            r = transport.call("POST", f"{ig}/media", {"image_url": f"STUB-NOT-HOSTED/{name}", "is_carousel_item": True})
            children.append(r["id"])
        car = transport.call("POST", f"{ig}/media", {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption})
        transport.call("POST", f"{ig}/media_publish", {"creation_id": car["id"]})
    except PublishError as e:
        notify("warn", f"[{aid}] 게시 실패(dry-run) — {kw}", str(e)[:300])
        return done("failed", [str(e)], sha, kw)
    return done("dry_run", [], sha, kw)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="카드뉴스 게시 dry-run(실제 게시 없음)")
    ap.add_argument("--account", required=True)
    ap.add_argument("--dir", required=True, help="결과 폴더 data/out/<날짜>/<계정>")
    a = ap.parse_args(argv)
    r = publish(a.dir, C.load_account(a.account))
    print(json.dumps({"status": r["status"], "reasons": r["reasons"], "stub_calls": len(r["calls"]),
                      "note": "dry-run — 네트워크 호출 없음"}, ensure_ascii=False, indent=1))
    return 0 if r["status"] == "dry_run" else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
