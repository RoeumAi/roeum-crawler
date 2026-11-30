"""ops/batch_report.py 래퍼 단위 테스트 — 원본 roeum-manage-server tools/batch-report/test_batch_report.py 를 그대로 옮김(경로만 다름)."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ops"))
import batch_report as br  # noqa: E402


class FakeOpener:
    """요청을 기록하고 미리 정한 응답을 돌려준다. fail=True면 URLError를 던진다.
    fail_first=N 이면 처음 N번은 URLError(또는 fail_status 가 있으면 그 HTTP 오류)를 던진다."""

    def __init__(self, fail=False, finish_status=204, fail_first=0, fail_status=None):
        self.fail = fail
        self.finish_status = finish_status
        self.fail_first = fail_first
        self.fail_status = fail_status
        self.calls = []

    def __call__(self, req, timeout=None):
        body = json.loads(req.data.decode()) if req.data else None
        self.calls.append((req.full_url, req.get_header("X-internal-report-key"), body))
        if self.fail or len(self.calls) <= self.fail_first:
            if self.fail_status:
                raise urllib.error.HTTPError(req.full_url, self.fail_status, "x", {}, io.BytesIO(b""))
            raise urllib.error.URLError("down")
        if req.full_url.endswith("/start"):
            run_id = (body or {}).get("runId") or "run-%d" % len(self.calls)
            return _Resp(201, json.dumps({"runId": run_id}).encode())
        if self.finish_status >= 400:
            raise urllib.error.HTTPError(req.full_url, self.finish_status, "x", {}, io.BytesIO(b""))
        return _Resp(self.finish_status, b"")


class _Resp:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def py(code):
    return [sys.executable, "-c", code]


class DecideTest(unittest.TestCase):
    def test_exit_nonzero_is_failed(self):
        self.assertEqual("FAILED", br.decide_status(3, {"processed": 1, "failed": 0}))

    def test_batch_result_failed_is_partial(self):
        r = br.parse_batch_result(["log", 'BATCH_RESULT {"processed":5,"failed":2,"failedTargets":["a","b"]}'])
        self.assertEqual("PARTIAL", br.decide_status(0, r))

    def test_broken_batch_result_falls_back_to_exit_code(self):
        r = br.parse_batch_result(["BATCH_RESULT {not json"])
        self.assertIsNone(r)
        self.assertEqual("SUCCESS", br.decide_status(0, r))

    def test_last_batch_result_line_wins(self):
        r = br.parse_batch_result(['BATCH_RESULT {"failed":1}', "x", 'BATCH_RESULT {"failed":0,"processed":3}'])
        self.assertEqual(3, r["processed"])


class RetryDelaysTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(br.DEFAULT_RETRY_DELAYS, br.parse_retry_delays(None))
        self.assertEqual(br.DEFAULT_RETRY_DELAYS, br.parse_retry_delays(""))
        self.assertEqual(br.DEFAULT_RETRY_DELAYS, br.parse_retry_delays("a,b"))
        self.assertEqual((1.0, 2.5), br.parse_retry_delays("1, 2.5"))
        self.assertEqual((), br.parse_retry_delays("0"))


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = {"BATCH_REPORT_URL": "http://srv", "BATCH_REPORT_KEY": "k", "BATCH_REPORT_SPOOL": self.tmp,
                    "BATCH_REPORT_HOST": "mini"}

    def run_main(self, cmd, opener):
        out, err = io.StringIO(), io.StringIO()
        self.slept = []
        code = br.main(["job-a", "--"] + cmd, env=self.env, opener=opener, stdout=out, stderr=err,
                       sleep=self.slept.append)
        return code, out.getvalue(), err.getvalue()

    def test_transient_failure_is_retried_in_place(self):
        # 시작 보고가 두 번 끊겼다가 붙는다 — 스풀 없이 그 자리에서 다시 보낸다(ECS 는 스풀이 남지 않는다).
        op = FakeOpener(fail_first=2)
        code, _, _ = self.run_main(py("pass"), op)
        self.assertEqual(0, code)
        self.assertEqual([5, 15], self.slept)
        self.assertEqual(4, len(op.calls))  # start 실패 2 + start 성공 + finish
        self.assertTrue(op.calls[-1][0].endswith("/finish"))
        self.assertEqual([], os.listdir(self.tmp))

    def test_retried_start_reuses_the_same_run_id(self):
        # 응답이 끊겨 다시 보낸 시작 보고도 같은 실행 id 를 싣는다 — 서버가 같은 실행을 돌려줘 RUNNING 행이 늘지 않는다.
        op = FakeOpener(fail_first=2)
        self.run_main(py("pass"), op)
        start_ids = {c[2]["runId"] for c in op.calls if c[0].endswith("/start")}
        self.assertEqual(1, len(start_ids))
        self.assertTrue(op.calls[-1][0].endswith("/%s/finish" % start_ids.pop()))

    def test_spooled_run_keeps_its_run_id(self):
        self.run_main(py("pass"), FakeOpener(fail=True))
        with open(os.path.join(self.tmp, os.listdir(self.tmp)[0])) as f:
            rec = json.load(f)
        op = FakeOpener()
        br.Reporter("http://srv", "k", "mini", self.tmp, op).flush_spool()
        self.assertEqual(rec["startId"], op.calls[0][2]["runId"])

    def test_start_lost_is_sent_with_finish_using_original_start_time(self):
        # 시작 보고 4번(첫 시도 + 재시도 3번)이 모두 끊기면, 끝난 뒤 원래 시작 시각으로 시작·종료를 함께 보낸다.
        op = FakeOpener(fail_first=4)
        code, _, _ = self.run_main(py("pass"), op)
        self.assertEqual(0, code)
        late_start, finish = op.calls[-2], op.calls[-1]
        self.assertTrue(late_start[0].endswith("/start"))
        self.assertEqual(op.calls[0][2]["startedAt"], late_start[2]["startedAt"])
        self.assertTrue(finish[0].endswith("/finish"))
        self.assertEqual([], os.listdir(self.tmp))

    def test_client_error_is_not_retried(self):
        op = FakeOpener(fail=True, fail_status=404)
        self.run_main(py("pass"), op)
        self.assertEqual([], self.slept)
        self.assertEqual(1, len(os.listdir(self.tmp)))

    def test_server_error_is_retried(self):
        op = FakeOpener(fail_first=1, fail_status=503)
        self.run_main(py("pass"), op)
        self.assertEqual([5], self.slept)
        self.assertEqual([], os.listdir(self.tmp))

    def test_retry_delays_can_be_turned_off(self):
        self.env["BATCH_REPORT_RETRY_DELAYS"] = "0"
        self.run_main(py("pass"), FakeOpener(fail=True))
        self.assertEqual([], self.slept)
        self.assertEqual(1, len(os.listdir(self.tmp)))

    def test_reports_start_and_finish_with_times(self):
        op = FakeOpener()
        code, out, _ = self.run_main(py('print("hi"); print(\'BATCH_RESULT {"processed":2,"failed":0}\')'), op)
        self.assertEqual(0, code)
        self.assertIn("hi", out)
        start, finish = op.calls
        self.assertTrue(start[0].endswith("/internal/batch/runs/start"))
        self.assertEqual("k", start[1])
        self.assertEqual({"jobName", "host", "startedAt", "runId"}, set(start[2]))
        self.assertTrue(finish[0].endswith("/internal/batch/runs/%s/finish" % start[2]["runId"]))
        self.assertEqual("SUCCESS", finish[2]["status"])
        self.assertEqual(2, finish[2]["processedCount"])
        self.assertIn("finishedAt", finish[2])

    def test_keeps_only_tail_8kb(self):
        op = FakeOpener()
        code, _, _ = self.run_main(py('import sys\nfor i in range(20000): print("x"*50)\nprint("LAST")'), op)
        excerpt = op.calls[1][2]["logExcerpt"]
        self.assertLessEqual(len(excerpt.encode()), 8192)
        self.assertTrue(excerpt.rstrip().endswith("LAST"))

    def test_report_failure_spools_and_preserves_exit_code(self):
        code, _, err = self.run_main(py("import sys; sys.exit(7)"), FakeOpener(fail=True))
        self.assertEqual(7, code)
        self.assertEqual(1, len(os.listdir(self.tmp)))
        self.assertIn("batch-report", err)

    def test_flush_spool_sends_with_original_times_and_drops_on_409(self):
        self.run_main(py("pass"), FakeOpener(fail=True))
        with open(os.path.join(self.tmp, os.listdir(self.tmp)[0])) as f:
            rec = json.load(f)
        op = FakeOpener(finish_status=409)
        br.Reporter("http://srv", "k", "mini", self.tmp, op).flush_spool()
        self.assertEqual(rec["startedAt"], op.calls[0][2]["startedAt"])
        self.assertEqual(rec["finish"]["finishedAt"], op.calls[1][2]["finishedAt"])
        self.assertEqual([], os.listdir(self.tmp))

    def test_spool_older_than_7_days_is_dropped(self):
        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        path = os.path.join(self.tmp, "old.json")
        with open(path, "w") as f:
            json.dump({"jobName": "job-a", "startedAt": old, "finish": {"status": "SUCCESS", "finishedAt": old}}, f)
        op = FakeOpener()
        br.Reporter("http://srv", "k", "mini", self.tmp, op).flush_spool()
        self.assertEqual([], op.calls)
        self.assertFalse(os.path.exists(path))

    def test_no_url_runs_without_reporting(self):
        self.env = {"BATCH_REPORT_SPOOL": self.tmp}
        op = FakeOpener()
        code, _, err = self.run_main(py("import sys; sys.exit(0)"), op)
        self.assertEqual(0, code)
        self.assertEqual([], op.calls)
        self.assertIn("BATCH_REPORT_URL", err)

    def test_key_file_is_read(self):
        kf = os.path.join(self.tmp, "..", "kf-%d" % time.time_ns())
        with open(kf, "w") as f:
            f.write("filekey\n")
        self.env = {"BATCH_REPORT_URL": "http://srv", "BATCH_REPORT_KEY_FILE": kf, "BATCH_REPORT_SPOOL": self.tmp}
        op = FakeOpener()
        self.run_main(py("pass"), op)
        self.assertEqual("filekey", op.calls[0][1])


if __name__ == "__main__":
    unittest.main()
