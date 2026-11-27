# -*- coding: utf-8 -*-
"""2단계(게시 없는 범위) 시험: G6 상한·스위치, G8 이상 연속 자동 정지, 게시 dry-run, 알림(폰 전송 0).
네트워크·Anthropic·Higgsfield·인스타 호출 0. 알림은 가짜 또는 임시 작업실 폴더."""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from cardnews import alert, config as C, ledger, limits as L, publish as P, run as R  # noqa: E402
import test_run as TR  # noqa: E402

DAY = "2026-11-27"
OK_QUOTA = {"quota_usage": 0, "quota_total": 50}
LIM = {"program_daily_post_cap": 3, "cost_count_from": "2026-11-15", "monthly_anthropic_calls_cap": 0,
       "monthly_higgsfield_credits_cap": 0, "g8_holds_per_day": 3, "g8_publish_fails_per_day": 2}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = self.tmp.name
        self.led = os.path.join(self.t, "ledger")
        self.stop = os.path.join(self.t, "STOP")
        self.acc = C.load_account("test")
        self.alerts = []

    def notify(self, *a):
        self.alerts.append(a)

    def limits(self, **over):
        self._n = getattr(self, "_n", 0) + 1   # 호출마다 다른 파일(넘긴 값이 덮이지 않게)
        p = os.path.join(self.t, f"limits{self._n}.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({**LIM, **over}, f)
        return p

    def post(self, status, account="test", day=DAY):
        ledger.append("post_ledger", {"date": day, "account_id": account, "status": status}, self.led)

    def held(self, account="test", day=DAY, rehearsal=False):
        ledger.append("run_ledger", {"date": day, "account_id": account, "status": "held", "rehearsal": rehearsal}, self.led)

    def cost(self, calls=0, credits=0, day=DAY):
        ledger.append("cost_ledger", {"date": day, "anthropic": {"calls": calls}, "higgsfield": {"credits": credits}}, self.led)


class G6Test(Base):
    def g6(self, **kw):
        a = {"mode": "live", "meta_quota": OK_QUOTA, "ledger_dir": self.led, "stop_file": self.stop,
             "limits_path": self.limits()}
        a.update(kw)
        return L.g6(a.pop("acc", self.acc), DAY, **a)

    def blocked(self, needle, **kw):
        ok, why = self.g6(**kw)
        self.assertFalse(ok, why)
        self.assertIn(needle, "; ".join(why))

    def test_pass_when_clean(self):
        self.assertEqual(self.g6(), (True, []))

    def test_stop_file(self):
        open(self.stop, "w").close()
        self.blocked("STOP")

    def test_paused(self):
        self.blocked("paused=true", acc={**self.acc, "paused": True})

    def test_auto_paused(self):
        os.makedirs(L.pause_dir(self.led))
        open(os.path.join(L.pause_dir(self.led), "test.json"), "w").close()   # 빈/깨진 파일이어도 정지
        self.blocked("자동 일시정지")

    def test_account_daily_cap(self):
        self.post("posted")
        self.blocked("계정 일일 상한 1/1")

    def test_unknown_counts_toward_cap_but_failed_and_dry_run_do_not_in_live(self):
        for s in ("failed", "blocked", "dry_run"):
            self.post(s)
        self.assertTrue(self.g6()[0])
        self.blocked("계정 일일 상한", mode="dry_run")
        self.post("unknown")
        self.blocked("계정 일일 상한")

    def test_other_day_not_counted(self):
        self.post("posted", day="2026-11-26")
        self.assertTrue(self.g6()[0])

    def test_program_daily_cap(self):
        for a in ("travel", "invest", "trend"):
            self.post("posted", account=a)
        self.blocked("프로그램 전체 일일 상한 3/3")

    def test_monthly_cost_zero_cap(self):
        self.cost(calls=1)
        self.blocked("종량 API 호출 1 / 상한 0")

    def test_monthly_credits(self):
        self.cost(credits=2)
        self.blocked("Higgsfield 크레딧 2 / 상한 0")

    def test_monthly_cost_positive_cap_boundary(self):
        p = self.limits(monthly_higgsfield_credits_cap=30)
        self.cost(credits=29)
        self.assertTrue(self.g6(limits_path=p)[0])
        self.cost(credits=1)
        self.blocked("30 / 상한 30", limits_path=p)

    def test_cost_before_count_from_and_other_month_ignored(self):
        self.cost(calls=2, day="2026-11-12")
        self.cost(calls=5, day="2026-10-30")
        self.assertTrue(self.g6()[0])

    def test_meta_quota(self):
        self.blocked("Meta 게시 한도 도달 50/50", meta_quota={"quota_usage": 50, "quota_total": 50})
        for bad in (None, {}, {"quota_usage": "0", "quota_total": 50}, {"quota_usage": True, "quota_total": 50}, "x"):
            self.blocked("조회값 없음/형식 오류", meta_quota=bad)

    def test_limits_file_missing_or_bad_blocks(self):
        self.blocked("상한 확인 불가", limits_path=os.path.join(self.t, "none.json"))
        self.blocked("상한 확인 불가", limits_path=self.limits(program_daily_post_cap="3"))
        self.blocked("상한 확인 불가", limits_path=self.limits(cost_count_from="아무때"))

    def test_non_canonical_dates_fail_closed(self):
        self.cost(calls=999, credits=999)
        for bad in ("20261115", "2026-W47-1"):   # date.fromisoformat 은 받지만 문자열 비교에선 비용 줄이 전부 빠지던 값
            p = self.limits(cost_count_from=bad)
            self.assertFalse(L.cost_gate(DAY, self.led, p)[0], bad)
            self.blocked("상한 확인 불가", limits_path=p)
        self.assertFalse(L.cost_gate("20261127", self.led, self.limits())[0])   # day 인자
        for name, row in (("cost_ledger", {"anthropic": {"calls": 9}, "higgsfield": {"credits": 0}}),
                          ("post_ledger", {"account_id": "test", "status": "posted"}),
                          ("run_ledger", {"account_id": "test", "status": "held"})):   # 원장 줄의 date
            led = os.path.join(self.t, name, "ledger")
            ledger.append(name, {"date": "20261127", **row}, led)
            if name == "run_ledger":
                self.assertTrue(L.g8("test", DAY, notify=self.notify, ledger_dir=led)["paused"])
            else:
                self.assertFalse(L.g6(self.acc, DAY, mode="live", meta_quota=OK_QUOTA, ledger_dir=led,
                                      stop_file=self.stop)[0], name)

    def test_corrupt_ledger_blocks(self):
        os.makedirs(self.led)
        with open(os.path.join(self.led, "post_ledger.jsonl"), "w") as f:
            f.write("{깨짐\n")
        self.blocked("상한 확인 불가")

    def test_unknown_mode_blocks(self):
        self.blocked("알 수 없는 mode", mode="Live")

    def test_shipped_limits_file_is_valid(self):
        self.assertEqual(L.load_limits()["monthly_anthropic_calls_cap"], 0)


class G8Test(Base):
    def g8(self, **kw):
        a = {"notify": self.notify, "ledger_dir": self.led, "limits_path": self.limits()}
        a.update(kw)
        return L.g8("test", DAY, **a)

    def paused(self):
        return not C.run_gate(self.acc, stop_file=self.stop, pause_dir=L.pause_dir(self.led))[0]

    def test_two_holds_no_pause_third_pauses_once(self):
        self.held()
        self.held()
        self.assertFalse(self.g8()["paused"])
        self.assertFalse(self.paused())
        self.held()
        r = self.g8()
        self.assertTrue(r["tripped"] and r["paused"] and self.paused(), r)
        self.held()
        r2 = self.g8()
        self.assertEqual((r2["tripped"], r2["paused"]), (False, True))
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.alerts[0][0], "error")

    def test_rehearsal_other_account_other_day_not_counted(self):
        for _ in range(3):
            self.held(rehearsal=True)
            self.held(account="travel")
            self.held(day="2026-11-26")
        self.assertFalse(self.g8()["paused"])

    def test_publish_failures(self):
        self.post("failed")
        self.post("blocked")
        self.assertFalse(self.g8()["paused"])
        self.post("failed")
        self.assertIn("게시 실패 2회", self.g8()["reason"])
        self.assertTrue(self.paused())

    def test_config_account_file_not_modified(self):
        p = os.path.join(C.CONFIG, "accounts", "test.json")
        before = open(p, "rb").read()
        for _ in range(3):
            self.held()
        self.g8()
        self.assertEqual(open(p, "rb").read(), before)

    def test_resume_keeps_old_events_out(self):
        for _ in range(3):
            self.held()
        self.g8()
        self.assertTrue(L.resume("test", DAY, self.led))
        self.assertFalse(self.paused())
        self.assertFalse(self.g8()["paused"])
        self.assertEqual([x for x in os.listdir(L.pause_dir(self.led)) if ".resumed-" in x].__len__(), 1)  # 지우지 않음
        for _ in range(3):
            self.held()
        self.assertTrue(self.g8()["tripped"])
        self.assertFalse(L.resume("travel", DAY, self.led))

    def test_corrupt_ledger_pauses(self):
        os.makedirs(self.led)
        with open(os.path.join(self.led, "run_ledger.jsonl"), "w") as f:
            f.write("{깨짐\n")
        with self.assertRaises(ValueError):
            ledger.read("run_ledger", self.led)
        r = L.g8("test", DAY, notify=self.notify, ledger_dir=self.led, limits_path=self.limits())
        self.assertTrue(r["paused"], r)

    def test_bad_limits_file_uses_prd_defaults(self):
        for _ in range(3):
            self.held()
        self.assertTrue(self.g8(limits_path=os.path.join(self.t, "none.json"))["tripped"])

    def test_pause_stays_when_alert_fails(self):
        for _ in range(3):
            self.held()

        def boom(*a):
            raise OSError("알림 실패")
        with self.assertRaises(OSError):
            self.g8(notify=boom)
        self.assertTrue(self.paused())


class RunWiringTest(unittest.TestCase):
    """run.py 에 붙은 G6 비용 상한·G8: test_run 의 가짜 fetcher 로 실제 run() 을 돈다."""
    setUp = TR.RunTest.setUp
    discover = TR.RunTest.discover
    fx = TR.RunTest.fx
    go = TR.RunTest.go

    def test_third_hold_pauses_account_and_next_run_stops(self):
        res = [self.go(classify=TR.bad_classify) for _ in range(4)]
        self.assertEqual([r["status"] for r in res], ["held", "held", "held", "stopped"])
        self.assertNotIn("G8", res[1]["reason"])
        self.assertIn("G8 계정 자동 일시정지", res[2]["reason"])
        self.assertIn("자동 일시정지(G8)", res[3]["reason"])
        self.assertEqual(res[3]["stage"], "trends")
        self.assertEqual(sum(1 for a in self.alerts if "자동 일시정지" in a[1]), 1)
        self.assertEqual(self.go()["status"], "stopped")   # 통과할 입력이어도 정지 중이면 안 돈다

    def test_monthly_cost_cap_stops_before_anything(self):
        ledger.append("cost_ledger", {"date": "2026-11-12", "account_id": "test", "anthropic": {"calls": 1},
                                      "higgsfield": {"credits": 0}}, self.d["ledger"])
        with mock.patch.object(L, "load_limits", return_value={**LIM, "cost_count_from": "2026-11-01"}):
            a, b = self.go(), self.go()
        self.assertEqual((a["status"], a["stage"]), ("stopped", "cost"), a["reason"])
        self.assertEqual(b["status"], "stopped")
        self.assertEqual(ledger.read("trend_ledger", self.d["ledger"]), [])
        self.assertEqual(len(self.alerts), 1)


class Result(Base):
    """가짜 fetcher 로 run() 이 만든 진짜 결과 폴더(PNG 5장·manifest)를 게시 시험에 쓴다."""

    @classmethod
    def setUpClass(cls):
        t = TR.RunTest("test_full_pass")
        t.setUp()
        cls.addClassCleanup(t.doCleanups)
        r = t.go()
        assert r["status"] == "ok", r["reason"]
        cls.result = r["out_dir"]

    def copy(self, **manifest):
        d = os.path.join(self.t, "res")
        shutil.copytree(self.result, d)
        p = os.path.join(d, "manifest.json")
        with open(p, encoding="utf-8") as f:
            m = json.load(f)
        m.update(manifest)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False)
        return d

    def pub(self, d=None, **kw):
        a = {"day": DAY, "ledger_dir": self.led, "notify": self.notify, "stop_file": self.stop, "limits_path": self.limits()}
        a.update(kw)
        return P.publish(d or self.result, a.pop("acc", self.acc), **a)


class PublishTest(Result):
    def test_dry_run_plan(self):
        r = self.pub()
        self.assertEqual(r["status"], "dry_run", r["reasons"])
        self.assertEqual([c["path"].rsplit("/", 1)[-1] for c in r["calls"]],
                         ["content_publishing_limit"] + ["media"] * 6 + ["media_publish"])
        self.assertEqual(r["calls"][6]["params"]["media_type"], "CAROUSEL")
        self.assertNotIn("access_token", json.dumps(r["calls"]))
        row = ledger.read("post_ledger", self.led)[-1]
        self.assertEqual((row["status"], row["ig_media_id"]), ("dry_run", None))

    def test_live_and_foreign_transport_refused(self):
        with self.assertRaises(P.LiveDisabled):
            self.pub(mode="live")

        class Real(P.StubTransport):
            pass
        with self.assertRaises(P.LiveDisabled):
            self.pub(transport=Real())
        self.assertEqual(ledger.read("post_ledger", self.led), [])

    def test_same_content_not_twice(self):
        self.pub()
        r = self.pub(day="2026-11-28")
        self.assertEqual(r["status"], "blocked")
        self.assertIn("재게시", r["reasons"][0])

    def test_rehearsal_and_failed_gate_and_wrong_account_blocked(self):
        self.assertIn("리허설", "; ".join(self.pub(self.copy(rehearsal=True))["reasons"]))
        shutil.rmtree(os.path.join(self.t, "res"))
        r = self.pub(self.copy(gates=[{"gate": "G1", "pass": True}]))
        self.assertIn("관문 통과 기록 없음", "; ".join(r["reasons"]))
        r = self.pub(acc={**self.acc, "account_id": "travel"})
        self.assertEqual(r["status"], "blocked")
        self.assertEqual(r["calls"], [])

    def test_missing_card_and_missing_folder_blocked(self):
        d = self.copy()
        os.replace(os.path.join(d, "card_3.png"), os.path.join(d, "card_3.bak"))
        self.assertEqual(self.pub(d)["status"], "blocked")
        self.assertEqual(self.pub(os.path.join(self.t, "none"))["status"], "blocked")

    def test_g6_blocks_publish_and_alerts_once(self):
        open(self.stop, "w").close()
        a, b = self.pub(), self.pub()
        self.assertEqual((a["status"], b["status"]), ("blocked", "blocked"))
        self.assertEqual([c["method"] for c in a["calls"] if c["method"] == "POST"], [])
        self.assertEqual(len(self.alerts), 1)

    def test_quota_reached_or_query_failed_blocks(self):
        r = self.pub(transport=P.StubTransport(quota={"quota_usage": 50, "quota_total": 50}))
        self.assertEqual(r["status"], "blocked")
        r = self.pub(transport=P.StubTransport(fail_at="content_publishing_limit"))
        self.assertEqual(r["status"], "blocked")
        self.assertEqual(len(r["calls"]), 1)

    def test_two_failures_pause_account(self):
        a = self.pub(transport=P.StubTransport(fail_at="media_publish"))
        self.assertEqual((a["status"], a["g8"]["paused"]), ("failed", False))
        b = self.pub(transport=P.StubTransport(fail_at="media"))
        self.assertEqual((b["status"], b["g8"]["tripped"]), ("failed", True))
        c = self.pub()
        self.assertEqual(c["status"], "blocked")
        self.assertIn("자동 일시정지", "; ".join(c["reasons"]))

    def test_source_has_no_network_import_or_token(self):
        with open(P.__file__, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                names.add((n.module or "").split(".")[0] or "." )
                names |= {a.name for a in n.names}
        self.assertEqual(names & {"requests", "urllib", "http", "socket", "subprocess", "httpx", "aiohttp", "importlib"}, set())


class NetworkZeroTest(Result):
    """별도 프로세스에서 audit hook 으로 socket·프로세스 생성을 막고 감시한 채 게시 경로를 돈다."""

    def guard(self, *args):
        p = subprocess.run([sys.executable, os.path.join(HERE, "netguard.py"), *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def test_detector_catches_sockets(self):   # 양성 대조 — 감시기가 실제로 잡는다
        r = self.guard("control")
        self.assertEqual(len(r["caught"]), 2, r)
        self.assertTrue(all(e.startswith("socket.") for e in r["events"]) and r["events"], r)

    def test_publish_paths_use_no_network(self):
        r = self.guard("publish", self.t, self.result)
        self.assertEqual(r["events"], [], r)
        self.assertEqual([r[k]["status"] for k in ("success", "fail1", "fail2", "after_pause")],
                         ["dry_run", "failed", "failed", "blocked"], r)
        self.assertTrue(r["fail2"]["g8_paused"])
        self.assertIn("실제 게시는 비활성", r["live"])
        self.assertEqual(r["net_modules_loaded"], [], r)
        self.assertTrue(r["alerts"] and all(a[2] != "sent" for a in r["alerts"]), r["alerts"])


class AlertTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        sys.path.insert(0, alert.WORKROOM)
        import workroom_notify as N
        self.N = N
        p = mock.patch.object(N, "DATA", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)

    def test_default_never_calls_phone_sender(self):
        with mock.patch.object(self.N, "_default_sender") as phone, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CARDNEWS_PHONE_PUSH", None)
            for lv in ("warn", "error"):
                rec = alert.send(lv, f"시험 {lv}")
                self.assertNotEqual(rec["phone"], "sent")
        phone.assert_not_called()
        self.assertEqual(len(self.N.read_alerts()), 2)

    def test_env_switch_restores_workroom_default(self):
        with mock.patch.object(self.N, "_default_sender", return_value=0) as phone, \
                mock.patch.dict(os.environ, {"CARDNEWS_PHONE_PUSH": "1"}):
            alert.send("warn", "켬 시험")
        phone.assert_called_once()


if __name__ == "__main__":
    unittest.main()
