#!/usr/bin/env python3
"""Read a teacher's published workload source data from qgjw.suet.edu.cn.

Credentials are accepted through stdin and are never written to disk or stdout.
"""
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path

try:  # imported as tools.platform_sync
    from .term_calendar import TERM_STARTS, first_monday, month_bucket, month_key_for_date, spring_holiday_dates
except ImportError:  # run directly as tools/platform_sync.py
    from term_calendar import TERM_STARTS, first_monday, month_bucket, month_key_for_date, spring_holiday_dates

try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options as ChromeOptions
    from selenium.webdriver.chrome.service import Service as ChromeService
    from selenium.webdriver.common.by import By
    from selenium.webdriver.edge.options import Options as EdgeOptions
    from selenium.webdriver.edge.service import Service as EdgeService
    from selenium.common.exceptions import TimeoutException
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import Select
    from selenium.webdriver.support.ui import WebDriverWait
except ModuleNotFoundError:  # Parsing and workbook tests do not need a browser.
    webdriver = ChromeOptions = EdgeOptions = ChromeService = EdgeService = By = EC = Select = WebDriverWait = None

    class TimeoutException(Exception):
        pass


BASE = "https://qgjw.suet.edu.cn"
LOGIN_FORM_TIMEOUT = 30
LOGIN_RESPONSE_TIMEOUT = 40
SESSION_PROBE_TIMEOUT = 20
LOGIN_ATTEMPTS = 2


def configure_stdio():
    """Keep the frozen Windows connector and its parent process on UTF-8 pipes."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure=getattr(stream,"reconfigure",None)
        if reconfigure:
            reconfigure(encoding="utf-8",errors="replace")


def chrome_start_error(exc):
    detail=re.sub(r"\s+"," ",str(exc)).strip()
    if os.name == "nt":
        hint=("无法启动浏览器登录组件。请确认已安装 Chrome 或 Edge。Windows 包已自带 159/158/156 版"
              "ChromeDriver 和 EdgeDriver；若浏览器版本不同，首次运行需联网获取匹配驱动，"
              "也可用 WORKCOUNT_CHROMEDRIVER 或 WORKCOUNT_EDGEDRIVER 手动指定驱动路径")
    else:
        hint=("无法启动浏览器登录组件。请确认已安装最新版 Chrome；首次运行还需联网获取匹配的驱动，"
              "也可用 WORKCOUNT_CHROMEDRIVER 手动指定驱动路径")
    return RuntimeError(f"{hint}。{detail[:400]}" if detail else hint)


def windows_browser_candidates(environ=None, isfile=os.path.isfile):
    """Return installed Chromium browsers in preferred order without touching the registry."""
    environ = environ or os.environ
    locations = (
        ("Chrome", "PROGRAMFILES", "Google/Chrome/Application/chrome.exe"),
        ("Chrome", "PROGRAMFILES(X86)", "Google/Chrome/Application/chrome.exe"),
        ("Chrome", "LOCALAPPDATA", "Google/Chrome/Application/chrome.exe"),
        ("Edge", "PROGRAMFILES(X86)", "Microsoft/Edge/Application/msedge.exe"),
        ("Edge", "PROGRAMFILES", "Microsoft/Edge/Application/msedge.exe"),
        ("Edge", "LOCALAPPDATA", "Microsoft/Edge/Application/msedge.exe"),
    )
    found = []
    for browser, variable, relative in locations:
        base = environ.get(variable, "")
        path = str(Path(base) / Path(relative)) if base else ""
        if path and isfile(path) and (browser, path) not in found:
            found.append((browser, path))
    return found


def bundled_driver_candidates(browser, environ=None, root=None, is_windows=None):
    """Return manual and bundled driver paths, newest version first.

    Selenium Manager needs network access to fetch a matching driver. School
    PCs often can reach the school site but not the driver CDNs, so the
    Windows package carries drivers for the current and extended-stable
    browser versions. A manual environment variable always wins.
    """
    environ = environ or os.environ
    if is_windows is None:
        is_windows = os.name == "nt"
    found = []
    variable = "WORKCOUNT_CHROMEDRIVER" if browser == "Chrome" else "WORKCOUNT_EDGEDRIVER"
    manual = str(environ.get(variable, "")).strip()
    if manual and os.path.isfile(manual):
        found.append(("手动指定驱动", manual))
    if not is_windows:
        return found
    root = Path(root) if root is not None else Path.cwd()
    prefix = "chromedriver" if browser == "Chrome" else "msedgedriver"
    executable = prefix + ".exe"
    base = root / "drivers" / "windows-x64"
    for path in sorted(base.glob(f"{prefix}-*/{executable}"), reverse=True):
        label = path.parent.name.split("-", 1)[-1]
        found.append((f"内置驱动 {label}", str(path)))
    flat = base / executable
    if flat.is_file():
        found.append(("内置驱动", str(flat)))
    return found


def browser_options(options_class, binary=""):
    options = options_class()
    if binary:
        options.binary_location = binary
    options.page_load_strategy = "eager"
    options.add_experimental_option("prefs", {"profile.managed_default_content_settings.images": 2})
    for arg in ("--headless=new", "--ignore-certificate-errors", "--window-size=1440,1000", "--disable-gpu", "--no-sandbox"):
        options.add_argument(arg)
    return options


def start_browser(progress_callback=None):
    """Start an installed browser, trying bundled drivers before Selenium Manager."""
    configured = os.getenv("WORKCOUNT_CHROME_BINARY", "")
    configured_edge = os.getenv("WORKCOUNT_EDGE_BINARY", "")
    candidates = []
    if configured and os.path.isfile(configured):
        candidates.append(("Chrome", configured))
    if configured_edge and os.path.isfile(configured_edge):
        candidates.append(("Edge", configured_edge))
    if not candidates and os.name == "nt":
        candidates.extend(windows_browser_candidates())
    elif not candidates:
        default_mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        candidates.append(("Chrome", default_mac if os.path.isfile(default_mac) else ""))
    if not candidates:
        candidates = [("Chrome", ""), ("Edge", "")] if os.name == "nt" else [("Chrome", "")]

    errors = []
    for browser, binary in candidates:
        attempts = bundled_driver_candidates(browser)
        if not os.getenv("WORKCOUNT_BUNDLED_ONLY"):
            attempts = attempts + [("联网驱动", "")]
        for label, driver_path in attempts:
            if progress_callback:
                progress_callback(8, f"正在启动 {browser} 登录组件（{label}）")
            try:
                if browser == "Edge":
                    options = browser_options(EdgeOptions, binary)
                    service = EdgeService(executable_path=driver_path) if driver_path else None
                    driver = webdriver.Edge(service=service, options=options) if service else webdriver.Edge(options=options)
                else:
                    options = browser_options(ChromeOptions, binary)
                    service = ChromeService(executable_path=driver_path) if driver_path else None
                    driver = webdriver.Chrome(service=service, options=options) if service else webdriver.Chrome(options=options)
                driver.set_page_load_timeout(60)
                driver.set_script_timeout(30)
                return driver
            except Exception as exc:
                detail = re.sub(r"\s+", " ", str(exc)).strip()[:240]
                errors.append(f"{browser}（{label}）: {detail}")
    raise chrome_start_error(RuntimeError("；".join(errors)))

# Qingguo publishes the schedule for National Day week as if classes ran
# normally, but the 10/1-10/7 holiday has no lessons. Drop those days at the
# source so personal-hours sheets and event-based statistics stay truthful.
def is_national_day_holiday(value: date) -> bool:
    return value.month == 10 and value.day <= 7

def progress(percent, message):
    print("PROGRESS " + json.dumps({"percent": percent, "message": message}, ensure_ascii=False), file=sys.stderr, flush=True)


class Rows(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.rows=[]; self.row=None; self.cell=None
    def handle_starttag(self, tag, attrs):
        if tag == "tr": self.row=[]
        elif tag in ("td", "th") and self.row is not None: self.cell=[]
        elif tag == "br" and self.cell is not None: self.cell.append(" ")
    def handle_data(self, data):
        if self.cell is not None: self.cell.append(data)
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append(re.sub(r"\s+", " ", "".join(self.cell)).strip()); self.cell=None
        elif tag == "tr" and self.row is not None:
            if self.row: self.rows.append(self.row)
            self.row=None


class TextBlocks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.stack=[]; self.blocks=[]
    def handle_starttag(self, tag, attrs):
        if tag in ("div", "li"): self.stack.append([tag, []])
        elif tag == "br":
            for item in self.stack: item[1].append("\n")
    def handle_data(self, data):
        for item in self.stack: item[1].append(data)
    def handle_endtag(self, tag):
        if self.stack and self.stack[-1][0] == tag:
            _, data=self.stack.pop(); raw="".join(data)
            text="\n".join(re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw.split("\n") if line.strip())
            if text: self.blocks.append(text)


class ScheduleDivs(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.current=None; self.blocks=[]
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag=="div" and re.fullmatch(r"0[1-7][1-5]",attrs.get("id", "")):
            self.current=[attrs["id"],[]]
        elif tag=="br" and self.current: self.current[1].append("\n")
    def handle_data(self,data):
        if self.current: self.current[1].append(data)
    def handle_endtag(self,tag):
        if tag=="div" and self.current:
            self.blocks.append((self.current[0],"".join(self.current[1]))); self.current=None


def table_rows(html):
    parser=Rows(); parser.feed(html); return parser.rows


def semester_key(year, term):
    return f"{year}-{year+1}-{1 if int(term)==0 else 2}"


def parse_home_identity(html):
    match=re.search(r"\[([^]]+)\]\s*([^<\s]+)\s*</label>",html or "")
    return (match.group(1).strip(),match.group(2).strip()) if match else ("","")


def num(value, default=0.0):
    try: return float(re.search(r"-?\d+(?:\.\d+)?", str(value)).group())
    except Exception: return default


def numeric_teacher_count(value):
    """Count school-side teachers in a [id]name/[id]name cell.

    HY/WP/Y-prefixed staff are external/enterprise teachers and are not part
    of the school's Q/AD denominator; the template's Q6=2 for a three-name
    row (two numeric ids + one WP id) confirms this rule.
    """
    ids = re.findall(r"\[([^\]]+)\]", str(value or ""))
    return max(1, sum(1 for teacher_id in ids if teacher_id.strip().isdigit()))


def parse_theory(html, semester, employee_id, employee_name):
    items=[]; repeats=Counter(); warnings=[]
    for row in table_rows(html):
        if len(row) < 10: continue
        # The theory-task report lists "[code]course" in one cell; locate it by
        # pattern instead of a fixed column so a shifted serial column does not
        # drop the whole semester (which would lose course codes on fallback).
        col=next((i for i,v in enumerate(row[:4]) if re.match(r"\[[A-Z0-9]+\]", str(v).strip())),None)
        if col is None: continue
        offset=col-2
        pick=lambda i: row[i+offset] if 0<=i+offset<len(row) else ""
        match=re.match(r"\[([^]]+)\](.*)", row[col].strip()); code, course=match.group(1).strip(), match.group(2).strip()
        people=num(pick(17)); class_name=str(pick(18)).strip(); total=num(pick(4)); lecture=num(pick(5))
        if not course or not class_name: continue
        # Column drift guard: the school report has fixed column order, so a
        # layout change shifts these indexes and silently zeroes hours. Surface
        # it instead of exporting a workload of 0.
        numeric_after=any(num(v)>0 for v in row[col+1:])
        if total<=0 and numeric_after:
            warnings.append(f"{semester} 课程 {course}（{class_name}）总学时为0但行内存在其他数值，报告列序可能已变化，请核对工作量学时")
        nonlecture=max(0.0, total-lecture)
        repeat_key=(code, course); repeat=1.0 if repeats[repeat_key] == 0 else .9; repeats[repeat_key]+=1
        category=1.2 if ("本" in class_name or "专升本" in class_name) else 1.0
        items.append({"kind":"theory","employee_id":employee_id,"employee_name":employee_name,"semester":semester,
          "course":course,"class_name":class_name,"course_code":code,"student_count":people,"total_hours":total,
          "experiment_hours":nonlecture,"experiment_students":max(50,min(75,people)),"category_coeff":category,
          "repeat_coeff":repeat,"course_coeff":1,"online_coeff":1,"practice_coeff":0,"weeks":0,
          "instructors":1,"enterprise_coeff":1,"manual_workload":0,"source":"平台:承担理论课程"})
    if warnings:
        sys.stderr.write("\n".join(warnings)+"\n")
    return items


def parse_practice(html, semester, employee_id, employee_name):
    items=[]
    for row in table_rows(html):
        if len(row) < 7 or not row[0].isdigit(): continue
        match=re.match(r"\[([^]]+)\](.*)", row[1]);
        if not match: continue
        code, course=match.group(1).strip(),match.group(2).strip(); category=row[2]; weeks=num(row[4]); people=num(row[6]); cls=row[5]
        kind="training" if any(x in category+course for x in ("技能","实训","实战","认识实习","认知实习")) else "internship" if "实习" in course else "thesis" if any(x in course for x in ("毕业设计","毕业论文")) else "manual"
        coeff=.5 if kind=="training" else (4 if ("本" in cls or "专升本" in cls) else 3) if kind=="internship" else (6 if "本" in cls else .3) if kind=="thesis" else 0
        hours=(weeks*10 if kind=="training" else weeks*people*.5 if kind=="internship"
               else people*(6 if coeff>=1 else 3) if kind=="thesis" else 0)
        teacher_cell=next((value for value in row if f"[{employee_id}]" in str(value or "")), "")
        instructors=numeric_teacher_count(teacher_cell) if teacher_cell else 1
        items.append({"kind":kind,"employee_id":employee_id,"employee_name":employee_name,"semester":semester,"course":course,
          "class_name":cls,"course_code":code,"student_count":people,"total_hours":hours,"experiment_hours":0,
          "experiment_students":0,"category_coeff":1,"repeat_coeff":1,"course_coeff":1,"online_coeff":1,
          "practice_coeff":coeff,"weeks":weeks,"instructors":instructors,"enterprise_coeff":1,"manual_workload":0,
          "source":"平台:指导实践环节"})
    return items


def week_numbers(spec, parity=""):
    result=[]
    for part in spec.replace("周","").split(","):
        part=part.strip()
        if not part: continue
        if "-" in part:
            a,b=part.split("-",1); result.extend(range(int(a),int(b)+1))
        elif part.isdigit(): result.append(int(part))
    if "单" in parity: result=[x for x in result if x%2]
    if "双" in parity: result=[x for x in result if not x%2]
    return sorted(set(result))


def parse_schedule_hours(html, year, term):
    parser=TextBlocks(); parser.feed(html); monthly=defaultdict(lambda:[0.0,0.0]); notes=[]
    seen=set()
    lines=[line.strip() for block in parser.blocks for line in block.splitlines() if line.strip() and len(line.strip()) < 500]
    for text in lines:
        if text.startswith("注") and "周" in text: notes.append(text)
        if "周" not in text or "节" not in text: continue
        match=re.search(r"\[([^]]+)\]周\s*(单周|双周)?\s*(\d+)-(\d+)节",text)
        if not match: continue
        signature=(text,match.group(0))
        if signature in seen: continue
        seen.add(signature)
        weeks=week_numbers(match.group(1),match.group(2) or ""); periods=int(match.group(4))-int(match.group(3))+1
        practical=any(k in text for k in ("实验室","机房","实训室","计算中心","算力中心"))
        for week in weeks: monthly[month_bucket(year,term,week)][1 if practical else 0]+=periods
    return monthly, notes


def parse_schedule_theory(html, semester, employee_id, employee_name, known_codes=None):
    parser=TextBlocks(); parser.feed(html); grouped={}; seen=set()
    lines=[line.strip() for block in parser.blocks for line in block.splitlines() if line.strip() and len(line.strip()) < 500]
    for text in lines:
        match=re.search(r"\[([^]]+)\]周\s*(单周|双周)?\s*(\d+)-(\d+)节",text)
        tail=re.search(r"节\s+(\d+)\s+(.+?)\s+本部（中心校区）\s+(.+)$",text)
        exam=re.search(r"\s(考试|考查)\s",text)
        if not match or not tail or not exam: continue
        signature=(text,match.group(0))
        if signature in seen: continue
        seen.add(signature)
        prefix=text[:exam.start()].strip()
        course=re.sub(r"(?:\s+\d+(?:\.\d+)?){1,7}$","",prefix).strip()
        class_name=tail.group(3).strip(); people=num(tail.group(1)); periods=int(match.group(4))-int(match.group(3))+1
        hours=len(week_numbers(match.group(1),match.group(2) or ""))*periods
        key=(course,class_name); record=grouped.setdefault(key,{"hours":0.0,"experiment":0.0,"people":people})
        record["hours"]+=hours; record["people"]=max(record["people"],people)
        if any(k in tail.group(2) for k in ("实验室","机房","实训室","计算中心","算力中心")): record["experiment"]+=hours
    items=[]; repeats=Counter(); known_codes=known_codes or {}
    def code_for(course, class_name):
        clean_course=re.sub(r"\s+","",course or "")
        clean_class=re.sub(r"\s+","",class_name or "")
        return known_codes.get(f"{clean_course}|{clean_class}") or known_codes.get(clean_course) or ""
    for (course,class_name),data in grouped.items():
        code=code_for(course,class_name)
        repeat_key=(code,course) if code else course
        repeat=1.0 if repeats[repeat_key]==0 else .9; repeats[repeat_key]+=1; people=data["people"]
        items.append({"kind":"theory","employee_id":employee_id,"employee_name":employee_name,"semester":semester,"course":course,
          "class_name":class_name,"course_code":code,"student_count":people,"total_hours":data["hours"],"experiment_hours":data["experiment"],
          "experiment_students":max(50,min(75,people)),"category_coeff":1.2 if ("本" in class_name or "专升本" in class_name) else 1,
          "repeat_coeff":repeat,"course_coeff":1,"online_coeff":1,"practice_coeff":0,"weeks":0,"instructors":1,
          "enterprise_coeff":1,"manual_workload":0,"source":"平台:教学安排"})
    return items


def schedule_line(text):
    match=re.search(r"\[([^]]+)\]周\s*(单周|双周)?\s*(\d+)-(\d+)节",text)
    tail=re.search(r"节\s+(\d+)\s+(.+?)\s+本部（中心校区）\s+(.+)$",text)
    exam=re.search(r"\s(考试|考查)\s",text)
    if not match or not tail or not exam: return None
    prefix=text[:exam.start()].strip(); course=re.sub(r"(?:\s+\d+(?:\.\d+)?){1,7}$","",prefix).strip()
    return {"course":course,"class_name":tail.group(3).strip(),"people":num(tail.group(1)),"room":tail.group(2),
      "weeks":week_numbers(match.group(1),match.group(2) or ""),"periods":f"{match.group(3)}-{match.group(4)}",
      "hours":int(match.group(4))-int(match.group(3))+1}


def parse_schedule_events(html, year, term, employee_id, employee_name):
    parser=ScheduleDivs(); parser.feed(html); events=[]; seen=set(); semester=semester_key(year,term); start=first_monday(year,term)
    for div_id,raw in parser.blocks:
        weekday=int(div_id[1])
        for raw_line in raw.splitlines():
            text=re.sub(r"\s+"," ",raw_line).strip(); data=schedule_line(text)
            if not data: continue
            practical=any(k in data["room"] for k in ("实验室","机房","实训室","计算中心","算力中心"))
            for week in data["weeks"]:
                event_date=start+timedelta(days=(week-1)*7+weekday-1)
                if is_national_day_holiday(event_date): continue
                # The school calendar note also suspends teaching on New Year's
                # Day (Jan 1-3); Qingguo kept publishing the Friday lesson.
                if event_date.month == 1 and event_date.day <= 3: continue
                # The school-calendar list is term-specific. Other springs do
                # not inherit 2026's Qingming/Labour/Dragon-Boat dates.
                if event_date in spring_holiday_dates(semester):
                    continue
                key=(week,weekday,data["course"],data["class_name"],data["periods"])
                if key in seen: continue
                seen.add(key); events.append({"semester":semester,"employee_id":employee_id,"employee_name":employee_name,
                  "event_date":event_date.isoformat(),"academic_week":week,"weekday":weekday,"course":data["course"],
                  "class_name":data["class_name"],"student_count":data["people"],"periods":data["periods"],
                  "hours":data["hours"],"category":"practice" if practical else "theory","source":"平台:教学安排"})
    # Notes identify concentrated-practice projects and weeks, but do not give
    # daily periods. They remain workload items via parse_note_items(); creating
    # five synthetic "1-6" days here would make the personal-hours sheet false.
    return events


def parse_note_items(notes, semester, employee_id, employee_name):
    items=[]; seen=set()
    for text in notes:
        clean=re.sub(r"^注\d+：", "", text).strip()
        match=re.search(r"(?:\[([^]]+)\])?(.*?)、\[([^]]+)周\]、(.+?)\(第.*?(\d+)人\)",clean)
        if not match: continue
        code=(match.group(1) or "").strip(); course=match.group(2).strip(); weeks=len(week_numbers(match.group(3))); cls=match.group(4).strip(); people=num(match.group(5))
        key=(code,course,cls)
        if key in seen: continue
        seen.add(key)
        kind="internship" if "岗位实习" in course else "thesis" if any(k in course for k in ("毕业设计","毕业论文")) else "training"
        coeff=.5 if kind=="training" else (4 if ("本" in cls or "专升本" in cls) else 3) if kind=="internship" else (6 if "本" in cls or "专升本" in cls else .3)
        hours=(weeks*10 if kind=="training" else weeks*people*.5 if kind=="internship"
               else people*(6 if coeff>=1 else 3) if kind=="thesis" else 0)
        items.append({"kind":kind,"employee_id":employee_id,"employee_name":employee_name,"semester":semester,"course":course,"class_name":cls,
          "course_code":code,"student_count":people,"total_hours":hours,"experiment_hours":0,"experiment_students":0,
          "category_coeff":1,"repeat_coeff":1,"course_coeff":1,"online_coeff":1,"practice_coeff":coeff,"weeks":weeks,
          "instructors":1,"enterprise_coeff":1,"manual_workload":0,"source":"平台:教学安排备注"})
    return items


def install_login_observer(driver):
    """Bound Qingguo's otherwise unbounded AJAX call and retain its result."""
    driver.execute_script("""
        window.__workcountLogin = {state: "pending"};
        if (!window.jQuery || jQuery.ajax.__workcountWrapped) return;
        const originalAjax = jQuery.ajax;
        const wrappedAjax = function(settings) {
            if (!settings || String(settings.url || "").indexOf("cas/logon.action") < 0) {
                return originalAjax.apply(this, arguments);
            }
            const originalSuccess = settings.success;
            const originalError = settings.error;
            const observed = jQuery.extend({}, settings, {
                timeout: 30000,
                success: function(response) {
                    let data = null;
                    try { data = JSON.parse(response); } catch (ignored) {}
                    window.__workcountLogin = {state: "response", data: data};
                    if (originalSuccess) return originalSuccess.apply(this, arguments);
                },
                error: function(xhr, textStatus) {
                    window.__workcountLogin = {
                        state: "network_error",
                        httpStatus: xhr && xhr.status || 0,
                        reason: textStatus || "error"
                    };
                    if (originalError) return originalError.apply(this, arguments);
                }
            });
            return originalAjax.call(this, observed);
        };
        wrappedAjax.__workcountWrapped = true;
        jQuery.ajax = wrappedAjax;
    """)


def login_result(driver):
    try:
        return driver.execute_script("return window.__workcountLogin || null") or {}
    except Exception:
        return {}


def probe_authenticated_session(driver):
    """Check whether CAS accepted the login even if its JavaScript stalled."""
    try:
        driver.get(BASE+"/frame/homes.action")
        return bool(WebDriverWait(driver,SESSION_PROBE_TIMEOUT).until(
            lambda current: "/cas/" not in current.current_url
        ))
    except Exception:
        return False


def login(driver, username, password):
    last_failure = ""
    for attempt in range(LOGIN_ATTEMPTS):
        if _login_once(driver, username, password):
            return
        if probe_authenticated_session(driver):
            return
        last_failure = "青果登录请求超时或网络中断"
    raise RuntimeError(f"{last_failure}（已自动重试），请稍后再试")


def _login_once(driver, username, password):
    driver.get(BASE+"/cas/login.action")
    wait=WebDriverWait(driver,LOGIN_FORM_TIMEOUT)
    wait.until(
        EC.presence_of_element_located((By.ID,"username")),
        f"青果登录页未在 {LOGIN_FORM_TIMEOUT} 秒内加载出账号输入框，请确认浏览器能正常访问青果平台后重试",
    )
    install_login_observer(driver)
    driver.find_element(By.ID,"username1").click(); driver.find_element(By.ID,"username").send_keys(username)
    driver.find_element(By.ID,"password1").click(); driver.find_element(By.ID,"password").send_keys(password)
    driver.find_element(By.ID,"login").click()
    def finished(current):
        if "/cas/" not in current.current_url:
            return True
        if login_result(current).get("state") in ("response", "network_error"):
            return True
        try:
            message = re.sub(r"\s+", " ", current.find_element(By.ID, "msg").text).strip()
            return bool(message and "正在登录" not in message)
        except Exception:
            return False
    try:
        WebDriverWait(driver,LOGIN_RESPONSE_TIMEOUT).until(finished)
    except TimeoutException:
        return False
    result = login_result(driver)
    if result.get("state") == "network_error":
        return False
    data = result.get("data") if result.get("state") == "response" else None
    if isinstance(data, dict):
        if str(data.get("status")) == "200":
            return "/cas/" not in driver.current_url
        message = re.sub(r"\s+", " ", str(data.get("message") or "")).strip().split("|", 1)[0]
        raise RuntimeError(f"青果平台提示：{message}" if message else "青果平台未接受本次登录，请核对账号和密码")
    if "/cas/" in driver.current_url:
        message = ""
        try:
            message = re.sub(r"\s+", " ", driver.find_element(By.ID, "msg").text).strip()
        except Exception:
            pass
        raise RuntimeError(f"青果平台提示：{message}" if message else "青果平台未接受本次登录，请核对账号和密码")
    return True


def restore_session(driver, cookies):
    """Restore the authenticated Qingguo session without submitting credentials again."""
    if not cookies:
        return False
    try:
        driver.get(BASE + "/cas/login.action")
        accepted = 0
        allowed = {"name", "value", "path", "domain", "secure", "httpOnly", "expiry", "sameSite"}
        for raw in cookies:
            cookie = {key: value for key, value in raw.items() if key in allowed}
            if not cookie.get("name") or "value" not in cookie:
                continue
            if cookie.get("sameSite") not in (None, "Strict", "Lax", "None"):
                cookie.pop("sameSite", None)
            try:
                driver.add_cookie(cookie); accepted += 1
            except Exception:
                continue
        if not accepted:
            return False
        driver.get(BASE + "/frame/homes.action")
        return "/cas/" not in driver.current_url
    except Exception:
        return False


def session_cookies(driver):
    """Capture cookies across every Qingguo path, including CAS-only cookies."""
    try:
        cookies = driver.execute_cdp_cmd("Network.getAllCookies", {}).get("cookies", [])
    except Exception:
        cookies = driver.get_cookies()
    return [
        cookie for cookie in cookies
        if str(cookie.get("domain") or "").lstrip(".").lower().endswith("qgjw.suet.edu.cn")
    ]


def save_login_debug(driver, name):
    """Save page HTML, URL and a screenshot when the platform pages fail."""
    try:
        directory=Path.cwd()/"data"/"login-debug"
        directory.mkdir(parents=True,exist_ok=True)
        (directory/f"{name}.html").write_text(driver.page_source or "",encoding="utf-8")
        (directory/f"{name}.txt").write_text(f"url={driver.current_url}\ntitle={getattr(driver,'title','')}\n",encoding="utf-8")
        try:
            driver.save_screenshot(str(directory/f"{name}.png"))
        except Exception:
            pass
        sys.stderr.write(f"login debug saved to {directory / name}\n")
    except Exception:
        pass


def semester_options(driver, timeout=12):
    """Wait until the asynchronously populated semester selector has real values."""
    def read_options(current):
        try:
            values=[(option.get_attribute("value"),option.text.strip()) for option in Select(current.find_element(By.ID,"xnxq")).options if option.get_attribute("value")]
            return values or False
        except Exception:
            return False
    return WebDriverWait(driver,timeout).until(
        read_options,
        f"青果教学安排页面的学期下拉框未在 {timeout} 秒内加载完成，请确认浏览器能正常访问 qgjw.suet.edu.cn 后重试",
    )


def open_schedule_page(driver):
    """Warm up the portal menu before opening the schedule report.

    The direct report URL returns the school's 405 error page until the menu
    has been visited in this session. The old code tried the direct URL first
    and waited 20s for a dropdown that could never appear; warm up first and
    keep the direct URL only as a fallback.
    """
    url=BASE+"/wjstgdfw/jxap.jxapb.html?menucode=T20201"
    try:
        driver.get(BASE+"/frame/homes.action")
        driver.execute_async_script("const d=arguments[arguments.length-1];fetch('/wjstgdfw/jxap.jxapb.html?menucode=T20201',{credentials:'same-origin'}).then(r=>d(r.status)).catch(e=>d(0));")
        driver.get(url)
        return semester_options(driver,30)
    except Exception:
        save_login_debug(driver,"schedule-warmup")
        try:
            driver.get(url)
            return semester_options(driver,15)
        except Exception as exc:
            save_login_debug(driver,"schedule-direct")
            raise RuntimeError(
                "登录成功，但青果“教学安排”页面的学期下拉框加载超时；"
                "请确认浏览器能正常打开 https://qgjw.suet.edu.cn 后重试"
            ) from exc


def open_schedule_page_for_value(driver, value, label):
    """Open the schedule page and select a known semester.

    Wait briefly for the requested option so its real platform label is used
    by the report readiness check; fall back to a constructed option if the
    page has not populated the dropdown yet.
    """
    url=BASE+"/wjstgdfw/jxap.jxapb.html?menucode=T20201"
    def form_ready(current):
        try:
            return bool(current.execute_script(
                "return !!(document.getElementById('xnxq') && document.getElementById('btnQry'))"
            ))
        except Exception:
            return False
    try:
        driver.get(BASE+"/frame/homes.action")
        driver.execute_async_script("const d=arguments[arguments.length-1];fetch('/wjstgdfw/jxap.jxapb.html?menucode=T20201',{credentials:'same-origin'}).then(r=>d(r.status)).catch(e=>d(0));")
        driver.get(url)
        WebDriverWait(driver,15).until(form_ready,"青果教学安排页面的查询表单未在 15 秒内加载完成")
    except Exception:
        driver.get(url)
        WebDriverWait(driver,10).until(form_ready,"青果教学安排页面的查询表单未在 10 秒内加载完成")
    def option_ready(current):
        try:
            for option in Select(current.find_element(By.ID,"xnxq")).options:
                if option.get_attribute("value")==value:
                    text=option.text.strip()
                    if text:
                        return (value,text)
            return False
        except Exception:
            return False
    try:
        found=WebDriverWait(driver,12).until(
            option_ready,
            "青果教学安排页面未在 12 秒内返回所选学期，请稍后重试",
        )
        label=found[1]
    except Exception:
        # The page may still be populating its dropdown; the report query only
        # needs the value, so add a stable fallback option with the label we
        # constructed from the requested semester.
        pass
    driver.execute_script(
        """
        const s=document.getElementById('xnxq');
        if(![...s.options].some(o=>o.value===arguments[0])) s.add(new Option(arguments[1],arguments[0]));
        s.value=arguments[0];
        s.dispatchEvent(new Event('change',{bubbles:true}));
        """,
        value, label,
    )
    return [(value,label)]


def theory_semester_options(driver):
    """Read the available semesters from the teacher-task page (more stable than schedule)."""
    driver.get(BASE+"/frame/jw/teacherstudentmenu.jsp?menucode=T201")
    WebDriverWait(driver,20).until(
        lambda current: current.execute_script("return typeof switchMenu === 'function'"),
        "青果教师任务页面未在 20 秒内加载完成，请确认能访问青果平台后重试",
    )
    time.sleep(2)
    WebDriverWait(driver,20).until(
        EC.frame_to_be_available_and_switch_to_it("frame_1"),
        "青果教师任务页面未在 20 秒内加载出 frame_1，请稍后重试",
    )
    def read_options(current):
        try:
            values=[
                (option.get_attribute("value"),option.text.strip())
                for option in Select(current.find_element(By.ID,"sel_xnxq")).options
                if option.get_attribute("value")
            ]
            return values or False
        except Exception:
            return False
    try:
        options=WebDriverWait(driver,25).until(
            read_options,
            "青果教师任务页面的学期下拉框没有返回可用学期，请稍后重试",
        )
    except Exception:
        save_login_debug(driver,"teacher-frame")
        raise
    finally:
        driver.switch_to.default_content()
    return options


def wait_report_text(driver, expected_text="", timeout=20, message="", require_teacher=True):
    """Wait with cheap DOM text checks, then fetch the report HTML once.

    Polling driver.page_source on every 0.5s was expensive for large reports;
    execute_script only reads document.body.innerText and readyState.
    """
    expected=re.sub(r"\s+","",expected_text or "")
    def ready(current):
        try:
            return bool(current.execute_script(
                r"""
                const root = document.documentElement;
                const html = root ? (root.outerHTML || '') : '';
                const compact = html.replace(/\s+/g, '');
                if (document.readyState === 'loading') return false;
                if (arguments[1] && !html.includes('教师：')) return false;
                return arguments[0] === '' || compact.includes(arguments[0]);
                """,
                expected, bool(require_teacher),
            ))
        except Exception:
            return False
    WebDriverWait(driver,timeout).until(
        ready,
        message or f"青果报表页面未在 {timeout} 秒内加载完成，请稍后重试",
    )
    return driver.page_source


def read_report_frame(driver, frame_id="frmReport", expected_text="", timeout=20):
    """Wait for the report iframe body, not merely for the iframe element."""
    WebDriverWait(driver,timeout).until(EC.frame_to_be_available_and_switch_to_it((By.ID,frame_id)))
    try:
        return wait_report_text(
            driver,
            expected_text,
            timeout,
            f"青果报表页面（{frame_id}）未在 {timeout} 秒内加载完成，请稍后重试",
        )
    except Exception:
        save_login_debug(driver,f"report-{frame_id}")
        raise


def extend_unique_practice(items, additions):
    """Merge practice sources without dropping thesis/internship notes or duplicating rows."""
    def key(item):
        return (item.get("semester",""),re.sub(r"\s+","",item.get("course","")).replace("课程实战","实战"),re.sub(r"\s+","",item.get("class_name","")))
    known={key(item) for item in items if item.get("kind")!="theory"}
    for item in additions:
        marker=key(item)
        if marker not in known:
            items.append(item); known.add(marker)


def main():
    configure_stdio()
    if webdriver is None:
        raise RuntimeError("缺少 Selenium，无法启动青果平台读取组件")
    # Keep Selenium Manager from making a failed driver lookup look like a hung login.
    os.environ.setdefault("SE_TIMEOUT", "20")
    os.environ.setdefault("SE_AVOID_STATS", "true")
    request=json.loads(sys.stdin.readline()); username=str(request.get("username","")).strip(); password=str(request.get("password", "")); cookies=request.get("cookies") or []
    mode=str(request.get("mode") or "sync")
    requested_semester=str(request.get("semester") or "").strip()
    extra_known_codes={str(k):str(v) for k,v in (request.get("known_codes") or {}).items() if v}
    employee_id=str(request.get("employee_id") or username).strip(); employee_name=str(request.get("employee_name","")).strip()
    if not username or (not password and not cookies): raise RuntimeError("平台账号和密码不能为空")
    if mode == "catalog": progress(5,"正在启动青果登录组件")
    driver=start_browser(progress if mode == "catalog" else None)
    items=[]; monthly_rows=[]; schedule_events=[]
    try:
        if mode == "catalog": progress(20,"正在验证青果账号")
        if not restore_session(driver, cookies):
            login(driver,username,password)
        password=""
        home_id,home_name=parse_home_identity(driver.page_source)
        if home_id: employee_id=home_id
        if home_name: employee_name=home_name
        if mode == "auth":
            print(json.dumps({"employee_id":employee_id,"employee_name":employee_name or employee_id,"authenticated":True},ensure_ascii=False))
            return
        save_login_debug(driver,"home")
        progress(55 if mode == "catalog" else 10,"账号验证成功，正在读取可用学期")
        if mode == "catalog":
            errors=[]
            try:
                available_options=open_schedule_page(driver)
            except Exception as schedule_error:
                errors.append(str(schedule_error))
                try:
                    available_options=theory_semester_options(driver)
                except Exception as theory_error:
                    errors.append(str(theory_error))
                    raise RuntimeError("登录成功，但读取青果可用学期失败：" + "；".join(errors)) from theory_error
        elif requested_semester:
            semester_match=re.fullmatch(r"(\d{4})-(\d{4})-([12])",requested_semester)
            if not semester_match:
                raise RuntimeError(f"无法识别学期格式：{requested_semester}")
            year=int(semester_match.group(1)); term=int(semester_match.group(3))-1
            value=f"{year},{term}"
            label=f"{year}-{year+1}学年第{'一' if term==0 else '二'}学期"
            progress(15,f"正在读取教学安排：{label}")
            available_options=open_schedule_page_for_value(driver,value,label)
        else:
            available_options=open_schedule_page(driver)
        if mode == "catalog":
            progress(95,f"已读取 {len(available_options)} 个可用学期")
            print(json.dumps({"employee_id":employee_id,"employee_name":employee_name or employee_id,"college":"","semesters":[semester_key(*map(int,value.split(","))) for value,_ in available_options],"cookies":session_cookies(driver)},ensure_ascii=False))
            return
        semester_options=available_options
        if requested_semester:
            semester_options=[option for option in semester_options if semester_key(*map(int,option[0].split(",")))==requested_semester]
            if not semester_options: raise RuntimeError("平台没有该学期数据")
        schedules={}; inferred_name=""; college=""
        for option_index,(value,label) in enumerate(semester_options):
            progress(15+int(30*option_index/max(1,len(semester_options))),f"正在读取教学安排：{label}")
            Select(driver.find_element(By.ID,"xnxq")).select_by_value(value); driver.execute_script("arguments[0].dispatchEvent(new Event('change',{bubbles:true}));",driver.find_element(By.ID,"xnxq"))
            driver.find_element(By.ID,"btnQry").click()
            try: html=read_report_frame(driver,expected_text=label)
            finally: driver.switch_to.default_content()
            y,t=map(int,value.split(",")); schedules[(y,t)]=html
            ident=re.search(r"教师：\[([^]]+)\]([^<\s]+)",html); dept=re.search(r"部门：([^<]+)",html)
            if ident: employee_id=ident.group(1).strip(); inferred_name=ident.group(2).strip()
            if dept: college=re.sub(r"\s+","",dept.group(1))
        if inferred_name: employee_name=inferred_name

        driver.get(BASE+"/frame/jw/teacherstudentmenu.jsp?menucode=T201")
        WebDriverWait(driver,10).until(
            lambda current: current.execute_script("return typeof switchMenu === 'function'"),
            "青果教师任务页面未在 10 秒内加载完成，请稍后重试",
        )
        WebDriverWait(driver,10).until(
            EC.frame_to_be_available_and_switch_to_it("frame_1"),
            "青果教师任务页面未在 10 秒内加载出 frame_1，请稍后重试",
        )
        WebDriverWait(driver,10).until(
            EC.presence_of_element_located((By.ID,"sel_xnxq")),
            "青果教师任务页面的学期下拉框未在 10 秒内加载完成，请稍后重试",
        )
        terms=[(o.get_attribute("value"),o.text.strip()) for o in Select(driver.find_element(By.ID,"sel_xnxq")).options if o.get_attribute("value")]
        if requested_semester: terms=[option for option in terms if semester_key(*map(int,option[0].split(",")))==requested_semester]
        for term_index,(value,term_label) in enumerate(terms):
            progress(48+int(25*term_index/max(1,len(terms))),f"正在读取理论教学任务：{term_label}")
            Select(driver.find_element(By.ID,"sel_xnxq")).select_by_value(value); Select(driver.find_element(By.ID,"sel_xnxqh")).select_by_value(value)
            driver.find_element(By.ID,"btnQry").click()
            try: html=read_report_frame(driver,expected_text=term_label)
            finally: driver.switch_to.parent_frame()
            y,t=map(int,value.split(",")); items.extend(parse_theory(html,semester_key(y,t),employee_id,employee_name))
        driver.switch_to.default_content()

        progress(74,"正在读取实践教学环节")
        practice_current=[]
        try:
            year,term=next(iter(schedules))
            driver.get(BASE+"/frame/jw/teacherstudentmenu.jsp?menucode=T201")
            WebDriverWait(driver,8).until(lambda current: current.execute_script("return typeof switchMenu === 'function'"))
            try: driver.execute_script("switchMenu('2','T20102','指导实践环节')")
            except Exception: pass
            WebDriverWait(driver,8).until(EC.frame_to_be_available_and_switch_to_it((By.ID,"frame_2")))
            WebDriverWait(driver,8).until(EC.presence_of_element_located((By.ID,"ActionForm")))
            for field_id in ("xn","xn1","xq","sel_xnxq"):
                WebDriverWait(driver,8).until(EC.presence_of_element_located((By.ID,field_id)))
            value=f"{year},{term}"
            driver.execute_script(
                "document.getElementById('xn').value=arguments[0]; document.getElementById('xn1').value=arguments[1]; document.getElementById('xq').value=arguments[2]; const s=document.getElementById('sel_xnxq'); const v=arguments[0]+','+arguments[2]; if(![...s.options].some(o=>o.value===v)) s.add(new Option(v,v)); s.value=v; document.getElementById('ActionForm').action='./jxrw.zdhj_rpt.jsp?random='+Math.random(); document.getElementById('ActionForm').target='frmReport'; document.getElementById('ActionForm').submit();",
                str(year),str(year+1),str(term)
            )
            WebDriverWait(driver,10).until(EC.frame_to_be_available_and_switch_to_it((By.ID,"frmReport")))
            expected=f"{year}-{year+1}学年第{'一' if term==0 else '二'}学期"
            html=wait_report_text(
                driver,
                expected,
                8,
                "青果指导实践环节报表未在 8 秒内加载完成，将使用教学安排备注",
                require_teacher=False,
            )
            practice_current=parse_practice(html,semester_key(year,term),employee_id,employee_name)
        except Exception as exc:
            progress(76,f"实践环节报表未返回，将使用教学安排备注：{str(exc)[:80]}")
        finally: driver.switch_to.default_content()
        extend_unique_practice(items,practice_current)

        theory_semesters={x["semester"] for x in items if x["kind"]=="theory"}
        for schedule_index,((year,term),html) in enumerate(schedules.items()):
            progress(78+int(18*schedule_index/max(1,len(schedules))),f"正在计算第 {schedule_index+1}/{len(schedules)} 个学期")
            semester=semester_key(year,term); month_values,notes=parse_schedule_hours(html,year,term)
            if semester not in theory_semesters:
                # The timetable page carries no course codes, so borrow them by
                # course/class from theory-task rows in this sync and from the
                # server session's previously loaded terms. If neither has a
                # code, the field stays blank and is visibly incomplete.
                known_codes=dict(extra_known_codes)
                for x in items:
                    if x["kind"]=="theory" and x.get("course_code"):
                        clean_course=re.sub(r"\s+","",x["course"])
                        clean_class=re.sub(r"\s+","",x.get("class_name",""))
                        known_codes.setdefault(f"{clean_course}|{clean_class}",x["course_code"])
                        known_codes.setdefault(clean_course,x["course_code"])
                fallback=parse_schedule_theory(html,semester,employee_id,employee_name,known_codes)
                items.extend(fallback)
            term_events=parse_schedule_events(html,year,term,employee_id,employee_name); schedule_events.extend(term_events)
            event_monthly=defaultdict(lambda:[0.0,0.0])
            for event in term_events:
                d=date.fromisoformat(event["event_date"])
                key=month_key_for_date(d,term)
                event_monthly[key][1 if event["category"]=="practice" else 0]+=event["hours"]
            expected=("9月","10月","11月","12-1月") if term==0 else ("3月","4月","5月","6-7月")
            for key in expected:
                theory,practice=event_monthly[key]
                monthly_rows.append({"semester":semester,"employee_id":employee_id,"employee_name":employee_name,"college":college,"department":os.getenv("WORKCOUNT_TEACHER_DEPARTMENT","大数据教研室"),"month_key":key,"theory_hours":theory,"practice_hours":practice})
            extend_unique_practice(items,parse_note_items(notes,semester,employee_id,employee_name))
        progress(98,"正在整理工作量和个人学时数据")
        print(json.dumps({"employee_id":employee_id,"employee_name":employee_name,"college":college,"items":items,"monthly_hours":monthly_rows,"schedule_events":schedule_events,"semesters":[semester_key(*x) for x in schedules],"cookies":session_cookies(driver)},ensure_ascii=False))
    finally:
        password=""
        try:
            driver.quit()
        except Exception as exc:
            # A ChromeDriver/quit timeout must not overwrite an already printed
            # successful catalog/sync JSON response.
            sys.stderr.write(f"platform browser quit warning: {str(exc)[:300]}\n")


def check_browser():
    """Small no-login smoke test used by the Windows CI build."""
    configure_stdio()
    driver = None
    try:
        driver = start_browser()
        capabilities = driver.capabilities or {}
        print(json.dumps({
            "browser": capabilities.get("browserName"),
            "version": capabilities.get("browserVersion"),
        }, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


if __name__=="__main__":
    if "--check-browser" in sys.argv:
        check_browser()
    else:
        try: main()
        except Exception as exc:
            print(json.dumps({"error":str(exc)},ensure_ascii=False)); sys.exit(1)
