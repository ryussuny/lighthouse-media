# -*- coding: utf-8 -*-
"""네트워크·외부 프로세스 사용을 잡는 감시기(파이썬 audit hook). 별도 프로세스에서만 쓴다(hook 은 뗄 수 없다).

  py tests/netguard.py publish <작업폴더> <결과폴더>   dry-run 게시(성공 1 · 실패 2 → G8 정지)를 감시 아래 실행
  py tests/netguard.py control                         양성 대조: 일부러 소켓을 열어 감시기가 잡는지 확인

socket.* · subprocess.Popen · os.system 등의 audit 사건을 기록하고 막는다(requests·urllib·http 는 모두 socket 을 거친다).
마지막 줄에 JSON 을 낸다.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVENTS = []
BLOCK = ("socket.", "subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile", "_winapi.CreateProcess")
SENDER_CALLS = []


def hook(event, args):
    if event.startswith(BLOCK):
        EVENTS.append(event)
        raise RuntimeError(f"netguard 차단: {event}")


def control():
    import socket
    sys.addaudithook(hook)
    caught = []
    for name, fn in (("connect", lambda: socket.create_connection(("127.0.0.1", 9), timeout=1)),
                     ("dns", lambda: socket.getaddrinfo("example.invalid", 443))):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            caught.append([name, str(e)[:80]])
    print(json.dumps({"events": EVENTS, "caught": caught}, ensure_ascii=False))


def publish(work, result_dir):
    sys.path.insert(0, ROOT)
    os.environ["WORKROOM_DATA"] = os.path.join(work, "workroom")   # 알림도 시험 폴더로(실제 알림함·폰 구독을 안 읽음)
    os.environ.pop("CARDNEWS_PHONE_PUSH", None)
    sys.addaudithook(hook)
    from cardnews import alert, config as C, publish as P
    acc = C.load_account("test")
    kw = {"day": "2026-11-27", "stop_file": os.path.join(work, "STOP")}
    out = {}

    def one(label, ledger_name, transport):
        r = P.publish(result_dir, acc, transport=transport, ledger_dir=os.path.join(work, ledger_name, "ledger"),
                      notify=alert.send, **kw)
        out[label] = {"status": r["status"], "stub_calls": len(r["calls"]), "reasons": r["reasons"],
                      "g8_paused": bool(r["g8"] and r["g8"]["paused"])}

    one("success", "a", P.StubTransport())
    one("fail1", "b", P.StubTransport(fail_at="media_publish"))
    one("fail2", "b", P.StubTransport(fail_at="media_publish"))
    one("after_pause", "b", P.StubTransport())
    try:
        P.publish(result_dir, acc, mode="live", **kw)
        out["live"] = "NOT BLOCKED"
    except P.LiveDisabled as e:
        out["live"] = str(e)
    p = os.path.join(work, "workroom", "alerts.jsonl")
    alerts = [json.loads(x) for x in open(p, encoding="utf-8")] if os.path.exists(p) else []
    out["alerts"] = [[a["level"], a["title"], a["phone"]] for a in alerts]
    out["net_modules_loaded"] = sorted(m for m in ("requests", "urllib3", "http.client", "urllib.request", "pywebpush") if m in sys.modules)
    out["events"] = EVENTS
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    if sys.argv[1] == "control":
        control()
    else:
        publish(sys.argv[2], sys.argv[3])
