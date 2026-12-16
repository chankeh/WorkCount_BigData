import tempfile
import unittest
import io
import re
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

import app
from tools import platform_sync


class CalculationTests(unittest.TestCase):
    def test_connector_python_uses_current_interpreter_outside_local_venv(self):
        with patch.dict("app.os.environ", {"WORKCOUNT_CONNECTOR_PYTHON": "/usr/local/bin/python"}):
            self.assertEqual(app.connector_python(), "/usr/local/bin/python")

    def test_frozen_connector_is_next_to_server_bundle(self):
        with patch.object(app.sys, "frozen", True, create=True), patch.object(app, "ROOT", Path("/tmp/workcount-portable")), patch.object(app.os, "name", "nt"):
            self.assertEqual(app.connector_command(), ["/tmp/workcount-portable/PlatformConnector/PlatformConnector.exe"])

    def test_connector_environment_uses_native_temp_and_utf8(self):
        environment = app.connector_environment()
        self.assertEqual(environment["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(environment["PYTHONUTF8"], "1")
        self.assertTrue(environment["PYTHONPYCACHEPREFIX"].startswith(tempfile.gettempdir()))

    def test_connector_result_preserves_startup_error(self):
        with self.assertRaisesRegex(app.AppError, "chromedriver failed"):
            app.connector_result("", "chromedriver failed", 1, "平台登录组件未能正常启动")

    def test_windows_browser_candidates_prefer_chrome_and_fall_back_to_edge(self):
        environment = {"PROGRAMFILES": "C:/Program Files", "PROGRAMFILES(X86)": "C:/Program Files (x86)"}
        existing = {
            "C:/Program Files/Google/Chrome/Application/chrome.exe",
            "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
        }
        candidates = platform_sync.windows_browser_candidates(environment, existing.__contains__)
        self.assertEqual(candidates, [
            ("Chrome", "C:/Program Files/Google/Chrome/Application/chrome.exe"),
            ("Edge", "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
        ])

    def test_windows_bundled_drivers_prefer_manual_and_newest_versions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            driver_root = root / "drivers" / "windows-x64"
            files = {
                "chromedriver-159": "chromedriver.exe",
                "chromedriver-158": "chromedriver.exe",
                "chromedriver-156": "chromedriver.exe",
                "msedgedriver-159": "msedgedriver.exe",
                "msedgedriver-156": "msedgedriver.exe",
            }
            for directory, filename in files.items():
                path = driver_root / directory / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"driver")
            manual = root / "custom-chromedriver.exe"
            manual.write_bytes(b"driver")
            candidates = platform_sync.bundled_driver_candidates(
                "Chrome", {"WORKCOUNT_CHROMEDRIVER": str(manual)}, root=root, is_windows=True
            )
            self.assertEqual(candidates[0], ("手动指定驱动", str(manual)))
            self.assertEqual([value for _, value in candidates[1:]], [
                str(driver_root / "chromedriver-159" / "chromedriver.exe"),
                str(driver_root / "chromedriver-158" / "chromedriver.exe"),
                str(driver_root / "chromedriver-156" / "chromedriver.exe"),
            ])
            edge = platform_sync.bundled_driver_candidates("Edge", {}, root=root, is_windows=True)
            self.assertEqual([label for label, _ in edge], ["内置驱动 159", "内置驱动 156"])
            self.assertEqual(platform_sync.bundled_driver_candidates("Chrome", {}, root=root, is_windows=False), [])

    def test_qingguo_session_cookie_is_restored_without_second_login(self):
        class Driver:
            current_url = ""
            cookies = []

            def get(self, url):
                self.current_url = url if not self.cookies else platform_sync.BASE + "/frame/homes.action"

            def add_cookie(self, cookie):
                self.cookies.append(cookie)

        driver = Driver()
        restored = platform_sync.restore_session(driver, [{"name": "JSESSIONID", "value": "secret", "unexpected": "drop"}])
        self.assertTrue(restored)
        self.assertEqual(driver.cookies, [{"name": "JSESSIONID", "value": "secret"}])

    def test_qingguo_session_captures_cas_path_cookie(self):
        class Driver:
            def execute_cdp_cmd(self, command, params):
                self.command = (command, params)
                return {"cookies": [
                    {"name": "CASTGC", "value": "ticket", "domain": "qgjw.suet.edu.cn", "path": "/cas"},
                    {"name": "other", "value": "drop", "domain": "example.com", "path": "/"},
                ]}

        driver = Driver()
        self.assertEqual(platform_sync.session_cookies(driver), [
            {"name": "CASTGC", "value": "ticket", "domain": "qgjw.suet.edu.cn", "path": "/cas"},
        ])
        self.assertEqual(driver.command, ("Network.getAllCookies", {}))

    def test_login_returns_qingguo_error_instead_of_generic_message(self):
        class Element:
            text = "账号或密码有误!"

            def click(self): pass
            def send_keys(self, value): pass

        class Driver:
            current_url = platform_sync.BASE + "/cas/login.action"

            def get(self, url): self.current_url = url
            def find_element(self, by, value): return Element()
            def execute_script(self, script): return None

        class Wait:
            def __init__(self, driver, timeout): self.driver = driver
            def until(self, predicate, message=None): return predicate(self.driver)

        class Conditions:
            @staticmethod
            def presence_of_element_located(locator): return lambda driver: True

        class Locator:
            ID = "id"

        with patch.object(platform_sync, "WebDriverWait", Wait), patch.object(platform_sync, "EC", Conditions), patch.object(platform_sync, "By", Locator):
            with self.assertRaisesRegex(RuntimeError, "青果平台提示：账号或密码有误"):
                platform_sync.login(Driver(), "user", "bad-password")

    def test_login_accepts_session_when_qingguo_redirect_is_slow(self):
        class Element:
            text = "正在登录......"

            def click(self): pass
            def send_keys(self, value): pass

        class Driver:
            current_url = platform_sync.BASE + "/cas/login.action"
            login_result = None

            def get(self, url):
                if url.endswith("/frame/homes.action"):
                    self.current_url = url
                else:
                    self.current_url = platform_sync.BASE + "/cas/login.action"

            def find_element(self, by, value):
                return Element()

            def execute_script(self, script):
                return self.login_result

        class Wait:
            calls = 0

            def __init__(self, driver, timeout): self.driver = driver
            def until(self, predicate, message=None):
                Wait.calls += 1
                if Wait.calls == 2:
                    raise platform_sync.TimeoutException("slow JavaScript redirect")
                return predicate(self.driver)

        class Conditions:
            @staticmethod
            def presence_of_element_located(locator): return lambda driver: True

        class Locator:
            ID = "id"

        with patch.object(platform_sync, "WebDriverWait", Wait), patch.object(platform_sync, "EC", Conditions), patch.object(platform_sync, "By", Locator):
            platform_sync.login(Driver(), "user", "password")
        self.assertEqual(Wait.calls, 3)

    def test_login_retries_once_after_ajax_network_error(self):
        class Element:
            text = "正在登录......"
            def click(self): pass
            def send_keys(self, value): pass

        class Driver:
            current_url = platform_sync.BASE + "/cas/login.action"
            attempts = 0
            def get(self, url):
                self.current_url = url
                if url.endswith("/cas/login.action"):
                    self.attempts += 1
            def find_element(self, by, value): return Element()
            def execute_script(self, script):
                if script.startswith("return"):
                    return {"state": "network_error"} if self.attempts == 1 else {"state": "response", "data": {"status": "200"}}

        class Wait:
            def __init__(self, driver, timeout): self.driver = driver; self.timeout = timeout
            def until(self, predicate, message=None):
                if self.timeout == platform_sync.SESSION_PROBE_TIMEOUT:
                    self.driver.current_url = platform_sync.BASE + "/cas/login.action"
                    return False
                result = predicate(self.driver)
                if self.timeout == platform_sync.LOGIN_RESPONSE_TIMEOUT and self.driver.attempts == 2:
                    self.driver.current_url = platform_sync.BASE + "/frame/homes.action"
                return result

        class Conditions:
            @staticmethod
            def presence_of_element_located(locator): return lambda driver: True

        class Locator:
            ID = "id"

        with patch.object(platform_sync, "WebDriverWait", Wait), patch.object(platform_sync, "EC", Conditions), patch.object(platform_sync, "By", Locator):
            platform_sync.login(Driver(), "user", "password")

    def test_production_cookie_requires_https(self):
        with patch.object(app, "SECURE_COOKIES", True):
            self.assertIn("; Secure", app.session_cookie("token", 60))
        with patch.object(app, "SECURE_COOKIES", False):
            self.assertNotIn("; Secure", app.session_cookie("token", 60))

    def test_export_templates_are_present(self):
        for name in app.REQUIRED_TEMPLATES:
            self.assertTrue((app.TEMPLATES / name).is_file(), name)

    def test_theory_matches_source_workbook(self):
        row = {"kind":"theory","course":"Python高级应用","student_count":60,"total_hours":46,"experiment_hours":18,"experiment_students":60,"category_coeff":1.2,"repeat_coeff":1,"course_coeff":1,"online_coeff":1}
        self.assertEqual(app.calculate(row)["workload"], 62.88)

    def test_complete_seed_matches_source_workbook(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "DB_PATH", Path(tmp) / "test.db"):
            app.init_db(seed_demo=True); items = app.item_list(); totals = app.summary(items)
            self.assertEqual(totals["theory_hours"], 222)
            self.assertEqual(totals["theory_workload"], 257.6992)
            self.assertEqual(totals["practice_hours"], 87)
            self.assertEqual(totals["practice_workload"], 108.15)
            self.assertEqual(totals["total_workload"], 365.8492)

    def test_validation_rejects_unknown_kind(self):
        with self.assertRaises(app.AppError): app.validate_item({"kind":"other","course":"x"})

    def test_overview_practice_hours_match_workbook_rules(self):
        internship = app.calculate({"kind":"internship", "student_count":30, "total_hours":10, "weeks":10, "practice_coeff":4, "instructors":1})
        thesis = app.calculate({"kind":"thesis", "student_count":6, "total_hours":10, "weeks":10, "practice_coeff":6, "instructors":1})
        self.assertEqual(internship["practice_hours"], 150)
        self.assertEqual(thesis["practice_hours"], 36)
        self.assertEqual(internship["display_hours"], 150)

    def test_course_experiment_workload_stays_in_theory_course_total(self):
        item = app.calculate({"kind":"theory", "course":"课程A", "student_count":50, "total_hours":32, "experiment_hours":16, "experiment_students":50, "category_coeff":1, "repeat_coeff":1, "course_coeff":1, "online_coeff":1})
        self.assertEqual(item["workload"], 32)
        self.assertEqual(item["theory_workload"], 32)
        self.assertEqual(item["practice_workload"], 0)

    def test_formula_export_is_auditable(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "DB_PATH", Path(tmp) / "test.db"):
            app.init_db(seed_demo=True)
            raw = app.make_formula_xlsx(app.item_list("0000000", "示例教师"))
            self.assertTrue(raw.startswith(b"PK"))
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                self.assertIn(b"SUMIF", archive.read("xl/worksheets/sheet1.xml"))

    def test_confirmed_term_start_dates(self):
        self.assertEqual(platform_sync.first_monday(2025, 1).isoformat(), "2026-03-09")
        self.assertEqual(platform_sync.first_monday(2026, 0).isoformat(), "2026-08-31")

    def test_schedule_events_follow_qingguo_without_inventing_note_periods(self):
        html = """
        <div id="015">课程A 考试 [5]周 1-2节 50 教室 本部（中心校区） 班级A</div>
        <div id="025">课程A 考试 [5]周 1-2节 50 教室 本部（中心校区） 班级A</div>
        <div>注1：[X]集中实训、[6周]、班级A(第1批50人)</div>
        """
        events = platform_sync.parse_schedule_events(html, 2025, 1, "1", "教师")
        # The school calendar excludes April 6 (Qingming); April 7 remains.
        self.assertEqual([event["event_date"] for event in events], ["2026-04-07"])
        self.assertFalse(any(event["periods"] == "1-6" for event in events))

    def test_personal_hours_combined_weeks_keep_one_label_and_sum_both(self):
        from openpyxl import load_workbook

        months = [
            {"semester":"2025-2026-2", "employee_id":"1", "employee_name":"教师", "college":"人工智能学院", "department":"大数据教研室", "month_key":month, "theory_hours":0, "practice_hours":0}
            for month in ("3月", "4月", "5月", "6-7月")
        ]
        events = [
            {"semester":"2025-2026-2", "employee_id":"1", "employee_name":"教师", "event_date":day, "academic_week":week, "weekday":1, "course":"课程A", "class_name":"班级A", "student_count":50, "periods":"5-6", "hours":2, "category":"practice", "source":"平台:教学安排"}
            for week, day in ((17, "2026-06-29"), (18, "2026-07-06"))
        ]
        raw = app.exact_personal_hours_xlsx("1", "教师", "2025-2026-2", months, events)
        workbook = load_workbook(io.BytesIO(raw), data_only=False)
        sheet = workbook["6-7月"]
        # Template plan: every teaching week overlapping the sheet months gets
        # one date-range header merged over its weekday columns, week label on
        # the subtotal column; weeks 17 and 18 land on their own groups.
        self.assertEqual(sheet["AA3"].value, "6月29日--7月3日")
        self.assertEqual(sheet["AF3"].value, "第十七周")
        self.assertEqual(sheet["AG3"].value, "7月6日--7月10日")
        self.assertEqual(sheet["AL3"].value, "第十八周")
        self.assertEqual((sheet["AA4"].value, sheet["AG4"].value), ("周一", "周一"))
        self.assertEqual((sheet["AA14"].value, sheet["AG14"].value), ("5-6", "5-6"))
        self.assertEqual((sheet["AF14"].value, sheet["AL14"].value), (2, 2))
        self.assertEqual(sheet["AM14"].value, 4)
        self.assertEqual(sheet["AA12"].value, sheet["AA3"].value)
        self.assertEqual(sheet["AL12"].value, sheet["AL3"].value)

    def test_september_narrow_week_group_preserves_dates_and_hours(self):
        from openpyxl import load_workbook

        base = {"semester": "2026-2027-1", "employee_id": "1"}
        months = [{**base, "month_key": "9月"}]
        slots = [(21, 4, 1), (23, 4, 3), (28, 5, 1)]
        events = [dict(base, event_date=f"2026-09-{day}", academic_week=week,
                       weekday=weekday, course="课程A", class_name="班级A", student_count=50,
                       periods="1-2", hours=2, category="theory") for day, week, weekday in slots]
        raw = app.exact_personal_hours_xlsx("1", "教师", base["semester"], months, events)
        workbook = load_workbook(io.BytesIO(raw))
        self.assertEqual(workbook.sheetnames, ["表1-统计表", "9月", "10月", "11月", "12月", "1月"])
        sheet = workbook["9月"]
        # Row 4 carries the date range per teaching week, row 5 the weekday,
        # and each lesson keeps its own column with periods only in the cell.
        week_starts = [cell.value for cell in sheet[3] if isinstance(cell.value, str) and "日--" in cell.value]
        self.assertIn("9月21日--9月25日", week_starts)
        self.assertIn("9月28日--9月30日", week_starts)
        cells = [c.coordinate for row in sheet.iter_rows(min_row=5, max_row=10) for c in row if c.value == "1-2"]
        self.assertEqual(len(cells), 3)
        self.assertNotIn(",", "".join(str(sheet[c].value) for c in cells))
        self.assertEqual(sheet["A5"].value, "课程A")

    def test_fall_personal_hours_removes_template_holiday_notes(self):
        from openpyxl import load_workbook

        months = [
            {"semester":"2024-2025-1", "employee_id":"1", "employee_name":"教师", "college":"人工智能学院", "department":"大数据教研室", "month_key":"9月", "theory_hours":0, "practice_hours":0}
        ]
        events = [{"semester":"2024-2025-1", "employee_id":"1", "employee_name":"教师", "event_date":"2024-10-08", "academic_week":6, "weekday":2, "course":"课程A", "class_name":"班级A", "student_count":50, "periods":"1-2", "hours":2, "category":"practice", "source":"平台:教学安排"}]
        raw = app.exact_personal_hours_xlsx("1", "教师", "2024-2025-1", months, events)
        workbook = load_workbook(io.BytesIO(raw), data_only=False)
        for sheet in workbook.worksheets[1:]:
            text = "\n".join(str(cell.value or "") for row in sheet.iter_rows() for cell in row)
            self.assertNotIn("清明节", text)
            self.assertNotIn("劳动节", text)
            self.assertNotIn("端午节", text)
            self.assertIn("每周每天上报上课时间", sheet["A22"].value)
            self.assertIn("国庆节：10月1日至10月7日放假", sheet["A23"].value)
            self.assertIn("元旦：1月1日至1月3日放假", sheet["A24"].value)
        summary = workbook["表1-统计表"]
        self.assertEqual(summary["B5"].value, "全称")
        self.assertEqual(summary["A6"].value, 1)
        self.assertEqual(summary["E6"].value, "教师")
        self.assertIn("统计人：", summary["B17"].value)
        self.assertIn("审核人：", summary["G17"].value)
        self.assertIn("院（部）领导审批：", summary["P17"].value)

    def test_spring_personal_hours_keeps_template_notes(self):
        from openpyxl import load_workbook

        months = [
            {"semester":"2025-2026-2", "employee_id":"1", "employee_name":"教师", "college":"人工智能学院", "department":"大数据教研室", "month_key":month, "theory_hours":0, "practice_hours":0}
            for month in ("3月", "4月", "5月", "6-7月")
        ]
        events = [{"semester":"2025-2026-2", "employee_id":"1", "employee_name":"教师", "event_date":"2026-04-06", "academic_week":5, "weekday":1, "course":"课程A", "class_name":"班级A", "student_count":50, "periods":"1-2", "hours":2, "category":"theory", "source":"平台:教学安排"}]
        raw = app.exact_personal_hours_xlsx("1", "教师", "2025-2026-2", months, events)
        workbook = load_workbook(io.BytesIO(raw), data_only=False)
        template = load_workbook(app.TEMPLATES / "个人学时统计表模板.xlsx")
        for export_sheet, template_sheet in zip(workbook.worksheets[1:], template.worksheets[1:]):
            for row_number in range(21, 26):
                self.assertEqual(export_sheet[f"A{row_number}"].value, template_sheet[f"A{row_number}"].value)
            self.assertEqual(export_sheet["A1"].value, f"         人工智能学院       教师{export_sheet.title}申报工作量表")

    def test_qingguo_no_practice_record_does_not_invent_workload(self):
        html = "<html><body><div>山东工程职业技术大学教师指导实践环节</div><div>没有检索到记录!</div></body></html>"
        self.assertEqual(platform_sync.parse_practice(html, "2024-2025-1", "1", "教师"), [])

    def test_decision_export_expands_practice_rows_without_truncation(self):
        from openpyxl import load_workbook

        base = {"kind":"training", "employee_id":"1", "employee_name":"教师", "semester":"2025-2026-2", "course_code":"X", "student_count":50, "total_hours":10, "experiment_hours":0, "experiment_students":0, "category_coeff":1, "repeat_coeff":1, "course_coeff":1, "online_coeff":1, "practice_coeff":0.5, "weeks":1, "instructors":1, "enterprise_coeff":1, "manual_workload":0, "source":"test"}
        items = [app.calculate({**base, "course":f"实训{i}", "class_name":f"班级{i}"}) for i in range(7)]
        raw = app.exact_workload_xlsx(items, "1", "教师", "2025-2026-2")
        workbook = load_workbook(io.BytesIO(raw), data_only=False)
        sheet = workbook["实践工作量"]
        self.assertEqual(sheet["H12"].value, "实训6")
        self.assertIn("S6:S12", sheet["AO6"].value)
        self.assertEqual(workbook["总工作量统计表"]["J3"].value, "='实践工作量'!AO6")

    def test_budget_weekly_hours_are_integer_without_changing_platform_total(self):
        from openpyxl import load_workbook

        item = {"kind":"theory", "employee_id":"1", "employee_name":"教师", "semester":"2026-2027-1", "course":"课程A", "class_name":"班级A", "course_code":"X", "student_count":50, "total_hours":50, "experiment_hours":16, "experiment_students":50, "category_coeff":1, "repeat_coeff":1, "course_coeff":1, "online_coeff":1, "practice_coeff":0, "weeks":0, "instructors":1, "enterprise_coeff":1, "manual_workload":0, "source":"test"}
        events = [{"semester":"2026-2027-1", "course":"课程A", "class_name":"班级A", "academic_week":week, "category":"theory"} for week in range(1,18)]
        raw = app.exact_budget_xlsx([item], events, "1", "教师", "2026-2027-1")
        workbook = load_workbook(io.BytesIO(raw), data_only=False)
        sheet = workbook["校内教师理论工作量"]
        self.assertEqual(sheet["Q4"].value, 3)
        self.assertEqual(sheet["R4"].value, 17)
        self.assertEqual(sheet["S4"].value, "=Q4*R4-1")

    def test_thesis_export_formula_matches_calculation_when_weeks_missing(self):
        from openpyxl import load_workbook

        item = app.calculate({"kind":"thesis", "employee_id":"1", "employee_name":"教师", "semester":"2025-2026-2", "course":"毕业设计", "class_name":"班级A", "course_code":"X", "student_count":8, "total_hours":0, "experiment_hours":0, "experiment_students":0, "category_coeff":1, "repeat_coeff":1, "course_coeff":1, "online_coeff":1, "practice_coeff":0.3, "weeks":0, "instructors":1, "enterprise_coeff":1, "manual_workload":0, "source":"test"})
        self.assertEqual(item["workload"], 2.4)
        raw = app.exact_workload_xlsx([item], "1", "教师", "2025-2026-2")
        sheet = load_workbook(io.BytesIO(raw), data_only=False)["实践工作量"]
        self.assertEqual(sheet["AE6"].value, "=AA6*AB6*IF(AND(AA6<1,AC6>0),AC6,1)/AD6")
        budget = load_workbook(io.BytesIO(app.exact_budget_xlsx([item], [], "1", "教师", "2025-2026-2")), data_only=False)["实践工作量"]
        self.assertEqual(budget["AE13"].value, "=AA13*AB13*IF(AND(AA13<1,AC13>0),AC13,1)/AD13")

    def test_chinese_week_handles_extended_ranges(self):
        self.assertEqual(app.chinese_week(20), "第二十周")
        self.assertEqual(app.chinese_week(25), "第二十五周")
        self.assertEqual(app.chinese_week(30), "第三十周")
        self.assertEqual(app.chinese_week(36), "第三十六周")
        self.assertEqual(app.chinese_week(41), "第41周")

    def test_schedule_events_skip_national_day_holiday(self):
        html = """
        <div id="045">课程A 考试 [5-6]周 1-2节 50 教室 本部（中心校区） 班级A</div>
        <div id="045">课程B 考试 [6]周 3-4节 40 教室 本部（中心校区） 班级B</div>
        """
        events = platform_sync.parse_schedule_events(html, 2026, 0, "1", "教师")
        dates = sorted(e["event_date"] for e in events)
        self.assertEqual(dates, ["2026-10-08", "2026-10-08"])
        self.assertTrue(all(not (e["event_date"][5:7] == "10" and int(e["event_date"][8:10]) <= 7) for e in events))


    def test_parse_theory_locates_code_column_even_without_serial(self):
        # No serial column: "[code]course" shifts one cell left; codes must survive.
        # Standard layout is [serial, x, [code]course, ..., people@17, class@18];
        # dropping the first two cells shifts everything left by two.
        html = """
        <table><tr><td>[3243101601]Python程序设计</td><td>a</td><td>b</td><td>64</td><td>32</td><td>x</td><td>x</td><td>x</td><td>x</td><td>x</td>
        <td>x</td><td>x</td><td>x</td><td>x</td><td>x</td><td>43</td><td>26大数据本2（春）</td></tr></table>
        """
        items = platform_sync.parse_theory(html, "2026-2027-1", "1", "教师")
        self.assertEqual([(i["course"], i["course_code"], i["class_name"], i["student_count"]) for i in items],
                         [("Python程序设计", "3243101601", "26大数据本2（春）", 43)])

    def test_schedule_fallback_borrows_course_code_by_course_name(self):
        theory_html = """
        <table><tr><td>1</td><td>x</td><td>[3243101601]Python程序设计</td><td>a</td><td>b</td><td>64</td><td>32</td><td>x</td><td>x</td><td>x</td><td>x</td>
        <td>x</td><td>x</td><td>x</td><td>x</td><td>x</td><td>x</td><td>43</td><td>26大数据本2（春）</td></tr></table>
        """
        items = platform_sync.parse_theory(theory_html, "2025-2026-2", "1", "教师")
        known = {re.sub(r"\s+", "", x["course"]): x["course_code"] for x in items if x["kind"] == "theory" and x.get("course_code")}
        schedule_html = """
        <div id="015">Python程序设计 考试 必修课 [4-20]周 1-2节 43 敏行楼6-103 本部（中心校区） 26大数据本2（春）</div>
        """
        fallback = platform_sync.parse_schedule_theory(schedule_html, "2026-2027-1", "1", "教师")
        self.assertEqual([x["course_code"] for x in fallback], [""])
        for item in fallback:
            item["course_code"] = known.get(re.sub(r"\s+", "", item["course"]), "")
        self.assertEqual([x["course_code"] for x in fallback], ["3243101601"])

    def test_practice_arrangement_rows_use_school_teacher_count_and_team_rows(self):
        headers = ["年级", "院（系）/部", "专业", "班级名称", "环节", "环节类别", "周次", "实践地点", "指导教师", "学生人数"]
        rows = [
            ["2025", "人工智能学院", "x", "25大数据本3（夏）", "[C1]认知实习", "实习", "4-5", "x", "[1]教师甲/[2]教师乙/[WP3]外聘", "56"],
            ["2025", "人工智能学院", "x", "25大数据本3（夏）", "[C1]认知实习", "实习", "4-5", "x", "[1]教师甲/[2]教师乙/[WP3]外聘", "56"],
        ]
        items = app.practice_items_from_rows(headers, rows, "2025-2026-2", "1", "教师")
        self.assertEqual(len(items), 2)
        item = items[0]
        self.assertEqual(item["kind"], "training")
        self.assertEqual(item["course"], "认知实习")
        self.assertEqual(item["instructors"], 2)
        self.assertEqual(item["weeks"], 2)
        self.assertEqual(item["total_hours"], 20)
        self.assertEqual(item["source"], "学校:实践教学安排表")
        self.assertEqual(app.practice_label(item), "认知实习")

    def test_practice_enrichment_replaces_aggregated_thesis_and_keeps_unmatched(self):
        headers = ["年级", "院（系）/部", "专业", "班级名称", "环节", "环节类别", "周次", "实践地点", "指导教师", "学生人数"]
        rows = [
            ["2022", "x", "x", "22大数据本1春（博赛）", "[C1]毕业设计（论文、创作）", "毕业设计", "1-11", "x", "[1]教师甲/[HY2]外聘甲", "1"],
            ["2022", "x", "x", "22大数据本1春（博赛）", "[C1]毕业设计（论文、创作）", "毕业设计", "1-11", "x", "[1]教师甲/[HY3]外聘乙", "1"],
        ]
        template_items = app.practice_items_from_rows(headers, rows, "2025-2026-2", "1", "教师")
        theory = {"kind": "theory", "class_name": "x", "course": "课程A"}
        aggregated = {"kind": "thesis", "class_name": "22大数据本1春（博赛）", "course": "毕业设计"}
        unmatched = {"kind": "thesis", "class_name": "24大数据（专升本）1", "course": "毕业设计"}
        records = app.enrich_practice_records([theory, aggregated, unmatched], "2025-2026-2", "1", "教师", template_items)
        self.assertEqual(len(records), 4)
        self.assertEqual(sum(1 for item in records if item["class_name"] == "22大数据本1春（博赛）"), 2)
        self.assertIn(unmatched, records)
        self.assertIn(theory, records)

    def test_decision_export_fills_level_weekly_group_and_practice_labels(self):
        base = {"employee_id": "1", "employee_name": "教师", "semester": "2025-2026-2"}
        items = [
            app.calculate({**base, "kind": "theory", "course": "Python高级应用", "class_name": "24大数据本1（春）", "course_code": "X", "student_count": 60, "total_hours": 46, "experiment_hours": 18, "experiment_students": 60, "category_coeff": 1.2, "repeat_coeff": 1, "course_coeff": 1, "online_coeff": 1, "practice_coeff": 0, "weeks": 0, "instructors": 1, "enterprise_coeff": 1, "manual_workload": 0, "source": "t"}),
            app.calculate({**base, "kind": "training", "course": "Python程序设计实战", "class_name": "24大数据专1（夏）", "course_code": "Y", "student_count": 47, "total_hours": 10, "category_coeff": 1, "repeat_coeff": 1, "course_coeff": 1, "online_coeff": 1, "practice_coeff": .5, "weeks": 1, "instructors": 2, "enterprise_coeff": 1, "manual_workload": 0, "source": "t"}),
            app.calculate({**base, "kind": "training", "course": "认知实习", "class_name": "25大数据本3（夏）", "course_code": "Z", "student_count": 56, "total_hours": 20, "category_coeff": 1, "repeat_coeff": 1, "course_coeff": 1, "online_coeff": 1, "practice_coeff": .5, "weeks": 2, "instructors": 2, "enterprise_coeff": 1, "manual_workload": 0, "source": "t"}),
            app.calculate({**base, "kind": "thesis", "course": "毕业设计", "class_name": "24大数据（专升本）1", "course_code": "T", "student_count": 6, "total_hours": 36, "category_coeff": 1, "repeat_coeff": 1, "course_coeff": 1, "online_coeff": 1, "practice_coeff": 6, "weeks": 10, "instructors": 1, "enterprise_coeff": 1, "manual_workload": 0, "source": "t"}),
        ]
        events = [{"semester": "2025-2026-2", "course": "Python高级应用", "class_name": "24大数据本1（春）", "academic_week": week} for week in range(1, 17)]
        teacher = {"college": "测试学院", "department": "测试教研室", "post": "测试岗位"}
        workbook = load_workbook(io.BytesIO(app.exact_workload_xlsx(items, "1", "教师", "2025-2026-2", events, teacher)))
        theory = workbook["校内教师理论工作量"]
        practice = workbook["实践工作量"]
        total = workbook["总工作量统计表"]
        self.assertEqual(theory["O5"].value, "本科（春考）")
        self.assertEqual(theory["R5"].value, 3)
        self.assertEqual((theory["A5"].value, theory["B5"].value, theory["C5"].value, theory["F5"].value),
                         ("测试学院", "测试学院", "测试教研室", "测试岗位"))
        self.assertEqual(practice["A1"].value, "2025-2026学年第二学期实践教学工作量决算表")
        self.assertEqual((practice["G6"].value, practice["G7"].value), ("集中实训", "认知实习"))
        self.assertEqual(practice["Z8"].value, "两年制本科")
        self.assertEqual((total["B3"].value, total["C3"].value, total["D3"].value, total["G3"].value),
                         ("测试学院", "测试学院", "测试教研室", "测试岗位"))

    def test_personal_hours_month_crossings_weekends_and_template_page_setup(self):
        base = {"semester": "2025-2026-2", "employee_id": "1", "employee_name": "教师"}
        months = [{**base, "college": "人工智能学院", "department": "大数据教研室", "month_key": month, "theory_hours": 0, "practice_hours": 0}
                  for month in ("3月", "4月", "5月", "6-7月")]
        events = [
            {**base, "event_date": "2026-03-14", "academic_week": 1, "weekday": 6, "course": "课程A", "class_name": "班级A", "student_count": 50, "periods": "1-2", "hours": 2, "category": "theory", "source": "t"},
            {**base, "event_date": "2026-04-07", "academic_week": 5, "weekday": 2, "course": "课程A", "class_name": "班级A", "student_count": 50, "periods": "3-4", "hours": 2, "category": "theory", "source": "t"},
        ]
        workbook = load_workbook(io.BytesIO(app.exact_personal_hours_xlsx("1", "教师", "2025-2026-2", months, events)))
        march = workbook["3月"]
        april = workbook["4月"]
        self.assertEqual(march.page_setup.orientation, "portrait")
        self.assertFalse(march.sheet_properties.pageSetUpPr.fitToPage)
        self.assertIn("A25:F25", {str(merged) for merged in march.merged_cells.ranges})
        self.assertIn("3月9日--3月14日", [cell.value for cell in march[3] if isinstance(cell.value, str)])
        self.assertTrue(any(cell.value == "1-2" for row in march.iter_rows(min_row=5, max_row=10) for cell in row))
        self.assertEqual(april["H3"].value, "4月7日--4月10日（公选课开课）")

    def test_personal_hours_accepts_august_first_week_and_uses_portrait_template(self):
        base = {"semester": "2026-2027-1", "employee_id": "1", "employee_name": "教师"}
        months = [{**base, "college": "人工智能学院", "department": "大数据教研室", "month_key": month, "theory_hours": 0, "practice_hours": 0}
                  for month in ("9月", "10月", "11月", "12月", "1月")]
        event = {**base, "event_date": "2026-08-31", "academic_week": 1, "weekday": 1, "course": "课程A", "class_name": "班级A", "student_count": 50, "periods": "1-2", "hours": 2, "category": "theory", "source": "t"}
        workbook = load_workbook(io.BytesIO(app.exact_personal_hours_xlsx("1", "教师", "2026-2027-1", months, [event])))
        september = workbook["9月"]
        self.assertEqual(september.page_setup.orientation, "portrait")
        self.assertIn("8月31日--9月4日", [cell.value for cell in september[3] if isinstance(cell.value, str)])
        self.assertTrue(any(cell.value == "1-2" for row in september.iter_rows(min_row=5, max_row=10) for cell in row))

    def test_teacher_profile_overrides_department_and_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_data = app.DATA
            try:
                app.DATA = Path(tmp)
                (Path(tmp) / "teacher_profiles.json").write_text('{"1": {"department": "测试教研室", "post": "测试岗位"}}', encoding="utf-8")
                profile = app.teacher_profile("1", "平台学院")
                self.assertEqual(profile["college"], "平台学院")
                self.assertEqual(profile["department"], "测试教研室")
                self.assertEqual(profile["post"], "测试岗位")
            finally:
                app.DATA = old_data

    def test_spring_holidays_are_term_specific_and_unknown_term_start_is_rejected(self):
        self.assertTrue(app.is_spring_holiday(date(2026, 4, 6), "2025-2026-2"))
        self.assertFalse(app.is_spring_holiday(date(2027, 4, 6), "2026-2027-2"))
        with self.assertRaises(RuntimeError):
            platform_sync.first_monday(2010, 1)

    def test_practice_report_teacher_cell_supplies_instructor_count(self):
        html = """
        <table><tr>
          <td>1</td><td>[C1]Python程序设计实战</td><td>技能训练</td><td>x</td><td>1</td>
          <td>24大数据专1（夏）</td><td>47</td><td>[1]教师/[2]教师/[WP3]外聘</td>
        </tr></table>
        """
        items = platform_sync.parse_practice(html, "2025-2026-2", "1", "教师")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "training")
        self.assertEqual(items[0]["instructors"], 2)

    def test_schedule_theory_known_codes_drive_repeat_coefficient(self):
        schedule_html = """
        <div id="015">Python程序设计 考试 必修课 [4-20]周 1-2节 43 敏行楼6-103 本部（中心校区） 26大数据本2（春）</div>
        <div id="015">Python程序设计 考试 必修课 [4-20]周 1-2节 42 敏行楼6-103 本部（中心校区） 26大数据本3（春）</div>
        """
        known = {"Python程序设计|26大数据本2（春）": "C2", "Python程序设计|26大数据本3（春）": "C3"}
        items = platform_sync.parse_schedule_theory(schedule_html, "2026-2027-1", "1", "教师", known)
        self.assertEqual([(item["course_code"], item["repeat_coeff"]) for item in items], [("C2", 1.0), ("C3", 1.0)])
        self.assertEqual(app.known_codes_from_records([{"kind": "theory", "course": "Python程序设计", "class_name": "26大数据本2（春）", "course_code": "C2"}])["Python程序设计|26大数据本2（春）"], "C2")

    def test_friendly_platform_error_replaces_bare_selenium_timeout(self):
        self.assertIn("加载超时", app.friendly_platform_error("Message:"))
        self.assertEqual(app.friendly_platform_error("青果平台提示：账号或密码有误!"), "青果平台提示：账号或密码有误!")

if __name__ == "__main__": unittest.main()
