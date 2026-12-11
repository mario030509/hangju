"""마감 구조대 — Stlite 공개 실행 파일.

planner.py, file_io.py, ui.py, app.py의 원본을 묶은 파일이다.
소스는 파이썬 표준 모듈로 등록한 뒤 기존 Streamlit 앱을 실행한다.
"""
from __future__ import annotations

import sys as _bundle_sys
from types import ModuleType as _BundleModule


_BUNDLED_SOURCES = {
    'planner': '"""마감 구조대의 일정 계산. 모든 내부 시각은 한국 시각의 분 단위다."""\nfrom __future__ import annotations\n\nfrom dataclasses import dataclass\nfrom datetime import datetime, timedelta, timezone\nimport hashlib\n\nKST = timezone(timedelta(hours=9))\nPRIORITIES = {"높음": 0, "보통": 1, "낮음": 2}\n\n\ndef local_time(value: datetime) -> datetime:\n    if not isinstance(value, datetime):\n        raise ValueError("날짜와 시각이 필요합니다.")\n    if value.tzinfo is not None:\n        value = value.astimezone(KST).replace(tzinfo=None)\n    return value.replace(second=0, microsecond=0)\n\n\ndef now_kst() -> datetime:\n    return local_time(datetime.now(KST))\n\n\ndef duration(minutes: int) -> str:\n    hours, rest = divmod(int(minutes), 60)\n    return f"{hours}시간 {rest}분" if hours and rest else (f"{hours}시간" if hours else f"{rest}분")\n\n\ndef integer(value, name: str, low: int, high: int) -> int:\n    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:\n        raise ValueError(f"{name}: {low}~{high} 사이의 정수를 입력해 주세요.")\n    return value\n\n\n@dataclass(frozen=True)\nclass Task:\n    id: str\n    title: str\n    subject: str\n    due: datetime\n    estimate: int\n    done: int = 0\n    priority: str = "보통"\n\n    def __post_init__(self):\n        for name, value, limit in [("식별자", self.id, 128), ("할 일", self.title, 160), ("과목", self.subject, 80)]:\n            if not isinstance(value, str) or not value.strip() or len(value) > limit:\n                raise ValueError(f"{name}은(는) 1~{limit}글자로 입력해 주세요.")\n        object.__setattr__(self, "due", local_time(self.due))\n        integer(self.estimate, "예상 시간", 1, 60000)\n        integer(self.done, "완료 시간", 0, self.estimate)\n        if self.priority not in PRIORITIES:\n            raise ValueError("우선순위는 높음·보통·낮음 중에서 선택해 주세요.")\n\n    @property\n    def remaining(self):\n        return self.estimate - self.done\n\n\n@dataclass(frozen=True)\nclass Window:\n    start: datetime\n    end: datetime\n\n    def __post_init__(self):\n        object.__setattr__(self, "start", local_time(self.start))\n        object.__setattr__(self, "end", local_time(self.end))\n        if self.end <= self.start:\n            raise ValueError("가능한 시간의 종료는 시작보다 늦어야 합니다.")\n\n\n@dataclass(frozen=True)\nclass Settings:\n    start: datetime\n    days: int = 7\n    block: int = 50\n    rest: int = 10\n    strategy: str = "마감 우선"\n\n    def __post_init__(self):\n        object.__setattr__(self, "start", local_time(self.start))\n        integer(self.days, "계획 기간", 1, 28)\n        integer(self.block, "한 번에 집중할 시간", 5, 180)\n        integer(self.rest, "휴식 시간", 0, 60)\n        if self.strategy not in ("마감 우선", "중요도 우선"):\n            raise ValueError("지원하지 않는 배치 방식입니다.")\n        try:\n            _ = self.end\n        except OverflowError as exc:\n            raise ValueError("계획 종료일을 계산할 수 없습니다. 시작 날짜를 확인해 주세요.") from exc\n\n    @property\n    def end(self):\n        return datetime.combine(self.start.date() + timedelta(days=self.days), datetime.min.time())\n\n\n@dataclass(frozen=True)\nclass Session:\n    id: str\n    task_id: str\n    title: str\n    subject: str\n    priority: str\n    start: datetime\n    end: datetime\n\n    @property\n    def minutes(self):\n        return int((self.end - self.start).total_seconds() // 60)\n\n\n@dataclass\nclass Plan:\n    sessions: list[Session]\n    windows: list[Window]\n    unallocated: dict[str, int]\n    deadline_checks: list[dict]\n\n    @property\n    def planned_minutes(self):\n        return sum(s.minutes for s in self.sessions)\n\n    @property\n    def available_minutes(self):\n        return sum(int((w.end - w.start).total_seconds() // 60) for w in self.windows)\n\n\ndef merge_windows(windows: list[Window], start: datetime, end: datetime) -> list[Window]:\n    """중복·연속 구간을 합치고 계획 범위를 벗어난 부분을 자른다."""\n    clipped = sorted((max(w.start, start), min(w.end, end)) for w in windows\n                     if max(w.start, start) < min(w.end, end))\n    merged = []\n    for begin, finish in clipped:\n        if merged and begin <= merged[-1].end:\n            previous = merged.pop()\n            merged.append(Window(previous.start, max(previous.end, finish)))\n        else:\n            merged.append(Window(begin, finish))\n    return merged\n\n\ndef exclude_completed(windows: list[Window], logs: list[dict]) -> list[Window]:\n    """이미 완료한 계획 구간과 당시의 휴식 구간을 재사용하지 않는다."""\n    result = list(windows)\n    for entry in logs:\n        begin = local_time(datetime.fromisoformat(entry["planned_start"]))\n        end = local_time(datetime.fromisoformat(entry["reserved_until"]))\n        next_result = []\n        for window in result:\n            if end <= window.start or begin >= window.end:\n                next_result.append(window)\n            else:\n                if window.start < begin:\n                    next_result.append(Window(window.start, begin))\n                if end < window.end:\n                    next_result.append(Window(end, window.end))\n        result = next_result\n    return result\n\n\ndef make_plan(tasks: list[Task], windows: list[Window], settings: Settings) -> Plan:\n    """선택한 순서의 탐욕 배치. 마감 후로 밀어 넣지 않고 잔여량을 반환한다.\n\n    모든 작업은 분할 가능하다고 가정한다. 각 작업 구간은 block분 이하이며,\n    구간 사이에는 rest분을 확보한다. 중요도 우선은 마감 충족을 보장하지 않는다.\n    """\n    if len({t.id for t in tasks}) != len(tasks):\n        raise ValueError("할 일 식별자가 중복되었습니다.")\n    if len(tasks) > 500 or len(windows) > 1000:\n        raise ValueError("할 일 500개, 시간 구간 1000개까지 입력할 수 있습니다.")\n    merged = merge_windows(windows, settings.start, settings.end)\n    remaining = {t.id: t.remaining for t in tasks}\n    if settings.strategy == "마감 우선":\n        ordered = sorted(tasks, key=lambda t: (t.due, PRIORITIES[t.priority], t.title, t.id))\n    else:\n        ordered = sorted(tasks, key=lambda t: (PRIORITIES[t.priority], t.due, t.title, t.id))\n    sessions = []\n    ready = settings.start\n    for window in merged:\n        cursor = max(window.start, ready)\n        while cursor < window.end:\n            candidates = [t for t in ordered if remaining[t.id] and t.due > cursor]\n            if not candidates:\n                break\n            task = candidates[0]\n            minutes = min(remaining[task.id], settings.block,\n                          int((min(window.end, task.due) - cursor).total_seconds() // 60))\n            if minutes <= 0:\n                break\n            finish = cursor + timedelta(minutes=minutes)\n            signature = f"{task.id}|{cursor.isoformat()}|{finish.isoformat()}"\n            sessions.append(Session(hashlib.sha256(signature.encode()).hexdigest()[:24],\n                                    task.id, task.title, task.subject, task.priority, cursor, finish))\n            remaining[task.id] -= minutes\n            ready = finish + timedelta(minutes=settings.rest)\n            cursor = ready\n    checks = []\n    for due in sorted({t.due for t in tasks if t.remaining}):\n        needed = sum(t.remaining for t in tasks if t.due <= due)\n        capacity = sum(max(0, int((min(w.end, due) - w.start).total_seconds() // 60)) for w in merged)\n        checks.append({"due": due, "needed": needed, "capacity": capacity,\n                       "shortage": max(0, needed - capacity)})\n    return Plan(sessions, merged, {key: value for key, value in remaining.items() if value}, checks)\n\n\ndef apply_completion(tasks: list[Task], sessions: list[Session], selected: list[str], logs: list[dict], rest=0):\n    """화면에서 선택한 실제 작업 분량만 반영한다. 자동으로 완료 처리하지 않는다."""\n    from dataclasses import replace\n    import uuid\n    lookup = {s.id: s for s in sessions}\n    selected = list(dict.fromkeys(selected))\n    if not selected or any(key not in lookup for key in selected):\n        raise ValueError("현재 계획에서 완료한 작업을 선택해 주세요.")\n    if set(selected) & {entry["session_id"] for entry in logs}:\n        raise ValueError("이미 반영한 완료 기록입니다.")\n    increments = {}\n    for key in selected:\n        session = lookup[key]\n        increments[session.task_id] = increments.get(session.task_id, 0) + session.minutes\n    updated = []\n    for task in tasks:\n        amount = increments.get(task.id, 0)\n        if amount > task.remaining:\n            raise ValueError("남은 작업보다 완료 분량이 큽니다. 계획을 다시 확인해 주세요.")\n        updated.append(replace(task, done=task.done + amount))\n    stamp = now_kst().isoformat()\n    batch = uuid.uuid4().hex\n    additions = [{"id": uuid.uuid4().hex, "batch": batch, "task_id": lookup[key].task_id,\n                  "title": lookup[key].title, "minutes": lookup[key].minutes, "recorded_at": stamp,\n                  "session_id": key, "planned_start": lookup[key].start.isoformat(),\n                  "planned_end": lookup[key].end.isoformat(),\n                  "reserved_until": (lookup[key].end + timedelta(minutes=rest)).isoformat()}\n                 for key in selected]\n    return updated, logs + additions\n\n\ndef undo_completion(tasks: list[Task], logs: list[dict]):\n    from dataclasses import replace\n    if not logs:\n        raise ValueError("취소할 완료 기록이 없습니다.")\n    batch = logs[-1]["batch"]\n    removed = [entry for entry in logs if entry["batch"] == batch]\n    amounts = {}\n    for entry in removed:\n        amounts[entry["task_id"]] = amounts.get(entry["task_id"], 0) + entry["minutes"]\n    lookup = {t.id: t for t in tasks}\n    if any(key not in lookup or lookup[key].done < value for key, value in amounts.items()):\n        raise ValueError("할 일 삭제 또는 완료 시간 수정으로 이 기록은 취소할 수 없습니다.")\n    return ([replace(t, done=t.done - amounts.get(t.id, 0)) for t in tasks],\n            [entry for entry in logs if entry["batch"] != batch])\n',
    'file_io': '"""입력 검증, 개인정보를 서버 파일에 남기지 않는 백업, CSV/ICS 내보내기."""\nfrom dataclasses import asdict\nfrom datetime import datetime, timedelta, timezone\nimport csv\nimport io\nimport json\n\nfrom planner import Task, Window, Settings, Session, KST, integer, local_time, now_kst\n\nMAX_BYTES = 2 * 1024 * 1024\n\n\ndef backup_bytes(tasks, windows, settings, logs, demo=False):\n    document = {"version": 1, "app": "마감 구조대", "saved_at": now_kst().isoformat(),\n                "tasks": [asdict(t) for t in tasks], "windows": [asdict(w) for w in windows],\n                "settings": asdict(settings), "logs": logs, "demo": demo}\n    return json.dumps(document, default=lambda x: x.isoformat(), ensure_ascii=False, indent=2).encode("utf-8")\n\n\ndef read_backup(raw: bytes):\n    """전체 검증이 통과한 결과만 반환하여 현재 계획이 부분적으로 덮이지 않게 한다."""\n    if len(raw) > MAX_BYTES:\n        raise ValueError("백업 파일은 2MB 이하여야 합니다.")\n    try:\n        doc = json.loads(raw.decode("utf-8-sig"))\n        if not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != 1:\n            raise ValueError("지원하지 않는 백업 버전입니다.")\n        if not isinstance(doc.get("tasks"), list) or len(doc["tasks"]) > 500:\n            raise ValueError("할 일은 500개 이하여야 합니다.")\n        if not isinstance(doc.get("windows"), list) or len(doc["windows"]) > 1000:\n            raise ValueError("가능한 시간은 1000개 구간 이하여야 합니다.")\n        tasks = [Task(**{**t, "due": datetime.fromisoformat(t["due"])}) for t in doc["tasks"]]\n        if len({t.id for t in tasks}) != len(tasks):\n            raise ValueError("할 일 식별자가 중복되었습니다.")\n        windows = [Window(datetime.fromisoformat(w["start"]), datetime.fromisoformat(w["end"]))\n                   for w in doc["windows"]]\n        settings = Settings(**{**doc["settings"], "start": datetime.fromisoformat(doc["settings"]["start"])})\n        logs = doc.get("logs", [])\n        if not isinstance(logs, list) or len(logs) > 10000:\n            raise ValueError("완료 기록 형식이 잘못되었습니다.")\n        seen = set()\n        normalized = []\n        for log in logs:\n            required = ("id", "batch", "task_id", "title", "recorded_at", "session_id",\n                        "planned_start", "planned_end", "reserved_until")\n            if not isinstance(log, dict) or any(not isinstance(log.get(k), str) or not log[k] for k in required):\n                raise ValueError("완료 기록에 필수 값이 없습니다.")\n            if any(len(log[k]) > 200 for k in required):\n                raise ValueError("완료 기록의 텍스트가 너무 깁니다.")\n            if log["session_id"] in seen:\n                raise ValueError("완료한 작업 구간이 중복되었습니다.")\n            seen.add(log["session_id"])\n            minutes = integer(log["minutes"], "완료 시간", 1, 180)\n            parsed = {key: local_time(datetime.fromisoformat(log[key])) for key in\n                      ("recorded_at", "planned_start", "planned_end", "reserved_until")}\n            if (parsed["planned_end"] - parsed["planned_start"]).total_seconds() != minutes * 60:\n                raise ValueError("완료 기록의 시간과 분량이 일치하지 않습니다.")\n            rest = (parsed["reserved_until"] - parsed["planned_end"]).total_seconds() / 60\n            if not 0 <= rest <= 60:\n                raise ValueError("완료 기록의 휴식 시간이 잘못되었습니다.")\n            normalized.append({**{k: log[k] for k in required}, "minutes": minutes,\n                               **{k: v.isoformat() for k, v in parsed.items()}})\n        return tasks, windows, settings, normalized, doc.get("demo") is True\n    except (KeyError, TypeError, AttributeError, UnicodeError, json.JSONDecodeError, OverflowError, RecursionError) as exc:\n        raise ValueError("마감 구조대에서 내려받은 올바른 JSON 백업을 선택해 주세요.") from exc\n\n\nCSV_FIELDS = ["id", "할 일", "과목", "마감", "예상(분)", "완료(분)", "우선순위"]\n\n\ndef task_csv(tasks):\n    output = io.StringIO(newline="")\n    writer = csv.writer(output)\n    writer.writerow(CSV_FIELDS)\n    for t in tasks:\n        # Excel이 사용자 텍스트를 수식으로 실행하지 않도록 한다.\n        safe = lambda text: "\'" + text if text.startswith(("=", "+", "-", "@", "\\t", "\\r")) else text\n        writer.writerow([t.id, safe(t.title), safe(t.subject), t.due.isoformat(" ", timespec="minutes"),\n                         t.estimate, t.done, t.priority])\n    return output.getvalue().encode("utf-8-sig")\n\n\ndef read_task_csv(raw):\n    if len(raw) > MAX_BYTES:\n        raise ValueError("CSV 파일은 2MB 이하여야 합니다.")\n    import uuid\n    try:\n        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))\n        required = set(CSV_FIELDS) - {"id"}\n        if not required <= set(reader.fieldnames or []):\n            raise ValueError("CSV 열 이름을 확인해 주세요. 할 일·과목·마감·예상(분)·완료(분)·우선순위가 필요합니다.")\n        result = []\n        for number, row in enumerate(reader, 2):\n            if number > 501:\n                raise ValueError("CSV는 할 일 500개까지 가져올 수 있습니다.")\n            result.append(Task(row.get("id") or uuid.uuid4().hex, row["할 일"].strip(), row["과목"].strip(),\n                               datetime.fromisoformat(row["마감"]), int(row["예상(분)"]),\n                               int(row["완료(분)"]), row["우선순위"]))\n        if len({t.id for t in result}) != len(result):\n            raise ValueError("CSV의 할 일 식별자가 중복되었습니다.")\n        if not result:\n            raise ValueError("CSV에 할 일을 한 개 이상 넣어 주세요.")\n        return result\n    except (KeyError, TypeError, UnicodeError, csv.Error) as exc:\n        raise ValueError("CSV 형식을 확인해 주세요.") from exc\n\n\ndef schedule_csv(sessions):\n    out = io.StringIO(newline="")\n    writer = csv.writer(out)\n    writer.writerow(["날짜", "시작", "종료", "할 일", "과목", "분량(분)", "우선순위"])\n    for s in sessions:\n        safe = lambda value: "\'" + value if value.startswith(("=", "+", "-", "@", "\\t", "\\r")) else value\n        writer.writerow([s.start.date(), s.start.strftime("%H:%M"), s.end.strftime("%H:%M"),\n                         safe(s.title), safe(s.subject), s.minutes, s.priority])\n    return out.getvalue().encode("utf-8-sig")\n\n\ndef calendar_bytes(sessions: list[Session]):\n    def escape(text):\n        return text.replace("\\\\", "\\\\\\\\").replace("\\r\\n", "\\n").replace("\\r", "\\n").replace("\\n", "\\\\n").replace(";", "\\\\;").replace(",", "\\\\,")\n\n    def utc(value):\n        return value.replace(tzinfo=KST).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")\n\n    def fold(line):\n        # RFC 5545: CRLF 뒤 공백 하나로 이어지는 각 줄은 최대 75바이트.\n        result, current = [], ""\n        for char in line:\n            if len((current + char).encode("utf-8")) > 75:\n                result.append(current)\n                current = " "\n            current += char\n        result.append(current)\n        return "\\r\\n".join(result)\n\n    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Deadline Rescue//KO", "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]\n    stamp = utc(now_kst())\n    for s in sessions:\n        lines += ["BEGIN:VEVENT", f"UID:{s.id}@deadline-rescue", f"DTSTAMP:{stamp}",\n                  f"DTSTART:{utc(s.start)}", f"DTEND:{utc(s.end)}", f"SUMMARY:{escape(s.title)}",\n                  f"DESCRIPTION:{escape(s.subject)} / {s.minutes}분 집중", "END:VEVENT"]\n    lines.append("END:VCALENDAR")\n    return ("\\r\\n".join(fold(line) for line in lines) + "\\r\\n").encode("utf-8")\n\n\ndef demo_data(start: datetime):\n    from datetime import time\n    day = start.date()\n    due = lambda offset: datetime.combine(day + timedelta(days=offset), time(23, 59))\n    tasks = [Task("demo-1", "기말 프로젝트 기획 정리", "컴퓨팅 탐색", due(1), 150, 30, "높음"),\n             Task("demo-2", "실험 보고서 작성", "전공 실험", due(2), 210, 0, "높음"),\n             Task("demo-3", "연습문제 3장 풀기", "통계학", due(3), 120, 30, "보통"),\n             Task("demo-4", "발표 슬라이드 만들기", "전공 세미나", due(4), 180, 0, "보통"),\n             Task("demo-5", "영문 자료 읽고 요약", "영어", due(5), 90, 0, "낮음")]\n    windows = []\n    for offset in range(7):\n        date = day + timedelta(days=offset)\n        begin, end = (time(14), time(18)) if date.weekday() >= 5 else (time(19), time(22))\n        windows.append(Window(datetime.combine(date, begin), datetime.combine(date, end)))\n    return tasks, windows, Settings(start), [], True\n',
    'ui': '"""Streamlit 화면 스타일과 사용자 텍스트를 이스케이프한 주간 계획표."""\nfrom datetime import timedelta\nfrom html import escape\nimport hashlib\n\nfrom planner import duration\n\nWEEKDAYS = "월화수목금토일"\nCOLORS = [("#EBEFFF", "#354DB9"), ("#E5F5F1", "#1E6C5C"), ("#FFF2DE", "#86580D"),\n          ("#F4EBFC", "#7145A0"), ("#E8F3FE", "#28678F"), ("#FCEBF0", "#9C3F60")]\n\n\ndef color(subject):\n    return COLORS[int(hashlib.sha256(subject.encode()).hexdigest()[:8], 16) % len(COLORS)]\n\n\nCSS = """\n<style>\nhtml,body,[class*="css"] {font-family:\'Malgun Gothic\',\'Apple SD Gothic Neo\',sans-serif;}\n.brand,.topline,.hero,.section-title,.section-caption,.calendar-wrap,.footer {font-family:\'Malgun Gothic\',\'Apple SD Gothic Neo\',sans-serif;}\n.stApp {background:#F6F8FC;}\n.block-container {max-width:1440px;padding-top:4.5rem;padding-bottom:3rem;}\n[data-testid="stSidebar"] {background:#fff;border-right:1px solid #E4E9F2;}\n[data-testid="stSidebar"] .block-container {padding-top:1.7rem;}\n[data-testid="stSidebar"] h3 {font-size:1rem;}\n[data-testid="stSidebar"] hr {margin:1.3rem 0;}\n[data-testid="stMetric"] {background:white;border:1px solid #E3E8F1;border-radius:14px;padding:18px;}\n[data-testid="stMetricValue"] {font-size:1.65rem;font-weight:750;}\n[data-testid="stMetricLabel"] {font-size:.9rem;color:#53617A;}\n[data-testid="stRadio"] [role="radiogroup"] {gap:8px;}\n[data-testid="stRadio"] [data-baseweb="radio"] {background:#fff;border:1px solid #E2E7F2;border-radius:10px;padding:9px 15px;margin:0;}\n[data-testid="stForm"] {background:#fff;}\n.brand {display:flex;align-items:center;gap:11px;margin-bottom:6px;}\n.brand-mark {display:grid;place-items:center;width:38px;height:38px;background:#3C58E8;color:white;border-radius:12px;font-size:25px;font-weight:700;}\n.brand-name {font-size:1.25rem;font-weight:800;color:#14213A;letter-spacing:-.7px;}\n.brand-sub {font-size:.875rem;color:#64728A;margin-top:3px;}\n.topline {display:flex;justify-content:space-between;align-items:center;margin-bottom:21px;gap:12px;}\n.eyebrow {color:#6A778D;font-size:.875rem;letter-spacing:.08em;font-weight:650;}\n.today-tag {font-size:.875rem;color:#596A86;background:#E9EEF9;padding:7px 12px;border-radius:8px;}\n.hero {position:relative;overflow:hidden;background:#172747;border-radius:20px;padding:22px 28px;margin:14px 0 21px;color:white;}\n.hero:after {content:\'\';position:absolute;width:240px;height:240px;right:-50px;top:-98px;border:38px solid #293E68;border-radius:50%;pointer-events:none;}\n.hero .kicker {position:relative;z-index:1;color:#AABFFB;font-size:.875rem;font-weight:700;margin-bottom:8px;}\n.hero h1 {font-size:2rem;color:#fff;line-height:1.4;letter-spacing:-1px;margin:0 0 9px;padding:0;position:relative;z-index:1;}\n.hero p {font-size:1rem;color:#CED8ED;margin:0;position:relative;z-index:1;max-width:770px;line-height:1.7;}\n.hero-badge {display:inline-block;margin-top:18px;font-size:.875rem;padding:5px 11px;border:1px solid #51658D;border-radius:7px;color:#E4EBFE;}\n.section-title {font-size:1.22rem;font-weight:750;color:#1C2A43;margin:18px 0 4px;letter-spacing:-.4px;}\n.section-caption {font-size:.9rem;color:#64728A;margin-bottom:17px;line-height:1.6;}\n.calendar-wrap {overflow-x:auto;margin:4px 0 17px;padding-bottom:5px;}\n.calendar-grid {display:grid;grid-template-columns:repeat(7,minmax(122px,1fr));min-width:860px;gap:9px;}\n.day {background:#fff;border:1px solid #E1E7F1;border-radius:12px;min-height:263px;padding:12px 9px;}\n.day.is-today {border:1.5px solid #6179EC;}\n.day-header {padding:0 4px 12px;border-bottom:1px solid #EEF1F7;margin-bottom:10px;}\n.day-week {font-size:.875rem;color:#6A778D;}\n.day-number {font-size:1.35rem;font-weight:750;margin:3px 0;color:#23324F;}\n.day-total {font-size:.875rem;color:#7B879D;}\n.session {border-left:3px solid;border-radius:6px;padding:8px 7px;margin:8px 0;overflow-wrap:anywhere;}\n.session-time {font-size:.875rem;font-weight:600;white-space:nowrap;}\n.session-title {font-size:.9rem;line-height:1.45;margin-top:5px;font-weight:650;}\n.session-subject {font-size:.875rem;opacity:.85;margin-top:4px;}\n.empty-day {color:#8793A8;font-size:.875rem;padding:20px 4px;line-height:1.7;}\n.more {font-size:.875rem;color:#63738E;padding:4px;}\n.rule-box {background:#EDF1FC;border-radius:12px;padding:17px 19px;color:#4E6082;font-size:.9rem;line-height:1.8;margin:12px 0;}\n.footer {font-size:.875rem;color:#77859A;border-top:1px solid #E1E7F0;margin-top:35px;padding-top:17px;line-height:1.7;}\n[data-testid="stAlert"] p {font-size:.95rem;}\n@media(max-width:640px){.block-container{padding-top:4rem;padding-left:1rem;padding-right:1rem;}.hero{padding:22px;}.hero h1{font-size:1.55rem;}.hero:after{right:-130px;}.topline{align-items:flex-start;}.eyebrow{letter-spacing:0;}[data-testid="stRadio"] [data-baseweb="radio"]{padding:7px 9px;}[data-testid="stMetric"]{padding:12px;}[data-testid="stMetricValue"]{font-size:1.35rem;}div[data-testid="stHorizontalBlock"]:has([data-testid="stMetric"]){display:grid;grid-template-columns:1fr 1fr;gap:10px;}div[data-testid="stColumn"]:has([data-testid="stMetric"]){width:100%!important;min-width:0!important;}}\n</style>\n"""\n\n\ndef calendar_html(plan, first_day, today):\n    columns = []\n    for index in range(7):\n        day = first_day + timedelta(days=index)\n        sessions = [s for s in plan.sessions if s.start.date() == day]\n        content = []\n        for session in sessions[:5]:\n            background, foreground = color(session.subject)\n            content.append(f\'<div class="session" style="background:{background};color:{foreground};border-color:{foreground}">\'\n                           f\'<div class="session-time">{session.start:%H:%M}–{session.end:%H:%M}</div>\'\n                           f\'<div class="session-title">{escape(session.title)}</div>\'\n                           f\'<div class="session-subject">{escape(session.subject)}</div></div>\')\n        if len(sessions) > 5:\n            content.append(f\'<div class="more">외 {len(sessions)-5}개 · 아래 상세 보기</div>\')\n        if not sessions:\n            content.append(\'<div class="empty-day">배치된 작업이<br>없어요.</div>\')\n        active = " is-today" if day == today else ""\n        columns.append(f\'<div class="day{active}"><div class="day-header"><div class="day-week">{WEEKDAYS[day.weekday()]}요일</div>\'\n                       f\'<div class="day-number">{day.month}.{day.day:02d}</div>\'\n                       f\'<div class="day-total">{duration(sum(s.minutes for s in sessions))}</div></div>{"".join(content)}</div>\')\n    return \'<div class="calendar-wrap"><div class="calendar-grid">\' + "".join(columns) + \'</div></div>\'\n',
}

for _bundle_name, _bundle_source in _BUNDLED_SOURCES.items():
    _bundle_module = _BundleModule(_bundle_name)
    _bundle_module.__file__ = _bundle_name + ".py"
    _bundle_sys.modules[_bundle_name] = _bundle_module
    exec(compile(_bundle_source, _bundle_module.__file__, "exec"), _bundle_module.__dict__)


# app.py — original Streamlit entry point
"""실행: python -m streamlit run app.py"""
from dataclasses import replace
from datetime import datetime, timedelta, time
from html import escape
import math
import uuid

import altair as alt
import pandas as pd
import streamlit as st

from planner import (Task, Window, Settings, PRIORITIES, apply_completion, undo_completion,
                     duration, exclude_completed, make_plan, now_kst)
from file_io import (backup_bytes, calendar_bytes, demo_data, read_backup, read_task_csv,
                     schedule_csv, task_csv)
from ui import CSS, WEEKDAYS, calendar_html

st.set_page_config(page_title="마감 구조대 · 나의 공부 계획", page_icon="🛟", layout="wide")
st.html(CSS)


def install_state(bundle, remember=True):
    if remember and "tasks" in st.session_state:
        st.session_state.previous = (st.session_state.tasks, st.session_state.windows,
                                     st.session_state.settings, st.session_state.logs,
                                     st.session_state.demo)
    for key, value in zip(("tasks", "windows", "settings", "logs", "demo"), bundle):
        st.session_state[key] = value
    st.session_state.revision = st.session_state.get("revision", 0) + 1


def changed(message):
    st.session_state.revision += 1
    st.session_state.demo = False
    st.session_state.flash = message
    st.rerun()


if "tasks" not in st.session_state:
    install_state(demo_data(now_kst()), remember=False)


def sidebar():
    state = st.session_state
    settings = state.settings
    rev = state.revision
    with st.sidebar:
        st.html('<div class="brand"><span class="brand-mark">+</span><div><div class="brand-name">마감구조대</div>'
                '<div class="brand-sub">막막한 할 일을, 가능한 계획으로</div></div></div>')
        st.divider()
        st.subheader("계획 설정")
        with st.form(f"settings-{rev}"):
            start_date = st.date_input("계획 시작일", settings.start.date(), key=f"start-date-{rev}")
            start_time = st.time_input("시작 시각", settings.start.time(), step=300, key=f"start-time-{rev}")
            days = st.selectbox("계획 기간", [7, 14, 21, 28],
                                index=([7, 14, 21, 28].index(settings.days) if settings.days in [7, 14, 21, 28] else 0),
                                format_func=lambda n: f"{n}일", key=f"days-{rev}")
            c1, c2 = st.columns(2)
            block = c1.number_input("집중(분)", 5, 180, settings.block, 5)
            rest = c2.number_input("휴식(분)", 0, 60, settings.rest, 5)
            strategy = st.selectbox("배치 방식", ["마감 우선", "중요도 우선"],
                                    index=0 if settings.strategy == "마감 우선" else 1)
            if st.form_submit_button("설정 적용 · 다시 배치", type="primary", width="stretch"):
                state.settings = Settings(datetime.combine(start_date, start_time), days, int(block), int(rest), strategy)
                changed("새 설정으로 남은 작업을 다시 배치했어요.")
        if st.button("현재 시각부터 다시 계획", width="stretch"):
            state.settings = replace(settings, start=now_kst())
            changed("현재 한국 시각 이후로 남은 작업을 다시 배치했어요.")
        st.caption("모든 날짜와 시각은 한국 시각(KST)입니다.")
        st.divider()
        st.caption("입력은 현재 연결에서 유지돼요. 다시 방문할 때 이어 쓰려면 ‘분석 · 백업’에서 JSON 백업을 내려받아 주세요.")
        with st.expander("예시 · 새 계획"):
            st.caption("데이터를 교체한 직후에는 아래 버튼으로 이전 상태를 되돌릴 수 있어요.")
            if st.button("예시 계획 불러오기", width="stretch"):
                install_state(demo_data(now_kst()))
                st.rerun()
            if st.button("빈 계획 시작", width="stretch"):
                install_state(([], [], Settings(now_kst()), [], False))
                st.rerun()
            if "previous" in state and st.button("교체 전 데이터 되돌리기", width="stretch"):
                previous = state.previous
                install_state(previous)
                st.rerun()


sidebar()
state = st.session_state
settings = state.settings
tasks = state.tasks
open_windows = exclude_completed(state.windows, state.logs)
plan = make_plan(tasks, open_windows, settings)
revision = state.revision

today = now_kst().date()
st.html(f'<div class="topline"><div class="eyebrow">마감구조대 · 나의 공부 계획</div>'
        f'<div class="today-tag">{today:%Y.%m.%d} {WEEKDAYS[today.weekday()]}요일 · KST</div></div>')
page = st.radio("화면 선택", ["내 계획", "할 일 관리", "가능한 시간", "분석 · 백업"],
                horizontal=True, label_visibility="collapsed", key="page")
if "flash" in state:
    st.success(state.pop("flash"))
if state.demo:
    st.caption("예시 데이터로 둘러보는 중이에요. ‘할 일 관리’에서 내용을 바꾸거나 왼쪽에서 빈 계획을 시작할 수 있어요.")


def heading(title, caption):
    st.html(f'<div class="section-title">{escape(title)}</div><div class="section-caption">{escape(caption)}</div>')


def shortage_view():
    if not plan.unallocated:
        if tasks:
            st.success("남은 작업을 모두 마감 전에 배치했어요. 완료한 분량을 반영하면서 계획을 이어가세요.")
        return
    st.warning(f"아직 자리를 찾지 못한 작업이 {duration(sum(plan.unallocated.values()))} 있어요.")
    lookup = {t.id: t for t in tasks}
    with st.expander("미배치 작업과 부족한 시간 확인"):
        rows = []
        for key, amount in plan.unallocated.items():
            task = lookup[key]
            reason = "계획 시작 전에 마감됨" if task.due <= settings.start else "마감 전 시간·휴식 조건에서 미배치"
            if task.due > settings.end:
                reason = "현재 계획 기간 안에서 미배치 · 기간을 늘려 보세요"
            rows.append({"할 일": task.title, "마감": task.due.strftime("%m.%d %H:%M"),
                         "남은 분량": duration(amount), "상태": reason})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        failed = [check for check in plan.deadline_checks if check["shortage"]]
        if failed:
            check = failed[0]
            st.write(f"**{check['due']:%m월 %d일 %H:%M}까지** 끝내야 할 작업은 {duration(check['needed'])}인데, "
                     f"현재 계획에 등록한 시간은 {duration(check['capacity'])}이에요. "
                     f"휴식을 빼기 전에도 최소 **{duration(check['shortage'])}**이 부족해요.")
        else:
            st.caption("총시간이 충분해도 집중 구간 사이의 휴식이나 배치 순서 때문에 작업이 남을 수 있어요.")
        st.caption("‘가능한 시간’에서 시간을 추가하거나, 예상 작업량·마감·배치 방식을 검토해 보세요.")


def dashboard():
    total = sum(t.estimate for t in tasks)
    done = sum(t.done for t in tasks)
    remaining = total - done
    st.html('<section class="hero"><div class="kicker">나의 시간을 위한 작은 구조대</div>'
            '<h1>막막한 할 일, 하나씩.</h1>'
            '<p>마감과 빈 시간을 보고, 오늘 할 일을 나눠 보세요.</p>'
            f'<div class="hero-badge">{settings.start:%m.%d %H:%M}부터 {settings.end-timedelta(days=1):%m.%d}까지 · '
            f'{escape(settings.strategy)} · 집중 {settings.block}분 / 휴식 {settings.rest}분</div></section>')
    cols = st.columns(4)
    for column, label, value in zip(cols, ["남은 작업", "이번 계획에 배치", "미배치 작업", "전체 진행률"],
                                    [duration(remaining), duration(plan.planned_minutes),
                                     duration(sum(plan.unallocated.values())), f"{round(done/total*100) if total else 0}%"]):
        column.metric(label, value)
    if not tasks:
        st.info("먼저 ‘할 일 관리’에서 작업을, ‘가능한 시간’에서 공부할 시간을 등록해 주세요.")
    shortage_view()
    heading("나의 주간 계획", "색은 과목을 구분해요. 집중 구간 사이에는 설정한 휴식 시간이 확보되어 있어요.")
    first = settings.start.date()
    weeks = list(range(math.ceil(settings.days / 7)))
    week = st.selectbox("표시할 주", weeks,
                        format_func=lambda n: f"{n+1}주차 · {(first+timedelta(days=n*7)):%m.%d}부터", label_visibility="collapsed")
    st.html(calendar_html(plan, first + timedelta(days=week * 7), today))
    dates = [first + timedelta(days=i) for i in range(settings.days)]
    chosen = st.selectbox("하루 자세히 보기", dates, format_func=lambda d: f"{d:%m월 %d일} {WEEKDAYS[d.weekday()]}요일")
    sessions = [s for s in plan.sessions if s.start.date() == chosen]
    selected = []
    with st.container(border=True):
        st.write(f"**{chosen:%m월 %d일} · {len(sessions)}개 구간 · {duration(sum(s.minutes for s in sessions))} 집중**")
        if not sessions:
            st.caption("배치된 작업이 없어요. 다른 날짜를 선택하거나 가능한 시간을 추가해 보세요.")
        for session in sessions:
            if st.checkbox(f"{session.start:%H:%M}–{session.end:%H:%M}  |  {session.title} · {duration(session.minutes)}",
                           key=f"complete-{revision}-{session.id}"):
                selected.append(session.id)
        left, right = st.columns(2)
        if left.button("선택한 작업 완료 반영", type="primary", disabled=not selected, width="stretch"):
            try:
                state.tasks, state.logs = apply_completion(tasks, plan.sessions, selected, state.logs, settings.rest)
                changed("완료한 분량을 반영했어요. 사용한 시간은 다시 배치하지 않아요.")
            except ValueError as exc:
                st.error(str(exc))
        if right.button("마지막 완료 반영 취소", disabled=not state.logs, width="stretch"):
            try:
                state.tasks, state.logs = undo_completion(tasks, state.logs)
                changed("마지막으로 반영한 완료 분량을 되돌렸어요.")
            except ValueError as exc:
                st.error(str(exc))
        st.caption("실제로 끝낸 구간만 체크해 주세요. 체크 후 ‘완료 반영’을 눌러야 진행률에 반영돼요.")
    with st.expander("계획을 읽는 방법"):
        st.write("마감 우선은 마감이 빠른 순서로 배치하고, 마감이 같으면 중요도를 봐요. 중요도 우선은 높은 중요도부터 배치하므로 가까운 마감의 작업이 밀릴 수 있어요.")
        st.write("모든 작업은 나눠서 진행할 수 있다고 가정해요. 한 구간은 집중 설정 시간 이하이며, 짧은 빈 시간이나 마지막 남은 분량은 더 짧게 배치돼요. 미배치 작업을 마감 뒤에 넣지는 않아요.")
        st.write("시간이 흘렀다면 왼쪽의 ‘현재 시각부터 다시 계획’을 눌러 미완료 작업을 다시 배치해 주세요.")


def task_management():
    heading("할 일을 가볍게 꺼내 놓기", "마감과 필요한 시간을 적으면 계획이 시작돼요. 예상 시간은 전체 작업량을 뜻해요.")
    with st.expander("새 할 일 추가", expanded=not tasks):
        with st.form(f"add-task-{revision}", clear_on_submit=True):
            c1, c2 = st.columns([2, 1])
            title = c1.text_input("할 일", max_chars=160, placeholder="예: 기말 프로젝트 보고서 작성")
            subject = c2.text_input("과목 · 분류", value="개인", max_chars=80)
            a, b, c = st.columns(3)
            due_date = a.date_input("마감 날짜", settings.start.date() + timedelta(days=1))
            due_time = b.time_input("마감 시각", time(23, 59), step=60)
            priority = c.selectbox("중요도", list(PRIORITIES), index=1)
            a, b = st.columns(2)
            estimate = a.number_input("전체 예상 시간(분)", 1, 60000, 120, 15)
            done = b.number_input("이미 완료한 시간(분)", 0, 60000, 0, 15)
            if st.form_submit_button("할 일 등록", type="primary"):
                try:
                    task = Task(uuid.uuid4().hex, title.strip(), subject.strip(),
                                datetime.combine(due_date, due_time), int(estimate), int(done), priority)
                    if len(tasks) >= 500:
                        raise ValueError("할 일은 500개까지 등록할 수 있어요.")
                    state.tasks = tasks + [task]
                    changed("할 일을 등록하고 계획을 갱신했어요.")
                except ValueError as exc:
                    st.error(str(exc))
    st.caption("표에서 내용을 수정하거나 행을 추가·삭제한 뒤 ‘변경 저장’을 눌러 주세요. 완료 분량은 ‘내 계획’에서 반영해요.")
    frame = pd.DataFrame([{"id": t.id, "할 일": t.title, "과목": t.subject, "마감": t.due,
                           "예상(분)": t.estimate, "완료(분)": t.done, "우선순위": t.priority} for t in tasks],
                         columns=["id", "할 일", "과목", "마감", "예상(분)", "완료(분)", "우선순위"])
    frame["마감"] = pd.to_datetime(frame["마감"])
    edited = st.data_editor(frame, num_rows="dynamic", hide_index=True, width="stretch", key=f"tasks-editor-{revision}",
                            disabled=["완료(분)"], column_config={"id": None,
                            "할 일": st.column_config.TextColumn(required=True, max_chars=160),
                            "과목": st.column_config.TextColumn(required=True, max_chars=80, default="개인"),
                            "마감": st.column_config.DatetimeColumn(required=True, format="YYYY-MM-DD HH:mm", step=60),
                            "예상(분)": st.column_config.NumberColumn(required=True, min_value=1, max_value=60000, step=1, default=60),
                            "완료(분)": st.column_config.NumberColumn(default=0),
                            "우선순위": st.column_config.SelectboxColumn(options=list(PRIORITIES), required=True, default="보통")})
    if st.button("변경 저장", type="primary"):
        try:
            updated = []
            for _, row in edited.iterrows():
                if pd.isna(row["할 일"]) or not str(row["할 일"]).strip():
                    raise ValueError("모든 행에 할 일을 입력하거나 빈 행을 삭제해 주세요.")
                if pd.isna(row["마감"]) or pd.isna(row["예상(분)"]):
                    raise ValueError("마감과 예상 시간을 입력해 주세요.")
                updated.append(Task(str(row["id"]) if pd.notna(row["id"]) else uuid.uuid4().hex,
                                    str(row["할 일"]).strip(), str(row["과목"]).strip() if pd.notna(row["과목"]) else "개인",
                                    pd.Timestamp(row["마감"]).to_pydatetime(), int(row["예상(분)"]),
                                    int(row["완료(분)"]) if pd.notna(row["완료(분)"]) else 0,
                                    row["우선순위"] if pd.notna(row["우선순위"]) else "보통"))
            make_plan(updated, open_windows, settings)
            state.tasks = updated
            changed("할 일 변경을 저장했어요.")
        except (ValueError, TypeError) as exc:
            st.error(str(exc))


def availability_management():
    heading("공부할 수 있는 시간만", "수업·식사·약속을 제외한 빈 시간을 등록해 주세요. 겹치는 구간은 한 번만 계산해요.")
    with st.expander("반복 시간표로 한 번에 채우기", expanded=not state.windows):
        with st.form(f"repeat-{revision}"):
            weekdays = st.multiselect("요일", list(WEEKDAYS), default=list(WEEKDAYS[:5]))
            left, right = st.columns(2)
            begin = left.time_input("공부 시작", time(19), step=300)
            finish = right.time_input("공부 종료", time(22), step=300)
            st.caption("현재 계획 기간에 해당하는 시간표로 전체 교체해요. 하루에 여러 구간이 필요하면 아래 표에서 추가할 수 있어요.")
            if st.form_submit_button("반복 시간표 적용", type="primary"):
                if not weekdays:
                    st.error("요일을 한 개 이상 선택해 주세요.")
                elif begin >= finish:
                    st.error("종료를 시작보다 늦게 설정해 주세요. 자정을 넘는 일정은 날짜별로 나누어 등록해 주세요.")
                else:
                    windows = []
                    for offset in range(settings.days):
                        day = settings.start.date() + timedelta(days=offset)
                        if WEEKDAYS[day.weekday()] in weekdays:
                            windows.append(Window(datetime.combine(day, begin), datetime.combine(day, finish)))
                    state.windows = windows
                    changed("반복 시간표를 적용했어요.")
    frame = pd.DataFrame([{"날짜": w.start.date(), "시작": w.start.time(), "종료": w.end.time()}
                          for w in state.windows], columns=["날짜", "시작", "종료"])
    edited = st.data_editor(frame, num_rows="dynamic", hide_index=True, width="stretch", key=f"windows-editor-{revision}",
                            column_config={"날짜": st.column_config.DateColumn(required=True, format="YYYY-MM-DD"),
                                           "시작": st.column_config.TimeColumn(required=True, format="HH:mm", step=60),
                                           "종료": st.column_config.TimeColumn(required=True, format="HH:mm", step=60)})
    st.caption("자정을 넘는 일정은 날짜별로 나누어 주세요. 계획 시작 전·계획 기간 밖 구간은 배치 계산에서 제외돼요.")
    if st.button("가능한 시간 저장", type="primary"):
        try:
            windows = []
            for _, row in edited.iterrows():
                if any(pd.isna(row[key]) for key in ("날짜", "시작", "종료")):
                    raise ValueError("날짜·시작·종료를 모두 입력하거나 빈 행을 삭제해 주세요.")
                day = pd.Timestamp(row["날짜"]).date()
                windows.append(Window(datetime.combine(day, row["시작"]), datetime.combine(day, row["종료"])))
            if len(windows) > 1000:
                raise ValueError("시간은 1000개 구간까지 등록할 수 있어요.")
            state.windows = windows
            changed("가능한 시간을 저장하고 남은 작업을 다시 배치했어요.")
        except (ValueError, TypeError) as exc:
            st.error(str(exc))
    st.info(f"현재 계획에서 남아 있는 빈 시간은 {duration(plan.available_minutes)}이에요. "
            "완료로 반영한 구간과 당시 휴식 구간을 제외한 값이며, 앞으로 배치할 작업 사이의 휴식은 아직 포함돼 있어요.")


def analysis_and_backup():
    heading("계획을 돌아보고, 이어 쓰기", "배치 결과와 실제 완료 분량을 구분해서 확인해요.")
    chart_rows = []
    for offset in range(settings.days):
        day = settings.start.date() + timedelta(days=offset)
        capacity = sum(int((w.end-w.start).total_seconds() // 60) for w in plan.windows if w.start.date() == day)
        planned = sum(s.minutes for s in plan.sessions if s.start.date() == day)
        chart_rows.extend([{"날짜": f"{day:%m.%d}", "구분": "공부 배치", "시간(분)": planned},
                           {"날짜": f"{day:%m.%d}", "구분": "빈 시간(휴식 포함)", "시간(분)": capacity}])
    chart = alt.Chart(pd.DataFrame(chart_rows)).mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4).encode(
        x=alt.X("날짜:N", sort=None, axis=alt.Axis(labelAngle=0)),
        xOffset="구분:N", y=alt.Y("시간(분):Q", title="분"),
        color=alt.Color("구분:N", scale=alt.Scale(domain=["공부 배치", "빈 시간(휴식 포함)"], range=["#4964E9", "#D8DFEF"]), legend=alt.Legend(title=None, orient="top")),
        tooltip=["날짜:N", "구분:N", "시간(분):Q"]).properties(height=270)
    st.altair_chart(chart, width="stretch")
    heading("작업별 진행", "진행률은 직접 반영한 완료 분량이에요. 계획에 배치한 것만으로는 올라가지 않아요.")
    if not tasks:
        st.caption("할 일을 등록하면 진행률을 볼 수 있어요.")
    for task in sorted(tasks, key=lambda t: t.due):
        st.progress(task.done / task.estimate, text=f"{task.title} · {duration(task.done)} / {duration(task.estimate)}")
    with st.expander("배치 방식 비교"):
        rows = []
        for strategy in ("마감 우선", "중요도 우선"):
            result = make_plan(tasks, open_windows, replace(settings, strategy=strategy))
            rows.append({"방식": strategy, "배치한 작업": duration(result.planned_minutes),
                         "미배치 작업": duration(sum(result.unallocated.values())), "집중 구간 수": len(result.sessions)})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption("마감 우선은 빠른 마감을, 중요도 우선은 높은 중요도를 먼저 고려해요. 휴식과 잘게 나뉜 빈 시간 때문에 이 비교는 최적 일정의 보증이 아니에요.")
    heading("기록과 계획 내보내기", "JSON은 이어 쓰기용, CSV는 표 확인용, ICS는 캘린더 가져오기용이에요.")
    left, right = st.columns(2)
    left.download_button("전체 기록 백업 · JSON", backup_bytes(tasks, state.windows, settings, state.logs, state.demo),
                         file_name="마감구조대_백업.json", mime="application/json", width="stretch")
    right.download_button("할 일 목록 · CSV", task_csv(tasks), file_name="마감구조대_할일.csv", mime="text/csv", width="stretch")
    left, right = st.columns(2)
    left.download_button("배치된 일정 · CSV", schedule_csv(plan.sessions), file_name="마감구조대_계획.csv", mime="text/csv", width="stretch", disabled=not plan.sessions)
    right.download_button("캘린더 일정 · ICS", calendar_bytes(plan.sessions), file_name="마감구조대_계획.ics", mime="text/calendar", width="stretch", disabled=not plan.sessions)
    st.caption("ICS를 캘린더에 가져오면 일정이 등록돼요. 이 앱에서 계획을 수정해도 이미 가져온 캘린더 일정은 자동으로 변경되지 않아요.")
    with st.expander("백업에서 이어 쓰기 · CSV로 할 일 가져오기"):
        mode = st.radio("가져올 파일", ["전체 백업 JSON", "할 일 CSV"], horizontal=True)
        upload = st.file_uploader("파일 선택", type=["json"] if mode == "전체 백업 JSON" else ["csv"], key=f"upload-{mode}-{revision}")
        st.caption("JSON은 전체 데이터를, CSV는 할 일 목록을 교체해요. CSV 교체 시 기존 완료 이력은 초기화하고 파일의 완료 분량을 사용해요. 최대 2MB.")
        if st.button("선택한 파일 가져오기", disabled=upload is None, type="primary"):
            try:
                raw = upload.getvalue()
                if mode == "전체 백업 JSON":
                    bundle = read_backup(raw)
                else:
                    bundle = (read_task_csv(raw), state.windows, settings, [], False)
                install_state(bundle)
                state.flash = "파일을 확인하고 불러왔어요. 왼쪽에서 교체 전 데이터로 되돌릴 수도 있어요."
                st.rerun()
            except (ValueError, OverflowError) as exc:
                st.error(str(exc))
        sample_tasks, *_ = demo_data(settings.start)
        st.download_button("CSV 입력 예시 내려받기", task_csv(sample_tasks), file_name="마감구조대_CSV예시.csv", mime="text/csv")
    with st.expander(f"완료 반영 이력 · {len(state.logs)}개"):
        if state.logs:
            st.dataframe(pd.DataFrame([{"할 일": x["title"], "완료(분)": x["minutes"],
                                        "반영 시각(KST)": x["recorded_at"].replace("T", " ")} for x in reversed(state.logs)]),
                         hide_index=True, width="stretch")
        else:
            st.caption("아직 반영한 완료 기록이 없어요.")


if page == "내 계획":
    dashboard()
elif page == "할 일 관리":
    task_management()
elif page == "가능한 시간":
    availability_management()
else:
    analysis_and_backup()

st.html('<div class="footer">마감구조대 · 예상 작업량을 바탕으로 만드는 나의 공부 계획<br>'
        '할 일 등록 → 가능한 시간 입력 → 계획 확인 → 실제 완료 반영. 연결을 종료하기 전 JSON 백업으로 기록을 보관하세요.</div>')
