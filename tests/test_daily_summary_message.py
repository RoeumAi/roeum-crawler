import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.notify import daily_summary
from scripts.notify.alert_format import CHANNEL_ENV, format_alert, resolve_webhook
from scripts.notify.daily_summary import build_message


def ok(success=0, no_change=0, skipped=0, total=10):
    return {"status": "success", "total_urls": total, "total_success": success,
            "total_no_change": no_change, "total_failed": 0, "skipped": skipped}


SUCCESS = {"law": ok(skipped=165, total=165), "case": ok(success=3, skipped=29_997, total=30_000)}
# law.go.kr 404 로 목록조차 못 모은 밤 (2026-08-22 재현)
LISTING_FAILURE = {"law": {"status": "failed", "total_urls": 0, "total_success": 0, "total_failed": 0},
                   "decision": ok(skipped=511, total=511)}


def message(scrapers, **kw):
    kw.setdefault("duration_min", 19)
    kw.setdefault("attempts", 1)
    kw.setdefault("date_str", "2026-10-28 00:00")
    return build_message(scrapers, **kw)["embeds"][0]


# 10-29 00:00 실행 재현: 별표 파싱 중 추출 서버가 재시작해 행정규칙 50건·법령 2건 실패
OCT29 = {
    "law": dict(ok(success=57, no_change=0, skipped=100, total=160), total_failed=2,
                failure_reasons={"국가법령 Open API 일시 오류": 2}),
    "adrule": dict(ok(success=105, skipped=24_000, total=24_155), total_failed=50,
                   failure_reasons={"문서 추출 서버 연결 실패": 49, "국가법령 Open API 일시 오류": 1}),
    "case": ok(no_change=1, skipped=17_273, total=17_274),
    "constitutional_decc": ok(no_change=6, skipped=198, total=204),
}


class BuildMessageTest(unittest.TestCase):
    def test_success_is_one_embed_with_status_title_and_lines(self):
        embed = message(SUCCESS)
        self.assertEqual(embed["title"], "✅ 법률 자료 일일 수집 — 성공")
        lines = embed["description"].split("\n")
        self.assertEqual(lines[0], "🕛 2026-10-28 00:00 실행 · 19분 소요")
        self.assertEqual(lines[1], "")
        self.assertEqual(lines[2], "✅ 판례: 3건 업데이트 (변경없음 0 · 건너뜀 29,997)")  # 업데이트가 변경 없음보다 먼저
        self.assertEqual(lines[3], "✅ 법령: 변경 없음 (건너뜀 165)")
        self.assertIn("⬜ 행정규칙: 미실행", lines)
        self.assertEqual(lines[-1], "🔢 전체 업데이트 3건 · 변경없음 0건")
        self.assertNotIn("실패 원인", embed["description"])
        self.assertEqual(embed["footer"]["text"], "[INFO] 데이터 수집 · roeum-crawler(daily) · 환경 prod")

    def test_deferred_count_is_shown_on_unchanged_lines(self):
        scrapers = {"nlrc_decision": dict(ok(no_change=20, skipped=5), deferred=1500)}
        embed = message(scrapers)
        self.assertIn("✅ 노동위원회 결정문: 변경 없음 (재확인 20 · 건너뜀 5 · 다음 실행 1,500)", embed["description"])
        self.assertEqual(embed["title"], "✅ 법률 자료 일일 수집 — 성공")

    def test_nothing_processed_with_deferred_documents_is_a_warning(self):
        scrapers = dict(SUCCESS, nlrc_decision=dict(ok(skipped=5), deferred=1500))
        embed = message(scrapers)
        self.assertEqual(embed["title"], "⚠️ 법률 자료 일일 수집 — 처리 못 한 자료 있음")
        self.assertEqual(embed["description"].split("\n")[2], "⚠️ 노동위원회 결정문: 처리 0건 (건너뜀 5 · 다음 실행 1,500)")
        self.assertTrue(embed["footer"]["text"].startswith("[WARN]"))
        self.assertNotIn("실패 원인", embed["description"])

    def test_failures_come_first_with_reasons_and_log_location(self):
        embed = message(OCT29, duration_min=22, log_location="CloudWatch /ecs/roeum-crawler")
        self.assertEqual(embed["title"], "❌ 법률 자료 일일 수집 — 일부 실패")
        lines = embed["description"].split("\n")
        self.assertEqual(lines[2:6], [
            "❌ 법령: 실패 2건 (업데이트 57 · 변경없음 0)",
            "❌ 행정규칙: 실패 50건 (업데이트 105 · 변경없음 0)",
            "✅ 판례: 변경 없음 (재확인 1 · 건너뜀 17,273)",
            "✅ 헌재결정례: 변경 없음 (재확인 6 · 건너뜀 198)",
        ])
        text = embed["description"]
        self.assertIn("**실패 원인**\n• 문서 추출 서버 연결 실패 49건\n• 국가법령 Open API 일시 오류 3건", text)
        self.assertIn("추출 서버 연결 또는 응답 오류가 발생했습니다", text)
        self.assertNotIn("추출 서버가 실행 중 멈췄습니다", text)
        self.assertIn("실패한 문서는 다음 실행에서 다시 시도합니다.", text)
        self.assertIn("로그: CloudWatch /ecs/roeum-crawler", text)
        self.assertTrue(text.endswith("🔢 전체 업데이트 162건 · 변경없음 7건"))
        self.assertTrue(embed["footer"]["text"].startswith("[ERROR] 데이터 수집"))

    def test_failure_without_known_reason_is_counted_as_other(self):
        # status 가 success 여도 문서 실패가 있으면 숨기지 않는다.
        scrapers = dict(SUCCESS, case=dict(ok(success=2, total=10), total_failed=4))
        embed = message(scrapers)
        self.assertEqual(embed["title"], "❌ 법률 자료 일일 수집 — 일부 실패")
        self.assertIn("❌ 판례: 실패 4건", embed["description"])
        self.assertIn("• 기타 저장 실패 4건", embed["description"])

    def test_listing_failure_is_warn_with_external_source_wording(self):
        embed = message(LISTING_FAILURE, attempts=3, exit_code=2)
        self.assertEqual(embed["title"], "⚠️ 법률 자료 일일 수집 — 수집원 일시 오류")
        text = embed["description"]
        self.assertIn("수집원 오류로 2회 재시도", text)
        self.assertIn("법령 목록 미수집 — 데이터 유실 아님", text)
        self.assertTrue(embed["footer"]["text"].startswith("[WARN]"))

    def test_lawgokr_maintenance_names_window_on_lawgokr_sources_only(self):
        # 11-14 00:02 재현: law.go.kr 점검(11-13 21:00 ~ 11-14 21:00)으로 법제처 자료 목록 실패, 노동위 자료는 정상
        window = "11월 13일(금) 21:00 ~ 11월 14일(토) 21:00"
        scrapers = dict(LISTING_FAILURE,
                        judgment={"status": "failed", "total_urls": 0, "total_success": 0, "total_failed": 0})
        embed = message(scrapers, attempts=3, exit_code=2, lawgokr_maintenance=window)
        self.assertEqual(embed["title"], "⚠️ 법률 자료 일일 수집 — 법제처 점검")
        text = embed["description"]
        self.assertIn("⚠️ 법령: law.go.kr 점검 중 (목록을 못 받음)", text)
        self.assertIn("⚠️ 주요판정사례: 수집원 일시 오류 (목록을 못 받음)", text)  # nlrc 는 점검과 무관
        self.assertIn(f"• law.go.kr 시스템 점검({window})으로 법령 목록 미수집 — 데이터 유실 아님", text)
        self.assertIn("• 외부 수집원 일시 오류로 주요판정사례 목록 미수집 — 데이터 유실 아님", text)
        self.assertIn("점검이 끝난 뒤 다음 실행에서 다시 받습니다.", text)
        self.assertIn("· 법제처 점검으로 2회 재시도", text)
        self.assertTrue(embed["footer"]["text"].startswith("[WARN]"))

    def test_maintenance_ignored_without_lawgokr_listing_failure(self):
        embed = message(SUCCESS, lawgokr_maintenance="11월 13일(금) 21:00 ~ 11월 14일(토) 21:00")
        self.assertEqual(embed["title"], "✅ 법률 자료 일일 수집 — 성공")
        self.assertNotIn("점검", embed["description"])

    def test_crash_or_missing_result_is_error(self):
        embed = message({}, missing_attempt=True, exit_code=1)
        self.assertEqual(embed["title"], "🚨 법률 자료 일일 수집 — 실패")
        self.assertIn("• 크롤러 비정상 종료(코드 1)", embed["description"])

    def test_refresh_failure_is_error(self):
        embed = message(SUCCESS, refresh_exit_code=3)
        self.assertIn("버전 재계산 실패(코드 3)", embed["description"])
        self.assertTrue(embed["footer"]["text"].startswith("[ERROR]"))

    def test_payload_is_valid_discord_embed_within_limits(self):
        payload = build_message(OCT29, duration_min=22, attempts=3, date_str="d")
        self.assertEqual(set(payload), {"embeds"})
        embed = payload["embeds"][0]
        self.assertLessEqual(len(embed["title"]), 256)
        self.assertLessEqual(len(embed["description"]), 4096)
        self.assertLessEqual(len(embed["footer"]["text"]), 2048)
        self.assertIsInstance(embed["color"], int)
        json.dumps(payload)


class FailureAttachmentTest(unittest.TestCase):
    def test_failed_documents_become_csv_rows_and_message_points_to_attachment(self):
        from scripts.core.run_report import EXTRACT_PARTIAL
        scrapers = {"law": {"status": "success", "total_urls": 3, "total_success": 1, "total_failed": 2,
                            "failed_targets": ["law:doc:289523", "law:list-org:1"],
                            "failure_reasons": {EXTRACT_PARTIAL: 1},
                            "failed_documents": [{"target": "law:doc:289523", "title": "국가기술자격법 시행규칙",
                                                  "reason": EXTRACT_PARTIAL, "detail": "별표8(못 읽은 쪽 3)"}]}}
        rows = daily_summary.failed_document_rows(scrapers)
        self.assertEqual([(r["kind"], r["target"], r["title"]) for r in rows],
                         [("법령", "law:doc:289523", "국가기술자격법 시행규칙"), ("법령", "law:list-org:1", "")])
        text = daily_summary.failure_csv(rows).decode("utf-8-sig")
        self.assertIn("국가기술자격법 시행규칙,문서 일부 미판독,별표8(못 읽은 쪽 3)", text)
        description = daily_summary.build_message(scrapers, duration_min=1, attempts=1, date_str="d")["embeds"][0]["description"]
        self.assertIn("📎 실패 문서 2건", description)
        self.assertIn("일부 쪽을 읽지 못한 별표", description)


class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.result = self.tmp / "attempt_1.json"
        self.result.write_text(json.dumps({"exit_code": 0, "scrapers": SUCCESS}))

    def run_main(self, env, send=None):
        out = io.StringIO()
        with mock.patch.dict("os.environ", env, clear=True), \
             mock.patch("scripts.notify.daily_summary.send_discord_payload", send or mock.Mock()) as sent, \
             contextlib.redirect_stdout(out):
            daily_summary.main(["--attempt-json", str(self.result), "--date", "d"])
        return out.getvalue(), sent

    def test_reads_result_json_and_sends_to_data_collect_channel(self):
        out, sent = self.run_main({"DISCORD_WEBHOOK": "https://example.invalid/old",
                                   "DISCORD_WEBHOOK_DATA_COLLECT": "https://example.invalid/data"})
        url, payload, attachment = sent.call_args.args
        self.assertEqual(url, "https://example.invalid/data")
        self.assertIsNone(attachment)  # 실패가 없으면 첨부 파일도 없다
        self.assertIn("전체 업데이트 3건", payload["embeds"][0]["description"])
        self.assertIn("전송 완료", out)

    def test_probes_lawgokr_only_when_its_listing_failed(self):
        probe = mock.Mock(return_value="11월 13일(금) 21:00 ~ 11월 14일(토) 21:00")
        with mock.patch("scripts.notify.daily_summary.probe_maintenance", probe):
            _, sent = self.run_main({"DISCORD_WEBHOOK": "https://example.invalid/data"})
            probe.assert_not_called()  # SUCCESS 에는 목록 실패가 없다
            self.result.write_text(json.dumps({"exit_code": 2, "scrapers": LISTING_FAILURE}))
            _, sent = self.run_main({"DISCORD_WEBHOOK": "https://example.invalid/data"})
        probe.assert_called_once()
        self.assertIn("법제처 점검", sent.call_args.args[1]["embeds"][0]["title"])

    def test_skips_without_webhook(self):
        self.result.write_text(json.dumps({"exit_code": 2, "scrapers": LISTING_FAILURE}))
        with mock.patch("scripts.notify.daily_summary.probe_maintenance") as probe:
            out, sent = self.run_main({})
        probe.assert_not_called()  # 보낼 곳이 없으면 law.go.kr 에 묻지도 않는다
        sent.assert_not_called()
        self.assertIn("웹훅 환경변수 없음", out)

    def test_send_failure_does_not_print_webhook(self):
        url = "https://example.invalid/SECRET-TOKEN"
        out, _ = self.run_main({"DISCORD_WEBHOOK": url}, send=mock.Mock(side_effect=RuntimeError(url)))
        self.assertIn("전송 실패: RuntimeError", out)
        self.assertNotIn("SECRET-TOKEN", out)


class AlertFormatTest(unittest.TestCase):
    def test_format_shape_and_detail_limit(self):
        txt = format_alert("ERROR", "데이터 수집", "roeum-crawler(daily)", "요약\n두줄", "prod",
                           "/logs/a.log", "맥미니 로그", [f"d{i}" for i in range(20)], max_detail_lines=3)
        lines = txt.split("\n")
        self.assertEqual(lines[0], "[ERROR] 데이터 수집 · roeum-crawler(daily)")
        self.assertEqual(lines[1], "요약 두줄")
        self.assertIn("… 외 17줄", txt)
        self.assertNotIn("d3", txt)

    def test_rejects_unknown_severity_and_kind(self):
        with self.assertRaises(ValueError):
            format_alert("FATAL", "배치", "t", "s", "prod", "i", "w")
        with self.assertRaises(ValueError):
            format_alert("INFO", "기타", "t", "s", "prod", "i", "w")

    def test_channel_env_names_defined_for_four_channels(self):
        self.assertEqual(set(CHANNEL_ENV), {"server_error", "batch", "deploy", "data_collect"})

    def test_webhook_falls_back_to_existing_variable(self):
        env = {"DISCORD_WEBHOOK": "https://example.invalid/old"}
        self.assertEqual(resolve_webhook("data_collect", environ=env), "https://example.invalid/old")
        env["DISCORD_WEBHOOK_DATA_COLLECT"] = "https://example.invalid/new"
        self.assertEqual(resolve_webhook("data_collect", environ=env), "https://example.invalid/new")
        self.assertEqual(resolve_webhook("batch", environ=env), "https://example.invalid/old")


if __name__ == "__main__":
    unittest.main()


class DocumentRejectionMessageTest(unittest.TestCase):
    def test_document_rejection_does_not_claim_server_stopped(self):
        from scripts.core.run_report import EXTRACT_PROCESS_KILLED
        result = {'law': dict(ok(),total_failed=1,failure_reasons={EXTRACT_PROCESS_KILLED:1})}
        text = message(result)['description']
        self.assertIn(EXTRACT_PROCESS_KILLED,text)
        self.assertNotIn('추출 서버가 실행 중 멈췄습니다',text)
        self.assertNotIn('추출 서버 연결 또는 응답 오류',text)


class EmptySourceLineTest(unittest.TestCase):
    def test_line_shows_empty_source_count(self):
        result = dict(ok(no_change=2, skipped=5), empty_source=3, empty_source_new=1)
        embed = message({"ppc_decision": result})
        text = json.dumps(embed, ensure_ascii=False)
        self.assertIn("원본 빈 문서 3건(건너뜀)", text)
        self.assertNotIn("파싱 깨짐", text)

    def test_five_new_empty_sources_raise_warning(self):
        result = dict(ok(no_change=5, skipped=5), empty_source=5, empty_source_new=5, empty_source_burst=True)
        embed = message({"ppc_decision": result})
        text = json.dumps(embed, ensure_ascii=False)
        self.assertIn("원본 빈 문서 5건이 새로 생김", text)
        self.assertIn("원본 빈 문서 다수", text)
