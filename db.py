# -*- coding: utf-8 -*-
"""数据库层：建表、迁移、种子数据、通用读写。"""
import sqlite3
import os
import json
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, 'data')
DB_PATH = os.path.join(DATA_DIR, 'party_review.db')
UPLOAD_DIR = os.path.join(DATA_DIR, 'uploads')
SMTP_CONFIG_PATH = os.path.join(DATA_DIR, 'smtp.json')

os.makedirs(UPLOAD_DIR, exist_ok=True)


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS branches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  code TEXT,
  secretary_name TEXT,
  secretary_email TEXT,
  org_member TEXT,
  propaganda_member TEXT,
  discipline_member TEXT,
  deputy_secretary TEXT,
  member_total INTEGER,
  has_group INTEGER DEFAULT 0,
  sort INTEGER
);
CREATE TABLE IF NOT EXISTS work_points (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  year INTEGER,
  title TEXT,
  content TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS task_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  year INTEGER,
  title TEXT,
  requirement TEXT,
  due_date TEXT,
  scope TEXT DEFAULT 'all',
  action_type TEXT,
  keyword TEXT,
  suggestion TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS manual_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch_id INTEGER,
  year INTEGER,
  file_path TEXT,
  file_name TEXT,
  uploaded_at TEXT,
  parse_status TEXT DEFAULT 'pending',
  parse_detail TEXT,
  member_count INTEGER
);
CREATE TABLE IF NOT EXISTS activities (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch_id INTEGER,
  year INTEGER,
  file_id INTEGER,
  type TEXT,
  act_date TEXT,
  act_year INTEGER,
  act_month INTEGER,
  place TEXT,
  host TEXT,
  recorder TEXT,
  should_num INTEGER,
  actual_num INTEGER,
  topic TEXT,
  speaker TEXT,
  attendees TEXT,
  leave_note TEXT,
  body TEXT
);
CREATE TABLE IF NOT EXISTS check_rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT UNIQUE,
  name TEXT,
  action_type TEXT,
  unit TEXT,
  min_count INTEGER,
  sort INTEGER,
  enabled INTEGER DEFAULT 1,
  note TEXT
);
CREATE TABLE IF NOT EXISTS self_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch_id INTEGER,
  year INTEGER,
  rule_key TEXT,
  period_label TEXT,
  status TEXT,
  count INTEGER,
  evidence TEXT,
  alert_level TEXT,
  updated_at TEXT,
  unit TEXT,
  period_index INTEGER
);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch_id INTEGER,
  year INTEGER,
  rule_key TEXT,
  period_label TEXT,
  level TEXT,
  message TEXT,
  created_at TEXT,
  resolved INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS emails (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch_id INTEGER,
  year INTEGER,
  to_email TEXT,
  subject TEXT,
  body TEXT,
  status TEXT DEFAULT 'draft',
  created_at TEXT,
  sent_at TEXT
);
CREATE TABLE IF NOT EXISTS manual_sections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch_id INTEGER,
  year INTEGER,
  key TEXT,
  data TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS content_rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_name TEXT,
  tab TEXT,
  sub_key TEXT,
  short TEXT,
  title TEXT,
  auto_mode TEXT,
  checker TEXT,
  params TEXT,
  suggestion TEXT,
  order_no INTEGER,
  enabled INTEGER DEFAULT 1,
  source TEXT
);
CREATE TABLE IF NOT EXISTS content_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch_id INTEGER,
  year INTEGER,
  rule_id INTEGER,
  auto_status TEXT,
  auto_detail TEXT,
  manual_status TEXT,
  note TEXT,
  reviewer TEXT,
  updated_at TEXT,
  UNIQUE(branch_id, year, rule_id)
);
CREATE TABLE IF NOT EXISTS app_settings (
  key TEXT PRIMARY KEY,
  value TEXT
);
CREATE TABLE IF NOT EXISTS req_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  year INTEGER,
  quarter INTEGER,
  seq INTEGER,
  text TEXT,
  start_date TEXT,
  end_date TEXT,
  keywords TEXT,
  source TEXT,
  enabled INTEGER DEFAULT 1,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS req_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch_id INTEGER,
  year INTEGER,
  req_id INTEGER,
  auto_status TEXT,
  auto_detail TEXT,
  matched TEXT,
  manual_status TEXT,
  note TEXT,
  reviewer TEXT,
  updated_at TEXT,
  UNIQUE(branch_id, year, req_id)
);
"""

# 规定动作规则（来自大红本手册频次要求；enabled 可在「系统设置」里关掉）
DEFAULT_RULES = [
    ('branch_committee', '支委会', '支委会', 'month', 1, 10,
     '每月至少召开一次支委会'),
    ('party_member_meeting', '党员大会', '党员大会', 'quarter', 1, 20,
     '每季度至少召开一次党员大会'),
    ('party_group_meeting', '党小组会', '党小组会', 'month', 1, 30,
     '设党小组的支部每月一次；不设党小组自动不涉及'),
    ('party_class', '党课', '党课', 'year', 1, 40,
     '每年至少一次党课（书记专题党课一般 6 月底前）'),
    ('org_life_meeting', '组织生活会', '组织生活会', 'year', 1, 50,
     '每年至少一次组织生活会'),
    ('democratic_review', '民主评议党员', '民主评议', 'year', 1, 60,
     '每年一次，从组织生活会记录中识别“民主评议”'),
    ('theme_day', '主题党日/主题实践', '主题实践', 'month', 1, 70,
     '每月开展一次主题党日或主题实践活动'),
]


def now_str():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _add_col(conn, table, col, ddl):
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def migrate(conn):
    """给已有数据库补齐新字段，保证老库直接可用。"""
    _add_col(conn, 'self_checks', 'unit', 'unit TEXT')
    _add_col(conn, 'self_checks', 'period_index', 'period_index INTEGER')
    _add_col(conn, 'manual_files', 'member_count', 'member_count INTEGER')
    _add_col(conn, 'check_rules', 'enabled', 'enabled INTEGER DEFAULT 1')
    _add_col(conn, 'check_rules', 'note', 'note TEXT')
    _add_col(conn, 'branches', 'sort', 'sort INTEGER')
    # 支部班子信息：组织委员 / 宣传委员 / 纪检委员 / 副书记 / 总人数
    _add_col(conn, 'branches', 'org_member', 'org_member TEXT')
    _add_col(conn, 'branches', 'propaganda_member', 'propaganda_member TEXT')
    _add_col(conn, 'branches', 'discipline_member', 'discipline_member TEXT')
    _add_col(conn, 'branches', 'deputy_secretary', 'deputy_secretary TEXT')
    _add_col(conn, 'branches', 'member_total', 'member_total INTEGER')
    conn.execute(
        "CREATE TABLE IF NOT EXISTS manual_sections ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, branch_id INTEGER, year INTEGER, "
        "key TEXT, data TEXT, updated_at TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS content_rules ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, group_name TEXT, tab TEXT, sub_key TEXT, "
        "short TEXT, title TEXT, auto_mode TEXT, checker TEXT, params TEXT, suggestion TEXT, "
        "order_no INTEGER, enabled INTEGER DEFAULT 1, source TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS content_checks ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, branch_id INTEGER, year INTEGER, rule_id INTEGER, "
        "auto_status TEXT, auto_detail TEXT, manual_status TEXT, note TEXT, reviewer TEXT, "
        "updated_at TEXT, UNIQUE(branch_id, year, rule_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS req_items ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, year INTEGER, quarter INTEGER, seq INTEGER, "
        "text TEXT, start_date TEXT, end_date TEXT, keywords TEXT, source TEXT, "
        "enabled INTEGER DEFAULT 1, created_at TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS req_checks ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, branch_id INTEGER, year INTEGER, req_id INTEGER, "
        "auto_status TEXT, auto_detail TEXT, matched TEXT, manual_status TEXT, note TEXT, "
        "reviewer TEXT, updated_at TEXT, UNIQUE(branch_id, year, req_id))")


def get_setting(key, default=''):
    conn = get_conn()
    row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return (row['value'] if row and row['value'] is not None else default)


def set_setting(key, value):
    conn = get_conn()
    conn.execute(
        "INSERT INTO app_settings(key, value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    conn.commit()
    conn.close()


def seed_content_rules(conn):
    """内容核查规则库为空时，用《自查对照表》原文初始化。"""
    if conn.execute("SELECT COUNT(*) c FROM content_rules").fetchone()['c']:
        return 0
    try:
        from content_rules_seed import RULES, SOURCE
    except ImportError:
        return 0
    for i, (group, tab, sub, short, title, mode, checker, params, sug) in enumerate(RULES, 1):
        conn.execute(
            "INSERT INTO content_rules(group_name,tab,sub_key,short,title,auto_mode,checker,"
            "params,suggestion,order_no,enabled,source) VALUES(?,?,?,?,?,?,?,?,?,?,1,?)",
            (group, tab, sub, short, title, mode, checker,
             json.dumps(params or {}, ensure_ascii=False), sug, i, SOURCE))
    return len(RULES)


# 规则库升级补丁：只改判定方式，不动用户改过的要求原文 / 建议动作
RULE_PATCHES = [
    ('评定结果与优秀比例是否合规', 'semi', 'review_grades', {}),
]


def patch_content_rules(conn):
    for short, mode, checker, params in RULE_PATCHES:
        conn.execute(
            "UPDATE content_rules SET auto_mode=?, checker=?, params=? WHERE short=?",
            (mode, checker, json.dumps(params, ensure_ascii=False), short))


def init_db():
    conn = get_conn()
    conn.executescript(SCHEMA)
    migrate(conn)

    if conn.execute("SELECT COUNT(*) c FROM branches").fetchone()['c'] == 0:
        cn = ['一', '二', '三', '四', '五', '六', '七', '八']
        for i, ch in enumerate(cn, 1):
            conn.execute(
                "INSERT INTO branches(name, code, has_group, sort) VALUES(?,?,0,?)",
                (f"教师第{ch}支部", f"T{i:02d}", i))

    if conn.execute("SELECT COUNT(*) c FROM check_rules").fetchone()['c'] == 0:
        for key, name, atype, unit, min_count, sort, note in DEFAULT_RULES:
            conn.execute(
                "INSERT INTO check_rules(key,name,action_type,unit,min_count,sort,enabled,note) "
                "VALUES(?,?,?,?,?,?,1,?)", (key, name, atype, unit, min_count, sort, note))
    else:
        # 老库补备注
        notes = {r[0]: r[6] for r in DEFAULT_RULES}
        for key, note in notes.items():
            conn.execute("UPDATE check_rules SET note=? WHERE key=? AND (note IS NULL OR note='')",
                         (note, key))

    seed_content_rules(conn)
    patch_content_rules(conn)
    conn.commit()
    conn.close()


if __name__ == '__main__':
    init_db()
    print('DB ready at', DB_PATH)
