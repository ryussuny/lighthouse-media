# -*- coding: utf-8 -*-
"""카드뉴스 공장 → 통합 작업실 알림 통로(workroom_notify.notify).

보류(G 관문 실패)·지표 0개·비용 상한 도달·실행 오류를 보낸다. 알림 통로를 못 찾아도 공장은 멈추지 않는다.
폰 푸시는 기본 꺼짐(2026-11-27 CEO 지시): 작업실 알림함 파일 기록까지만. CARDNEWS_PHONE_PUSH=1 일 때만 작업실 기본 전송을 쓴다.
"""
import os
import sys

WORKROOM = os.environ.get("WORKROOM_DIR") or os.path.join(os.path.expanduser("~"), "jarvis-workroom")


def _no_phone(title, data_dir=None):
    return 0


def send(level, title, body="", sender=None):
    if sender is None and os.environ.get("CARDNEWS_PHONE_PUSH") != "1":
        sender = _no_phone
    try:
        if WORKROOM not in sys.path:
            sys.path.insert(0, WORKROOM)
        import workroom_notify
        return workroom_notify.notify(level, title, body, source="cardnews", sender=sender)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"[cardnews.alert] 알림 통로 실패: {e!r}\n")
        return None
